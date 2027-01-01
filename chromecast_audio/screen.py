"""Screen mirroring: capture a display or window, encode it, feed a Cast video stream.

The display is grabbed on the graphics card with FFmpeg's ``ddagrab``, or ``gdigrab`` where that
isn't possible (both come with PyAV, so nothing extra to install), scaled into a canvas shaped like
the receiver's display and encoded as VP8 or H.264 (whichever the receiver accepted) with settings
tuned for low latency. Frames carry
their capture time, so the receiver lines the picture up with the audio stream.

What is shown, how it is fitted to the TV and how the quality follows the network are all
options (``ScreenOptions``).
"""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import queue
import threading
import time
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass
from fractions import Fraction

import av
import numpy as np

from .dxgi import output_index
from .streaming import VIDEO_RATE, CastStreamingSender, Timeline
from .thumbnails import region_pixels, window_pixels

log = logging.getLogger(__name__)

SCREEN_FPS = 30
SCREEN_MIN_DELAY_MS = 300        # picture + sound share one buffer; video needs more than audio alone. (On a TV
                                 # over Wi-Fi, 200 ms lost sound at 60 fps.)
SCREEN_SAFE_DELAY_MS = 400       # used once a stream with a shorter one broke down
KEYFRAME_SECONDS = 30            # a spare key frame now and then; a receiver that needs one asks for it
MIN_KEYFRAME_GAP = 0.5           # ...and at most this often when one is requested (they are large)
WINDOW_BLANK_AFTER = 0.5          # a window that stops drawing keeps its last picture this long, then shows black
RECOVER_AFTER = 0.5              # pause before reopening the capture after it fails
DISPLAY_CHECK_EVERY = 1.0        # look this often whether the main display changed (resolution, docking, rotation)
AUTO_HEIGHT = 1080               # "Auto" never goes above this (4K needs a fast PC: pick it by hand)
AUTO_MIN_HEIGHT = 480            # ...or below this

# Tallest picture to send: 0 = Auto (the device's own display size, up to 1080p).
SCREEN_HEIGHTS = {
    0: "Auto - match your screen and the TV (up to 1080p)",
    480: "480p - lightest",
    720: "720p - smoother on weak Wi-Fi",
    1080: "1080p - sharp",
    1440: "1440p - very sharp, needs a fast PC",
    2160: "4K - needs a 4K device and a fast PC",
}

# Frame rate (0 = Auto: 30, or what the device's display allows if lower) and bitrate (Mbit/s; 0 = Auto,
# which follows the picture size and frame rate).
SCREEN_FPS_CHOICES = {0: "Auto - 30 fps", 15: "15 fps - lightest", 24: "24 fps - film", 30: "30 fps",
                      60: "60 fps - smoothest, needs a fast PC and Wi-Fi"}
SCREEN_BITRATES = {0: "Auto - follows the picture size", 2: "2 Mbit/s", 4: "4 Mbit/s", 8: "8 Mbit/s",
                   15: "15 Mbit/s", 25: "25 Mbit/s", 40: "40 Mbit/s", 60: "60 Mbit/s - extreme"}
SCREEN_CODECS = {"auto": "Auto - VP8, H.264 if the device refuses it", "vp8": "VP8", "h264": "H.264"}
CODEC_PREFERENCE = {"auto": ("vp8", "h264"), "vp8": ("vp8", "h264"), "h264": ("h264", "vp8")}

# How the PC screen is fitted to the TV when their shapes differ.
FIT_MODES = {
    "fit": "Fit - show everything, black bars if needed",
    "fill": "Fill - crop to fill the whole TV",
    "stretch": "Stretch - fill the TV, picture distorted",
}

# Many TVs and set-top boxes zoom the picture a little (overscan) and cut off its edges. A margin
# shrinks the picture inside a black border so the edges stay visible. percent per side -> label
SCREEN_MARGINS = {0: "Off - full picture", 2: "2%", 3: "3%", 4: "4%", 5: "5%", 6: "6%", 8: "8%", 10: "10%"}

# When the network struggles, step down this ladder: (bitrate, frame rate) as a share of what was
# chosen. The picture size stays the same (receivers cope badly with a size change mid-stream).
ADAPT_LADDER = ((1.0, 1.0), (0.7, 1.0), (0.5, 1.0), (0.35, 2 / 3), (0.25, 0.5))
ADAPT_BAD_TICKS = 2              # seconds of trouble before stepping down
ADAPT_GOOD_TICKS = 15            # seconds of calm before stepping back up...
ADAPT_MAX_GOOD_TICKS = 240       # ...doubling up to this each time stepping up turned out to be too much
ADAPT_PROBE_TICKS = 20           # trouble this soon after stepping up means it was too much
ADAPT_BACKLOG = 0.5              # share of the delay left unacknowledged that counts as trouble
ADAPT_RESENT = 0.08              # share of packets sent again that counts as trouble

# A PC that can't encode every picture in time sends fewer of them: a lower bitrate would hardly help it.
FPS_STEPS = (60, 30, 24, 20, 15, 10)
ENCODER_BUSY = 0.85              # share of the time between pictures spent encoding that is too much...
ENCODER_EASY = 0.6               # ...and that leaves room for the next higher rate
GPU_CAPTURE_TRIES = 3            # the graphics card may still be letting go of the last capture

CODEC_NAMES = {"h264": "libx264", "vp8": "libvpx"}
CODEC_OPTIONS = {
    "h264": {"preset": "veryfast", "tune": "zerolatency", "profile": "main"},
    # max-intra-rate caps a key frame at 3 frames' worth of bits, as Chrome does
    "vp8": {"deadline": "realtime", "cpu-used": "8", "lag-in-frames": "0", "auto-alt-ref": "0",
            "error-resilient": "1", "max-intra-rate": "300", "qmin": "4", "qmax": "56"},
}


@dataclass
class ScreenOptions:
    """What to show and how."""
    source: str = "display:primary"     # see list_sources()
    height: int = 0                     # tallest picture, 0 = Auto
    fit: str = "fit"                    # fit | fill | stretch
    margin: int = 0                     # percent of black border on every side
    adapt: bool = True                  # lower the quality when the network struggles
    fps: int = 0                        # 0 = Auto
    bitrate: int = 0                    # Mbit/s, 0 = Auto
    codec: str = "auto"                 # auto | vp8 | h264
    ignore_limits: bool = False         # send what was chosen even if the device says it shows less


# Shown on a TV that only gets the sound: a card drawn by the app (ui/now_playing_card.py), never the screen. 720p: its
# background is soft anyway, and the PC and the TV must have time left for the sound.
NOW_PLAYING_SOURCE = "now-playing"
NOW_PLAYING = ScreenOptions(source=NOW_PLAYING_SOURCE, height=720)


# ----------------------------------------------------------------- sizing
def _even(n: float) -> int:
    return max(2, int(n) // 2 * 2)


def canvas_size(height: int, aspect: float = 16 / 9) -> tuple[int, int]:
    """Even-sized picture of the given height and shape."""
    return max(2, round(height * aspect / 2) * 2), _even(height)


def bitrate_for(width: int, height: int, fps: int = 30) -> int:
    """Bits per second that suit a picture of this size and frame rate (8 Mbit/s at 1080p30)."""
    motion = (max(fps, 30) / 30) ** 0.6                  # 60 fps needs about 1.5x
    return min(60_000_000, max(1_500_000, int(8_000_000 * width * height / (1920 * 1080) * motion)))


def auto_height() -> int:
    """Picture height for "Auto": the PC screen's own. Enlarging it here would only cost bandwidth, the TV
    does that itself."""
    return min(AUTO_HEIGHT, max(AUTO_MIN_HEIGHT, primary_screen_size()[1]))


def screen_height_limit() -> int:
    """A picture taller than the PC's own screen shows nothing more: it only takes longer to encode, send and
    decode, and the TV enlarges it just as well."""
    return max(AUTO_MIN_HEIGHT, primary_screen_size()[1])


def limit_bitrate(bitrate: int, answer: dict | None) -> int:
    """Keep the bitrate within what the receiver says it accepts (ANSWER ``constraints.video``)."""
    try:
        cap = float(((answer or {}).get("constraints") or {}).get("video", {})["maxBitRate"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return bitrate
    cap = cap * 1000 if cap < 100_000 else cap            # some receivers answer in kbit/s
    return min(bitrate, int(cap)) if cap > 0 else bitrate


def _clamp_to(width: int, height: int, fps: int, dims: dict | None) -> tuple[int, int, int]:
    """Shrink picture size and frame rate to ``dims`` ({width, height, frameRate}); never grows them."""
    dims = dims or {}
    try:
        dw, dh = int(dims["width"]), int(dims["height"])
        if dw > 0 and dh > 0 and height > dh:
            height = dh
            width = _even(height * dw / dh)
    except (KeyError, TypeError, ValueError):
        pass
    try:
        fps = max(1, min(fps, int(float(dims["frameRate"]))))
    except (KeyError, TypeError, ValueError):
        pass
    return width, height, fps


def fit_to_display(width: int, height: int, fps: int, answer: dict | None) -> tuple[int, int, int]:
    """Shrink the offered picture size and frame rate to what the receiver says it shows: its
    display (``display.dimensions``) and its stated maximum (``constraints.video.maxDimensions``)
    in the ANSWER. Never grows them."""
    answer = answer or {}
    constraints = (answer.get("constraints") or {}).get("video") or {}
    for dims in ((answer.get("display") or {}).get("dimensions"), constraints.get("maxDimensions")):
        width, height, fps = _clamp_to(width, height, fps, dims)
    return width, height, fps


def inner_size(width: int, height: int, margin_percent: int) -> tuple[int, int, int, int]:
    """(width, height, x, y) of the area inside a canvas, leaving margin_percent on every side."""
    keep = 1 - 2 * margin_percent / 100
    inner_w, inner_h = _even(width * keep), _even(height * keep)
    return inner_w, inner_h, (width - inner_w) // 4 * 2, (height - inner_h) // 4 * 2


@dataclass(frozen=True)
class Layout:
    width: int                              # size the picture is scaled to
    height: int
    x: int                                  # where it sits on the canvas
    y: int
    crop: tuple[int, int, int, int] | None  # part of the source kept (x, y, w, h); None = all of it


def compute_layout(src_w: int, src_h: int, canvas_w: int, canvas_h: int,
                   fit: str = "fit", margin: int = 0) -> Layout:
    """Place a src_w x src_h picture on the canvas: whole and centred (fit), cropped to cover the
    area (fill), or stretched over it (stretch). The margin is left black on every side."""
    area_w, area_h, ax, ay = inner_size(canvas_w, canvas_h, margin)
    if fit == "stretch":
        return Layout(area_w, area_h, ax, ay, None)
    if fit == "fill":
        if src_w * area_h > src_h * area_w:          # source is wider than the area: crop the sides
            crop_w = _even(src_h * area_w / area_h)
            crop = ((src_w - crop_w) // 4 * 2, 0, crop_w, src_h)
        else:                                        # taller: crop top and bottom
            crop_h = _even(src_w * area_h / area_w)
            crop = (0, (src_h - crop_h) // 4 * 2, src_w, crop_h)
        return Layout(area_w, area_h, ax, ay, crop)
    scale = min(area_w / src_w, area_h / src_h)
    w, h = min(_even(src_w * scale), area_w), min(_even(src_h * scale), area_h)
    return Layout(w, h, ax + (area_w - w) // 4 * 2, ay + (area_h - h) // 4 * 2, None)


# ---------------------------------------------------------------- sources
@dataclass(frozen=True)
class Display:
    device: str
    x: int
    y: int
    width: int
    height: int
    primary: bool


@dataclass(frozen=True)
class CaptureTarget:
    """How to open a gdigrab capture."""
    name: str
    options: dict[str, str]
    label: str


def _dpi_aware() -> None:
    try:
        ctypes.windll.user32.SetProcessDPIAware()   # no-op in the window (Qt already is); needed on the CLI
    except Exception:
        pass


def list_displays() -> list[Display]:
    """Connected displays, the primary one first."""
    _dpi_aware()
    user32 = ctypes.windll.user32

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

    found: list[Display] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                   ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def callback(monitor, _dc, _rect, _lparam):
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(MonitorInfo)
        if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            r = info.rcMonitor
            found.append(Display(info.szDevice, r.left, r.top, r.right - r.left, r.bottom - r.top,
                                 bool(info.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, proc_type(callback), 0)
    found.sort(key=lambda d: (not d.primary, d.device))
    if not found:                       # should not happen; fall back to the metrics of the main display
        found.append(Display("primary", 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1), True))
    return found


def primary_screen_size() -> tuple[int, int]:
    d = list_displays()[0]
    return d.width, d.height


def list_windows() -> list[tuple[int, str]]:
    """(handle, title) of the visible, titled, non-minimised top-level windows."""
    user32 = ctypes.windll.user32
    dwm = ctypes.windll.dwmapi
    found: list[tuple[int, str]] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if not length:
            return True
        if user32.GetWindowLongW(hwnd, -20) & 0x80:          # WS_EX_TOOLWINDOW
            return True
        cloaked = wintypes.DWORD(0)                          # UWP apps parked on other desktops
        dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        if cloaked.value:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        found.append((int(hwnd), buf.value))
        return True

    user32.EnumWindows(proc_type(callback), 0)
    return found


@dataclass(frozen=True)
class SourceInfo:
    """One thing that can be shown, with what the picker needs to draw it."""
    spec: str                                 # display:primary | window:<handle>
    kind: str                                 # display | window
    title: str
    detail: str = ""                          # e.g. "1920×1080", or the program's file name
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)    # x, y, width, height on the desktop
    hwnd: int = 0
    exe: str = ""                             # full path of the program that owns the window

    @property
    def label(self) -> str:
        if self.kind == "window":
            return "Window: " + (self.title if len(self.title) <= 48 else self.title[:47] + "…")
        return f"{self.title} ({self.detail})"


def _window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD(0)
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def window_process_path(hwnd: int) -> str:
    """Full path of the program that owns a window ('' if unknown or not allowed)."""
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(0x1000, False, pid.value)     # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        return buf.value if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else ""
    finally:
        kernel32.CloseHandle(handle)


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return (0, 0, 0, 0)
    return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)


def list_source_infos() -> list[SourceInfo]:
    """Everything that can be shown: the main display, then windows."""
    displays = list_displays()
    first = displays[0]
    infos = [SourceInfo("display:primary", "display", "Mirror main display", f"{first.width}×{first.height}",
                        (first.x, first.y, first.width, first.height))]
    for hwnd, title in list_windows():
        if title == "Chromecast Audio" or _window_pid(hwnd) == os.getpid():
            continue                          # this app's own windows are no use on the TV
        exe = window_process_path(hwnd)
        detail = exe.rsplit("\\", 1)[-1] if exe else ""
        infos.append(SourceInfo(f"window:{hwnd}", "window", title, detail, window_rect(hwnd), hwnd, exe))
    return infos


def list_sources() -> list[tuple[str, str]]:
    """(spec, label) of everything that can be shown. Specs: ``display:primary`` and ``window:<handle>``."""
    return [(info.spec, info.label) for info in list_source_infos()]


def desktop_target(fps: int = SCREEN_FPS) -> CaptureTarget:
    """What to open to capture the main display through GDI."""
    d = list_displays()[0]
    return CaptureTarget("desktop", {"framerate": str(fps), "draw_mouse": "1", "video_size": f"{d.width}x{d.height}",
                                     "offset_x": str(d.x), "offset_y": str(d.y)}, "main display")


def gpu_capture_graph(output: int, fps: int) -> av.filter.Graph:
    """FFmpeg's Desktop Duplication capture of a GPU output, delivering plain BGRA frames."""
    graph = av.filter.Graph()
    chain = [graph.add("ddagrab", f"output_idx={output}:framerate={fps}:draw_mouse=1"),
             graph.add("hwdownload"), graph.add("format", "bgra"), graph.add("buffersink")]
    graph.link_nodes(*chain).configure()
    return graph


def window_id(spec: str) -> int | None:
    """The handle in a ``window:<handle>`` spec (0, which is no window, if it is malformed); None for a display."""
    if not spec.startswith("window:"):
        return None
    try:
        return int(spec[7:])
    except ValueError:
        return 0


def window_exists(spec: str) -> bool:
    """Whether the window ``spec`` names is still there, even if minimised."""
    return bool(ctypes.windll.user32.IsWindow(window_id(spec) or 0))


# ---------------------------------------------------------------- encoder
class VideoEncoder:
    """Captured frames -> encoded frames, laid out on a width x height canvas."""

    def __init__(self, codec: str, width: int, height: int, fps: int, bitrate: int,
                 margin: int = 0, fit: str = "fit"):
        self.codec = codec
        self.width, self.height = width, height
        self.margin, self.fit = margin, fit
        self._layouts: dict[tuple[int, int], Layout] = {}
        ctx = av.CodecContext.create(CODEC_NAMES[codec], "w")
        ctx.width, ctx.height = width, height
        ctx.pix_fmt = "yuv420p"
        ctx.time_base = Fraction(1, VIDEO_RATE)
        ctx.framerate = Fraction(fps, 1)
        ctx.bit_rate = bitrate
        ctx.gop_size = fps * KEYFRAME_SECONDS
        options = dict(CODEC_OPTIONS[codec])
        if codec == "h264":
            kbit = bitrate // 1000
            options["x264-params"] = (f"repeat-headers=1:forced-idr=1:scenecut=0:"
                                      f"vbv-maxrate={kbit}:vbv-bufsize={kbit // 4}")
        else:                             # constant bitrate: a burst the Wi-Fi can't carry shows as a freeze
            options.update(minrate=str(bitrate), maxrate=str(bitrate), bufsize=str(bitrate // 2))
        ctx.options = options
        try:                              # tell the receiver which colour matrix the picture uses
            ctx.colorspace = ctx.color_primaries = ctx.color_trc = 1      # BT.709
            ctx.color_range = 1                                           # limited
        except Exception:
            log.debug("Could not tag colour space", exc_info=True)
        ctx.open()
        self.ctx = ctx

    def layout_for(self, src_w: int, src_h: int) -> Layout:
        key = (src_w, src_h)
        if key not in self._layouts:
            self._layouts[key] = compute_layout(src_w, src_h, self.width, self.height, self.fit, self.margin)
        return self._layouts[key]

    @staticmethod
    def _crop(frame: av.VideoFrame, crop: tuple[int, int, int, int]) -> av.VideoFrame:
        x, y, w, h = crop
        pixels = frame.to_ndarray()
        return av.VideoFrame.from_ndarray(np.ascontiguousarray(pixels[y:y + h, x:x + w]),
                                          format=frame.format.name)

    def _with_border(self, picture: av.VideoFrame, x: int, y: int) -> av.VideoFrame:
        """The picture placed at (x, y) on a black (limited-range) canvas of the full size."""
        out = av.VideoFrame(self.width, self.height, "yuv420p")
        for i, (src, dst) in enumerate(zip(picture.planes, out.planes, strict=True)):
            sub = 1 if i == 0 else 2                     # chroma planes are half size
            canvas = np.frombuffer(dst, np.uint8).reshape(dst.height, dst.line_size)
            canvas[:] = 16 if i == 0 else 128
            pixels = np.frombuffer(src, np.uint8).reshape(src.height, src.line_size)
            px, py = x // sub, y // sub
            canvas[py:py + src.height, px:px + src.width] = pixels[:, :src.width]
        return out

    def encode(self, frame: av.VideoFrame, pts: int, force_key: bool) -> list[tuple[bytes, bool]]:
        layout = self.layout_for(frame.width, frame.height)
        if layout.crop:
            frame = self._crop(frame, layout.crop)
        shrinking = layout.width * layout.height < frame.width * frame.height
        frame = frame.reformat(width=layout.width, height=layout.height, format="yuv420p",
                               dst_colorspace="ITU709", interpolation="AREA" if shrinking else "BICUBIC")
        if (layout.width, layout.height) != (self.width, self.height):
            frame = self._with_border(frame, layout.x, layout.y)
        frame.pts = pts
        frame.pict_type = av.video.frame.PictureType.I if force_key else av.video.frame.PictureType.NONE
        return [(bytes(p), bool(p.is_keyframe)) for p in self.ctx.encode(frame)]


# ------------------------------------------------------------------ adapt
class Adapter:
    """Steps the quality down the ladder while the network can't keep up, and back up after
    a calm spell. A step up that brings the trouble back is tried again later and later, so the picture
    settles instead of swinging. Fed once a second."""

    def __init__(self, fps: int):
        self.fps = fps
        self.level = 0
        self.good_ticks_needed = ADAPT_GOOD_TICKS
        self._bad = 0
        self._good = 0
        self._since_up = ADAPT_PROBE_TICKS + 1
        self._last_lost = 0
        self._last_resent = 0
        self._last_sent = 0

    def update(self, lost: int, resent: int = 0, sent: int = 0, backlog: float = 0.0) -> int | None:
        """``lost`` (frames dropped or skipped, sound included), ``resent`` and ``sent`` (packets) are
        running totals; ``backlog`` is the unacknowledged share of the delay. Returns the new level when it
        changed."""
        new_lost, new_resent, new_sent = lost - self._last_lost, resent - self._last_resent, sent - self._last_sent
        self._last_lost, self._last_resent, self._last_sent = lost, resent, sent
        self._since_up += 1
        severe = new_lost > self.fps / 3
        trouble = (severe or new_lost > 0 or backlog > ADAPT_BACKLOG
                   or new_resent > max(5, new_sent * ADAPT_RESENT))
        if trouble:
            self._good = 0
            self._bad += 1
            if (self._bad >= ADAPT_BAD_TICKS or severe) and self.level < len(ADAPT_LADDER) - 1:
                self._bad = 0
                if self._since_up <= ADAPT_PROBE_TICKS:
                    self.good_ticks_needed = min(self.good_ticks_needed * 2, ADAPT_MAX_GOOD_TICKS)
                    self._since_up = ADAPT_PROBE_TICKS + 1            # one failed try counts once
                self.level += 1
                return self.level
        else:
            self._bad = 0
            self._good += 1
            if self._good >= self.good_ticks_needed and self.level > 0:
                self._good = 0
                self._since_up = 0
                self.level -= 1
                return self.level
            if self.level == 0 and self._good > ADAPT_MAX_GOOD_TICKS:
                self.good_ticks_needed = ADAPT_GOOD_TICKS
        return None


class FramePacer:
    """Lets through the frames wanted at ``fps``, however unevenly they arrive. (Dropping every frame that
    comes a little early, as captured frames do, would lose a third of them.)"""

    def __init__(self):
        self._due = 0.0

    def wants(self, at: float, fps: float) -> bool:
        period = 1 / fps
        if at < self._due - period / 2:
            return False
        self._due = at + period if at - self._due > period else self._due + period      # late: start afresh
        return True


class FpsLimiter:
    """The highest frame rate this PC can encode in time. Fed once a second."""

    def __init__(self):
        self.limit = FPS_STEPS[0]
        self._busy = self._easy = 0

    def update(self, encode_ms: float, fps: float) -> bool:
        """``fps``: the rate being sent. True when ``limit`` changed."""
        if not encode_ms:
            return False
        self._busy = self._busy + 1 if encode_ms * fps / 1000 > ENCODER_BUSY else 0
        higher = min((s for s in FPS_STEPS if s > self.limit), default=None)
        easy = higher is not None and encode_ms * higher / 1000 < ENCODER_EASY
        self._easy = self._easy + 1 if easy else 0
        if self._busy >= 2:
            self._busy = 0
            lower = max((s for s in FPS_STEPS if s < fps), default=None)
            if lower is not None:
                self.limit = lower
                return True
        elif self._easy >= ADAPT_GOOD_TICKS:
            self._easy = 0
            self.limit = higher
            return True
        return False


class ScreenMirror:
    """Captures the chosen source and sends it on a video ``CastStreamingSender``."""

    def __init__(self, sender: CastStreamingSender, codec: str, width: int, height: int,
                 fps: int = SCREEN_FPS, bitrate: int = 8_000_000, options: ScreenOptions | None = None,
                 audio: CastStreamingSender | None = None, timeline: Timeline | None = None, card=None):
        """``audio``: the sound's stream; trouble there also lowers the picture quality. ``timeline``: shared
        with the sound, so both play in step. ``card``: draws the Now Playing picture (NowPlayingCard)."""
        self.card = card
        self.timeline = timeline or Timeline()
        self.sender = sender
        self.audio = audio
        self.codec = codec
        self.width, self.height, self.fps, self.bitrate = width, height, fps, bitrate
        self.options = options or ScreenOptions()
        self.frames_encoded = 0
        self.frames_skipped = 0           # grabbed but dropped because the encoder was behind
        self.frames_held = 0              # not encoded because the network was behind
        self.encode_ms = 0.0              # typical time to convert + encode one frame
        self._encode_times: deque[float] = deque(maxlen=31)
        self.level = 0                    # how far the quality has been lowered (0 = as chosen)
        self.nothing_to_show = False      # the chosen window is closed or hidden: the picture is black
        self.error: str | None = None
        self._adapter = Adapter(fps) if self.options.adapt else None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._encode_thread: threading.Thread | None = None
        self._frames: queue.Queue = queue.Queue(maxsize=1)
        self._reopen = threading.Event()      # the source changed: reopen the capture
        self._rebuild = threading.Event()     # fit/margin changed: rebuild the encoder
        self._limiter = FpsLimiter()

    @property
    def current_bitrate(self) -> int:
        return int(self.bitrate * ADAPT_LADDER[self.level][0])

    @property
    def current_fps(self) -> float:
        return min(self.fps * ADAPT_LADDER[self.level][1], self._limiter.limit)

    def start(self) -> None:
        # Grabbing and encoding run side by side (both release the interpreter lock), so a slow
        # encode doesn't delay the next grab. The queue keeps only the newest frames.
        self._thread = threading.Thread(target=self._capture_loop, name="screen", daemon=True)
        self._encode_thread = threading.Thread(target=self._encode_loop, name="screen-encode", daemon=True)
        self._encode_thread.start()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        for thread in (self._thread, self._encode_thread):
            if thread is not None:
                thread.join(3)
        self._thread = self._encode_thread = None

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def apply(self, options: ScreenOptions) -> None:
        """Switch what is shown, how it is fitted and whether quality adapts, without a new stream."""
        old, self.options = self.options, options
        if options.adapt and self._adapter is None:
            self._adapter = Adapter(self.fps)
        elif not options.adapt and self._adapter is not None:
            self._adapter = None
            self.level = 0
            self._rebuild.set()               # back to the chosen quality
        if options.source != old.source:
            self._reopen.set()
        if (options.fit, options.margin) != (old.fit, old.margin):
            self._rebuild.set()

    def retune(self, fps: int, bitrate: int) -> None:
        """Change the frame rate and bitrate without a new stream: receivers take the pictures as they come."""
        if (fps, bitrate) == (self.fps, self.bitrate):
            return
        log.info("Now %d fps, %.1f Mbit/s", fps, bitrate / 1e6)
        reopen = fps != self.fps                 # the capture delivers at this rate
        self.fps, self.bitrate = fps, bitrate
        if self._adapter is not None:
            self._adapter.fps = fps
        self._rebuild.set()
        if reopen:
            self._reopen.set()

    def _new_encoder(self) -> VideoEncoder:
        return VideoEncoder(self.codec, self.width, self.height, self.fps, self.current_bitrate,
                            self.options.margin, self.options.fit)

    def _desktop_frames(self):
        """Frames of the display: grabbed on the graphics card if possible (a fraction of the work, and
        steadier), else through GDI."""
        display = list_displays()[0]
        index = output_index(display.device)
        for left in range(GPU_CAPTURE_TRIES if index is not None else 0, 0, -1):
            graph = None
            try:
                graph = gpu_capture_graph(index, self.fps)
                first = graph.pull()
            except Exception as e:
                graph = None
                if left == 1:
                    log.info("GPU screen capture unavailable, using GDI: %s", e)
                    break
            else:
                log.info("Capturing main display (GPU)")
                yield first
                while True:                     # an error here (display mode, UAC prompt) reopens the capture
                    yield graph.pull()
            gc.collect()
            if self._stop.wait(0.2):
                return
        target = desktop_target(self.fps)
        log.info("Capturing %s (GDI)", target.label)
        container = av.open(target.name, format="gdigrab", options=target.options)
        try:
            yield from container.decode(video=0)
        finally:
            container.close()

    def _put_latest(self, item) -> None:
        while True:
            try:
                self._frames.put_nowait(item)
                return
            except queue.Full:
                try:
                    self._frames.get_nowait()          # drop the oldest: the encoder is behind
                    self.frames_skipped += 1
                except queue.Empty:
                    pass

    def _blank(self) -> av.VideoFrame:
        return av.VideoFrame.from_ndarray(np.zeros((self.height, self.width, 4), np.uint8), format="bgra")

    def _window_frames(self, hwnd: int):
        """Frames of one window, taken with PrintWindow: unlike FFmpeg's window grab it also works
        for apps drawn by the graphics card (browsers, editors), which would come out black.

        Someone who picked a window did not agree to show the rest of the screen, so this never turns into the
        display: a minimised window repeats its last picture, and one that is closed or hidden (many apps hide in
        the tray instead of closing) shows black. Only a window that never drew itself uses its patch of the screen."""
        user32 = ctypes.windll.user32
        period = 1.0 / self.fps
        next_at = time.perf_counter()
        last: av.VideoFrame | None = None
        drew_itself = closed = False
        drawn_at = 0.0
        while not self._stop.is_set() and not self._reopen.is_set():
            closed = closed or not user32.IsWindow(hwnd)     # for good: Windows can give the handle to another window
            gone = closed or not user32.IsWindowVisible(hwnd)
            if gone != self.nothing_to_show:
                self.nothing_to_show = gone
                log.info("The window is %s", "closed" if closed else "hidden" if gone else "back")
            if gone:
                last = None
            elif not user32.IsIconic(hwnd):
                x, y, w, h = window_rect(hwnd)
                pixels = window_pixels(hwnd, w, h)
                if pixels is not None:
                    drew_itself, drawn_at = True, time.perf_counter()
                elif not drew_itself:
                    pixels = region_pixels(x, y, w, h)
                elif time.perf_counter() - drawn_at > WINDOW_BLANK_AFTER:
                    last = None                              # it really is black (or stopped drawing)
                if pixels is not None:
                    last = av.VideoFrame.from_ndarray(np.frombuffer(pixels, np.uint8).reshape(h, w, 4), format="bgra")
            yield last or self._blank()
            next_at += 0.2 if gone else period
            wait = next_at - time.perf_counter()
            if wait > 0:
                time.sleep(wait)
            else:
                next_at = time.perf_counter()         # running behind: don't try to catch up

    def _card_frames(self):
        """The Now Playing picture, drawn for each moment; less often while nothing in it moves."""
        if self.card is None:
            raise RuntimeError("nothing to draw the Now Playing picture")
        self.card.start()
        try:
            next_at = time.perf_counter()
            while not self._stop.is_set() and not self._reopen.is_set():
                yield av.VideoFrame.from_ndarray(self.card.picture(self.width, self.height), format="bgra")
                next_at += 1.0 / self.current_fps if self.card.moving else 0.2
                wait = next_at - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
                else:
                    next_at = time.perf_counter()     # running behind: don't try to catch up
        finally:
            self.card.stop()

    def _capture_loop(self) -> None:
        failures = 0
        while not self._stop.is_set():
            frames = None
            moved = False
            display = None
            try:
                hwnd = window_id(self.options.source)
                self.nothing_to_show = False
                if self.options.source == NOW_PLAYING_SOURCE:        # if this fails, black: never the display
                    log.info("Showing what's playing")
                    frames = self._card_frames()
                elif hwnd is not None:
                    log.info("Capturing window %d", hwnd)
                    frames = self._window_frames(hwnd)
                else:
                    display = list_displays()[0]
                    check_at = time.perf_counter() + DISPLAY_CHECK_EVERY
                    frames = self._desktop_frames()
                for frame in frames:
                    if self._stop.is_set() or self._reopen.is_set():
                        break
                    if display is not None and time.perf_counter() >= check_at:
                        # Neither way of capturing notices by itself: it would go on showing the old area.
                        check_at = time.perf_counter() + DISPLAY_CHECK_EVERY
                        now = list_displays()[0]
                        if now != display:
                            log.info("The main display changed to %dx%d", now.width, now.height)
                            moved = True
                            break
                    failures = 0
                    self._put_latest((frame, time.perf_counter()))
            except Exception as e:
                # The capture fails while the secure desktop (UAC, Ctrl+Alt+Del) or a lock
                # screen is up, a window closes, or the display mode changes: wait, then start over.
                failures += 1
                if failures in (1, 20):
                    log.warning("Screen capture interrupted: %s", e)
                self.error = str(e)
                if self.options.source == NOW_PLAYING_SOURCE:        # the last picture may be of the screen
                    self._put_latest((self._blank(), time.perf_counter()))
            finally:
                if frames is not None:
                    frames.close()
                    frames = frame = None
                    # Windows allows one GPU capture of a display per program, and PyAV's filter graphs are
                    # reference cycles: until this one is collected, the next capture would fail.
                    gc.collect()
            if self._reopen.is_set():             # switching source: no pause needed
                self._reopen.clear()
                continue
            if not moved:
                self._stop.wait(RECOVER_AFTER)

    def _adapt(self) -> bool:
        """Once a second: lower or raise the frame rate (for this PC) and the quality (for the network) if
        needed. True when the encoder has to be rebuilt."""
        if self._limiter.update(self.encode_ms, self.current_fps):
            log.info("Encoding takes %.0f ms a picture: now up to %d fps", self.encode_ms, self._limiter.limit)
        if self._adapter is None:
            return False
        streams = [s for s in (self.sender, self.audio) if s is not None]
        changed = self._adapter.update(
            lost=self.frames_held + sum(s.frames_dropped for s in streams),
            resent=sum(s.retransmits for s in streams), sent=sum(s.packets_sent for s in streams),
            backlog=max(s.backlog() / s.target_delay for s in streams))
        if changed is None:
            return False
        self.level = changed
        log.info("Screen quality level %d: %.1f Mbit/s, %.0f fps", changed, self.current_bitrate / 1e6,
                 self.current_fps)
        return True

    def _note_encode_time(self, ms: float) -> None:
        """The median: one picture held up while the PC froze says nothing about the frame rate it can manage."""
        self._encode_times.append(ms)
        self.encode_ms = sorted(self._encode_times)[len(self._encode_times) // 2]

    def _encode_loop(self) -> None:
        encoder = self._new_encoder()
        pacer = FramePacer()
        last_key = 0.0
        next_adapt = time.perf_counter() + 1
        last: tuple | None = None                 # the newest picture, repeated if the capture pauses
        while not self._stop.is_set():
            try:
                frame, captured_at = self._frames.get(timeout=0.2)
                last = frame
            except queue.Empty:
                # UAC prompt, lock screen, display change: keep showing the last picture, or the
                # receiver takes the silence for the end of the cast.
                if last is None:
                    continue
                frame, captured_at = last, time.perf_counter()
            try:
                if self._rebuild.is_set():
                    self._rebuild.clear()
                    encoder = self._new_encoder()
                if captured_at >= next_adapt:
                    next_adapt = captured_at + 1
                    if self._adapt():
                        encoder = self._new_encoder()
                if not pacer.wants(captured_at, self.current_fps):
                    continue
                rtp_ts = round((captured_at - self.timeline.begin(captured_at)) * VIDEO_RATE)
                if rtp_ts < 0:                        # grabbed just before the sound started
                    continue
                if self.sender.congested(rtp_ts):
                    self.frames_held += 1
                    continue
                force = self.sender.wants_keyframe
                if force and captured_at - last_key < MIN_KEYFRAME_GAP:
                    continue                          # nothing but a key frame is any use now
                started = time.perf_counter()
                for data, key in encoder.encode(frame, rtp_ts, force):
                    if key:
                        last_key = captured_at
                    self.sender.send_frame(data, rtp_ts, captured_at, key=key)
                self.frames_encoded += 1
                self._note_encode_time((time.perf_counter() - started) * 1000)
            except Exception:
                log.exception("Encoding the screen failed")
                self._stop.wait(RECOVER_AFTER)
        log.info("Screen mirror stopped: %d frames, %.1f ms/frame, %d skipped (PC busy), %d held back (network busy)",
                 self.frames_encoded, self.encode_ms, self.frames_skipped, self.frames_held)
