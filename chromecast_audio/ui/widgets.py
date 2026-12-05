"""Custom-painted, animated controls built on the design tokens in theme.py."""

from __future__ import annotations

import math

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QElapsedTimer,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from . import theme

W = QFont.Weight


def _mix(a: str, b: str, t: float) -> QColor:
    ca, cb = QColor(a), QColor(b)
    return QColor(
        round(ca.red() + (cb.red() - ca.red()) * t),
        round(ca.green() + (cb.green() - ca.green()) * t),
        round(ca.blue() + (cb.blue() - ca.blue()) * t),
    )


class ToggleSwitch(QAbstractButton):
    """On/off switch with an eased knob and track-colour transition."""

    def __init__(self, checked: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.setCheckable(True)
        super().setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._pos = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(180)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def sizeHint(self) -> QSize:
        return QSize(42, 24)

    def _animate(self, on: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def _get_knob(self) -> float:
        return self._pos

    def _set_knob(self, v: float) -> None:
        self._pos = v
        self.update()

    knob = Property(float, _get_knob, _set_knob)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, 41, 23)
        bg = _mix(theme.LINE_STRONG, theme.ACCENT, self._pos)
        if not self.isEnabled():
            bg.setAlpha(110)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(r, 12, 12)
        p.setBrush(QColor(theme.KNOB if self._pos < 0.5 else theme.ON_ACCENT if theme.MODE == "dark" else "#FFFFFF"))
        p.drawEllipse(QRectF(3 + self._pos * 18, 3, 18, 18))
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.ACCENT), 1.5))
            p.drawRoundedRect(r.adjusted(-0.25, -0.25, 0.25, 0.25), 12, 12)


class SegmentedControl(QWidget):
    """Single-choice selector whose highlight slides between segments."""

    changed = Signal(int)

    def __init__(self, labels: list[str], index: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self.labels = labels
        self.index = index
        self._x = float(index)                 # animated indicator position, in segments
        self._hover = -1
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(38)

    def sizeHint(self) -> QSize:
        return QSize(84 * len(self.labels), 38)

    def _on_anim(self, v) -> None:
        self._x = float(v)
        self.update()

    def _select(self, i: int, emit: bool = True) -> None:
        if not (0 <= i < len(self.labels)) or i == self.index:
            return
        self.index = i
        self._anim.stop()
        self._anim.setStartValue(self._x)
        self._anim.setEndValue(float(i))
        self._anim.start()
        if emit:
            self.changed.emit(i)

    def setIndex(self, i: int) -> None:  # noqa: N802
        self._select(i, emit=False)

    def _segment_at(self, x: float) -> int:
        return min(len(self.labels) - 1, max(0, int(x / (self.width() / len(self.labels)))))

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        self._hover = self._segment_at(e.position().x())
        self.update()

    def leaveEvent(self, _e) -> None:  # noqa: N802
        self._hover = -1
        self.update()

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
        outer = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setPen(QPen(QColor(theme.ACCENT if self.hasFocus() else theme.LINE), 1))
        p.setBrush(QColor(theme.RAISED))
        p.drawRoundedRect(outer, theme.RADIUS_M, theme.RADIUS_M)
        n = len(self.labels)
        w = (self.width() - 8) / n
        if 0 <= self._hover < n and self._hover != self.index and self.isEnabled():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.HOVER))
            p.drawRoundedRect(QRectF(4 + self._hover * w, 4, w, self.height() - 8), 7, 7)
        ind = QRectF(4 + self._x * w, 4, w, self.height() - 8)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.SURFACE if theme.MODE == "light" else theme.HOVER))
        if theme.MODE == "light":
            p.setPen(QPen(QColor(theme.LINE_STRONG), 1))
        p.drawRoundedRect(ind, 7, 7)
        p.setFont(theme.font(9.5, W.Medium))
        for i, label in enumerate(self.labels):
            seg = QRectF(4 + i * w, 4, w, self.height() - 8)
            active = i == self.index
            color = theme.TEXT if active else theme.TEXT_2
            p.setPen(QColor(color if self.isEnabled() else theme.TEXT_3))
            p.drawText(seg, Qt.AlignmentFlag.AlignCenter, label)


class StatusPill(QWidget):
    """Status chip; the dot breathes while live or connecting."""

    LABELS = {"idle": "Not casting", "starting": "Connecting", "casting": "Live", "error": "Problem"}

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.state = "idle"
        self._phase = 0.0
        self._clock = QElapsedTimer()
        self._clock.start()
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self.setFixedHeight(28)
        self.set_state("idle")

    def _colors(self) -> tuple[str, str]:
        return {
            "idle": (theme.TEXT_3, theme.RAISED),
            "starting": (theme.WARN, theme.WARN_SOFT),
            "casting": (theme.ACCENT, theme.ACCENT_SOFT),
            "error": (theme.ERROR, theme.ERROR_SOFT),
        }[self.state]

    def set_state(self, state: str) -> None:
        self.state = state if state in self.LABELS else "idle"
        label = self.LABELS[self.state]
        self.setFixedWidth(self.fontMetrics().horizontalAdvance(label) + 46)
        self.setAccessibleName(f"Status: {label}")
        if self.state in ("casting", "starting"):
            self._timer.start()
        else:
            self._timer.stop()
            self._phase = 0.0
        self.update()

    def _tick(self) -> None:
        self._phase = (self._clock.elapsed() % 1600) / 1600
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        fg, bg = self._colors()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setPen(QPen(QColor(theme.LINE), 1))
        p.setBrush(QColor(bg) if not bg.startswith("rgba") else _rgba(bg))
        p.drawRoundedRect(r, 14, 14)
        cx, cy = 18, self.height() / 2
        if self._timer.isActive():   # expanding halo
            t = self._phase
            halo = QColor(fg)
            halo.setAlphaF(0.45 * (1 - t))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            rad = 4 + 6 * t
            p.drawEllipse(QRectF(cx - rad, cy - rad, rad * 2, rad * 2))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(fg))
        p.drawEllipse(QRectF(cx - 4, cy - 4, 8, 8))
        p.setPen(QColor(fg if self.state != "idle" else theme.TEXT_2))
        p.setFont(theme.font(9, W.DemiBold))
        p.drawText(r.adjusted(30, 0, -10, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                   self.LABELS[self.state])


def _rgba(css: str) -> QColor:
    r, g, b, a = (float(x) for x in css[css.index("(") + 1:css.index(")")].split(","))
    c = QColor(int(r), int(g), int(b))
    c.setAlphaF(a)
    return c


class LevelMeter(QWidget):
    """Output-level meter driven by the real audio being cast.

    ``source()`` returns recent RMS levels (linear 0..1, one per ~10 ms chunk).
    Each bar is the peak of a 40 ms window, oldest on the left, on a dB scale
    (-54 dBFS .. 0 dBFS), with fast attack and slow release like a hardware
    meter. With no signal the bars stay flat.
    """

    WINDOW = 4          # chunks per bar (4 x 10 ms)
    FLOOR_DB = -54.0

    def __init__(self, source=None, bars: int = 5, parent: QWidget | None = None):
        super().__init__(parent)
        self.source = source
        self.bars = bars
        self.active = False
        self._shown = [0.0] * bars
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self.setFixedSize(26, 18)
        self.setToolTip("Output level")

    def set_active(self, on: bool) -> None:
        self.active = on
        if on:
            self._timer.start()
        else:
            self._timer.stop()
            self._shown = [0.0] * self.bars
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
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        gap = 2.0
        bw = (self.width() - gap * (self.bars - 1)) / self.bars
        for i, level in enumerate(self._shown):
            lit = self.active and level > 0.02
            p.setBrush(QColor(theme.ACCENT if lit else theme.LINE_STRONG))
            h = max(3.0, self.height() * (0.16 + 0.84 * level if self.active else 0.16))
            p.drawRoundedRect(QRectF(i * (bw + gap), self.height() - h, bw, h), bw / 2, bw / 2)


class PrimaryButton(QAbstractButton):
    """Large call-to-action button with animated hover/press colour."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setText(text)
        self.variant = "primary"           # primary | stop
        self.icon_name = ""
        self._hover = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(140)
        self._anim.valueChanged.connect(self._on_hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(46)

    def sizeHint(self) -> QSize:
        return QSize(240, 46)

    def set_variant(self, variant: str, text: str, icon_name: str) -> None:
        self.variant, self.icon_name = variant, icon_name
        self.setText(text)
        self.setAccessibleName(text)
        self.update()

    def _on_hover(self, v) -> None:
        self._hover = float(v)
        self.update()

    def _fade(self, to: float) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._hover)
        self._anim.setEndValue(to)
        self._anim.start()

    def enterEvent(self, e) -> None:  # noqa: N802
        self._fade(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._fade(0.0)
        super().leaveEvent(e)

    def paintEvent(self, _e) -> None:  # noqa: N802
        import qtawesome as qta

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        enabled = self.isEnabled()
        if self.variant == "primary":
            base = _mix(theme.ACCENT, theme.ACCENT_HOVER, self._hover)
            if self.isDown():
                base = QColor(theme.ACCENT_PRESSED)
            fg = theme.ON_ACCENT
            if not enabled:
                base = QColor(theme.RAISED)
                fg = theme.TEXT_3
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(base)
        else:
            base = _mix(theme.RAISED, theme.HOVER, self._hover)
            fg = theme.TEXT
            p.setPen(QPen(QColor(theme.LINE_STRONG), 1))
            p.setBrush(base)
        p.drawRoundedRect(r, theme.RADIUS_M + 2, theme.RADIUS_M + 2)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.TEXT if self.variant == "primary" else theme.ACCENT), 1.5))
            p.drawRoundedRect(r.adjusted(2, 2, -2, -2), theme.RADIUS_M, theme.RADIUS_M)
        f = theme.font(10.5, W.DemiBold)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(self.text())
        icon_w = 18 if self.icon_name else 0
        x = (self.width() - tw - icon_w - (8 if icon_w else 0)) / 2
        if self.icon_name:
            qta.icon(self.icon_name, color=fg).paint(p, int(x), int((self.height() - 18) / 2), 18, 18)
            x += icon_w + 8
        p.setPen(QColor(fg))
        p.drawText(QRectF(x, 0, tw + 2, self.height()), Qt.AlignmentFlag.AlignVCenter, self.text())


def caption(text: str) -> QLabel:
    lbl = QLabel(text.upper())
    lbl.setProperty("role", "caption")
    return lbl


def divider() -> QFrame:
    f = QFrame()
    f.setObjectName("Divider")
    return f


def card() -> QFrame:
    f = QFrame()
    f.setObjectName("Card")
    return f


class SettingRow(QWidget):
    """Title (+ optional description) on the left, a control on the right."""

    def __init__(self, title: str, control: QWidget, description: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        text = QVBoxLayout()
        text.setSpacing(2)
        t = QLabel(title)
        t.setFont(theme.font(10, W.Medium))
        text.addWidget(t)
        if description:
            d = QLabel(description)
            d.setProperty("role", "muted")
            d.setWordWrap(True)
            text.addWidget(d)
        lay.addLayout(text, 1)
        lay.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        control.setAccessibleName(title)
