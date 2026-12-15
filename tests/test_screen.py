"""Screen sizing, layout, sources, adaptive quality and the video encoders (no network needed)."""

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
    changes = [adapter.update(kw.get("dropped", 0), kw.get("resent", 0), kw.get("backlog", 0))
               for _ in range(ticks)]
    return [c for c in changes if c is not None]


def test_adapter_steps_down_after_sustained_trouble_only():
    a = Adapter(fps=30)
    assert run(a, 5) == [] and a.level == 0                                  # calm: no change
    assert a.update(1, 0, 0) is None                                         # one bad second is tolerated
    assert a.update(1, 0, 0) is None                                         # (no new drops: calm again)
    assert a.update(2, 0, 0) is None and a.update(3, 0, 0) == 1              # drops in a row: step down
    assert a.level == 1


def test_adapter_reacts_to_backlog_and_resends():
    a = Adapter(fps=30)
    assert run(a, ADAPT_BAD_TICKS, backlog=20) == [1]                        # 20 frames unacknowledged
    b = Adapter(fps=30)
    assert [b.update(0, n * 20, 0) for n in range(1, ADAPT_BAD_TICKS + 2)][ADAPT_BAD_TICKS - 1] == 1


def test_adapter_stops_at_the_bottom_and_recovers_when_calm():
    a = Adapter(fps=30)
    for n in range(1, 60):
        a.update(n, 0, 0)                                                    # constant drops
    assert a.level == len(ADAPT_LADDER) - 1
    run(a, ADAPT_GOOD_TICKS)
    assert a.level == len(ADAPT_LADDER) - 2                                  # one step up per calm spell
    run(a, ADAPT_GOOD_TICKS * 10)
    assert a.level == 0


# ----------------------------------------------------------------- sources
def test_displays_and_sources_are_listed():
    displays = sc.list_displays()
    assert displays and displays[0].primary and displays[0].width > 0 and displays[0].height > 0
    sources = sc.list_sources()
    assert sources[0][0] == "display:primary" and sources[0][1].startswith("Mirror main display")
    assert len({spec for spec, _ in sources}) == len(sources)


def test_missing_windows_and_displays_fall_back_to_the_main_display():
    main = sc.resolve_source("display:primary")
    assert main.name == "desktop" and "video_size" in main.options and main.options["offset_x"] == "0"
    for spec in ("window:12345678", "window:abc", "display:\\\\.\\DISPLAY99", "all", "nonsense"):
        assert sc.resolve_source(spec).options == main.options


def test_codec_preference_always_keeps_a_fallback():
    assert sc.CODEC_PREFERENCE["auto"][0] == "vp8" and sc.CODEC_PREFERENCE["h264"][0] == "h264"
    assert all(set(order) == {"vp8", "h264"} for order in sc.CODEC_PREFERENCE.values())


def test_extreme_choices_are_offered():
    assert 2160 in sc.SCREEN_HEIGHTS and 1440 in sc.SCREEN_HEIGHTS
    assert 60 in sc.SCREEN_FPS_CHOICES and max(sc.SCREEN_BITRATES) >= 60


class FakeSender:
    wants_keyframe = False
    frames_dropped = retransmits = last_frame_id = checkpoint = 0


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
    def __init__(self, iconic=False, alive=True):
        self.iconic, self.alive = iconic, alive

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


def test_window_frames_stop_when_the_window_closes(monkeypatch):
    m = _window_mirror(monkeypatch, _FakeUser32(alive=False), b"\x01" * 32, None)
    with pytest.raises(RuntimeError):
        next(m._window_frames(1234))
