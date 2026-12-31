"""Tests for the Cast Streaming sender, checked against the wire formats in
Open Screen's cast/streaming (rtp_defines.h, frame_crypto.cc, ...)."""

import socket
import struct
import time

import numpy as np
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from chromecast_audio import streaming as cs


class FakeReceiver:
    """Minimal Cast Streaming receiver: collects RTP, can send RTCP back."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(1.0)
        self.port = self.sock.getsockname()[1]
        self.sender_addr = None

    def recv(self, timeout=1.0):
        self.sock.settimeout(timeout)
        data, self.sender_addr = self.sock.recvfrom(4096)
        return data

    def recv_rtp(self, count, timeout=2.0):
        packets, deadline = [], time.monotonic() + timeout
        while len(packets) < count and time.monotonic() < deadline:
            try:
                data = self.recv(0.2)
            except TimeoutError:
                continue
            if data[1] & 0x7F == cs.PAYLOAD_TYPE_OPUS:   # skip RTCP sender reports
                packets.append(data)
        return packets

    def send(self, data):
        self.sock.sendto(data, self.sender_addr)

    def close(self):
        self.sock.close()


def parse_rtp(pkt):
    b0, b1, seq, ts, ssrc, flags, fid, pid, max_pid, ref = struct.unpack_from(">BBHIIBBHHB", pkt)
    return dict(version=b0 >> 6, marker=bool(b1 & 0x80), pt=b1 & 0x7F, seq=seq, ts=ts, ssrc=ssrc,
                key=bool(flags & 0x80), has_ref=bool(flags & 0x40), ext=flags & 0x3F,
                fid=fid, pid=pid, max_pid=max_pid, ref=ref, payload=pkt[cs.BASE_RTP_HEADER:])


def decrypt(cfg, frame_id, data):
    nonce = bytearray(16)
    struct.pack_into(">I", nonce, 8, frame_id)
    nonce = bytes(a ^ b for a, b in zip(nonce, cfg.aes_iv_mask, strict=False))
    d = Cipher(algorithms.AES(cfg.aes_key), modes.CTR(nonce)).decryptor()
    return d.update(data) + d.finalize()


def feedback(rx_ssrc, tx_ssrc, checkpoint, nacks=(), delay_ms=200):
    body = struct.pack(">IIIBBH", rx_ssrc, tx_ssrc, cs.CAST_WORD, checkpoint & 0xFF, len(nacks), delay_ms)
    for fid, pid, bits in nacks:
        body += struct.pack(">BHB", fid & 0xFF, pid, bits)
    return struct.pack(">BBH", 0x80 | cs.SUBTYPE_FEEDBACK, cs.RTCP_PSFB, len(body) // 4) + body


@pytest.fixture
def link():
    rx = FakeReceiver()
    cfg = cs.StreamConfig(target_delay_ms=400)
    snd = cs.CastStreamingSender("127.0.0.1", rx.port, cfg, receiver_ssrc=777)
    rx.sender_addr = ("127.0.0.1", snd.sock.getsockname()[1])
    yield rx, cfg, snd
    snd.close()
    rx.close()


def test_offer_matches_open_screen_fields():
    cfg = cs.StreamConfig(bitrate=128000, target_delay_ms=150)
    offer = cfg.offer(seq_num=5)
    assert offer["type"] == "OFFER" and offer["seqNum"] == 5
    assert offer["offer"]["castMode"] == "mirroring"
    stream = offer["offer"]["supportedStreams"][0]
    assert stream["type"] == "audio_source" and stream["codecName"] == "opus"
    assert stream["rtpProfile"] == "cast" and stream["timeBase"] == "1/48000"
    assert stream["targetDelay"] == 150 and stream["bitRate"] == 128000 and stream["channels"] == 2
    assert bytes.fromhex(stream["aesKey"]) == cfg.aes_key
    assert bytes.fromhex(stream["aesIvMask"]) == cfg.aes_iv_mask
    assert 1 <= stream["ssrc"] <= 50000          # "higher priority" SSRC range used for audio


def test_rtp_header_and_encryption(link):
    rx, cfg, snd = link
    payload = bytes(range(200))
    assert snd.send_frame(payload, rtp_ts=960, reference_time=snd.now())
    p = parse_rtp(rx.recv_rtp(1)[0])
    assert p["version"] == 2 and p["marker"] and p["pt"] == 127 and p["ts"] == 960
    assert p["ssrc"] == cfg.sender_ssrc
    assert p["key"] and p["has_ref"] and p["ext"] == 0
    assert (p["fid"], p["pid"], p["max_pid"], p["ref"]) == (0, 0, 0, 0)
    assert p["payload"] != payload                         # encrypted on the wire
    assert decrypt(cfg, 0, p["payload"]) == payload        # AES-128-CTR, nonce = frame id ^ IV mask


def test_ctr_counter_spans_blocks(link):
    """The CTR counter must increment as a 128-bit big-endian number (OpenSSL AES_ctr128)."""
    _, cfg, snd = link
    data = bytes(100)
    out = snd._crypt(7, data)
    nonce = bytearray(16)
    struct.pack_into(">I", nonce, 8, 7)
    counter = int.from_bytes(bytes(a ^ b for a, b in zip(nonce, cfg.aes_iv_mask, strict=False)), "big")
    ecb = Cipher(algorithms.AES(cfg.aes_key), modes.ECB()).encryptor()
    stream = b"".join(ecb.update(((counter + i) % (1 << 128)).to_bytes(16, "big")) for i in range(7))
    assert out == bytes(a ^ b for a, b in zip(data, stream, strict=False))


def test_large_frame_is_split_into_packets(link):
    rx, cfg, snd = link
    snd.send_frame(bytes(3000), rtp_ts=0, reference_time=snd.now())
    raw = rx.recv_rtp(3)
    assert all(len(x) <= cs.MAX_PACKET_SIZE for x in raw)
    pkts = [parse_rtp(x) for x in raw]
    assert [p["pid"] for p in pkts] == [0, 1, 2]
    assert all(p["max_pid"] == 2 for p in pkts)
    assert [p["marker"] for p in pkts] == [False, False, True]


def test_checkpoint_and_nack_retransmit(link):
    rx, cfg, snd = link
    for i in range(3):
        snd.send_frame(bytes([i]) * 50, rtp_ts=i * 480, reference_time=snd.now())
    rx.recv_rtp(3)
    time.sleep(0.05)
    # Receiver: has frame 0, is missing all of frame 2.
    deadline = time.monotonic() + 2
    while snd.retransmits == 0 and time.monotonic() < deadline:
        rx.send(feedback(777, cfg.sender_ssrc, checkpoint=0, nacks=[(2, cs.ALL_PACKETS_LOST, 0)]))
        time.sleep(0.03)                                         # receivers repeat it this often
    assert snd.checkpoint == 0 and snd.retransmits >= 1
    resent = [parse_rtp(x) for x in rx.recv_rtp(1)]
    assert resent and resent[0]["fid"] == 2
    assert snd.seconds_since_progress() < 1


def test_drops_frames_when_receiver_stalls(link):
    rx, cfg, snd = link
    sent = [snd.send_frame(b"x", rtp_ts=i * 480, reference_time=snd.now()) for i in range(100)]
    # Without any ACK, at most ~target delay (400 ms = 40 frames) may be in flight.
    assert sent.count(True) <= 42 and snd.frames_dropped > 0


def test_sender_report_goes_out_before_the_first_frame(link):
    """Receivers throw away a frame that arrives before they have a clock report."""
    rx, cfg, snd = link
    snd.send_frame(b"abc", rtp_ts=0, reference_time=snd.now())
    data = rx.recv()
    assert data[1] == cs.RTCP_SR
    b0, _pt, words, ssrc, ntp, _rtp, packets, _octets = struct.unpack(">BBHIQIII", data)
    assert b0 == 0x80 and words == 6 and ssrc == cfg.sender_ssrc and packets == 0
    assert abs((ntp >> 32) - (time.time() + cs.NTP_UNIX_OFFSET)) < 5
    assert parse_rtp(rx.recv())["fid"] == 0


def test_expand_frame_ids():
    assert cs._expand(0x05, 0x105, greater_than=False) == 0x105
    assert cs._expand(0xFF, 0x105, greater_than=False) == 0xFF
    assert cs._expand(0xFF, 5, greater_than=False) == -1     # "nothing received yet"
    assert cs._expand(0x06, 0x105, greater_than=True) == 0x106
    assert cs._expand(0x02, 0x1FE, greater_than=True) == 0x202


def test_frame_clock_continuous_and_gap():
    clk = cs.FrameClock()
    t = 100.0
    for _ in range(10):
        clk.on_capture(0.01, t)
        t += 0.01
    rtps = [clk.next_frame()[0] for _ in range(10)]
    assert rtps == [i * 480 for i in range(10)]
    clk.on_capture(0.01, t + 0.5)            # capture stalled for half a second
    rtp, _ = clk.next_frame()
    assert rtp >= 10 * 480 + 0.45 * 48000    # timeline skipped ahead


def test_sound_and_picture_count_from_the_same_instant():
    """Receivers play frames by their RTP time, so a stream that starts later must say so."""
    line = cs.Timeline(wait_for_picture=60)
    assert not line.sound_may_start(100.0), "the sound waits for the first picture"
    assert line.begin(100.5) == 100.5                       # the picture starts the session
    assert not line.sound_may_start(100.4)
    assert line.sound_may_start(100.51) and line.begin(100.51) == 100.5
    clk = cs.FrameClock(line)
    clk.on_capture(0.01, 100.51)
    rtp, ref = clk.next_frame()
    assert rtp == 480 and ref == pytest.approx(100.51)
    alone = cs.Timeline()                                   # no picture: straight away, from 0
    assert alone.sound_may_start(5.0)
    clk = cs.FrameClock(alone)
    clk.on_capture(0.01, 5.0)
    assert clk.next_frame()[0] == 0


def test_end_to_end_opus_roundtrip(link):
    """Encode a 1 kHz tone, send it, decrypt and decode it like a receiver would."""
    av = pytest.importorskip("av")
    rx, cfg, snd = link
    enc = cs.OpusEncoder(128000, 48000)
    t = np.arange(48000 * 0.3) / 48000
    tone = (np.sin(2 * np.pi * 1000 * t) * 0.5 * 32767).astype(np.int16)
    pcm = np.repeat(tone[:, None], 2, axis=1).tobytes()
    frames, received = [], []
    for i in range(0, len(pcm), 1920):
        frames += enc.encode(pcm[i:i + 1920])
    for i, f in enumerate(frames):
        snd.send_frame(f, rtp_ts=i * 480, reference_time=snd.now())
        if i % 10 == 9:   # ACK as we go so the in-flight limit isn't hit
            received += rx.recv_rtp(10)
            rx.send(feedback(777, cfg.sender_ssrc, checkpoint=i))
            time.sleep(0.02)
    got = {}
    for pkt in received + rx.recv_rtp(len(frames) % 10, timeout=3):
        p = parse_rtp(pkt)
        got.setdefault(p["fid"], decrypt(cfg, p["fid"], p["payload"]))
    assert len(got) == len(frames)

    dec = av.CodecContext.create("libopus", "r")
    dec.sample_rate, dec.layout = 48000, "stereo"
    out = []
    for fid in sorted(got):
        for frame in dec.decode(av.Packet(got[fid])):
            out.append(frame.to_ndarray().reshape(-1))
    audio = np.concatenate(out).astype(np.float32)
    left = audio[::2][2400:]                        # skip codec warm-up
    spectrum = np.abs(np.fft.rfft(left * np.hanning(len(left))))
    peak_hz = np.argmax(spectrum) * 48000 / len(left)
    assert abs(peak_hz - 1000) < 20


# ------------------------------------------------------------------ screen / video
def test_offer_with_screen_adds_a_video_stream():
    cfg = cs.StreamConfig(target_delay_ms=400, video=cs.VideoConfig(1280, 720, fps=30, bitrate=4_000_000))
    streams = cfg.offer(1)["offer"]["supportedStreams"]
    audio, *video = streams
    assert audio["index"] == 0 and audio["type"] == "audio_source"
    assert [v["codecName"] for v in video] == list(cs.VIDEO_CODECS)
    for i, v in enumerate(video, start=1):
        assert v["index"] == i and v["type"] == "video_source" and v["timeBase"] == "1/90000"
        assert v["rtpPayloadType"] == cs.PAYLOAD_TYPE_VIDEO and v["targetDelay"] == 400
        assert v["resolutions"] == [{"width": 1280, "height": 720}] and v["maxBitRate"] == 4_000_000
        assert 50001 <= v["ssrc"] <= 100000          # video's SSRC range, apart from audio's
        assert v["ssrc"] != audio["ssrc"]
    assert video[0]["ssrc"] != video[1]["ssrc"]


def test_offer_can_name_a_single_codec():
    video = cs.VideoConfig(1280, 720)
    video.codecs = ("h264",)
    streams = cs.StreamConfig(video=video).offer(1)["offer"]["supportedStreams"]
    assert [s["codecName"] for s in streams[1:]] == ["h264"] and streams[1]["index"] == 1


def _controller_with_answer(indexes, ssrcs):
    ctl = cs.MirroringController.__new__(cs.MirroringController)
    import threading
    ctl._answers, ctl._cond, ctl._seq = {}, threading.Condition(), 10
    ctl.send_message = lambda offer, **kw: ctl._answers.__setitem__(
        offer["seqNum"], {"result": "ok", "seqNum": offer["seqNum"],
                          "answer": {"udpPort": 4000, "sendIndexes": indexes, "ssrcs": ssrcs}})
    return ctl


def test_negotiate_reads_the_video_codec_the_receiver_chose():
    video = cs.VideoConfig(1280, 720)
    video.codecs = ("vp8",)
    got = _controller_with_answer([0, 1], [11, 22]).negotiate(cs.StreamConfig(video=video))
    assert (got.port, got.audio_ssrc, got.video_codec, got.video_ssrc) == (4000, 11, "vp8", 22)


def test_negotiate_without_screen_stays_audio_only():
    got = _controller_with_answer([0], [11]).negotiate(cs.StreamConfig())
    assert got.video_codec is None and got.video_ssrc is None


def test_negotiate_fails_when_the_receiver_accepts_no_video():
    with pytest.raises(RuntimeError, match="show a screen"):
        _controller_with_answer([0], [11]).negotiate(cs.StreamConfig(video=cs.VideoConfig(1280, 720)))


@pytest.fixture
def video_link():
    rx = FakeReceiver()
    cfg = cs.StreamConfig(target_delay_ms=400, video=cs.VideoConfig(640, 360))
    transport = cs.CastTransport()
    audio = cs.CastStreamingSender("127.0.0.1", rx.port, cfg, 777, transport=transport)
    video = cs.CastStreamingSender("127.0.0.1", rx.port, cfg, 888, transport=transport, video=cfg.video)
    rx.sender_addr = ("127.0.0.1", transport.sock.getsockname()[1])
    yield rx, cfg, audio, video
    video.close()
    audio.close()
    transport.close()
    rx.close()


def recv_video(rx, count):
    out, deadline = [], time.monotonic() + 2
    while len(out) < count and time.monotonic() < deadline:
        try:
            data = rx.recv(0.2)
        except TimeoutError:
            continue
        if data[1] & 0x7F == cs.PAYLOAD_TYPE_VIDEO:
            out.append(parse_rtp(data))
    return out


def test_video_key_and_delta_frame_headers(video_link):
    rx, cfg, _audio, video = video_link
    assert video.send_frame(b"K" * 50, rtp_ts=0, reference_time=video.now(), key=True)
    assert video.send_frame(b"d" * 50, rtp_ts=3000, reference_time=video.now(), key=False)
    key, delta = recv_video(rx, 2)
    assert key["ssrc"] == delta["ssrc"] == cfg.video.ssrc and key["pt"] == cs.PAYLOAD_TYPE_VIDEO
    assert key["key"] and key["has_ref"] and (key["fid"], key["ref"]) == (0, 0)
    assert not delta["key"] and delta["has_ref"] and (delta["fid"], delta["ref"]) == (1, 0)
    assert decrypt(cfg.video, 1, delta["payload"]) == b"d" * 50     # video uses its own key


def test_a_dropped_video_frame_forces_the_next_key_frame(video_link):
    _rx, _cfg, _audio, video = video_link
    video.wants_keyframe = True
    assert not video.send_frame(b"d" * 50, rtp_ts=0, reference_time=video.now(), key=False)
    assert video.send_frame(b"K" * 50, rtp_ts=3000, reference_time=video.now(), key=True)
    assert not video.wants_keyframe


def test_picture_loss_indication_asks_for_a_key_frame(video_link):
    rx, _cfg, _audio, video = video_link
    video.send_frame(b"K" * 50, rtp_ts=0, reference_time=video.now(), key=True)
    pli = struct.pack(">BBHII", 0x80 | cs.SUBTYPE_PLI, cs.RTCP_PSFB, 2, 888, video.ssrc)
    rx.send(pli)
    time.sleep(0.1)
    assert not video.wants_keyframe, "one is already on its way: another would only add to the congestion"
    rx.send(feedback(888, video.ssrc, checkpoint=0))
    rx.send(pli)
    deadline = time.monotonic() + 1
    while not video.wants_keyframe and time.monotonic() < deadline:
        time.sleep(0.01)
    assert video.wants_keyframe


def test_streams_sharing_a_socket_only_react_to_their_own_feedback(video_link):
    rx, cfg, audio, video = video_link
    for i in range(3):
        audio.send_frame(b"a" * 20, rtp_ts=i * 480, reference_time=audio.now())
        video.send_frame(b"K" * 20, rtp_ts=i * 3000, reference_time=video.now(), key=i == 0)
    rx.send(feedback(888, video.ssrc, checkpoint=2))             # acknowledges only the video stream
    deadline = time.monotonic() + 1
    while video.checkpoint < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert video.checkpoint == 2 and audio.checkpoint == -1


def test_a_big_key_frame_is_spread_out_and_sound_overtakes_it(video_link):
    rx, _cfg, audio, video = video_link
    size = 400_000                                               # about 280 packets
    video.send_frame(bytes(size), rtp_ts=0, reference_time=video.now(), key=True)
    audio.send_frame(b"a" * 100, rtp_ts=0, reference_time=audio.now())
    started, order, total = time.perf_counter(), [], 0
    while total < size and time.perf_counter() - started < 3:
        data = rx.recv(1)
        if data[1] in (cs.RTCP_SR,):
            continue
        order.append(data[1] & 0x7F)
        total += len(data) - cs.BASE_RTP_HEADER if order[-1] == cs.PAYLOAD_TYPE_VIDEO else 0
    took = time.perf_counter() - started
    assert total >= size
    assert took > size * 8 / cs.START_PACE_BPS * 0.7, "sent in one burst: this overflows a Wi-Fi queue"
    assert order.index(cs.PAYLOAD_TYPE_OPUS) < 60, "the sound waited behind the picture"


def test_a_packet_reported_missing_twice_is_sent_again_once(link):
    rx, cfg, snd = link
    snd.rtt = 0.2
    for i in range(3):
        snd.send_frame(bytes([i]) * 50, rtp_ts=i * 480, reference_time=snd.now())
    rx.recv_rtp(3)
    time.sleep(0.35)
    for _ in range(5):                                           # the receiver repeats itself every 30 ms
        rx.send(feedback(777, cfg.sender_ssrc, checkpoint=0, nacks=[(1, cs.ALL_PACKETS_LOST, 0)]))
        time.sleep(0.02)
    assert snd.retransmits == 1


def test_pace_slows_down_on_loss_and_recovers():
    transport = cs.CastTransport()
    transport.close()                                            # drive it by hand
    transport._pace_checked = 0.0
    try:
        class Stream:
            packets_sent = retransmits = 0

        stream = Stream()
        transport.senders = [stream]
        now = 100.0
        for _ in range(8):
            now += cs.PACE_CHECK_SECONDS * 1.01
            stream.packets_sent += 100
            stream.retransmits += 30
            transport._adjust_pace(now)
        slowed = transport.pace_bps
        assert cs.MIN_PACE_BPS <= slowed < cs.START_PACE_BPS / 4
        for _ in range(400):
            now += cs.PACE_CHECK_SECONDS * 1.01
            stream.packets_sent += 100
            stream.retransmits += 1                              # a little random loss is normal
            transport._adjust_pace(now)
        assert transport.pace_bps == cs.START_PACE_BPS
    finally:
        transport.senders = []


def test_video_is_held_back_before_encoding_when_the_receiver_falls_behind(video_link):
    _rx, _cfg, _audio, video = video_link
    video.send_frame(b"K", rtp_ts=0, reference_time=video.now(), key=True)
    assert not video.congested(3000)
    assert video.congested(int(0.4 * cs.VIDEO_RATE)), "nothing acknowledged for the whole delay"
