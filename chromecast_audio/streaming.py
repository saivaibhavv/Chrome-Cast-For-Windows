"""Cast Streaming (the protocol Chrome uses for "Cast tab" / mirroring).

Audio is Opus-encoded in 10 ms frames, AES-128-CTR encrypted per frame, and
sent over UDP as Cast RTP packets straight to the speaker. The speaker answers
with RTCP feedback (ACKs, NACKs, receiver reports) on the same socket, and
plays each frame at its capture time + the negotiated playout delay.

Wire formats follow Google's reference implementation, Open Screen:
https://chromium.googlesource.com/openscreen/+/refs/heads/main/cast/streaming/
(impl/rtp_defines.h, rtp_packetizer.cc, frame_crypto.cc, sender_impl.cc,
compound_rtcp_parser.cc, sender_report_builder.cc, public/offer_messages.cc).
"""

from __future__ import annotations

import logging
import os
import random
import socket
import struct
import threading
import time
from bisect import insort
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from fractions import Fraction

import numpy as np
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from pychromecast.controllers import BaseController

log = logging.getLogger(__name__)

WEBRTC_NAMESPACE = "urn:x-cast:com.google.cast.webrtc"
AUDIO_MIRRORING_APP_ID = "85CDB22F"      # "Chrome Audio Mirroring": audio-only speakers
CHROME_MIRRORING_APP_ID = "0F5096E8"     # "Chrome Mirroring": TVs and displays have only this one
# Tried in order. Same webrtc namespace and OFFER/ANSWER protocol in both.
MIRRORING_APP_IDS = (AUDIO_MIRRORING_APP_ID, CHROME_MIRRORING_APP_ID)

SAMPLE_RATE = 48000
CHANNELS = 2
FRAME_SAMPLES = 480                      # 10 ms Opus frames, as Chrome sends
FRAME_SECONDS = FRAME_SAMPLES / SAMPLE_RATE
PAYLOAD_TYPE_OPUS = 127                  # what Chrome sends for audio (see rtp_defines.h)
PAYLOAD_TYPE_VIDEO = 96                  # ... and for video
VIDEO_RATE = 90000                       # video RTP clock (timeBase 1/90000)
# Preference order, tried one codec per OFFER (a receiver offered both takes its own favourite,
# regardless of order). VP8 first: it is what Chrome sends by default, and a Jio set-top box
# (JMSB200A) closes its receiver app a few seconds into an H.264 stream but plays VP8 fine.
VIDEO_CODECS = ("vp8", "h264")

LAUNCH_RETRY_WAITS = (0.7, 1.5, 3.0)      # pauses before trying a receiver app again
MAX_PACKET_SIZE = 1500 - 20 - 8          # Ethernet MTU - IPv4 - UDP
BASE_RTP_HEADER = 19                     # 12 RTP + 7 Cast
MAX_PAYLOAD = MAX_PACKET_SIZE - BASE_RTP_HEADER - 4
MAX_UNACKED_FRAMES = 120
# The receiver keeps its streaming port bound to the last sender's IP:port for
# ~15 s after a stream ends, even across app relaunches. Sending every stream
# from the same local port (as Chrome does within a session) lets reconnects
# and app restarts be accepted immediately.
LOCAL_PORTS = range(50344, 50364)
RTCP_REPORT_INTERVAL = 0.5
RTCP_FIRST_INTERVAL = 0.1                # ...until the receiver has answered the first one
START_PACE_BPS = 24_000_000              # packets leave no faster than this (Open Screen's default)
PACE_HEADROOM = 2.5                      # ...or this many times the video bitrate, if that is more
MIN_PACE_BPS = 3_000_000                 # slowest pace while packets are being lost
PACE_CHECK_SECONDS = 0.1                 # how often the pace is reconsidered
PACE_LOSS = 0.06                         # share of packets asked for again that means "too fast"
BURST_INTERVAL = 0.004                   # pause between bursts while packets are waiting
BURST_SECONDS = 0.010                    # most that may leave at once, in time at the pace above
SOCKET_BUFFER = 1 << 20
NACK_GRACE = 0.01                        # besides the round trip, before a packet reported missing is sent again
VIDEO_BACKLOG_SHARE = 0.6                # skip new pictures once this share of the delay is unacknowledged
NTP_UNIX_OFFSET = 2208988800

_CLOCK0 = time.perf_counter()
_NTP0 = time.time() + NTP_UNIX_OFFSET

RTCP_SR, RTCP_RR, RTCP_APP, RTCP_PSFB, RTCP_XR = 200, 201, 204, 206, 207
SUBTYPE_PLI = 1                          # picture loss indication: "send me a key frame"
SUBTYPE_FEEDBACK = 15
CAST_WORD = struct.unpack(">I", b"CAST")[0]
CST2_WORD = struct.unpack(">I", b"CST2")[0]
ALL_PACKETS_LOST = 0xFFFF


class Cancelled(Exception):
    """The user stopped casting while it was still connecting."""


class NoScreenError(RuntimeError):
    """The device plays sound but can't show a screen."""


# --------------------------------------------------------------------- session
@dataclass
class VideoConfig:
    """The screen stream: offered once per codec, the receiver chooses."""
    width: int
    height: int
    fps: int = 30
    bitrate: int = 8_000_000
    codecs: tuple[str, ...] = VIDEO_CODECS   # what to offer (start_stream offers them one by one)
    ssrc: int = field(default_factory=lambda: random.randint(50001, 99000))  # video's SSRC range
    aes_key: bytes = field(default_factory=lambda: os.urandom(16))
    aes_iv_mask: bytes = field(default_factory=lambda: os.urandom(16))

    def ssrc_for(self, codec: str) -> int:
        return self.ssrc + VIDEO_CODECS.index(codec)

    def streams(self, target_delay_ms: int) -> list[dict]:
        return [{
            "index": 1 + i,
            "type": "video_source",
            "codecName": codec,
            "rtpProfile": "cast",
            "rtpPayloadType": PAYLOAD_TYPE_VIDEO,
            "ssrc": self.ssrc_for(codec),
            "targetDelay": target_delay_ms,
            "aesKey": self.aes_key.hex().upper(),
            "aesIvMask": self.aes_iv_mask.hex().upper(),
            "receiverRtcpEventLog": False,
            "timeBase": f"1/{VIDEO_RATE}",
            "codecParameter": "",
            "maxFrameRate": f"{self.fps}000/1000",
            "maxBitRate": self.bitrate,
            "resolutions": [{"width": self.width, "height": self.height}],
        } for i, codec in enumerate(self.codecs)]


@dataclass
class Negotiated:
    """What the receiver agreed to in its ANSWER."""
    port: int
    audio_ssrc: int
    video_codec: str | None = None
    video_ssrc: int | None = None
    answer: dict = field(default_factory=dict)


@dataclass
class StreamConfig:
    bitrate: int = 128000
    target_delay_ms: int = 200
    sender_ssrc: int = field(default_factory=lambda: random.randint(1, 50000))
    aes_key: bytes = field(default_factory=lambda: os.urandom(16))
    aes_iv_mask: bytes = field(default_factory=lambda: os.urandom(16))
    video: VideoConfig | None = None        # set to mirror the screen as well

    def offer(self, seq_num: int) -> dict:
        streams = [{
                    "index": 0,
                    "type": "audio_source",
                    "codecName": "opus",
                    "rtpProfile": "cast",
                    "rtpPayloadType": PAYLOAD_TYPE_OPUS,
                    "ssrc": self.sender_ssrc,
                    "targetDelay": self.target_delay_ms,
                    "aesKey": self.aes_key.hex().upper(),
                    "aesIvMask": self.aes_iv_mask.hex().upper(),
                    "receiverRtcpEventLog": False,
                    "timeBase": f"1/{SAMPLE_RATE}",
                    "codecParameter": "",
                    "channels": CHANNELS,
                    "bitRate": self.bitrate,
        }]
        if self.video:
            streams += self.video.streams(self.target_delay_ms)
        return {
            "type": "OFFER",
            "seqNum": seq_num,
            "offer": {"castMode": "mirroring", "supportedStreams": streams},
        }


class MirroringController(BaseController):
    """Talks to the mirroring receiver app over urn:x-cast:com.google.cast.webrtc."""

    def __init__(self):
        super().__init__(WEBRTC_NAMESPACE, supporting_app_id=AUDIO_MIRRORING_APP_ID)
        self._answers: dict[int, dict] = {}
        self._cond = threading.Condition()
        self._seq = random.randint(1, 1_000_000)
        self.cancelled: Callable[[], bool] = lambda: False

    def receive_message(self, _message, data: dict) -> bool:
        if data.get("type") == "ANSWER":
            with self._cond:
                self._answers[data.get("seqNum")] = data
                self._cond.notify_all()
        else:
            log.debug("Mirroring app message: %s", data)
        return True

    def _wait(self, done: threading.Event, timeout: float) -> bool:
        """Wait for ``done``, giving up at once when casting is stopped."""
        deadline = time.monotonic() + timeout
        while not done.wait(0.05):
            if self.cancelled():
                raise Cancelled
            if time.monotonic() >= deadline:
                return False
        return True

    def launch_app(self, timeout: float = 20, video: bool = False) -> str:
        """Start a mirroring receiver app; returns the app id that launched.

        Audio-only speakers have "Chrome Audio Mirroring"; TVs answer NOT_FOUND
        for it and only have "Chrome Mirroring", so fall back to that. Showing the
        screen needs the latter (the audio-only app has no display).
        """
        reason = None
        for app_id in ((CHROME_MIRRORING_APP_ID,) if video else MIRRORING_APP_IDS):
            for wait in (*LAUNCH_RETRY_WAITS, 0):
                done = threading.Event()
                result: dict = {}

                def cb(ok, resp, result=result, done=done):
                    result["ok"] = ok
                    result["resp"] = resp
                    done.set()

                self.supporting_app_id = app_id
                self._socket_client.receiver_controller.launch_app(app_id, callback_function=cb)
                if not self._wait(done, timeout):
                    raise RuntimeError("The speaker didn't start its audio-mirroring receiver (no response)")
                if result.get("ok"):
                    return app_id
                resp = result.get("resp") or {}
                reason = resp.get("reason") or resp.get("type") or "launch failed"
                log.info("Receiver app %s did not launch (%s)", app_id, reason)
                if reason == "NOT_FOUND":
                    break                # this device doesn't have the app: try the next one
                self._wait(threading.Event(), wait)   # e.g. SYSTEM_ERROR while the last session is still closing
        if video and reason == "NOT_FOUND":
            raise NoScreenError("This device can't show a screen.")
        raise RuntimeError(f"The speaker didn't start its audio-mirroring receiver ({reason})")

    def negotiate(self, config: StreamConfig, timeout: float = 10) -> Negotiated:
        """Send an OFFER; return what the ANSWER accepted (UDP port, receiver SSRCs, video codec)."""
        self._seq += 1
        seq = self._seq
        self.send_message(config.offer(seq), no_add_request_id=True)
        deadline = time.monotonic() + timeout
        with self._cond:
            while seq not in self._answers and time.monotonic() < deadline:
                if self.cancelled():
                    raise Cancelled
                self._cond.wait(0.1)
            answer = self._answers.pop(seq, None)
        if answer is None:
            raise TimeoutError("The speaker didn't answer the stream offer")
        if answer.get("result") != "ok":
            raise RuntimeError(f"The speaker rejected the stream: {answer.get('error')}")
        body = answer["answer"]
        indexes, ssrcs = body["sendIndexes"], body["ssrcs"]
        got = Negotiated(int(body["udpPort"]), int(ssrcs[indexes.index(0)]), answer=body)
        if config.video:
            for i, codec in enumerate(config.video.codecs):
                if 1 + i in indexes:
                    got.video_codec, got.video_ssrc = codec, int(ssrcs[indexes.index(1 + i)])
                    break
            else:
                raise NoScreenError("This device can't show a screen.")
        return got


# ---------------------------------------------------------------------- opus
class OpusEncoder:
    """PCM (int16 stereo, any rate) -> list of 10 ms Opus packets."""

    def __init__(self, bitrate: int, input_rate: int):
        import av

        self._av = av
        self.input_rate = input_rate
        self.ctx = av.CodecContext.create("libopus", "w")
        self.ctx.sample_rate = SAMPLE_RATE
        self.ctx.layout = "stereo"
        self.ctx.format = "s16"
        self.ctx.bit_rate = bitrate
        self.ctx.time_base = Fraction(1, SAMPLE_RATE)
        self.ctx.options = {"frame_duration": "10", "application": "audio"}
        self.resampler = (av.AudioResampler(format="s16", layout="stereo", rate=SAMPLE_RATE)
                          if input_rate != SAMPLE_RATE else None)
        self._pts = 0

    def encode(self, pcm: bytes) -> list[bytes]:
        av = self._av
        frame = av.AudioFrame.from_ndarray(np.frombuffer(pcm, np.int16).reshape(1, -1),
                                           format="s16", layout="stereo")
        frame.sample_rate = self.input_rate
        frames = self.resampler.resample(frame) if self.resampler else [frame]
        out = []
        for f in frames:
            f.pts = self._pts
            self._pts += f.samples
            out.extend(bytes(p) for p in self.ctx.encode(f))
        return out


# -------------------------------------------------------------------- sender
class _Slot:
    """One frame the receiver has not acknowledged yet."""
    __slots__ = ("frame_id", "rtp_ts", "packets", "sent", "pending", "acked")

    def __init__(self, frame_id: int, rtp_ts: int, packets: list[bytearray]):
        self.frame_id = frame_id
        self.rtp_ts = rtp_ts
        self.packets = packets
        self.sent = [0.0] * len(packets)                # when each packet last left (0 = never)
        self.pending = deque(range(len(packets)))       # packets waiting to be (re)sent, in order
        self.acked = False


def _expand(truncated: int, reference: int, greater_than: bool) -> int:
    """Expand an 8-bit frame ID relative to a full one (see FrameId::Expand*)."""
    if greater_than:      # smallest id > reference with these low bits
        candidate = (reference & ~0xFF) | truncated
        while candidate <= reference:
            candidate += 256
        return candidate
    candidate = (reference & ~0xFF) | truncated   # largest id <= reference
    while candidate > reference:
        candidate -= 256
    return candidate


class CastTransport:
    """The UDP socket the streams to one receiver share, and the one thread that sends on it.

    The receiver binds its streaming port to one sender IP:port, so the audio and
    video streams must leave from the same local port; its RTCP replies come back
    on it too and every stream picks out the ones addressed to it (by SSRC).

    Packets leave in small bursts at a limited rate (cf. Open Screen's SenderPacketRouter).
    A key frame is hundreds of packets: sent all at once they overflow the Wi-Fi queue, which
    loses them and holds up the sound behind them. Clock reports go first, then audio, then video.
    """

    def __init__(self):
        self.max_pace_bps = self.pace_bps = float(START_PACE_BPS)
        self._pace_checked = 0.0
        self._pace_sent = self._pace_resent = 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for option in (socket.SO_SNDBUF, socket.SO_RCVBUF):
            try:
                self.sock.setsockopt(socket.SOL_SOCKET, option, SOCKET_BUFFER)
            except OSError:
                pass
        for local_port in [*LOCAL_PORTS, 0]:
            try:
                self.sock.bind(("0.0.0.0", local_port))
                break
            except OSError:
                continue
        self.sock.settimeout(0.05)
        try:
            self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, 0xB8)  # DSCP EF, like Chrome
        except OSError:
            pass
        self.senders: list[CastStreamingSender] = []
        self.wake = threading.Event()       # a stream has something to send
        self._running = True
        self._threads = [threading.Thread(target=self._rx_loop, name="rtcp-rx", daemon=True),
                         threading.Thread(target=self._tx_loop, name="cast-tx", daemon=True)]
        for thread in self._threads:
            thread.start()

    def allow_bitrate(self, bits_per_second: float) -> None:
        """Let packets leave at least this fast while the network copes."""
        self.max_pace_bps = max(START_PACE_BPS, bits_per_second)
        self.pace_bps = self.max_pace_bps

    def add(self, sender: CastStreamingSender) -> None:
        self.senders = sorted([*self.senders, sender], key=lambda s: s.is_video)     # audio first

    def remove(self, sender: CastStreamingSender) -> None:
        self.senders = [s for s in self.senders if s is not sender]

    def send(self, packet: bytes | bytearray, addr: tuple[str, int]) -> None:
        try:
            self.sock.sendto(packet, addr)
        except OSError as e:                # lost, like on the network: the receiver will ask again
            log.debug("sendto failed: %s", e)

    def _adjust_pace(self, now: float) -> None:
        """Slow down while the network loses packets, speed up again gently (about 10% a second)."""
        if now - self._pace_checked < PACE_CHECK_SECONDS:
            return
        self._pace_checked = now
        sent = sum(s.packets_sent for s in self.senders)
        resent = sum(s.retransmits for s in self.senders)
        new_sent, new_resent = sent - self._pace_sent, resent - self._pace_resent
        self._pace_sent, self._pace_resent = sent, resent
        if new_resent > max(3, new_sent * PACE_LOSS):
            self.pace_bps = max(MIN_PACE_BPS, self.pace_bps * 0.75)
        else:
            self.pace_bps = min(self.max_pace_bps, self.pace_bps * 1.01)

    def _tx_loop(self) -> None:
        budget, last = 0.0, time.perf_counter()
        while self._running:
            self.wake.clear()
            now = time.perf_counter()
            self._adjust_pace(now)
            rate = self.pace_bps / 8
            # Unused time is worth one burst at most, so a pause never turns into a flood.
            budget = min(budget + (now - last) * rate, rate * BURST_SECONDS)
            last = now
            due = now + 0.5
            blocked = False
            senders = self.senders
            for sender in senders:
                due = min(due, sender.send_report_if_due(now))
            for sender in senders:
                while budget > 0:
                    sent = sender.send_next_packet(now)
                    if not sent:
                        break
                    budget -= sent
                blocked = blocked or (budget <= 0 and sender.has_pending())
                due = min(due, sender.next_kickstart())
            if blocked:
                time.sleep(BURST_INTERVAL)          # more to send, next burst
            else:
                self.wake.wait(max(0.001, due - time.perf_counter()))

    def _rx_loop(self) -> None:
        while self._running:
            try:
                data, source = self.sock.recvfrom(4096)
            except (TimeoutError, ConnectionResetError):     # reset: Windows reporting an earlier send's ICMP error
                continue
            except OSError:
                if not self._running:
                    return
                time.sleep(0.05)
                continue
            for sender in self.senders:
                if source[0] == sender.addr[0]:
                    sender.on_datagram(data)

    def close(self) -> None:
        self._running = False
        self.wake.set()
        try:
            self.sock.close()
        except OSError:
            pass
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(1)


class CastStreamingSender:
    """One Cast RTP stream (audio or video) to a receiver, with RTCP handling."""

    def __init__(self, host: str, port: int, config: StreamConfig, receiver_ssrc: int,
                 on_event: Callable[..., None] | None = None, *,
                 transport: CastTransport | None = None, video: VideoConfig | None = None):
        """``video``: send the screen stream described by it (``config`` still gives the
        target delay); ``transport``: share a socket with another stream."""
        self.addr = (host, port)
        self.cfg = config
        self.is_video = video is not None
        self.ssrc = video.ssrc if video else config.sender_ssrc
        self.aes_key = video.aes_key if video else config.aes_key
        self.aes_iv_mask = video.aes_iv_mask if video else config.aes_iv_mask
        self.rate = VIDEO_RATE if video else SAMPLE_RATE
        self.payload_type = PAYLOAD_TYPE_VIDEO if video else PAYLOAD_TYPE_OPUS
        self.receiver_ssrc = receiver_ssrc
        self.on_event = on_event or (lambda *a, **k: None)
        self.target_delay = config.target_delay_ms / 1000
        self.wants_keyframe = False      # set on loss; the encoder should send a key frame

        self._lock = threading.Lock()
        self._seq = random.randint(0, 0xFFFF)
        self._slots: dict[int, _Slot] = {}
        self._to_send: list[int] = []    # ids of frames with packets waiting, oldest first
        self.last_frame_id = -1
        self.last_key_id = -1
        self.checkpoint = -1
        self._latest_expected = -1
        self.rtt = 0.0
        self.playout_delay_ms = config.target_delay_ms

        self._sr_rtp = 0
        self._sr_ref = None
        self._sr_due = 0.0
        self._sr_ids: dict[int, float] = {}
        self.packets_sent = 0
        self._octets_sent = 0

        self.last_rtcp = 0.0
        self.last_progress = 0.0     # when the receiver last ACKed new audio
        self.frames_sent = 0
        self.frames_dropped = 0
        self.retransmits = 0

        self._owns_transport = transport is None
        self.transport = transport or CastTransport()
        self.sock = self.transport.sock
        self.transport.add(self)

    # ---- clocks
    def now(self) -> float:
        return time.perf_counter()

    def _ntp(self, t: float) -> int:
        secs = _NTP0 + (t - _CLOCK0)
        whole = int(secs)
        return ((whole & 0xFFFFFFFF) << 32) | int((secs - whole) * (1 << 32))

    # ---- queueing media
    def _crypt(self, frame_id: int, data: bytes) -> bytes:
        nonce = bytearray(16)
        struct.pack_into(">I", nonce, 8, frame_id & 0xFFFFFFFF)
        nonce = bytes(a ^ b for a, b in zip(nonce, self.aes_iv_mask, strict=False))
        enc = Cipher(algorithms.AES(self.aes_key), modes.CTR(nonce)).encryptor()
        return enc.update(data) + enc.finalize()

    def _packetize(self, frame_id: int, rtp_ts: int, payload: bytes, key: bool = True) -> list[bytearray]:
        n = max(1, -(-len(payload) // MAX_PAYLOAD))
        packets = []
        for pid in range(n):
            chunk = payload[pid * MAX_PAYLOAD:(pid + 1) * MAX_PAYLOAD]
            last = pid == n - 1
            hdr = struct.pack(
                ">BBHII" "BBHHB",
                0x80, (0x80 if last else 0) | self.payload_type, 0, rtp_ts & 0xFFFFFFFF,
                self.ssrc,
                (0x80 if key else 0) | 0x40,  # key frame?, reference frame ID present, 0 extensions
                frame_id & 0xFF, pid, n - 1,
                # key frames (all audio frames) reference themselves, others the previous frame
                (frame_id if key else frame_id - 1) & 0xFF,
            )
            packets.append(bytearray(hdr + chunk))
        return packets

    def _in_flight(self, rtp_ts: int) -> float:
        """Seconds of media between the oldest unacknowledged frame and ``rtp_ts``."""
        oldest = self._slots.get(self.checkpoint + 1)
        return (rtp_ts - oldest.rtp_ts) / self.rate if oldest is not None else 0.0

    def backlog(self) -> float:
        """Seconds of media sent (or queued) that the receiver has not acknowledged."""
        with self._lock:
            newest = self._slots.get(self.last_frame_id)
            return self._in_flight(newest.rtp_ts) if newest is not None else 0.0

    def congested(self, rtp_ts: int) -> bool:
        """Whether a video frame captured at ``rtp_ts`` should be skipped *before* encoding it. An
        unencoded frame costs nothing; dropping an encoded one breaks the chain of pictures and
        costs a key frame, which is the last thing a struggling network needs."""
        with self._lock:
            return (self.last_frame_id + 1 - self.checkpoint > MAX_UNACKED_FRAMES
                    or self._in_flight(rtp_ts) > self.target_delay * VIDEO_BACKLOG_SHARE)

    def send_frame(self, data: bytes, rtp_ts: int, reference_time: float, key: bool = True) -> bool:
        """Queue one frame (a 10 ms Opus packet, or one encoded video frame). Returns
        False if it was dropped because the receiver is too far behind (same rules as
        Open Screen's SenderImpl); a dropped video frame breaks the chain, so the next
        one must be a key frame (``wants_keyframe``)."""
        with self._lock:
            frame_id = self.last_frame_id + 1
            if self.is_video and self.wants_keyframe and not key:
                self.frames_dropped += 1     # a delta frame would reference a frame the receiver lacks
                return False
            if (frame_id - self.checkpoint > MAX_UNACKED_FRAMES
                    or self._in_flight(rtp_ts) > max(self.target_delay, 0.082)):
                self.frames_dropped += 1
                self.wants_keyframe = True
                return False
        # Only the thread feeding this stream adds frames, so the id stays ours outside the lock.
        slot = _Slot(frame_id, rtp_ts, self._packetize(frame_id, rtp_ts, self._crypt(frame_id, data), key))
        with self._lock:
            if key:
                self.wants_keyframe = False
                self.last_key_id = frame_id
            self._slots[frame_id] = slot
            self._to_send.append(frame_id)
            self.last_frame_id = frame_id
            # The receiver's clock is fitted to these: they must never run backwards.
            self._sr_ref = reference_time if self._sr_ref is None else max(reference_time, self._sr_ref)
            self._sr_rtp = rtp_ts
            self.frames_sent += 1
            if self.rtt == 0.0 and frame_id == 0:
                self._sr_due = 0.0           # receivers ignore a frame that arrives before the first report
        self.transport.wake.set()
        return True

    # ---- sending (called by the transport's thread)
    def has_pending(self) -> bool:
        return bool(self._to_send)

    def send_next_packet(self, now: float) -> int:
        """Send the oldest packet waiting, or a kickstart if one is due. Returns the bytes sent (0 = nothing to do)."""
        with self._lock:
            while self._to_send:
                slot = self._slots.get(self._to_send[0])
                if slot is None or slot.acked or not slot.pending:
                    self._to_send.pop(0)
                    continue
                return self._send_packet(slot, slot.pending.popleft(), now)
            if now >= self._kickstart_at():
                slot = self._slots[self.last_frame_id]
                return self._send_packet(slot, len(slot.packets) - 1, now)
            return 0

    def next_kickstart(self) -> float:
        with self._lock:
            return self._kickstart_at()

    def _kickstart_at(self) -> float:
        """When to re-send the newest frame's last packet, because the receiver has not shown that it
        knows about that frame (sender_impl.cc ChooseKickstartPacket)."""
        slot = self._slots.get(self.last_frame_id)
        if slot is None or slot.pending or slot.acked or self._latest_expected >= self.last_frame_id:
            return float("inf")
        return slot.sent[-1] + max(self.target_delay / 20, self.rtt * 2)

    def _send_packet(self, slot: _Slot, pid: int, now: float) -> int:
        pkt = slot.packets[pid]
        struct.pack_into(">H", pkt, 2, self._seq)
        self._seq = (self._seq + 1) & 0xFFFF
        self.transport.send(pkt, self.addr)
        slot.sent[pid] = now
        self.packets_sent += 1
        self._octets_sent += len(pkt) - BASE_RTP_HEADER
        return len(pkt)

    # ---- RTCP out
    def send_report_if_due(self, now: float) -> float:
        """Send a sender report when it is time; returns when the next one is due."""
        with self._lock:
            if self._sr_ref is None:
                return float("inf")
            if now >= self._sr_due:
                self._send_sender_report(self.now())
                # Until the receiver has answered one, it may not have any: repeat quickly.
                self._sr_due = now + (RTCP_REPORT_INTERVAL if self.rtt else RTCP_FIRST_INTERVAL)
            return self._sr_due

    def _send_sender_report(self, now: float) -> None:
        rtp = (self._sr_rtp + round((now - self._sr_ref) * self.rate)) & 0xFFFFFFFF
        ntp = self._ntp(now)
        pkt = struct.pack(">BBHIQIII", 0x80, RTCP_SR, 6, self.ssrc, ntp, rtp,
                          self.packets_sent & 0xFFFFFFFF, self._octets_sent & 0xFFFFFFFF)
        self._sr_ids[(ntp >> 16) & 0xFFFFFFFF] = now
        if len(self._sr_ids) > 64:
            for k in list(self._sr_ids)[:-32]:
                del self._sr_ids[k]
        self.transport.send(pkt, self.addr)

    # ---- RTCP in
    def on_datagram(self, data: bytes) -> None:
        """An RTCP packet from the shared socket (it may be for another stream: those are ignored)."""
        now = self.now()
        try:
            with self._lock:
                self._parse_rtcp(data, now)
                waiting = bool(self._to_send)
            self.last_rtcp = now
            if waiting:
                self.transport.wake.set()
        except Exception:
            log.debug("Bad RTCP packet", exc_info=True)

    def _parse_rtcp(self, buf: bytes, now: float) -> None:
        off = 0
        while off + 4 <= len(buf):
            b0, ptype, words = struct.unpack_from(">BBH", buf, off)
            if b0 >> 5 != 0b100:
                return
            count_or_subtype = b0 & 0x1F
            payload = buf[off + 4: off + 4 + words * 4]
            off += 4 + words * 4
            if ptype == RTCP_RR:
                self._on_receiver_report(payload, count_or_subtype, now)
            elif ptype == RTCP_PSFB and count_or_subtype == SUBTYPE_FEEDBACK:
                self._on_feedback(payload, now)
            elif ptype == RTCP_PSFB and count_or_subtype == SUBTYPE_PLI:
                # Repeated until a key frame arrives: one already on its way will do.
                if (len(payload) >= 8 and struct.unpack_from(">II", payload) == (self.receiver_ssrc, self.ssrc)
                        and self.checkpoint >= self.last_key_id):
                    self.wants_keyframe = True

    def _on_receiver_report(self, p: bytes, count: int, now: float) -> None:
        if len(p) < 4 or struct.unpack_from(">I", p)[0] != self.receiver_ssrc or count < 1:
            return
        for i in range(count):
            block = p[4 + i * 24: 4 + (i + 1) * 24]
            if len(block) < 24:
                return
            ssrc, _lost, _ehsn, _jitter, lsr, dlsr = struct.unpack(">IIIIII", block)
            if ssrc != self.ssrc or not lsr:
                continue
            sent_at = self._sr_ids.get(lsr)
            if sent_at is None:
                continue
            rtt = max(now - sent_at - dlsr / 65536, 0.000075)
            rtt = min(rtt, self.target_delay)
            if self.rtt == 0.0:
                self.rtt = rtt
            elif rtt > self.rtt:
                self.rtt = (self.rtt + rtt) / 2
            else:
                self.rtt = (7 * self.rtt + rtt) / 8

    def _on_feedback(self, p: bytes, now: float) -> None:
        if len(p) < 16:
            return
        rx_ssrc, tx_ssrc, ident, ckpt8, nloss, delay_ms = struct.unpack_from(">IIIBBH", p)
        if rx_ssrc != self.receiver_ssrc or tx_ssrc != self.ssrc or ident != CAST_WORD:
            return
        if self.last_frame_id < 0:
            return
        checkpoint = _expand(ckpt8, self.last_frame_id, greater_than=False)
        if checkpoint < self.checkpoint:
            return
        self.playout_delay_ms = delay_ms
        # Everything up to the checkpoint is received: forget it.
        if checkpoint > self.checkpoint:
            self.last_progress = now
        while self.checkpoint < checkpoint:
            self.checkpoint += 1
            self._slots.pop(self.checkpoint, None)
        self._latest_expected = max(self._latest_expected, checkpoint)

        pos = 16
        nacks: list[tuple[int, int]] = []
        for _ in range(nloss):
            if pos + 4 > len(p):
                return
            fid8, pid, bits = struct.unpack_from(">BHB", p, pos)
            pos += 4
            fid = _expand(fid8, checkpoint, greater_than=True)
            nacks.append((fid, pid))
            if pid != ALL_PACKETS_LOST:
                while bits:
                    pid += 1
                    if bits & 1:
                        nacks.append((fid, pid))
                    bits >>= 1

        # Optional CST2 frame-level ACK bit vector.
        if pos + 6 <= len(p) and struct.unpack_from(">I", p, pos)[0] == CST2_WORD:
            octets = p[pos + 5]
            start = checkpoint + 2
            for i in range(octets):
                if pos + 6 + i >= len(p):
                    break
                bits = p[pos + 6 + i]
                fid = start + i * 8
                while bits:
                    if bits & 1 and fid <= self.last_frame_id:
                        slot = self._slots.get(fid)
                        if slot:
                            slot.acked = True
                        self._latest_expected = max(self._latest_expected, fid)
                    fid += 1
                    bits >>= 1

        too_recent = now - self.rtt * 1.5 - NACK_GRACE      # it may still sit in a queue on the way
        for fid, pid in nacks:
            slot = self._slots.get(fid)
            if slot is None or slot.acked:
                continue
            self._latest_expected = max(self._latest_expected, fid)
            pids = range(len(slot.packets)) if pid == ALL_PACKETS_LOST else [pid]
            for q in pids:
                # Not again if it is still waiting to leave, or left so recently that this report can't know.
                if q < len(slot.packets) and slot.sent[q] and slot.sent[q] <= too_recent and q not in slot.pending:
                    slot.pending.append(q)
                    self.retransmits += 1
                    if fid not in self._to_send:
                        insort(self._to_send, fid)

    # ---- lifecycle
    def seconds_since_feedback(self) -> float:
        return self.now() - self.last_rtcp if self.last_rtcp else float("inf")

    def seconds_since_progress(self) -> float:
        """Time since the receiver last acknowledged new audio (inf = never)."""
        return self.now() - self.last_progress if self.last_progress else float("inf")

    def close(self) -> None:
        self.transport.remove(self)
        if self._owns_transport:
            self.transport.close()


class Timeline:
    """The instant that is RTP time 0 for every stream of one session.

    Receivers play a frame at the time its RTP timestamp says, counted from the start of the session (Chromium's
    mirroring_decoder_buffer_factory.cc; some versions also take each stream's first frame as 0). So sound and
    picture must count from the same instant and start together: if one runs ahead, the receiver holds it back
    until the other catches up, which looks like a stream that got stuck."""

    def __init__(self, wait_for_picture: float = 0.0):
        """``wait_for_picture``: seconds the sound waits for the first picture before it starts alone."""
        self.origin: float | None = None
        self._lock = threading.Lock()
        self._sound_waits_until = time.perf_counter() + wait_for_picture

    def begin(self, at: float) -> float:
        """The origin; the first stream to start sets it to ``at`` (perf_counter() time)."""
        with self._lock:
            if self.origin is None:
                self.origin = at
            return self.origin

    def sound_may_start(self, captured_at: float) -> bool:
        if self.origin is None:
            return time.perf_counter() >= self._sound_waits_until
        return captured_at >= self.origin


class FrameClock:
    """Maps the captured sample stream to RTP timestamps and capture times.

    RTP timestamps count 48 kHz samples. Each frame's reference (capture) time
    follows the real capture clock, smoothed; if capture stalls, the RTP
    timeline skips ahead so the speaker stays in sync (cf. StreamingOpusEncoder).
    """

    def __init__(self, timeline: Timeline | None = None):
        self.timeline = timeline or Timeline()
        self.start: float | None = None
        self.offset = 0.0
        self.input_seconds = 0.0
        self.skip_samples = 0
        self.frames_out = 0

    def on_capture(self, chunk_seconds: float, captured_at: float) -> None:
        """``captured_at``: perf_counter() time of the chunk's first sample."""
        if self.start is None:
            self.start = self.timeline.begin(captured_at)
            self.skip_samples = max(0, round((captured_at - self.start) * SAMPLE_RATE))
        nominal = self.start + self.input_seconds + self.skip_samples / SAMPLE_RATE
        err = captured_at - nominal
        if err - self.offset > 0.1:              # capture gap: jump the timeline forward
            self.skip_samples += round((err - self.offset) * SAMPLE_RATE)
        else:
            self.offset += (err - self.offset) * 0.02
        self.input_seconds += chunk_seconds

    def next_frame(self) -> tuple[int, float]:
        rtp = self.frames_out * FRAME_SAMPLES + self.skip_samples
        self.frames_out += 1
        return rtp, self.start + rtp / SAMPLE_RATE + self.offset
