"""Screen sizing, layout, sources, adaptive quality and the video encoders (no network needed)."""

import threading
import time
import types

import av
import numpy as np
import pytest

from chromecast_audio import screen as sc
from chromecast_audio.screen import (
    ADAPT_BAD_TICKS,
    ADAPT_GOOD_TICKS,
    ADAPT_LADDER,
    Adapter,
    VideoEncoder,
    bitrate_for,
    canvas_size,
    compute_layout,
    fit_to_display,
    inner_size,
    limit_bitrate,
)


# ------------------------------------------------------------------ sizing
@pytest.mark.parametrize(("height", "expected"), [
    (1080, (1920, 1080)), (720, (1280, 720)), (480, (854, 480)), (2160, (3840, 2160)),
])
def test_canvas_size_is_16_9_and_even(height, expected):
    assert canvas_size(height) == expected


def test_bitrate_scales_with_picture_size():
    assert bitrate_for(1920, 1080) == 8_000_000
    assert bitrate_for(1280, 720) < bitrate_for(1920, 1080) < bitrate_for(3840, 2160)
    assert 1_500_000 <= bitrate_for(320, 180) and bitrate_for(7680, 4320) <= 60_000_000


def test_fit_to_display_follows_the_receivers_display_and_never_grows():
    display = {"display": {"dimensions": {"width": 1920, "height": 1080, "frameRate": "60"}}}
    assert fit_to_display(2560, 1440, 30, display) == (1920, 1080, 30)      # smaller display: shrink
    assert fit_to_display(1280, 720, 30, display) == (1280, 720, 30)        # never upscale
    assert fit_to_display(3840, 2160, 60, display) == (1920, 1080, 60)
    hd = {"display": {"dimensions": {"width": 1280, "height": 720, "frameRate": "24"}}}
    assert fit_to_display(1920, 1080, 30, hd) == (1280, 720, 24)
    assert fit_to_display(1920, 1080, 30, None) == (1920, 1080, 30)         # nothing known: unchanged
    assert fit_to_display(1920, 1080, 30, {"display": {"dimensions": {"width": "x"}}}) == (1920, 1080, 30)


def test_fit_to_display_also_honours_the_stated_maximum():
    answer = {"display": {"dimensions": {"width": 3840, "height": 2160, "frameRate": "60"}},
              "constraints": {"video": {"maxDimensions": {"width": 1920, "height": 1080, "frameRate": 30},
                                        "maxBitRate": 6000}}}
    assert fit_to_display(3840, 2160, 60, answer) == (1920, 1080, 30)


def test_bitrate_follows_frame_rate_and_the_receivers_cap():
    assert bitrate_for(1920, 1080, 60) > bitrate_for(1920, 1080, 30)
    assert bitrate_for(1920, 1080, 15) == bitrate_for(1920, 1080, 30)       # never below the 30 fps rate
    assert limit_bitrate(8_000_000, {"constraints": {"video": {"maxBitRate": 5_000_000}}}) == 5_000_000
    assert limit_bitrate(8_000_000, {"constraints": {"video": {"maxBitRate": 6000}}}) == 6_000_000   # kbit/s
    assert limit_bitrate(8_000_000, {}) == 8_000_000 and limit_bitrate(8_000_000, None) == 8_000_000


def test_inner_size_leaves_an_even_centred_margin():
    assert inner_size(1920, 1080, 0) == (1920, 1080, 0, 0)
    w, h, x, y = inner_size(1920, 1080, 5)
    assert (w, h) == (1728, 972) and x % 2 == 0 and y % 2 == 0
    assert abs(x - 96) <= 2 and abs(y - 54) <= 2


# ------------------------------------------------------------------ layout
def test_fit_keeps_the_shape_with_bars_where_needed():
    same = compute_layout(1920, 1080, 1920, 1080)
    assert (same.width, same.height, same.x, same.y, same.crop) == (1920, 1080, 0, 0, None)
    tall = compute_layout(1920, 1200, 1920, 1080)                    # 16:10 laptop on a 16:9 TV
    assert tall.height == 1080 and tall.width < 1920 and tall.crop is None
    assert tall.x > 0 and tall.y == 0 and tall.x * 2 + tall.width <= 1920    # bars left and right
    wide = compute_layout(2560, 1080, 1920, 1080)                    # ultrawide: bars top and bottom
    assert wide.width == 1920 and wide.height < 1080 and wide.y > 0
    portrait = compute_layout(1080, 1920, 1920, 1080)                # a rotated screen or window
    assert portrait.height == 1080 and portrait.width < 1920


def test_fill_crops_the_source_to_cover_the_area():
    lay = compute_layout(1920, 1200, 1920, 1080, fit="fill")
    assert (lay.width, lay.height, lay.x, lay.y) == (1920, 1080, 0, 0)
    x, y, w, h = lay.crop
    assert x == 0 and w == 1920 and h < 1200 and y > 0               # top and bottom trimmed
    assert abs(w / h - 1920 / 1080) < 0.01
    wide = compute_layout(2560, 1080, 1920, 1080, fit="fill").crop
    assert wide[1] == 0 and wide[3] == 1080 and wide[2] < 2560       # sides trimmed


def test_stretch_fills_the_area_without_cropping():
    lay = compute_layout(1920, 1200, 1920, 1080, fit="stretch")
    assert (lay.width, lay.height, lay.crop) == (1920, 1080, None)


@pytest.mark.parametrize("fit", ["fit", "fill", "stretch"])
def test_margin_keeps_the_picture_inside_the_border(fit):
    lay = compute_layout(1920, 1080, 1920, 1080, fit=fit, margin=5)
    assert lay.x > 0 and lay.y > 0
    assert lay.x + lay.width <= 1920 - lay.x + 2 and lay.y + lay.height <= 1080 - lay.y + 2
    assert lay.width % 2 == lay.height % 2 == lay.x % 2 == lay.y % 2 == 0


# ----------------------------------------------------------------- encoder
def bgra_frame(width, height, shade):
    return av.VideoFrame.from_ndarray(np.full((height, width, 4), shade, np.uint8), format="bgra")


@pytest.mark.parametrize("codec", ["vp8", "h264"])
def test_encoder_makes_a_key_frame_first_then_delta_frames(codec):
    enc = VideoEncoder(codec, 320, 180, fps=30, bitrate=1_000_000)
    out = []
    for i in range(12):
        out += enc.encode(bgra_frame(640, 360, i * 10), pts=i * 3000, force_key=False)
    assert out and out[0][1], "first frame must be a key frame"
    assert not any(key for _, key in out[1:])
    forced = enc.encode(bgra_frame(640, 360, 99), pts=12 * 3000, force_key=True)
    assert forced and forced[0][1], "force_key must produce a key frame"


def test_h264_is_annex_b_with_parameter_sets_in_band():
    enc = VideoEncoder("h264", 320, 180, fps=30, bitrate=1_000_000)
    first = enc.encode(bgra_frame(640, 360, 5), pts=0, force_key=False)[0][0]
    assert first.startswith((b"\x00\x00\x00\x01", b"\x00\x00\x01"))
    assert b"\x67" in first[:8]                      # SPS ahead of the picture


def decode_first_frame(codec, packet):
    ctx = av.CodecContext.create(sc.CODEC_NAMES[codec].replace("libvpx", "vp8").replace("libx264", "h264"), "r")
    frames = ctx.decode(av.Packet(packet))
    return frames[0].to_ndarray(format="gray")      # luma only


def test_border_and_picture_land_where_the_layout_says():
    """Encode a bright picture with a margin, decode it, and look at the pixels."""
    enc = VideoEncoder("vp8", 640, 360, fps=30, bitrate=4_000_000, margin=10)
    packet = enc.encode(bgra_frame(1280, 720, 230), pts=0, force_key=True)[0][0]
    luma = decode_first_frame("vp8", packet)
    lay = enc.layout_for(1280, 720)
    assert luma[2, 2] < 40 and luma[-3, -3] < 40 and luma[2, 320] < 40               # black border all round
    assert luma[180, 320] > 180                                                       # picture in the middle
    assert luma[lay.y + 6, lay.x + 6] > 150 and luma[lay.y - 6, lay.x + 6] < 40       # edges at the margin


def test_fit_bars_are_black_and_fill_has_none():
    for fit, bars in (("fit", True), ("fill", False)):
        enc = VideoEncoder("vp8", 640, 360, fps=30, bitrate=4_000_000, fit=fit)
        luma = decode_first_frame("vp8", enc.encode(bgra_frame(800, 600, 230), pts=0, force_key=True)[0][0])
        assert (luma[180, 5] < 40) == bars                                           # 4:3 on 16:9: side bars
        assert luma[180, 320] > 180


# ------------------------------------------------------------------- adapt
def run(adapter, ticks, **kw):
    changes = [adapter.update(**{"lost": adapter._last_lost, **kw}) for _ in range(ticks)]
    return [c for c in changes if c is not None]


def test_adapter_steps_down_after_sustained_trouble_only():
    a = Adapter(fps=30)
    assert run(a, 5) == [] and a.level == 0                                  # calm: no change
    assert a.update(1) is None                                               # one bad second is tolerated
    assert a.update(1) is None                                               # (nothing new lost: calm again)
    assert a.update(2) is None and a.update(3) == 1                          # losses in a row: step down


def test_adapter_reacts_at_once_when_much_is_lost():
    assert Adapter(fps=30).update(lost=15) == 1


def test_adapter_reacts_to_backlog_and_resends():
    assert run(Adapter(30), ADAPT_BAD_TICKS, backlog=0.8) == [1]
    a = Adapter(30)
    assert [a.update(0, resent=n * 60, sent=n * 500) for n in (1, 2)] == [None, 1]
    b = Adapter(30)
    assert [b.update(0, resent=n * 10, sent=n * 500) for n in range(1, 9)] == [None] * 8     # 2%: normal


def test_a_slow_pc_sends_fewer_pictures_and_recovers():
    limiter = sc.FpsLimiter()
    assert not limiter.update(23.0, 60)                       # 23 ms a picture at 60 fps: 138% busy (from a real log)
    assert limiter.update(23.0, 60) and limiter.limit == 30
    assert not any(limiter.update(23.0, 30) for _ in range(60)), "30 fps fits: it stays there"
    changes = [n for n in range(1, 60) if limiter.update(8.0, limiter.limit)]
    assert limiter.limit == 60 and changes[0] >= ADAPT_GOOD_TICKS


def test_one_frozen_moment_does_not_lower_the_frame_rate():
    """Seen while the PC was busy: the first picture took 1.4 s, and a running average of that stayed high for long."""
    m = sc.ScreenMirror(object(), "vp8", 1280, 720, 60)
    for ms in (1404, 5, 5, 6, 900, 5):
        m._note_encode_time(ms)
    assert not any(m._limiter.update(m.encode_ms, 60) for _ in range(5))
    for _ in range(31):
        m._note_encode_time(23.0)                             # but a PC that really is too slow is noticed
    assert m._limiter.update(m.encode_ms, 60) or m._limiter.update(m.encode_ms, 60)


def test_frame_rate_and_bitrate_change_without_a_new_stream():
    m = sc.ScreenMirror(object(), "vp8", 1280, 720, 30, 4_000_000, sc.ScreenOptions())
    m.retune(30, 4_000_000)
    assert not m._rebuild.is_set() and not m._reopen.is_set()
    m.retune(30, 2_000_000)
    assert m._rebuild.is_set() and not m._reopen.is_set() and m.current_bitrate == 2_000_000
    m.retune(60, 2_000_000)
    assert m._reopen.is_set() and m.current_fps == 60


def test_the_graphics_card_is_let_go_between_captures(monkeypatch):
    """PyAV's filter graphs are reference cycles: the next capture failed until the garbage collector ran."""
    import weakref

    class Graph:
        def __init__(self):
            self.me = self                                    # a cycle

        def pull(self):
            return "frame"

    alive = []

    def graph(_index, _fps):
        assert not any(ref() for ref in alive), "the last capture still holds the display"
        g = Graph()
        alive.append(weakref.ref(g))
        return g

    monkeypatch.setattr(sc, "gpu_capture_graph", graph)
    monkeypatch.setattr(sc, "output_index", lambda _d: 0)
    m = sc.ScreenMirror(object(), "vp8", 320, 180)
    seen = []

    def put(_item):
        seen.append(1)
        (m._stop if len(seen) == 3 else m._reopen).set()

    monkeypatch.setattr(m, "_put_latest", put)
    m._capture_loop()
    assert len(alive) == 3


@pytest.mark.parametrize("after", [sc.Display("A", 0, 0, 1280, 720, True), sc.Display("B", 0, 0, 1920, 1080, True)])
def test_a_new_resolution_or_main_display_reopens_the_capture(monkeypatch, after):
    now = [sc.Display("A", 0, 0, 1920, 1080, True)]
    monkeypatch.setattr(sc, "list_displays", lambda: now)
    monkeypatch.setattr(sc, "DISPLAY_CHECK_EVERY", 0.0)
    m = sc.ScreenMirror(object(), "vp8", 320, 180)
    opened, seen = [], []

    def frames():
        opened.append(now[0])
        while True:
            yield "frame"

    def put(_item):
        seen.append(1)
        if len(seen) == 3:
            now[0] = after
        elif len(seen) == 6 or len(opened) == 3:
            m._stop.set()

    monkeypatch.setattr(m, "_desktop_frames", frames)
    monkeypatch.setattr(m, "_put_latest", put)
    m._capture_loop()
    assert [d.device + str(d.height) for d in opened] == ["A1080", after.device + str(after.height)]


def test_adapter_stops_at_the_bottom_and_recovers_when_calm():
    a = Adapter(fps=30)
    for n in range(1, 60):
        a.update(n)                                                          # constant losses
    assert a.level == len(ADAPT_LADDER) - 1
    run(a, ADAPT_GOOD_TICKS)
    assert a.level == len(ADAPT_LADDER) - 2                                  # one step up per calm spell
    run(a, ADAPT_GOOD_TICKS * 10)
    assert a.level == 0


def test_adapter_stops_swinging_between_two_levels():
    """A network that only carries level 1: every step back up to 0 fails again."""
    a, lost, ups = Adapter(fps=30), 0, []
    for second in range(1200):
        lost += 20 if a.level == 0 else 0
        before = a.level
        if a.update(lost) is not None and a.level < before:
            ups.append(second)
    waits = [y - x for x, y in zip(ups, ups[1:], strict=False)]
    assert len(ups) <= 8, f"still swinging: {len(ups)} tries in 20 minutes"
    assert waits == sorted(waits) and waits[-1] >= 200


def test_pacer_keeps_every_frame_of_an_uneven_30_fps_capture():
    """Captured frames come 20 to 47 ms apart. Dropping the early ones cost a third of them."""
    import random

    rng, pacer = random.Random(1), sc.FramePacer()
    times = [i / 30 + rng.uniform(-0.013, 0.013) for i in range(300)]
    assert sum(pacer.wants(100 + t, 30) for t in times) >= 295
    half = sc.FramePacer()
    assert 140 <= sum(half.wants(100 + t, 15) for t in times) <= 160          # a lowered frame rate


def test_auto_never_enlarges_the_pc_screen(monkeypatch):
    for screen, expected in (((1366, 768), 768), ((1920, 1080), 1080), ((3840, 2160), 1080), ((640, 400), 480)):
        monkeypatch.setattr(sc, "primary_screen_size", lambda screen=screen: screen)
        assert sc.auto_height() == expected


def test_vp8_key_frames_stay_small():
    """A 460 KB key frame at 4 Mbit/s took a second to send: the picture froze at every one."""
    rng = np.random.default_rng(1)
    noise = np.repeat(np.repeat(rng.integers(0, 255, (128, 228, 4), np.uint8), 6, 0), 6, 1)[:768, :1366]
    frame = av.VideoFrame.from_ndarray(np.ascontiguousarray(noise), format="bgra")
    enc = VideoEncoder("vp8", 1366, 768, fps=30, bitrate=4_000_000)
    data, key = enc.encode(frame, pts=0, force_key=False)[0]
    assert key and len(data) < 200_000


# ----------------------------------------------------------------- sources
def test_displays_and_sources_are_listed():
    displays = sc.list_displays()
    assert displays and displays[0].primary and displays[0].width > 0 and displays[0].height > 0
    sources = sc.list_sources()
    assert sources[0][0] == "display:primary" and sources[0][1].startswith("Mirror main display")
    assert len({spec for spec, _ in sources}) == len(sources)


def test_only_a_window_spec_is_captured_as_a_window():
    main = sc.desktop_target()
    assert main.name == "desktop" and "video_size" in main.options and main.options["offset_x"] == "0"
    assert sc.window_id("window:1234") == 1234
    assert sc.window_id("window:abc") == 0                    # still a window (that isn't there), never the display
    for spec in ("display:primary", "display:\\\\.\\DISPLAY99", "all", "nonsense"):
        assert sc.window_id(spec) is None


def test_codec_preference_always_keeps_a_fallback():
    assert sc.CODEC_PREFERENCE["auto"][0] == "vp8" and sc.CODEC_PREFERENCE["h264"][0] == "h264"
    assert all(set(order) == {"vp8", "h264"} for order in sc.CODEC_PREFERENCE.values())


def test_extreme_choices_are_offered():
    assert 2160 in sc.SCREEN_HEIGHTS and 1440 in sc.SCREEN_HEIGHTS
    assert 60 in sc.SCREEN_FPS_CHOICES and max(sc.SCREEN_BITRATES) >= 60


class FakeSender:
    wants_keyframe = False
    frames_dropped = retransmits = packets_sent = 0
    target_delay = 0.4

    def __init__(self):
        self.sent = []
        self.busy = False

    def backlog(self):
        return 0.0

    def congested(self, _rtp_ts):
        return self.busy

    def send_frame(self, data, rtp_ts, captured_at, key=True):
        self.sent.append((rtp_ts, key))
        return True


def test_apply_switches_source_fit_margin_and_adapt_without_a_new_stream():
    mirror = sc.ScreenMirror(FakeSender(), "vp8", 1280, 720, 30, 4_000_000, sc.ScreenOptions(adapt=True))
    assert mirror._adapter is not None
    mirror.apply(sc.ScreenOptions(source="window:7", adapt=True))
    assert mirror._reopen.is_set() and not mirror._rebuild.is_set()
    mirror._reopen.clear()
    mirror.apply(sc.ScreenOptions(source="window:7", fit="fill", margin=4, adapt=True))
    assert mirror._rebuild.is_set() and not mirror._reopen.is_set()
    mirror._rebuild.clear()
    mirror.level = 3
    mirror.apply(sc.ScreenOptions(source="window:7", fit="fill", margin=4, adapt=False))
    assert mirror._adapter is None and mirror.level == 0 and mirror._rebuild.is_set()
    mirror.apply(sc.ScreenOptions(source="window:7", fit="fill", margin=4, adapt=True))
    assert mirror._adapter is not None


def test_source_infos_describe_displays_and_windows():
    infos = sc.list_source_infos()
    assert infos[0].kind == "display" and infos[0].spec == "display:primary" and infos[0].rect[2] > 0
    assert all(i.rect[2] > 0 and i.rect[3] > 0 for i in infos if i.kind == "window")
    assert all(i.hwnd and i.title for i in infos if i.kind == "window")
    assert [i.label for i in infos] == [label for _, label in sc.list_sources()]


class _FakeUser32:
    def __init__(self, iconic=False, alive=True, visible=True):
        self.iconic, self.alive, self.visible = iconic, alive, visible

    def IsWindowVisible(self, _hwnd):
        return self.visible

    def IsWindow(self, _hwnd):
        return self.alive

    def IsIconic(self, _hwnd):
        return self.iconic


def _window_mirror(monkeypatch, user32, window_px, region_px):
    from types import SimpleNamespace
    monkeypatch.setattr(sc.ctypes, "windll", SimpleNamespace(user32=user32), raising=False)
    monkeypatch.setattr(sc, "window_rect", lambda _h: (10, 20, 4, 2))
    monkeypatch.setattr(sc, "window_pixels", lambda *_a: window_px)
    monkeypatch.setattr(sc, "region_pixels", lambda *_a: region_px)
    return sc.ScreenMirror(object(), "vp8", 1280, 720, 100, 1_000_000, sc.ScreenOptions())


def test_window_frames_use_the_window_itself(monkeypatch):
    px = bytes(range(32))                                   # 4 x 2 BGRA
    m = _window_mirror(monkeypatch, _FakeUser32(), px, b"\xff" * 32)
    frame = next(m._window_frames(1234))
    assert (frame.width, frame.height) == (4, 2)
    assert frame.to_ndarray().tobytes() == px


def test_window_frames_fall_back_to_the_screen_patch_when_it_will_not_draw(monkeypatch):
    m = _window_mirror(monkeypatch, _FakeUser32(), None, b"\x07" * 32)
    assert next(m._window_frames(1234)).to_ndarray().tobytes() == b"\x07" * 32


def _is_black(frame):
    return (frame.width, frame.height) == (1280, 720) and not frame.to_ndarray().any()


def test_a_closed_window_turns_black_and_stays_black(monkeypatch):
    """Never the rest of the screen, and not another window that is given the same handle later."""
    user32 = _FakeUser32()
    m = _window_mirror(monkeypatch, user32, b"\x01" * 32, b"\xff" * 32)
    frames = m._window_frames(1234)
    assert not _is_black(next(frames)) and not m.nothing_to_show
    user32.alive = False
    assert _is_black(next(frames)) and m.nothing_to_show
    user32.alive = True
    assert _is_black(next(frames)) and m.nothing_to_show


def test_a_window_hidden_in_the_tray_is_black_until_it_is_back(monkeypatch):
    user32 = _FakeUser32(visible=False)
    m = _window_mirror(monkeypatch, user32, None, b"\xff" * 32)      # it won't draw, and the desktop is behind it
    frames = m._window_frames(1234)
    assert _is_black(next(frames)) and m.nothing_to_show
    user32.visible = True
    assert not _is_black(next(frames)) and not m.nothing_to_show


def test_a_minimised_window_keeps_its_last_picture(monkeypatch):
    user32 = _FakeUser32()
    m = _window_mirror(monkeypatch, user32, b"\x01" * 32, b"\xff" * 32)
    frames = m._window_frames(1234)
    next(frames)
    user32.iconic = True
    assert next(frames).to_ndarray().tobytes() == b"\x01" * 32 and not m.nothing_to_show
    assert _is_black(next(_window_mirror(monkeypatch, user32, None, b"\xff" * 32)._window_frames(1234)))


def test_a_window_that_stops_drawing_never_uncovers_the_screen(monkeypatch):
    """While it closes, a window stops drawing before it is gone: what is behind it must not flash up."""
    m = _window_mirror(monkeypatch, _FakeUser32(), b"\x01" * 32, b"\xff" * 32)
    monkeypatch.setattr(sc, "WINDOW_BLANK_AFTER", 0.05)
    frames = m._window_frames(1234)
    next(frames)
    monkeypatch.setattr(sc, "window_pixels", lambda *_a: None)
    assert next(frames).to_ndarray().tobytes() == b"\x01" * 32
    time.sleep(0.06)
    assert _is_black(next(frames))


def test_a_closed_window_never_opens_the_display_capture(monkeypatch):
    m = sc.ScreenMirror(object(), "vp8", 1280, 720, 30, 1_000_000, sc.ScreenOptions(source="window:0"))
    monkeypatch.setattr(m, "_desktop_frames", lambda: pytest.fail("captured the whole screen"))
    got = []
    monkeypatch.setattr(m, "_put_latest", lambda item: (got.append(item[0]), m._stop.set()))
    m._capture_loop()
    assert _is_black(got[0]) and m.nothing_to_show


def test_the_last_picture_is_repeated_while_the_capture_is_interrupted():
    """A UAC prompt or display change stops the capture; the receiver must not think the cast ended."""
    sender = FakeSender()
    mirror = sc.ScreenMirror(sender, "vp8", 320, 180, 30, 1_000_000, sc.ScreenOptions())
    mirror._capture_loop = lambda: mirror._put_latest((bgra_frame(320, 180, 50), time.perf_counter()))
    mirror.start()
    until = time.perf_counter() + 5
    while len(sender.sent) < 3 and time.perf_counter() < until:
        time.sleep(0.05)
    mirror.stop()
    assert len(sender.sent) >= 3 and sender.sent[0][1]
    stamps = [ts for ts, _ in sender.sent]
    assert stamps == sorted(set(stamps))


def test_nothing_is_encoded_while_the_network_is_behind():
    sender = FakeSender()
    sender.busy = True
    mirror = sc.ScreenMirror(sender, "vp8", 320, 180, 30, 1_000_000, sc.ScreenOptions(adapt=False))
    mirror._capture_loop = lambda: mirror._put_latest((bgra_frame(320, 180, 50), time.perf_counter()))
    mirror.start()
    time.sleep(0.3)
    mirror.stop()
    assert not sender.sent and mirror.frames_held >= 1 and mirror.frames_encoded == 0


def test_gpu_capture_failure_falls_back_to_gdi(monkeypatch):
    class Container:
        closed = False

        def decode(self, video):
            yield "gdi frame"

        def close(self):
            self.closed = True

    container = Container()
    monkeypatch.setattr(sc, "output_index", lambda _device: 0)
    monkeypatch.setattr(sc, "gpu_capture_graph", lambda *_a: (_ for _ in ()).throw(OSError("no duplication")))
    monkeypatch.setattr(sc.av, "open", lambda *_a, **_k: container)
    frames = sc.ScreenMirror(FakeSender(), "vp8", 320, 180)._desktop_frames()
    assert next(frames) == "gdi frame"
    frames.close()
    assert container.closed


class FakeCard:
    moving = True
    running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    def picture(self, width, height):
        assert self.running
        return np.full((height, width, 4), 7, np.uint8)


def test_the_now_playing_picture_is_sent_and_its_card_stopped():
    card = FakeCard()
    m = sc.ScreenMirror(object(), "vp8", 320, 180, options=sc.NOW_PLAYING, card=card)
    got = []
    m._put_latest = lambda item: (got.append(item[0]), m._stop.set())
    m._capture_loop()
    assert got[0].to_ndarray()[0, 0, 0] == 7 and not card.running


@pytest.mark.parametrize("card", [None, types.SimpleNamespace(start=lambda: 1 / 0, stop=lambda: None)])
def test_now_playing_never_turns_into_the_display(monkeypatch, card):
    """Nobody agreed to show the screen, nor to leave its last picture on the TV after sharing it."""
    monkeypatch.setattr(sc, "RECOVER_AFTER", 0.01)
    m = sc.ScreenMirror(object(), "vp8", 1280, 720, options=sc.NOW_PLAYING, card=card)
    monkeypatch.setattr(m, "_desktop_frames", lambda: pytest.fail("captured the whole screen"))
    sent = []
    monkeypatch.setattr(m, "_put_latest", lambda item: sent.append(item[0]))
    threading.Timer(0.2, m._stop.set).start()
    m._capture_loop()
    assert m.error and sent and all(_is_black(frame) for frame in sent)
