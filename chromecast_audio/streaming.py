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

LAUNCH_ATTEMPTS = 3                      # tries per receiver app
LAUNCH_RETRY_WAIT = 2.0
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
NTP_UNIX_OFFSET = 2208988800

_CLOCK0 = time.perf_counter()
_NTP0 = time.time() + NTP_UNIX_OFFSET

RTCP_SR, RTCP_RR, RTCP_APP, RTCP_PSFB, RTCP_XR = 200, 201, 204, 206, 207
SUBTYPE_PLI = 1                          # picture loss indication: "send me a key frame"
SUBTYPE_FEEDBACK = 15
CAST_WORD = struct.unpack(">I", b"CAST")[0]
CST2_WORD = struct.unpack(">I", b"CST2")[0]
ALL_PACKETS_LOST = 0xFFFF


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

    def receive_message(self, _message, data: dict) -> bool:
        if data.get("type") == "ANSWER":
            with self._cond:
                self._answers[data.get("seqNum")] = data
                self._cond.notify_all()
        else:
            log.debug("Mirroring app message: %s", data)
        return True

    def launch_app(self, timeout: float = 20, video: bool = False) -> str:
        """Start a mirroring receiver app; returns the app id that launched.

        Audio-only speakers have "Chrome Audio Mirroring"; TVs answer NOT_FOUND
        for it and only have "Chrome Mirroring", so fall back to that. Showing the
        screen needs the latter (the audio-only app has no display).
        """
        reason = None
        for app_id in ((CHROME_MIRRORING_APP_ID,) if video else MIRRORING_APP_IDS):
            for _attempt in range(LAUNCH_ATTEMPTS):
                done = threading.Event()
                result: dict = {}

                def cb(ok, resp, result=result, done=done):
                    result["ok"] = ok
                    result["resp"] = resp
                    done.set()

                self.supporting_app_id = app_id
                self._socket_client.receiver_controller.launch_app(app_id, callback_function=cb)
                if not done.wait(timeout):
                    raise RuntimeError("The speaker didn't start its audio-mirroring receiver (no response)")
                if result.get("ok"):
                    return app_id
                resp = result.get("resp") or {}
                reason = resp.get("reason") or resp.get("type") or "launch failed"
                log.info("Receiver app %s did not launch (%s)", app_id, reason)
                if reason == "NOT_FOUND":
                    break                # this device doesn't have the app: try the next one
                time.sleep(LAUNCH_RETRY_WAIT)   # e.g. SYSTEM_ERROR while the last session is still closing
        if video and reason == "NOT_FOUND":
            raise RuntimeError("This device can't mirror a screen. Turn off \"Mirror my screen\" "
                               "to cast just the sound.")
        raise RuntimeError(f"The speaker didn't start its audio-mirroring receiver ({reason})")

    def negotiate(self, config: StreamConfig, timeout: float = 10) -> Negotiated:
        """Send an OFFER; return what the ANSWER accepted (UDP port, receiver SSRCs, video codec)."""
        self._seq += 1
        seq = self._seq
        self.send_message(config.offer(seq), no_add_request_id=True)
        with self._cond:
            self._cond.wait_for(lambda: seq in self._answers, timeout)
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
                raise RuntimeError("This device can't show a screen. Turn off \"Mirror my screen\" "
                                   "to cast just the sound.")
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
    __slots__ = ("frame_id", "rtp_ts", "packets", "sent", "acked")

    def __init__(self, frame_id: int, rtp_ts: int, packets: list[bytearray]):
        self.frame_id = frame_id
        self.rtp_ts = rtp_ts
        self.packets = packets
        self.sent = [0.0] * len(packets)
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
    """The UDP socket the streams to one receiver share.

    The receiver binds its streaming port to one sender IP:port, so the audio and
    video streams must leave from the same local port; its RTCP replies come back
    on it too and every stream picks out the ones addressed to it (by SSRC).
    """

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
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
        self._running = True
        threading.Thread(target=self._rx_loop, name="rtcp-rx", daemon=True).start()

    def _rx_loop(self) -> None:
        while self._running:
            try:
                data, _ = self.sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                if not self._running:
                    return
                time.sleep(0.05)
                continue
            for sender in list(self.senders):
                sender.on_datagram(data)

    def close(self) -> None:
        self._running = False
        try:
            self.sock.close()
        except OSError:
            pass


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

        self._owns_transport = transport is None
        self.transport = transport or CastTransport()
        self.sock = self.transport.sock
        self.transport.senders.append(self)

        self._lock = threading.Lock()
        self._seq = random.randint(0, 0xFFFF)
        self._slots: dict[int, _Slot] = {}
        self.last_frame_id = -1
        self.checkpoint = -1
        self._latest_expected = -1
        self.rtt = 0.0
        self.playout_delay_ms = config.target_delay_ms

        self._sr_rtp = 0
        self._sr_ref = None
        self._sr_ids: dict[int, float] = {}
        self._first_sr_time = 0.0
        self._packets_sent = 0
        self._octets_sent = 0

        self.last_rtcp = 0.0
        self.last_progress = 0.0     # when the receiver last ACKed new audio
        self.frames_sent = 0
        self.frames_dropped = 0
        self.retransmits = 0

        self._running = True
        self._timer = threading.Thread(target=self._timer_loop, name="rtcp-tx", daemon=True)
        self._timer.start()

    # ---- clocks
    def now(self) -> float:
        return time.perf_counter()

    def _ntp(self, t: float) -> int:
        secs = _NTP0 + (t - _CLOCK0)
        whole = int(secs)
        return ((whole & 0xFFFFFFFF) << 32) | int((secs - whole) * (1 << 32))

    # ---- sending media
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

    def _send_packet(self, slot: _Slot, pid: int, now: float) -> None:
        pkt = slot.packets[pid]
        struct.pack_into(">H", pkt, 2, self._seq)
        self._seq = (self._seq + 1) & 0xFFFF
        try:
            self.sock.sendto(pkt, self.addr)
        except OSError as e:
            log.debug("sendto failed: %s", e)
        slot.sent[pid] = now
        self._packets_sent += 1
        self._octets_sent += len(pkt) - BASE_RTP_HEADER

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
            if frame_id - self.checkpoint > MAX_UNACKED_FRAMES:
                self.frames_dropped += 1
                self.wants_keyframe = True
                return False
            oldest = self._slots.get(self.checkpoint + 1)
            if oldest is not None and (rtp_ts - oldest.rtp_ts) / self.rate > max(self.target_delay, 0.082):
                self.frames_dropped += 1
                self.wants_keyframe = True
                return False
            if key:
                self.wants_keyframe = False
            slot = _Slot(frame_id, rtp_ts, self._packetize(frame_id, rtp_ts, self._crypt(frame_id, data), key))
            self._slots[frame_id] = slot
            self.last_frame_id = frame_id
            self._sr_rtp, self._sr_ref = rtp_ts, reference_time
            now = self.now()
            for pid in range(len(slot.packets)):
                self._send_packet(slot, pid, now)
            self.frames_sent += 1
            if self.rtt == 0.0 and frame_id == 0:
                self._send_sender_report(now)
            return True

    # ---- RTCP out
    def _send_sender_report(self, now: float) -> None:
        if self._sr_ref is None:
            return
        rtp = (self._sr_rtp + round((now - self._sr_ref) * self.rate)) & 0xFFFFFFFF
        ntp = self._ntp(now)
        pkt = struct.pack(">BBHIQIII", 0x80, RTCP_SR, 6, self.ssrc, ntp, rtp,
                          self._packets_sent & 0xFFFFFFFF, self._octets_sent & 0xFFFFFFFF)
        report_id = (ntp >> 16) & 0xFFFFFFFF
        self._sr_ids[report_id] = now
        if len(self._sr_ids) > 64:
            for k in list(self._sr_ids)[:-32]:
                del self._sr_ids[k]
        if not self._first_sr_time:
            self._first_sr_time = now
        try:
            self.sock.sendto(pkt, self.addr)
        except OSError:
            pass

    def _timer_loop(self) -> None:
        next_sr = 0.0
        while self._running:
            time.sleep(0.01)
            now = self.now()
            with self._lock:
                if now >= next_sr:
                    self._send_sender_report(now)
                    next_sr = now + RTCP_REPORT_INTERVAL
                self._maybe_kickstart(now)

    def _maybe_kickstart(self, now: float) -> None:
        """Re-send the newest frame's last packet if the receiver hasn't
        acknowledged it in a while (sender_impl.cc ChooseKickstartPacket)."""
        if self._latest_expected >= self.last_frame_id:
            return
        slot = self._slots.get(self.last_frame_id)
        if slot is None:
            return
        pid = len(slot.packets) - 1
        interval = max(self.target_delay / 20, self.rtt * 2)
        if slot.sent[pid] and now - slot.sent[pid] >= interval:
            self._send_packet(slot, pid, now)

    # ---- RTCP in
    def on_datagram(self, data: bytes) -> None:
        """An RTCP packet from the shared socket (it may be for another stream: those are ignored)."""
        now = self.now()
        try:
            with self._lock:
                self._parse_rtcp(data, now)
            self.last_rtcp = now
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
                if len(payload) >= 8 and struct.unpack_from(">II", payload) == (self.receiver_ssrc, self.ssrc):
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

        too_recent = now - self.rtt
        for fid, pid in nacks:
            slot = self._slots.get(fid)
            if slot is None or slot.acked:
                continue
            self._latest_expected = max(self._latest_expected, fid)
            pids = range(len(slot.packets)) if pid == ALL_PACKETS_LOST else [pid]
            for q in pids:
                if q < len(slot.packets) and slot.sent[q] <= too_recent:
                    self._send_packet(slot, q, now)
                    self.retransmits += 1

    # ---- lifecycle
    def seconds_since_feedback(self) -> float:
        return self.now() - self.last_rtcp if self.last_rtcp else float("inf")

    def seconds_since_progress(self) -> float:
        """Time since the receiver last acknowledged new audio (inf = never)."""
        return self.now() - self.last_progress if self.last_progress else float("inf")

    def close(self) -> None:
        self._running = False
        if self in self.transport.senders:
            self.transport.senders.remove(self)
        if self._owns_transport:
            self.transport.close()


class FrameClock:
    """Maps the captured sample stream to RTP timestamps and capture times.

    RTP timestamps count 48 kHz samples. Each frame's reference (capture) time
    follows the real capture clock, smoothed; if capture stalls, the RTP
    timeline skips ahead so the speaker stays in sync (cf. StreamingOpusEncoder).
    """

    def __init__(self):
        self.start: float | None = None
        self.offset = 0.0
        self.input_seconds = 0.0
        self.skip_samples = 0
        self.frames_out = 0

    def on_capture(self, chunk_seconds: float, captured_at: float) -> None:
        """``captured_at``: perf_counter() time of the chunk's first sample."""
        if self.start is None:
            self.start = captured_at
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
