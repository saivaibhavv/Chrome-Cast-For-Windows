"""Custom-painted, animated controls built on the design tokens in theme.py.

The shapes and motion follow the Knowns UI kit components of the same name: Switch (the thumb
glides on a spring and stretches while pressed), SegmentedControl (a thumb that springs between
options), StatusDot (a ping), Button (chip variants, a thin top light, a 0.97 press) and Slider.
"""

from __future__ import annotations

import math

from PySide6.QtCore import (
    QElapsedTimer,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSlider,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from . import motion, theme
from .motion import MOTION, SPRING, Spring, SpringConfig

W = QFont.Weight

_PRESS = SpringConfig(700, 40)       # quick and settled: a press should feel immediate


def _mix(a: str | QColor, b: str | QColor, t: float) -> QColor:
    ca, cb = QColor(a), QColor(b)
    t = min(1.0, max(0.0, t))
    return QColor(
        round(ca.red() + (cb.red() - ca.red()) * t),
        round(ca.green() + (cb.green() - ca.green()) * t),
        round(ca.blue() + (cb.blue() - ca.blue()) * t),
    )


def _rgba(css: str) -> QColor:
    r, g, b, a = (float(x) for x in css[css.index("(") + 1:css.index(")")].split(","))
    c = QColor(int(r), int(g), int(b))
    c.setAlphaF(a)
    return c


def _alpha(color: str | QColor, a: float) -> QColor:
    c = QColor(color)
    c.setAlphaF(min(1.0, max(0.0, a)))
    return c


def _color(value: str) -> QColor:
    return _rgba(value) if value.startswith("rgba") else QColor(value)


_icons: dict[tuple, QPixmap] = {}


def icon_pixmap(name: str, color: str, size: int, dpr: float) -> QPixmap:
    """A Phosphor glyph as a crisp pixmap, cached (buttons repaint it every frame of an animation)."""
    key = (name, color, size, round(dpr, 2))
    pm = _icons.get(key)
    if pm is None:
        import qtawesome as qta

        px = round(size * dpr)
        pm = qta.icon(name, color=color).pixmap(px, px)
        pm.setDevicePixelRatio(dpr)
        _icons[key] = pm
    return pm


def _focus_ring(p: QPainter, rect: QRectF, radius: float) -> None:
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(theme.RING), 1.5))
    p.drawRoundedRect(rect, radius, radius)


# ------------------------------------------------------------------------------------------ switch
class ToggleSwitch(QAbstractButton):
    """On/off switch. The thumb glides on a spring and stretches toward its travel while pressed."""

    W, H, PAD = 34, 20, 2           # kit: h-5 w-8.5, p-0.5, 16 px thumb

    def __init__(self, checked: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._pos = Spring(1.0 if checked else 0.0, SPRING["glide"], self, lambda _v: self.update())
        self._press = Spring(0.0, _PRESS, self, lambda _v: self.update())
        self.setCheckable(True)
        self.toggled.connect(self._on_toggled)
        super().setChecked(checked)               # starts in place: nothing animates on first paint
        self._pos.set(1.0 if checked else 0.0, instant=True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def sizeHint(self) -> QSize:
        return QSize(self.W, self.H)

    def setChecked(self, checked: bool) -> None:  # noqa: N802 - the thumb follows even when signals are blocked
        super().setChecked(checked)
        self._pos.set(1.0 if self.isChecked() else 0.0)

    def _on_toggled(self, checked: bool) -> None:
        """A click, a key press or a program: whichever way it was toggled, the thumb glides to match."""
        self._pos.set(1.0 if checked else 0.0)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.isEnabled() and e.button() == Qt.MouseButton.LeftButton:
            self._press.set(1.0)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        self._press.set(0.0)
        super().mouseReleaseEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._press.set(0.0)
        super().leaveEvent(e)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Space and not e.isAutoRepeat():
            self._press.set(1.0)
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Space:
            self._press.set(0.0)
        super().keyReleaseEvent(e)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.5)
        w, h, pad = self.width(), self.height(), self.PAD
        r = QRectF(0, 0, w, h)
        pos = self._pos.value
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_mix(theme.SWITCH_OFF, theme.ACCENT, pos))          # track colour follows the thumb
        p.drawRoundedRect(r, h / 2, h / 2)

        d = h - 2 * pad                                               # thumb diameter
        travel = w - 2 * pad - d
        x = pad + pos * travel
        s = self._press.value
        tw, th = d * (1 + 0.15 * s), d * (1 - 0.06 * s)               # stretch while pressed
        left = x + d - tw if self.isChecked() else x                  # grow toward the direction of travel
        thumb = QRectF(left, (h - th) / 2, tw, th)
        p.setBrush(QColor(0, 0, 0, theme.SHADOW_ALPHA // 2))           # shadow-sm
        p.drawRoundedRect(thumb.translated(0, 0.8), th / 2, th / 2)
        on = _mix(theme.KNOB, theme.ON_ACCENT if theme.MODE == "dark" else theme.KNOB, pos)
        p.setBrush(on)
        p.drawRoundedRect(thumb, th / 2, th / 2)
        if self.hasFocus():
            _focus_ring(p, r.adjusted(0.75, 0.75, -0.75, -0.75), h / 2)


# --------------------------------------------------------------------------- segmented control
class SegmentedControl(QWidget):
    """Single-choice selector. The thumb springs between segments and can turn mid-flight."""

    changed = Signal(int)

    def __init__(self, labels: list[str], index: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self.labels = labels
        self.index = index
        self._thumb = Spring(float(index), SPRING["glide"], self, lambda _v: self.update())
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(32)                 # kit: p-0.5 around h-7 buttons

    @property
    def _x(self) -> float:                      # indicator position, in segments
        return self._thumb.value

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(theme.font_px(13, W.Medium))
        cell = max(fm.horizontalAdvance(t) for t in self.labels) + 24        # px-3 on every button
        return QSize(cell * len(self.labels) + 4, 32)

    def _select(self, i: int, emit: bool = True) -> None:
        if not (0 <= i < len(self.labels)) or i == self.index:
            return
        self.index = i
        self._thumb.set(float(i))
        if emit:
            self.changed.emit(i)

    def setIndex(self, i: int) -> None:  # noqa: N802
        self._select(i, emit=False)

    def _segment_at(self, x: float) -> int:
        return min(len(self.labels) - 1, max(0, int(x / (self.width() / len(self.labels)))))

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.isEnabled():
            self._select(self._segment_at(e.position().x()))

    def keyPressEvent(self, e) -> None:  # noqa: N802
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(e.key())
        if step and self.isEnabled():
            self._select(self.index + step)
        else:
            super().keyPressEvent(e)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(0, 0, self.width(), self.height())
        enabled = self.isEnabled()
        if not enabled:
            p.setOpacity(0.55)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.MUTED))
        p.drawRoundedRect(track, 10, 10)
        n, pad = len(self.labels), 2.0
        w = (self.width() - 2 * pad) / n
        thumb = QRectF(pad + self._thumb.value * w, pad, w, self.height() - 2 * pad)
        p.setBrush(QColor(0, 0, 0, 20 if theme.MODE == "light" else 70))    # 0 1px 3px black/.08
        p.drawRoundedRect(thumb.translated(0, 1), 8, 8)
        p.setBrush(_mix(theme.SURFACE, theme.TEXT, 0.12) if theme.MODE == "dark" else QColor(theme.SURFACE))
        p.setPen(QPen(QColor(theme.LINE), 1))
        p.drawRoundedRect(thumb.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        p.setFont(theme.font_px(13, W.Medium))
        for i, label in enumerate(self.labels):
            seg = QRectF(pad + i * w, pad, w, self.height() - 2 * pad)
            near = max(0.0, 1.0 - abs(self._thumb.value - i))          # the label under the thumb brightens
            p.setPen(_mix(theme.TEXT_2, theme.TEXT, near))
            p.drawText(seg, Qt.AlignmentFlag.AlignCenter, label)
        if self.hasFocus():
            _focus_ring(p, track.adjusted(0.75, 0.75, -0.75, -0.75), 10)


# ------------------------------------------------------------------------------------ status pill
class StatusPill(QWidget):
    """The kit's soft Badge with a dot. The dot pings while live or connecting, and the colours ease between states."""

    LABELS = {"idle": "Not casting", "starting": "Connecting", "casting": "Live", "error": "Problem"}

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.state = "idle"
        self._phase = 0.0
        self._clock = QElapsedTimer()
        self._clock.start()
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._from = self._to = self._colors()
        self._blend = 1.0
        self._level = 0.0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(MOTION["base"])
        self._fade.setEasingCurve(motion.ease_out())
        self._fade.valueChanged.connect(self._on_fade)
        self.setFixedHeight(22)                 # kit Badge md: h-5.5, px-2 pill, gap-1.5, 6 px dot, 11.5 px text
        self.set_state("idle")

    def _colors(self) -> tuple[QColor, QColor]:
        fg, bg = {                                      # Badge tones: dot colour, soft wash
            "idle": (theme.TEXT_3, theme.MUTED),
            "starting": (theme.INFO, theme.INFO_SOFT),
            "casting": (theme.OK, theme.OK_SOFT),
            "error": (theme.ERROR, theme.ERROR_SOFT),
        }[self.state]
        return QColor(fg), _color(bg)

    def retheme(self) -> None:
        self._from = self._to = self._colors()

    def _text_color(self) -> QColor:
        return QColor({"idle": theme.TEXT_2, "starting": theme.INFO_TEXT, "casting": theme.OK_TEXT,
                       "error": theme.ERROR_TEXT}[self.state])

    def _on_fade(self, v) -> None:
        self._blend = float(v)
        self.update()

    def set_state(self, state: str) -> None:
        previous = self.state
        self.state = state if state in self.LABELS else "idle"
        label = self.LABELS[self.state]
        self.setFixedWidth(QFontMetrics(theme.font_px(11.5, W.Medium)).horizontalAdvance(label) + 16 + 6 + 6 + 2)
        self.setAccessibleName(f"Status: {label}")
        if self.state != "casting":
            self._level = 0.0
        if self.state != previous:
            self._from = self._current()
            self._to = self._colors()
            self._fade.stop()
            self._fade.setStartValue(0.0)
            self._fade.setEndValue(1.0)
            if motion.reduced():
                self._blend = 1.0
            else:
                self._fade.start()
        if self.state in ("casting", "starting") and not motion.reduced():
            self._clock.restart()
            self._timer.start()
        else:
            self._timer.stop()
            self._phase = 1.0
        self.update()

    def _current(self) -> tuple[QColor, QColor]:
        t = self._blend
        (f0, b0), (f1, b1) = self._from, self._to
        lerp = motion.lerp
        return (QColor(round(lerp(f0.red(), f1.red(), t)), round(lerp(f0.green(), f1.green(), t)),
                       round(lerp(f0.blue(), f1.blue(), t))),
                QColor(round(lerp(b0.red(), b1.red(), t)), round(lerp(b0.green(), b1.green(), t)),
                       round(lerp(b0.blue(), b1.blue(), t)), round(lerp(b0.alpha(), b1.alpha(), t))))

    def set_level(self, level: float) -> None:
        """The live output level (0..1): the dot glows with the audio being cast."""
        if self.state == "casting" and abs(level - self._level) > 0.01:
            self._level = level
            self.update()

    def _tick(self) -> None:
        period = 1000 if self.state == "starting" else 1600
        self._phase = (self._clock.elapsed() % period) / period
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        fg, bg = self._current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setPen(Qt.PenStyle.NoPen)                    # the kit's soft Badge: a tone wash, no ring
        p.setBrush(bg)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        cx, cy = 11, self.height() / 2
        if self._timer.isActive():
            t = min(1.0, self._phase / 0.75)           # the kit's ping: grows to 2x and fades by 75 % of the cycle
            if self._phase < 0.75:
                halo = QColor(fg)
                halo.setAlphaF(0.6 * (1 - t))
                rad = 3 * (1 + t)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(halo)
                p.drawEllipse(QRectF(cx - rad, cy - rad, rad * 2, rad * 2))
        p.setPen(Qt.PenStyle.NoPen)
        if self.state == "casting" and self._level > 0.02:      # glows with the audio
            glow = QColor(fg)
            glow.setAlphaF(0.35 * self._level)
            rad = 3 + 4 * self._level
            p.setBrush(glow)
            p.drawEllipse(QRectF(cx - rad, cy - rad, rad * 2, rad * 2))
        p.setBrush(fg)
        p.drawEllipse(QRectF(cx - 3, cy - 3, 6, 6))
        p.setPen(self._text_color())
        p.setFont(theme.font_px(11.5, W.Medium))
        p.drawText(r.adjusted(20, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   self.LABELS[self.state])


# ----------------------------------------------------------------------------------- level meter
class LevelMeter(QWidget):
    """Output-level meter driven by the real audio being cast.

    ``source()`` returns recent RMS levels (linear 0..1, one per ~10 ms chunk).
    Each bar is the peak of a 40 ms window, oldest on the left, on a dB scale
    (-54 dBFS .. 0 dBFS), with fast attack and slow release like a hardware
    meter. With no signal the bars stay flat. Drawn like the kit's now-playing bars.
    """

    WINDOW = 4          # chunks per bar (4 x 10 ms)
    FLOOR_DB = -54.0
    level = Signal(float)           # the loudest bar, 0..1 (drives the glow on the status pill)

    def __init__(self, source=None, bars: int = 4, parent: QWidget | None = None):
        super().__init__(parent)
        self.source = source
        self.bars = bars
        self.active = False
        self._shown = [0.0] * bars
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self.setFixedSize(bars * 4 + (bars - 1) * 2, 16)         # kit Now Playing bars: 22 x 16, 4 px wide, 2 px gap
        self.setToolTip("Output level")

    def set_active(self, on: bool) -> None:
        self.active = on
        if on:
            self._timer.start()
        else:
            self._timer.stop()
            self._shown = [0.0] * self.bars
            self.level.emit(0.0)
        self.update()

    def _targets(self) -> list[float]:
        levels = list(self.source()) if self.source else []
        need = self.bars * self.WINDOW
        levels = ([0.0] * need + levels)[-need:]
        out = []
        for i in range(self.bars):
            peak = max(levels[i * self.WINDOW:(i + 1) * self.WINDOW])
            db = 20 * math.log10(peak) if peak > 1e-6 else self.FLOOR_DB
            out.append(min(1.0, max(0.0, (db - self.FLOOR_DB) / -self.FLOOR_DB)))
        return out

    def _tick(self) -> None:
        for i, t in enumerate(self._targets()):
            cur = self._shown[i]
            self._shown[i] = t if t > cur else cur * 0.82 + t * 0.18   # fast attack, slow release
        self.level.emit(max(self._shown))
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        gap = 2.0
        bw = (self.width() - gap * (self.bars - 1)) / self.bars
        for i, level in enumerate(self._shown):
            lit = self.active and level > 0.02
            p.setBrush(QColor(theme.ACCENT if lit else theme.TEXT_3))
            h = max(3.0, self.height() * (0.16 + 0.84 * level if self.active else 0.16))
            p.drawRoundedRect(QRectF(i * (bw + gap), self.height() - h, bw, h), 2, 2)


# ----------------------------------------------------------------------------------------- buttons
class _Chip(QAbstractButton):
    """The kit's Button: a chip that eases its colour on hover and shrinks to 0.97 while pressed.

    Variants: ``primary`` (the accent chip with a thin top light), ``secondary`` (card chip, hairline ring),
    ``destructive`` (soft red) and ``ghost``.
    """

    RADIUS = 10          # kit lg; ChipButton (sm) and IconButton (md) override it

    def __init__(self, variant: str = "primary", parent: QWidget | None = None):
        super().__init__(parent)
        self.variant = variant
        self._hover = 0.0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(MOTION["fast"])
        self._fade.setEasingCurve(motion.ease_out())
        self._fade.valueChanged.connect(self._on_hover)
        self._down = Spring(0.0, _PRESS, self, lambda _v: self.update())
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def _on_hover(self, v) -> None:
        self._hover = float(v)
        self.update()

    def _fade_to(self, to: float) -> None:
        self._fade.stop()
        self._fade.setStartValue(self._hover)
        self._fade.setEndValue(to)
        if motion.reduced():
            self._hover = to
            self.update()
        else:
            self._fade.start()

    def enterEvent(self, e) -> None:  # noqa: N802
        self._fade_to(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._fade_to(0.0)
        self._down.set(0.0)
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.isEnabled() and e.button() == Qt.MouseButton.LeftButton:
            self._down.set(1.0)
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        self._down.set(0.0)
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter) and not e.isAutoRepeat():
            self._down.set(1.0)
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e) -> None:  # noqa: N802
        self._down.set(0.0)
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.isEnabled():
            self.click()
        super().keyReleaseEvent(e)

    # -- painting
    def _foreground(self) -> QColor:
        if not self.isEnabled():
            return QColor(theme.TEXT if self.variant == "primary" else theme.TEXT_3)
        return {
            "primary": QColor(theme.ON_ACCENT),
            "secondary": QColor(theme.TEXT),
            "destructive": QColor(theme.ERROR_TEXT),
            "ghost": _mix(theme.TEXT_2, theme.TEXT, self._hover),
        }[self.variant]

    def _paint_chip(self, p: QPainter, body: QRectF) -> None:
        """The chip itself (shadow, fill, ring, top light) inside ``body``, painted like the kit's Button."""
        r, h, down = self.RADIUS, self._hover, self._down.value
        enabled = self.isEnabled()
        ring = body.adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen)
        if self.variant == "primary" and enabled:
            fill = _mix(_mix(theme.ACCENT, theme.ACCENT_HOVER, h), theme.ACCENT_PRESSED, down * 0.5)
            dark = theme.MODE == "dark"
            p.setBrush(QColor(0, 0, 0, 100 if dark else 36))          # 0 1px 2px
            p.drawRoundedRect(body.translated(0, 1), r, r)
            if not dark:
                p.setBrush(QColor(0, 0, 0, 30))                       # 0 2px 6px -2px
                p.drawRoundedRect(body.adjusted(1, 0, -1, 0).translated(0, 2.5), r, r)
            p.setBrush(fill)
            p.drawRoundedRect(body, r, r)
            top = QLinearGradient(body.topLeft(), body.bottomLeft())  # inset 0 1px 0 white/.6 (dark) or /.14 (light)
            top.setColorAt(0.0, QColor(255, 255, 255, 153 if dark else 36))
            top.setColorAt(0.25, QColor(255, 255, 255, 0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QBrush(top), 1))
            p.drawRoundedRect(ring, r - 0.5, r - 0.5)
        elif self.variant == "primary":                               # disabled: transparent, just a ring
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.LINE_STRONG), 1))
            p.drawRoundedRect(ring, r, r)
        elif self.variant == "destructive":
            red = QColor(theme.ERROR)
            p.setBrush(_alpha(red, 0.08 + 0.04 * h))
            p.setPen(QPen(_alpha(red, 0.16 + 0.04 * h), 1))
            p.drawRoundedRect(ring, r, r)
        elif self.variant == "secondary":
            p.setBrush(_mix(theme.SECONDARY, theme.SECONDARY_HOVER, max(h, down)))
            p.setPen(QPen(QColor(theme.LINE), 1))
            p.drawRoundedRect(ring, r, r)
            if theme.MODE == "light":                                 # shadow-xs
                p.setPen(Qt.PenStyle.NoPen)
        else:                                                         # ghost: muted wash on hover
            p.setBrush(_alpha(theme.MUTED, 0.7 * max(h, down)))
            p.drawRoundedRect(body, r, r)

    def _scaled(self, p: QPainter, body: QRectF) -> None:
        s = 1 - 0.03 * self._down.value                               # pressed: scale .97
        c = body.center()
        p.translate(c)
        p.scale(s, s)
        p.translate(-c)


class PrimaryButton(_Chip):
    """The call-to-action: the kit's Button at size lg (36 px, 10 px radius, 14 px label), or its destructive
    variant while casting."""

    HEIGHT = 36

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__("primary", parent)
        self.setText(text)
        self.icon_name = ""
        self.setFixedHeight(self.HEIGHT + 2)             # 2 px under the chip for its shadow

    def sizeHint(self) -> QSize:
        return QSize(220, self.HEIGHT + 2)

    def set_variant(self, variant: str, text: str, icon_name: str) -> None:
        self.variant = "destructive" if variant == "stop" else variant
        self.icon_name = icon_name
        self.setText(text)
        self.setAccessibleName(text)
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(0, 0, self.width(), self.HEIGHT)
        if not self.isEnabled():
            p.setOpacity(0.5)
        self._scaled(p, body)
        self._paint_chip(p, body)
        fg = self._foreground()
        if self.hasFocus():
            _focus_ring(p, body.adjusted(-0.5, -0.5, 0.5, 0.5), self.RADIUS)
        p.setFont(theme.font_px(14, W.Medium))
        tw = p.fontMetrics().horizontalAdvance(self.text())
        icon_w = 17 if self.icon_name else 0
        x = (self.width() - tw - icon_w - (8 if icon_w else 0)) / 2
        if self.icon_name:
            pm = icon_pixmap(self.icon_name, fg.name(), 17, self.devicePixelRatioF())
            p.drawPixmap(QPointF(x, (body.height() - 17) / 2), pm)
            x += icon_w + 8
        p.setPen(fg)
        p.drawText(QRectF(x, 0, tw + 2, body.height()), Qt.AlignmentFlag.AlignVCenter, self.text())


class ChipButton(_Chip):
    """A compact text chip (the kit's ``sm`` Button: h-7, 8 px radius, 12.5 px label): the action under an Alert."""

    def __init__(self, text: str, variant: str = "secondary", parent: QWidget | None = None):
        super().__init__(variant, parent)
        self.RADIUS = 8
        self.setFixedHeight(28)
        self.set_label(text)

    def set_label(self, text: str) -> None:
        self.setText(text)
        self.setFixedWidth(QFontMetrics(theme.font_px(12.5, W.Medium)).horizontalAdvance(text) + 24)    # px-3
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self.width(), 28)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(0, 0, self.width(), self.height())
        if not self.isEnabled():
            p.setOpacity(0.5)
        self._scaled(p, body)
        self._paint_chip(p, body)
        if self.hasFocus():
            _focus_ring(p, body.adjusted(-0.5, -0.5, 0.5, 0.5), self.RADIUS)
        p.setFont(theme.font_px(12.5, W.Medium))
        p.setPen(self._foreground())
        p.drawText(body, Qt.AlignmentFlag.AlignCenter, self.text())


class IconButton(_Chip):
    """The kit's icon Button at md (32 px square, 9 px radius, 16 px icon). ``spin()`` turns the icon once."""

    SIZE = 32
    RADIUS = 9

    def __init__(self, icon_name: str, parent: QWidget | None = None):
        super().__init__("secondary", parent)
        self.icon_name = icon_name
        self._angle = 0.0
        self._spin = QVariantAnimation(self)
        self._spin.setDuration(MOTION["travel"] + 120)
        self._spin.setEasingCurve(motion.ease_in_out())
        self._spin.setStartValue(0.0)
        self._spin.setEndValue(360.0)
        self._spin.valueChanged.connect(self._on_spin)
        self.setFixedSize(self.SIZE, self.SIZE)

    def sizeHint(self) -> QSize:
        return QSize(self.SIZE, self.SIZE)

    def _on_spin(self, v) -> None:
        self._angle = float(v)
        self.update()

    def spin(self) -> None:
        if motion.reduced():
            return
        self._spin.stop()
        self._spin.start()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(0, 0, self.width(), self.height())
        if not self.isEnabled():
            p.setOpacity(0.5)
        self._scaled(p, body)
        self._paint_chip(p, body)
        if self.hasFocus():
            _focus_ring(p, body.adjusted(-0.5, -0.5, 0.5, 0.5), self.RADIUS)
        color = theme.TEXT_3 if not self.isEnabled() else _mix(theme.TEXT_2, theme.TEXT, self._hover).name()
        pm = icon_pixmap(self.icon_name, color, 16, self.devicePixelRatioF())
        c = body.center()
        p.translate(c)
        p.rotate(self._angle)
        p.drawPixmap(QPointF(-8, -8), pm)


# ----------------------------------------------------------------------------------------- slider
class VolumeSlider(QSlider):
    """The kit's Slider: a slim track with an accent fill and a round thumb that grows under the pointer.

    Clicking the track jumps there. It keeps QSlider's API (value, range, valueChanged, enabled).
    """

    TRACK, THUMB, PAD = 6, 18, 9          # kit md: h-1.5 track, size-4.5 thumb, px-[9px], h-5

    def __init__(self, parent: QWidget | None = None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._scale = Spring(1.0, _PRESS, self, lambda _v: self.update())
        self._hover = False
        self._drag = False
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(20)

    def _value_at(self, x: float) -> int:
        span = max(1, self.width() - 2 * self.PAD)
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), round(x - self.PAD), span)

    def _refresh_grow(self) -> None:
        self._scale.set(0.9 if self._drag else 1.08 if self._hover else 1.0)    # held 0.9, hover at most 1.08

    def enterEvent(self, e) -> None:  # noqa: N802
        self._hover = True
        self._refresh_grow()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hover = False
        self._refresh_grow()
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.isEnabled() and e.button() == Qt.MouseButton.LeftButton:
            self._drag = True
            self.setSliderDown(True)
            self.setValue(self._value_at(e.position().x()))
            self._refresh_grow()
            self.setFocus(Qt.FocusReason.MouseFocusReason)

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        if self._drag:
            self.setValue(self._value_at(e.position().x()))

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if self._drag:
            self._drag = False
            self.setSliderDown(False)
            self._refresh_grow()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.isEnabled()
        span = max(1, self.width() - 2 * self.PAD)
        rng = max(1, self.maximum() - self.minimum())
        frac = (self.value() - self.minimum()) / rng
        cy = self.height() / 2
        track = QRectF(0, cy - self.TRACK / 2, self.width(), self.TRACK)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.TRACK))
        p.drawRoundedRect(track, self.TRACK / 2, self.TRACK / 2)
        x = self.PAD + frac * span
        if enabled and frac > 0:
            p.setBrush(QColor(theme.ACCENT))
            p.drawRoundedRect(QRectF(track.left(), track.top(), x - track.left(), track.height()),
                              self.TRACK / 2, self.TRACK / 2)
        d = self.THUMB * self._scale.value
        thumb = QRectF(x - d / 2, cy - d / 2, d, d)
        p.setBrush(QColor(0, 0, 0, 46))                              # 0 1px 3px black/.18
        p.drawEllipse(thumb.translated(0, 1))
        p.setBrush(QColor(theme.SURFACE))                             # bg-card thumb, ring foreground/18
        p.setPen(QPen(_mix(theme.SURFACE, theme.TEXT, 0.18), 1))
        p.drawEllipse(thumb.adjusted(0.5, 0.5, -0.5, -0.5))
        if self.hasFocus() and enabled:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.RING), 1.5))
            p.drawEllipse(thumb.adjusted(-2.5, -2.5, 2.5, 2.5))


# ------------------------------------------------------------------------------------------ combo
class Combo(QComboBox):
    """A drop-down whose list fades in. Opened with the pointer it also rises 4 px from the field; opened
    from the keyboard it only fades, so keyboard users are never slowed down (the kit's rule for menus)."""

    _via_pointer = False

    def mousePressEvent(self, e) -> None:  # noqa: N802
        self._via_pointer = True
        super().mousePressEvent(e)

    def keyPressEvent(self, e) -> None:  # noqa: N802
        self._via_pointer = False
        super().keyPressEvent(e)

    def showPopup(self) -> None:  # noqa: N802
        via_pointer, self._via_pointer = self._via_pointer, False
        super().showPopup()
        if motion.reduced():
            return
        try:
            win = self.view().window()
            end = win.pos()
            win.setWindowOpacity(0.0)
            fade = QPropertyAnimation(win, b"windowOpacity", win)
            fade.setDuration(MOTION["fast"])
            fade.setStartValue(0.0)
            fade.setEndValue(1.0)
            fade.setEasingCurve(motion.ease_out())
            fade.start()
            self._popup_anims = [fade]
            if via_pointer:
                rise = QPropertyAnimation(win, b"pos", win)
                rise.setDuration(MOTION["base"])
                rise.setStartValue(end + QPoint(0, 4))
                rise.setEndValue(end)
                rise.setEasingCurve(motion.ease_out())
                rise.start()
                self._popup_anims.append(rise)
        except RuntimeError:
            pass


# --------------------------------------------------------------------------------------- helpers
def caption(text: str) -> QLabel:
    """A card title (the kit's CardTitle)."""
    lbl = QLabel(text)
    lbl.setProperty("role", "title")
    return lbl


def divider() -> QFrame:
    f = QFrame()
    f.setObjectName("Divider")
    return f


def card() -> QFrame:
    f = QFrame()
    f.setObjectName("Card")
    return f


class IconTile(QWidget):
    """A rounded muted tile holding one icon: the kit's Empty / list-row mark."""

    def __init__(self, icon_name: str, size: int = 36, parent: QWidget | None = None):
        super().__init__(parent)
        self.icon_name = icon_name
        self.setFixedSize(size, size)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.MUTED))
        p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        pm = icon_pixmap(self.icon_name, theme.TEXT_2 if self.isEnabled() else theme.TEXT_3, 18, self.devicePixelRatioF())
        p.drawPixmap(QPointF((self.width() - 18) / 2, (self.height() - 18) / 2), pm)


class SettingRow(QWidget):
    """An icon tile, a title (+ optional description), and a control at the right."""

    def __init__(self, title: str, control: QWidget, description: str = "", icon: str = "",
                 parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        if icon:
            self.tile = IconTile(icon)
            lay.addWidget(self.tile, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(2)
        t = QLabel(title)
        t.setFont(theme.font_px(13.5, W.Medium))
        text.addWidget(t)
        if description:
            d = QLabel(description)
            d.setProperty("role", "muted")
            d.setWordWrap(True)
            text.addWidget(d)
            self.desc = d
        lay.addLayout(text, 1)
        lay.addSpacing(4)
        lay.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        control.setAccessibleName(title)
