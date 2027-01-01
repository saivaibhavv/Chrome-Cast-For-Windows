"""The picture a TV shows while it only gets the sound: the cover of what's playing over a slowly flowing background
in its colours, the title, the position, and shapes that move with the music. Three looks: Poster, Flow and Pulse.

Drawn into plain images from the video thread (Qt allows that for QImage, not for widgets), in the units of a
1920 x 1080 picture. What stays the same during a song is drawn once; the rest each time, in a few milliseconds.
"""

from __future__ import annotations

import colorsys
import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass

import av
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QTextLayout,
    QTextOption,
)

from .. import APP_NAME, resource_path
from ..covers import read_image
from ..now_playing import MediaWatcher, Song
from . import theme

log = logging.getLogger(__name__)

W, H = 1920, 1080
FADE = 0.7                                  # seconds from one song's picture to the next
SOFTEN, CLEAR_UP = 0.5, 0.9                 # when the original was found: seconds to blur the small cover, then to it
OTHER_SOUND = 5.0                           # sound for this long while the song is paused comes from something else
SOUND_GAP = 2.0                             # a shorter silence doesn't interrupt a sound
AUDIBLE = 0.001                             # -60 dBFS
DIM_AFTER, DIM_SECONDS, DIM = 300.0, 3.0, 0.8    # nothing to hear: spare the TV a bright picture that never changes
QUIET_SPEED = 0.35                          # the background flows this much slower while nothing is heard
TEXT_BACKDROP = 92                          # brightest the background gets, so white text is always readable (0-255)
COVER_GLARE = 140                           # average brightness (0-255) above which a cover filling the TV is dimmed

BANDS = 64
FFT = 2048                                  # samples looked at: 43 ms, short enough to follow a beat
LOWEST, HIGHEST = 50.0, 14000.0             # Hz
RANGE_DB = 36.0                             # a band this far below the loudest is flat
TILT_DB = 4.0                               # per octave: music has far less energy in its high notes
LOUDEST_FALLS = 3.0                         # dB per second: quiet music fills the height too, after a while
LOUDEST_MIN = -55.0                         # ...but noise at the edge of hearing doesn't

Bold = QFont.Weight.Bold
Medium = QFont.Weight.Medium
Normal = QFont.Weight.Normal
SMOOTH = (QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
          | QPainter.RenderHint.TextAntialiasing)


# ------------------------------------------------------------------------------------------- sound
class Sound:
    """How high each band of notes stands right now. ``hear`` is called by the audio thread and only takes notes;
    the video thread does the work in ``listen``."""

    def __init__(self):
        self._chunks: deque[tuple[float, np.ndarray, int]] = deque(maxlen=24)
        self._heard_at = -math.inf
        self.sound_since = -math.inf        # when the current spell of sound began
        self.silent_since: float | None = None
        self.heights = np.zeros(BANDS)      # low notes first, 0..1
        self.beat = 0.0                     # 0..1: jumps up with a kick drum, then falls
        self._bass = 0.0                    # its usual strength
        self._loudest = LOUDEST_MIN
        self._listened_at: float | None = None

    def hear(self, at: float, samples: np.ndarray, level: float, rate: int) -> None:
        """``samples``: 16-bit stereo captured at ``at`` (perf_counter); ``level``: their RMS, 0..1."""
        if level > AUDIBLE:
            if at - self._heard_at > SOUND_GAP:
                self.sound_since = at
            self._heard_at, self.silent_since = at, None
        elif self.silent_since is None:
            self.silent_since = at
        self._chunks.append((at, samples, rate))

    def hearing(self, now: float) -> float:
        """Seconds of sound so far, 0 while it is silent."""
        return now - self.sound_since if now - self._heard_at < SOUND_GAP else 0.0

    def _spectrum(self, now: float) -> np.ndarray | None:
        chunks = list(self._chunks.copy())
        if not chunks or now - chunks[-1][0] > 0.25:
            return None
        rate = chunks[-1][2]
        stereo = np.concatenate([s for _at, s, r in chunks if r == rate])[-FFT * 2:]
        mono = stereo.reshape(-1, 2).mean(1) / 32768
        if len(mono) < FFT:
            mono = np.pad(mono, (FFT - len(mono), 0))
        if np.sqrt(np.mean(mono ** 2)) < AUDIBLE:
            return None
        power = np.abs(np.fft.rfft(mono * np.hanning(FFT))) / (FFT / 4)
        edges = np.geomspace(LOWEST, HIGHEST, BANDS + 1)
        middle = np.sqrt(edges[:-1] * edges[1:])
        width = rate / FFT                                  # Hz per bin; the lowest bands are narrower than that
        first = np.minimum((edges[:-1] / width).astype(int), len(power) - 1)
        peaks = np.maximum(np.maximum.reduceat(power, first)[:BANDS], 0)
        between = np.interp(middle / width, np.arange(len(power)), power)
        strength = np.where(np.diff(edges) < width, between, peaks)
        return 20 * np.log10(strength + 1e-9) + TILT_DB * np.log2(middle / 1000)

    def listen(self, now: float) -> None:
        dt = 0.033 if self._listened_at is None else min(0.5, max(0.0, now - self._listened_at))
        self._listened_at = now
        db = self._spectrum(now)
        if db is None:
            target = np.zeros(BANDS)
        else:
            self._loudest = max(LOUDEST_MIN, self._loudest - LOUDEST_FALLS * dt, float(db.max()))
            target = np.clip(1 + (db - self._loudest) / RANGE_DB, 0, 1) ** 1.4
        rising = target > self.heights
        self.heights += (target - self.heights) * np.where(rising, 1 - math.exp(-dt / 0.03), 1 - math.exp(-dt / 0.18))
        self.heights[self.heights < 0.004] = 0
        bass = float(target[:8].mean())
        self.beat = max(self.beat * math.exp(-dt / 0.2), min(1.0, max(0.0, (bass - self._bass) * 2.5)))
        self._bass += (bass - self._bass) * (1 - math.exp(-dt / 0.6))


# ------------------------------------------------------------------------------------------- images
def _pixels(image: QImage) -> np.ndarray:
    """A 32-bit image's pixels (B, G, R, A). A copy: numpy doesn't keep the image, and so its memory, alive."""
    return np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4).copy()


def _image(pixels: np.ndarray, kind=QImage.Format.Format_ARGB32_Premultiplied) -> QImage:
    pixels = np.ascontiguousarray(pixels)
    return QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.shape[1] * 4, kind).copy()


def _shrunk(cover: QImage, size: int) -> np.ndarray:
    small = cover.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return _pixels(small.convertToFormat(QImage.Format.Format_RGB32))[..., :3].astype(np.float32)


def resized(image: QImage, width: int, height: int) -> QImage:
    """Sharper than Qt's when enlarging, as small covers need."""
    frame = av.VideoFrame.from_ndarray(_pixels(image), format="bgra")
    out = frame.reformat(width=max(2, width), height=max(2, height), interpolation="LANCZOS")
    return _image(out.to_ndarray(), QImage.Format.Format_RGB32)


def _smoothed(back: np.ndarray) -> QImage:
    """The small background without visible steps between its pixels. Qt can then stretch it over the picture: all
    in one go would look the same (within 2 of 255) and take six times the work."""
    small = np.full((*back.shape[:2], 4), 255, np.uint8)
    small[..., :3] = np.clip(back, 0, 255)
    frame = av.VideoFrame.from_ndarray(small, format="bgra")
    out = frame.reformat(width=320, height=180, interpolation="BICUBIC", threads=1)
    return _image(out.to_ndarray(), QImage.Format.Format_RGB32)


def _blurred(a: np.ndarray, sigma: float) -> np.ndarray:
    reach = int(sigma * 3) + 1
    kernel = np.exp(-0.5 * (np.arange(-reach, reach + 1) / sigma) ** 2).astype(np.float32)
    kernel /= kernel.sum()
    for axis in (0, 1):
        a = np.pad(a, [(reach, reach) if i == axis else (0, 0) for i in range(3)], mode="edge")
        size = a.shape[axis] - 2 * reach
        a = sum(k * np.take(a, range(i, i + size), axis=axis) for i, k in enumerate(kernel))
    return a


def accent(cover: QImage) -> QColor:
    """The cover's liveliest colour, light enough to stand out on the background."""
    pixels = _shrunk(cover, 24).reshape(-1, 3)[:, ::-1] / 255
    hue, saturation, _ = max((colorsys.rgb_to_hsv(*p) for p in pixels.tolist()), key=lambda c: c[1] * c[2] ** 1.2)
    return QColor.fromHsvF(hue, min(saturation, 0.62), 1.0)


def _between(one: QImage, other: QImage, share: float) -> QImage:
    """On the way from one picture to the other. (Drawn over each other, what they have in common would flicker.)"""
    image = one.copy()
    p = QPainter(image)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    p.setOpacity(share)                                              # with this mode: that share of it, the rest of one
    p.drawImage(0, 0, other)
    p.end()
    return image


def app_cover() -> QImage:
    """Shown when there is no cover."""
    image = QImage(resource_path("assets/now-playing.jpg"))
    if image.isNull():
        log.warning("The picture for songs without a cover is missing")
        image = QImage(64, 64, QImage.Format.Format_RGB32)
        image.fill(QColor(16, 70, 60))
    return image.convertToFormat(QImage.Format.Format_RGB32)


def brightness(cover: QImage) -> float:
    """On average, 0-255."""
    return float((_shrunk(cover, 16) @ np.array([0.07, 0.72, 0.21], np.float32)).mean())


def cropped(cover: QImage, widest: float) -> QImage:
    """The middle of the cover, at most ``widest`` times as wide as tall and never taller than wide."""
    w, h = cover.width(), cover.height()
    cw, ch = min(w, round(h * widest)), min(h, w)
    return cover.copy((w - cw) // 2, (h - ch) // 2, cw, ch)


class Fluid:
    """The cover, blurred beyond recognition, its colours boosted, and stirred like a liquid. Computed small:
    there is nothing sharp in it."""

    SIZE = 48
    ACROSS, DOWN = 96, 54

    def __init__(self, cover: QImage, brightness: float):
        a = _blurred(_shrunk(cover, self.SIZE), 3.2)
        grey = a.mean(2, keepdims=True)
        a = np.clip(grey + (a - grey) * 1.55, 0, 255) * brightness
        light = float((a @ np.array([0.07, 0.72, 0.21], np.float32)).max()) * 1.16           # 1.16: on the beat
        self.colors = (a * min(1.0, TEXT_BACKDROP / max(1.0, light))).astype(np.float32)
        y, x = np.mgrid[0:self.DOWN, 0:self.ACROSS].astype(np.float32)
        self.x = x / self.ACROSS * 2 - 1
        self.y = (y / self.DOWN * 2 - 1) * 0.5625

    def _sample(self, u: np.ndarray, v: np.ndarray) -> np.ndarray:
        """The colours at (u, v); beyond the edges the cover is mirrored."""
        last = self.SIZE - 1.001
        u, v = np.abs((u * 0.5 + 0.5) % 2 - 1) * last, np.abs((v * 0.5 + 0.5) % 2 - 1) * last
        i, j = v.astype(np.intp), u.astype(np.intp)
        fu, fv = (u - j)[..., None], (v - i)[..., None]
        flat = self.colors.reshape(-1, 3)
        at = i * self.SIZE + j
        top = flat.take(at, 0) * (1 - fu) + flat.take(at + 1, 0) * fu
        low = flat.take(at + self.SIZE, 0) * (1 - fu) + flat.take(at + self.SIZE + 1, 0) * fu
        return top * (1 - fv) + low * fv

    def at(self, t: float, beat: float) -> np.ndarray:
        x, y = self.x, self.y
        for k, (reach, waves, speed) in enumerate(((0.34, 1.7, 0.23), (0.22, 2.9, 0.31), (0.12, 4.3, 0.41))):
            x, y = (x + reach * np.sin(y * waves + t * speed + k * 1.9),
                    y + reach * np.cos(x * waves - t * speed * 0.8 + k * 2.7))
        c, s = math.cos(t * 0.05), math.sin(t * 0.05)
        one = self._sample(x * c - y * s, x * s + y * c)
        two = self._sample(-x * 0.7 + y * 0.5 + 0.3, y * 0.9 + x * 0.4 - 0.2)
        mix = (0.5 + 0.5 * np.sin(self.x * 1.6 + self.y * 2.2 + t * 0.17))[..., None]
        return (one * mix + two * (1 - mix)) * (1 + 0.16 * beat)


# --------------------------------------------------------------------------------------------- text
def _font(px: float, weight: QFont.Weight, tight: bool = False, digits: bool = False) -> QFont:
    """``digits``: all of the same width, so a running clock doesn't wobble."""
    f = theme.tabular_font(10, weight) if digits else theme.font(10, weight)
    f.setPixelSize(max(1, round(px)))
    if tight:
        f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 97)
    return f


def _latin(text: str) -> bool:
    return all(ord(c) < 0x250 or 0x2000 <= ord(c) < 0x2070 for c in text)       # large type is set tighter; Arabic
                                                                                # and Hindi letters would run together


def _width(text: str, font: QFont) -> float:
    return QFontMetricsF(font).horizontalAdvance(text)


def _elided(text: str, font: QFont, width: float) -> str:
    return QFontMetricsF(font).elidedText(text, Qt.TextElideMode.ElideRight, width).replace(" …", "…")


def wrap(text: str, font: QFont, width: float, lines: int) -> list[str]:
    """The text in at most ``lines`` lines; what doesn't fit is cut with an ellipsis."""
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    layout.beginLayout()
    starts = []
    while (line := layout.createLine()).isValid():
        line.setLineWidth(width)
        starts.append(line.textStart())
    layout.endLayout()
    # Qt counts in UTF-16 units, Python in characters: cut the text the way Qt counts
    units = text.encode("utf-16-le")
    parts = [units[a * 2:b * 2].decode("utf-16-le", "ignore").strip()
             for a, b in zip(starts, [*starts[1:lines], len(units) // 2], strict=False)][:lines]
    return [_elided(part, font, width) for part in parts]


def fitted(text: str, sizes: tuple[tuple[int, int], ...], width: float) -> tuple[list[str], int]:
    """(lines, size) for the first of ``sizes`` (pixels, most lines) in which all of the text fits without
    breaking a word; otherwise the last one, cut off."""
    for px, most in sizes:
        lines = wrap(text, _font(px, Bold, _latin(text)), width, most)
        if " ".join(lines) == text:
            break
    return lines, px


def _write(p: QPainter, x: float, y: float, text: str, px: float, weight: QFont.Weight, alpha: int,
           align: str = "left", tight: bool = False, digits: bool = False) -> None:
    """Text with its baseline at (x, y). Drawn unscaled, in its final size: Qt cuts off emoji on a scaled picture."""
    k = p.transform().m11()
    font = _font(px * k, weight, tight, digits)
    x, y = x * k, y * k
    if align != "left":
        x -= _width(text, font) / (2 if align == "center" else 1)
    p.save()
    p.resetTransform()
    p.setFont(font)
    p.setPen(QColor(255, 255, 255, alpha))
    if any(map(_emoji, text)):
        _draw_with_emoji(p, x, y, text, font)
    else:
        p.drawText(QPointF(x, y), text)
    p.restore()


def _emoji(c: str) -> bool:
    return ord(c) >= 0x1F000 and ord(c) < 0x20000


def _draw_with_emoji(p: QPainter, x: float, y: float, text: str, font: QFont) -> None:
    """Emoji have no bold: Qt makes one up, and cuts off their right edge."""
    ranges, at = [], 0
    for c in text:
        units = len(c.encode("utf-16-le")) // 2                 # what Qt counts in
        if _emoji(c):
            r = QTextLayout.FormatRange()
            r.start, r.length = at, units
            r.format.setFontWeight(Normal)
            ranges.append(r)
        at += units
    layout = QTextLayout(text, font)
    layout.setFormats(ranges)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.NoWrap)
    layout.setTextOption(option)
    layout.beginLayout()
    line = layout.createLine()
    line.setLineWidth(_width(text, font) + 1)
    layout.endLayout()
    layout.draw(p, QPointF(x, y - line.ascent()))


def clock(seconds: float) -> str:
    minutes, s = divmod(int(seconds), 60)
    return f"{minutes // 60}:{minutes % 60:02d}:{s:02d}" if minutes >= 60 else f"{minutes}:{s:02d}"


# ------------------------------------------------------------------------------------------- shapes
def _blend(color: QColor, amount: float, alpha: float) -> QColor:
    """White tinted with ``amount`` of the colour."""
    return QColor(round(255 + (color.red() - 255) * amount), round(255 + (color.green() - 255) * amount),
                  round(255 + (color.blue() - 255) * amount), round(alpha))


def _curve(xs: np.ndarray, ys: np.ndarray) -> QPainterPath:
    """A smooth line through the points (Catmull-Rom), evenly spaced in x."""
    path = QPainterPath(QPointF(xs[0], ys[0]))
    slope = np.gradient(ys) / 3
    third = float(xs[1] - xs[0]) / 3
    x, y, m = xs.tolist(), ys.tolist(), slope.tolist()
    for i in range(1, len(x)):
        path.cubicTo(x[i - 1] + third, y[i - 1] + m[i - 1], x[i] - third, y[i] - m[i], x[i], y[i])
    return path


def _bar(p: QPainter, x: float, y: float, width: float, share: float, thick: float) -> None:
    """How far the song is."""
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 55))
    p.drawRoundedRect(QRectF(x, y, width, thick), thick / 2, thick / 2)
    p.setBrush(QColor(255, 255, 255, 240))
    p.drawRoundedRect(QRectF(x, y, max(thick, width * share), thick), thick / 2, thick / 2)


def _draw_cover(p: QPainter, cover: QImage, area: QRectF, radius: float) -> None:
    k = p.transform().m11()
    shape = QPainterPath()
    shape.addRoundedRect(area, radius, radius)
    p.save()
    p.setClipPath(shape)
    p.drawImage(area, resized(cover, round(area.width() * k), round(area.height() * k)))
    p.restore()
    p.setPen(QPen(QColor(255, 255, 255, 38), 2))                     # keeps a dark cover apart from the background
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(area.adjusted(1, 1, -1, -1), radius, radius)


def _draw_glow(p: QPainter, cover: QImage, area: QRectF, strength: float) -> None:
    """The cover's own light around it; less from a bright one, which would drown what is drawn on it."""
    strength *= 1 - 0.65 * (brightness(cover) / 255) ** 2
    n, pad = 64, 22
    a = np.zeros((n + 2 * pad, n + 2 * pad, 4), np.float32)
    a[pad:-pad, pad:-pad, :3] = _shrunk(cover, n)
    a[pad:-pad, pad:-pad, 3] = 255
    a = np.clip(_blurred(a, 6.5) * strength, 0, 255).astype(np.uint8)
    dx, dy = area.width() * pad / n, area.height() * pad / n
    p.drawImage(area.adjusted(-dx, -dy, dx, dy), _image(a))


# -------------------------------------------------------------------------------------------- looks
@dataclass
class Words:
    title: str
    artist: str
    album: str
    timed: bool                             # the position in the song is known


class Look:
    """One song's picture. ``draw_still`` is drawn once, ``draw_live`` every time."""

    BRIGHTNESS = 0.6

    def __init__(self, cover: QImage, words: Words, width: int, height: int):
        self.cover, self.words = cover, words
        self.fluid = Fluid(cover, self.BRIGHTNESS)
        self.shade = self.shading(self.fluid.x, self.fluid.y / 0.5625).astype(np.float32)[..., None]
        self.accent = accent(cover)
        self.still = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        self.still.fill(Qt.GlobalColor.transparent)
        p = QPainter(self.still)
        p.setRenderHints(SMOOTH)
        p.scale(width / W, height / H)
        self.draw_still(p)
        p.end()

    def shading(self, x: np.ndarray, y: np.ndarray) -> np.ndarray:
        """How bright the background is at each place; x and y run from -1 to 1."""
        raise NotImplementedError

    def draw_still(self, p: QPainter) -> None:
        raise NotImplementedError

    def draw_live(self, p: QPainter, sound: Sound, t: float, at: float, length: float) -> None:
        raise NotImplementedError


class Flow(Look):
    """The cover glows into the background; fine lines swing with the music."""

    TOP, SIZE, WIDEST = 130, 620, 760
    LINES, POINTS = 9, 25

    def shading(self, x, y):
        return 1 - 0.62 * ((y + 1) / 2) ** 2

    def draw_still(self, p):
        cover, words = cropped(self.cover, 16 / 9), self.words
        scale = min(self.WIDEST / cover.width(), self.SIZE / cover.height())
        w, h = cover.width() * scale, cover.height() * scale
        area = QRectF(140, self.TOP + (self.SIZE - h) / 2, w, h)
        _draw_glow(p, cover, area.translated(0, 22), 0.75)
        _draw_cover(p, cover, area, 36)
        self.left = area.right() + 100
        self.room = W - 140 - self.left
        y = 570 if words.timed else 640                             # from the bottom up
        for text, px, weight, alpha, step in ((words.album, 36, Normal, 150, 60), (words.artist, 54, Medium, 215, 85)):
            if text:
                _write(p, self.left, y, _elided(text, _font(px, weight), self.room), px, weight, alpha)
                y -= step
        lines, px = fitted(words.title, ((124, 1), (104, 1), (92, 2), (76, 2)), self.room)
        for line in reversed(lines):
            _write(p, self.left, y, line, px, Bold, 255, tight=_latin(line))
            y -= px * 1.04

    def draw_live(self, p, sound, t, at, length):
        xs = np.linspace(-60, W + 60, self.POINTS)
        across = np.linspace(-1, 1, self.POINTS)
        high = np.convolve(np.pad(sound.heights, 3, mode="edge"), np.full(7, 1 / 7), "valid")
        swing = np.interp(np.abs(across), np.linspace(0, 1, BANDS), high) * np.cos(across * math.pi / 2) ** 0.7
        p.setBrush(Qt.BrushStyle.NoBrush)
        middle = self.LINES // 2
        for j in range(self.LINES):
            u = (j - middle) / middle
            ys = (930 + u * (8 + 125 * swing) * np.cos(xs / 260 + t * 1.5 + j * 0.17)
                  + 22 * np.sin(xs / 420 - t * 0.8 + j * 0.1))
            p.setPen(QPen(_blend(self.accent, 0.35 + 0.65 * abs(u), 215 * (1 - 0.75 * abs(u))), 3.2 if u == 0 else 2.4))
            p.drawPath(_curve(xs, ys))
        if length:
            _bar(p, self.left, 668, self.room, at / length, 10)
            _write(p, self.left, 724, clock(at), 28, Medium, 185, digits=True)
            _write(p, self.left + self.room, 724, "-" + clock(length - at), 28, Medium, 185, "right", digits=True)


class Poster(Look):
    """The cover fills one side of the TV and melts into the background, beside a very large title."""

    BRIGHTNESS = 0.46
    LEFT, ROOM = 120, 880
    BARS = 44

    def shading(self, x, y):
        return 0.65 + 0.175 * (x + 1)

    def draw_still(self, p):
        k = p.transform().m11()
        cover = cropped(self.cover, 1.2)
        h = round(H * k)
        w = round(h * cover.width() / cover.height())
        art = _pixels(resized(cover, w, h)).astype(np.float32)
        x = np.clip(np.linspace(0, 1, art.shape[1], dtype=np.float32) / 0.62, 0, 1)[None, :]
        y = np.clip((np.linspace(0, 1, art.shape[0], dtype=np.float32) - 0.62) / 0.38, 0, 1)[:, None]
        art[..., 3] = 255
        art[..., :3] *= min(1.0, COVER_GLARE / max(1.0, brightness(cover)))
        art *= (x * x * (3 - 2 * x) * (1 - 0.55 * y ** 1.5))[..., None]
        p.save()
        p.resetTransform()
        p.drawImage(p.device().width() - art.shape[1], 0, _image(art.astype(np.uint8)))
        p.restore()
        foot = QLinearGradient(0, H - 420, 0, H)
        foot.setColorAt(0, QColor(0, 0, 0, 0))
        foot.setColorAt(1, QColor(0, 0, 0, 150))
        p.fillRect(QRectF(0, H - 420, W, 420), foot)

        words, y = self.words, 886 if self.words.timed else 940     # from the bottom up
        if words.artist or words.album:
            first, second = (words.artist, words.album) if words.artist else (words.album, "")
            font = _font(52, Medium)
            first = _elided(first, font, self.ROOM)
            _write(p, self.LEFT, y, first, 52, Medium, 225)
            x = self.LEFT + _width(first, font) + 28
            if second and second != words.title and self.LEFT + self.ROOM - x > 160:
                _write(p, x, y, _elided(second, _font(52, Normal), self.LEFT + self.ROOM - x), 52, Normal, 135)
            y -= 86
        lines, px = fitted(words.title, ((176, 2), (148, 2), (120, 3), (96, 3)), self.ROOM)
        for line in reversed(lines):
            _write(p, self.LEFT - px * 0.03, y, line, px, Bold, 255, tight=_latin(line))
            y -= px * (0.91 if _latin(words.title) else 1.2)
        self.floor = y + px * 0.1 - 40                              # the bars stand above the title

    def draw_live(self, p, sound, t, at, length):
        p.setPen(Qt.PenStyle.NoPen)
        heights = np.interp(np.linspace(0, BANDS - 1, self.BARS), np.arange(BANDS), sound.heights).tolist()
        for i, high in enumerate(heights):
            tall = max(7.0, 170 * high)
            p.setBrush(_blend(self.accent, 0.45 + 0.55 * high, 235))
            p.drawRoundedRect(QRectF(self.LEFT + i * 15.5, self.floor - tall, 7, tall), 3.5, 3.5)
        if length:
            _bar(p, self.LEFT, 970, W - 2 * self.LEFT, at / length, 8)
            _write(p, self.LEFT, 1018, clock(at), 26, Medium, 190, digits=True)
            _write(p, W - self.LEFT, 1018, clock(length), 26, Medium, 190, "right", digits=True)


class Pulse(Look):
    """A round cover in the middle, with the sound radiating from it and the position as a ring."""

    BRIGHTNESS = 0.5
    CENTER, RADIUS = QPointF(W / 2, 415), 235
    RAYS = 120

    def shading(self, x, y):
        return np.clip(1.15 - 0.6 * np.hypot(x, y * 0.5625 + 0.12), 0.25, 1.0)     # over 1 would undo Fluid's limit

    def _circle(self, radius: float) -> QRectF:
        return QRectF(self.CENTER.x() - radius, self.CENTER.y() - radius, 2 * radius, 2 * radius)

    def draw_still(self, p):
        cover, words = cropped(self.cover, 1.0), self.words
        _draw_glow(p, cover, self._circle(self.RADIUS * 1.2), 0.95)
        _draw_cover(p, cover, self._circle(self.RADIUS), self.RADIUS)
        lines, px = fitted(words.title, ((108, 1), (88, 1), (72, 1)), W - 320)
        _write(p, W / 2, 905, lines[0], px, Bold, 255, "center", tight=_latin(lines[0]))
        both = [t for t in (words.artist, words.album if words.album != words.title else "") if t]
        under = "\u200e" + "  ·  ".join(f"\u2068{t}\u2069" for t in both)      # artist first, also in Arabic
        _write(p, W / 2, 978, _elided(under, _font(42, Medium), W - 320), 42, Medium, 190, "center")

    def draw_live(self, p, sound, t, at, length):
        heights = sound.heights.tolist()
        cx, cy, start = self.CENTER.x(), self.CENTER.y(), self.RADIUS + 34
        for i in range(self.RAYS):                                  # low notes at the top, the same on both sides
            u = i / self.RAYS
            high = heights[int((1 - abs(2 * u - 1)) * (BANDS - 1))]
            pen = QPen(_blend(self.accent, 0.4 + 0.6 * high, 150 + 105 * high), 6.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            c, s = math.cos(2 * math.pi * u - math.pi / 2), math.sin(2 * math.pi * u - math.pi / 2)
            end = start + 6 + 95 * high
            p.drawLine(QPointF(cx + start * c, cy + start * s), QPointF(cx + end * c, cy + end * s))
        if length:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 45), 7))
            ring = self._circle(self.RADIUS + 15)
            p.drawEllipse(ring)
            pen = QPen(QColor(255, 255, 255, 245), 7)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawArc(ring, 90 * 16, round(-360 * 16 * at / length))


LOOKS: dict[str, type[Look]] = {"poster": Poster, "flow": Flow, "pulse": Pulse}


def softened(cover: QImage) -> QImage:
    """Blurred, but still the same picture."""
    small = np.full((40, 40, 4), 255, np.uint8)
    small[..., :3] = np.clip(_blurred(_shrunk(cover, 40), 1.1), 0, 255)
    return _image(small, QImage.Format.Format_RGB32).scaled(cover.size(), Qt.AspectRatioMode.IgnoreAspectRatio,
                                                           Qt.TransformationMode.SmoothTransformation)


def compose(song: Song | None, style: str, width: int, height: int, soft: bool = False) -> Look:
    """``soft``: with a blurred cover."""
    cover = (read_image(song.cover) if song else None) or app_cover()
    cover = softened(cover) if soft else cover
    words = (Words(song.title, song.artist, song.album, bool(song.length)) if song
             else Words("Sound from this PC", APP_NAME, "", False))
    return LOOKS.get(style, Poster)(cover, words, width, height)


# --------------------------------------------------------------------------------------- the picture
@dataclass
class Shown:
    """A picture on its way in, shown, or on its way out."""

    look: Look
    song: Song | None
    seconds: float = FADE        # that it takes to appear
    same: bool = False           # only the cover differs from the one before


class Making(threading.Thread):
    """Draws the still parts of the next pictures, so that the one shown goes on moving meanwhile."""

    def __init__(self, wanted: tuple, song: Song | None, style: str, width: int, height: int, sharper: bool):
        super().__init__(name="now-playing-picture", daemon=True)
        self.wanted, self.pictures, self.error = wanted, [], None
        self._song, self._sharper, self._how = song, sharper, (style, width, height)

    def run(self) -> None:
        try:
            made = []
            if self._sharper:                    # first blur the small cover, then clear up into the sharp one
                made.append(Shown(compose(self._song, *self._how, soft=True), self._song, SOFTEN, same=True))
            made.append(Shown(compose(self._song, *self._how), self._song, CLEAR_UP if self._sharper else FADE,
                              same=self._sharper))
            self.pictures = made
        except Exception as e:
            self.error = e


class NowPlayingCard:
    """What the engine shows on the TV when the screen isn't shared. ``hear`` is called by the audio thread,
    ``style`` is set by the window, and the rest is for the video thread."""

    def __init__(self, style: str = "poster", watcher: MediaWatcher | None = None):
        self.style = style                      # poster | flow | pulse
        self.watcher = watcher or MediaWatcher()
        self.sound = Sound()
        self.hear = self.sound.hear
        self._size = (0, 0)
        self._wanted: tuple | None = None       # what the last picture asked for was made from
        self._song_wanted: Song | None = None
        self._making: Making | None = None
        self._shown: Shown | None = None
        self._next: list[Shown] = []            # the first of them is appearing
        self._changed_at = 0.0                  # since then
        self._canvas = np.zeros((1, 1, 4), np.uint8)
        self._flow = 40.0                       # the background's own clock
        self._speed = 1.0
        self._drawn_at: float | None = None
        self.moving = True                      # False: the last picture has nothing in it that moves

    def prepare(self) -> None:
        """A cast with this picture is about to start."""
        self.watcher.prepare()

    def start(self) -> None:
        self.watcher.start()
        self._shown = None

    def stop(self) -> None:
        self.watcher.stop()

    def _song(self, now: float) -> Song | None:
        song = self.watcher.song
        if song is not None and not song.playing and min(now - song.anchor, self.sound.hearing(now)) > OTHER_SOUND:
            return None                         # the player is paused, and something else can be heard
        return song

    def _follow(self, song: Song | None, width: int, height: int, now: float) -> None:
        """See to it that the picture of this song appears."""
        wanted = (song.look if song else None, self.style)
        if self._shown is None or self._size != (width, height):         # the first one: at once
            self._shown = Shown(compose(song, self.style, width, height), song)
            self._wanted, self._size, self._next, self._making = wanted, (width, height), [], None
            self._canvas = np.empty((height, width, 4), np.uint8)
        elif self._making is not None and not self._making.is_alive():
            making, self._making = self._making, None
            if making.error is not None:
                raise making.error
            if making.wanted == wanted:
                if not self._next:
                    self._changed_at = now
                self._next = self._next[:1] + making.pictures
        if wanted != self._wanted and self._making is None:
            before = self._song_wanted
            sharper = (song is not None and before is not None and song.sharp and not before.sharp
                       and self._wanted[1] == self.style and song.name == before.name)
            self._making = Making(wanted, song, self.style, width, height, sharper)
            self._making.start()
            self._wanted = wanted
        self._song_wanted = song
        for shown in (self._shown, *self._next):
            if song is not None and shown.song is not None and song.name == shown.song.name:
                shown.song = song                                        # its position runs on

    def picture(self, width: int, height: int, now: float | None = None) -> np.ndarray:
        """The picture for this moment as (height, width, 4) BGRA pixels. They are overwritten by the next one."""
        now = time.perf_counter() if now is None else now
        self._follow(self._song(now), width, height, now)
        share = 1.0
        while self._next:
            share = min(1.0, max(0.0, (now - self._changed_at) / self._next[0].seconds))
            if share < 1:
                break
            self._changed_at += self._next[0].seconds
            self._shown = self._next.pop(0)
        share = share * share * (3 - 2 * share)
        dim = self._dimmed(now)
        self._advance(now, still=dim >= DIM)

        pictures = [(self._shown, 1.0)] if not self._next else [(self._shown, 1 - share), (self._next[0], share)]
        back = sum(shown.look.fluid.at(self._flow, self.sound.beat) * shown.look.shade * part for shown, part in pictures)
        image = QImage(self._canvas.data, width, height, width * 4, QImage.Format.Format_RGB32)      # draws into it
        p = QPainter(image)
        p.setRenderHints(SMOOTH)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        p.drawImage(image.rect(), _smoothed(back))
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        p.drawImage(0, 0, pictures[0][0].look.still if len(pictures) == 1 else
                    _between(pictures[0][0].look.still, pictures[1][0].look.still, share))
        if len(pictures) == 2 and pictures[1][0].same:
            pictures = [(pictures[1][0], 1.0)]                           # what moves is the same in both
        for shown, part in pictures:
            p.setOpacity(part)
            p.save()
            p.scale(width / W, height / H)
            length = shown.song.length if shown.song else 0.0
            shown.look.draw_live(p, self.sound, self._flow, shown.song.position_at(now) if length else 0.0, length)
            p.restore()
        p.setOpacity(1)
        if dim:
            p.fillRect(image.rect(), QColor(0, 0, 0, round(255 * dim)))
        p.end()
        self.moving = dim < DIM or bool(self._next) or self._making is not None
        return self._canvas

    def _advance(self, now: float, still: bool) -> None:
        """Move on in time: the sound's shapes, and the background, slower while nothing is heard."""
        dt = 0.0 if self._drawn_at is None else min(0.5, max(0.0, now - self._drawn_at))
        self._drawn_at = now
        self.sound.listen(now)
        speed = 0.0 if still else 1.0 if self.sound.hearing(now) else QUIET_SPEED
        self._speed += (speed - self._speed) * (1 - math.exp(-dt / 0.8)) if not still else -self._speed
        self._flow += dt * self._speed

    def _dimmed(self, now: float) -> float:
        since = self.sound.silent_since
        return 0.0 if since is None else DIM * min(1.0, max(0.0, (now - since - DIM_AFTER) / DIM_SECONDS))
