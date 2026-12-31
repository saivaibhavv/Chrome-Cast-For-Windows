"""Live charts for the Insights row: a smooth scrolling area chart, bars, and the stat tile that holds one.

The charts are drawn the way the kit's chart blocks are: a soft curve under a gradient wash, a glowing dot on
the newest value, nothing but the data. New samples arrive once a second and the chart glides left between
them instead of jumping. Hovering reads a value off the curve. With reduced motion the chart only redraws
when a sample arrives.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from . import motion, theme
from .widgets import W, _alpha, _color, _mix

INTERVAL_MS = 1000


class Chart(QWidget):
    """A rolling series, newest on the right. ``kind`` is ``"area"`` (smooth curve over a gradient) or ``"bars"``."""

    hovered = Signal(object)                # the value under the pointer, or None when it leaves

    def __init__(self, kind: str = "area", points: int = 40, parent: QWidget | None = None):
        super().__init__(parent)
        self.kind = kind
        self.capacity = points
        self.values: list[float] = []
        self.color = QColor(theme.ACCENT)
        self._tinted = False                        # still the accent, which differs between themes
        self.fixed_max: float | None = None         # None: scale to the data (with headroom)
        self.floor = 0.0
        self.min_max = 1e-6                         # the scale never zooms in tighter than this
        self.formatter: Callable[[float], str] = lambda v: f"{v:.0f}"
        self._ymax = 1.0
        self._clock = QElapsedTimer()
        self._clock.start()
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self.update)
        self._hover: float | None = None            # x of the pointer
        self.setMouseTracking(True)
        self.setMinimumHeight(44)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    # -- data
    def set_color(self, color: QColor | str) -> None:
        self.color = QColor(color)
        self._tinted = True
        self.update()

    def retheme(self) -> None:
        if not self._tinted:
            self.color = QColor(theme.ACCENT)

    def clear(self) -> None:
        self.values.clear()
        self._ymax = 1.0
        self.update()

    def push(self, value: float) -> None:
        self.values.append(float(value))
        del self.values[:-self.capacity]
        self._clock.restart()
        if len(self.values) <= 2:                   # the first readings set the scale at once
            self._ymax = max(max(self.values) * 1.25, self.min_max)
        self.update()

    def showEvent(self, e) -> None:  # noqa: N802
        if not motion.reduced():
            self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(e)

    # -- geometry
    def _frac(self) -> float:
        return 0.0 if motion.reduced() else min(1.0, self._clock.elapsed() / INTERVAL_MS)

    def _scale(self) -> float:
        want = self.fixed_max if self.fixed_max is not None else max(max(self.values, default=0.0) * 1.25, self.min_max)
        self._ymax = want if self.fixed_max is not None or motion.reduced() else motion.lerp(self._ymax, want, 0.12)
        return max(self._ymax, 1e-6)

    def _points(self) -> list[QPointF]:
        w, h = self.width(), self.height()
        step = w / max(1, self.capacity - 1)
        n, frac = len(self.values), self._frac()
        top, bottom = 8.0, h - 5.0
        ymax = self._scale()
        pts = []
        for k, v in enumerate(self.values):
            x = w - (n - 1 - k + frac) * step
            t = min(1.0, max(0.0, (v - self.floor) / (ymax - self.floor)))
            pts.append(QPointF(x, bottom - t * (bottom - top)))
        return pts

    @staticmethod
    def _smooth(pts: list[QPointF]) -> QPainterPath:
        """A Catmull-Rom spline through the points, as cubic Béziers (it never overshoots the data's range much)."""
        path = QPainterPath(pts[0])
        for i in range(len(pts) - 1):
            p0, p1, p2 = pts[max(0, i - 1)], pts[i], pts[i + 1]
            p3 = pts[min(len(pts) - 1, i + 2)]
            c1 = QPointF(p1.x() + (p2.x() - p0.x()) / 6, p1.y() + (p2.y() - p0.y()) / 6)
            c2 = QPointF(p2.x() - (p3.x() - p1.x()) / 6, p2.y() - (p3.y() - p1.y()) / 6)
            path.cubicTo(c1, c2, p2)
        return path

    # -- hover
    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        self._hover = e.position().x()
        i = self._nearest()
        self.hovered.emit(self.values[i] if i is not None else None)
        self.update()

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hover = None
        self.hovered.emit(None)
        self.update()
        super().leaveEvent(e)

    def _nearest(self) -> int | None:
        if self._hover is None or not self.values:
            return None
        pts = self._points()
        return min(range(len(pts)), key=lambda i: abs(pts[i].x() - self._hover))

    # -- painting
    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        # two hairlines to read the scale against
        p.setPen(QPen(_alpha(theme.LINE, 0.9), 1, Qt.PenStyle.DotLine))
        for gy in (h * 0.3, h * 0.7):
            p.drawLine(QPointF(0, gy), QPointF(w, gy))
        if len(self.values) < 2:
            p.setPen(QPen(_alpha(theme.TEXT_3, 0.5), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(0, h - 6), QPointF(w, h - 6))
            return
        pts = self._points()
        hot = self._nearest()
        if self.kind == "bars":
            self._paint_bars(p, pts, hot)
        else:
            self._paint_area(p, pts, hot)
        if hot is not None:
            self._paint_hover(p, pts[hot], self.values[hot])

    def _paint_area(self, p: QPainter, pts: list[QPointF], hot: int | None) -> None:
        w, h = self.width(), self.height()
        line = self._smooth(pts)
        end = pts[-1]
        run = QPainterPath(line)
        run.lineTo(QPointF(w, end.y()))                 # the newest value holds to the edge until the next arrives
        fill = QPainterPath(run)
        fill.lineTo(QPointF(w, h))
        fill.lineTo(QPointF(pts[0].x(), h))
        fill.closeSubpath()
        g = QLinearGradient(0, 0, 0, h)
        g.setColorAt(0.0, _alpha(self.color, 0.32 if theme.MODE == "dark" else 0.26))
        g.setColorAt(1.0, _alpha(self.color, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        p.drawPath(fill)
        # the line fades in from the left edge
        fade = QLinearGradient(0, 0, w, 0)
        fade.setColorAt(0.0, _alpha(self.color, 0.15))
        fade.setColorAt(0.35, self.color)
        fade.setColorAt(1.0, self.color)
        pen = QPen(fade, 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawPath(run)
        if hot is None:                                  # a glowing dot on the newest value
            tip = QPointF(w - 3.5, end.y())
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_alpha(self.color, 0.22))
            p.drawEllipse(tip, 7, 7)
            p.setBrush(self.color)
            p.drawEllipse(tip, 3.2, 3.2)
            p.setBrush(QColor(theme.SURFACE))
            p.drawEllipse(tip, 1.3, 1.3)

    def _paint_bars(self, p: QPainter, pts: list[QPointF], hot: int | None) -> None:
        h = self.height()
        step = self.width() / max(1, self.capacity - 1)
        bw = max(2.0, step * 0.55)
        p.setPen(Qt.PenStyle.NoPen)
        for i, pt in enumerate(pts):
            top = min(pt.y(), h - 5.0 - 3.0)             # even a zero reading leaves a small stub
            c = self.color if self.values[i] > self.floor else _alpha(theme.TEXT_3, 0.35)
            if hot is not None and i != hot:
                c = _alpha(c, 0.45)
            p.setBrush(c)
            p.drawRoundedRect(QRectF(pt.x() - bw / 2, top, bw, h - 5.0 - top), bw / 2, bw / 2)

    def _paint_hover(self, p: QPainter, pt: QPointF, value: float) -> None:
        w, h = self.width(), self.height()
        p.setPen(QPen(_alpha(theme.TEXT_2, 0.5), 1))
        p.drawLine(QPointF(pt.x(), 0), QPointF(pt.x(), h))
        if self.kind == "area":
            p.setPen(QPen(QColor(theme.SURFACE), 2))
            p.setBrush(self.color)
            p.drawEllipse(pt, 4, 4)
        text = self.formatter(value)
        p.setFont(theme.font_px(11.5, W.Medium))
        tw = QFontMetrics(p.font()).horizontalAdvance(text) + 14
        bx = min(max(2.0, pt.x() - tw / 2), w - tw - 2)
        bubble = QRectF(bx, 1, tw, 20)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.TEXT))                    # the kit's value bubble: foreground on background
        p.drawRoundedRect(bubble, 7, 7)
        p.setPen(QColor(theme.BG))
        p.drawText(bubble, Qt.AlignmentFlag.AlignCenter, text)


class StatTile(QFrame):
    """A label, one big live number with a tone badge, and a chart under them. Hovering the chart shows the
    number at that moment instead."""

    TONES = {"ok": ("OK_SOFT", "OK_TEXT"), "warn": ("WARN_SOFT", "WARN_TEXT"),
             "bad": ("ERROR_SOFT", "ERROR_TEXT"), "info": ("INFO_SOFT", "INFO_TEXT"), "idle": ("MUTED", "TEXT_2")}

    def __init__(self, label: str, kind: str = "area", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Tile")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 10)
        lay.setSpacing(2)
        head = QHBoxLayout()
        head.setSpacing(6)
        self.label = QLabel(label)
        self.label.setProperty("role", "muted")
        head.addWidget(self.label)
        head.addStretch(1)
        self.badge = QLabel()
        self.badge.hide()
        head.addWidget(self.badge)
        lay.addLayout(head)
        self.value = QLabel("—")
        self.value.setFont(theme.tabular_font(10))             # tabular figures; the size comes from the "stat" role
        self.value.setProperty("role", "stat")
        lay.addWidget(self.value)
        self.chart = Chart(kind)
        self.chart.hovered.connect(self._on_hover)
        lay.addSpacing(4)
        lay.addWidget(self.chart, 1)
        self._live = "—"
        self._tone = "idle"
        self.setMinimumHeight(132)

    def set_color(self, color: QColor | str) -> None:
        self.chart.set_color(color)

    def set_value(self, text: str) -> None:
        self._live = text
        if self.chart._hover is None:
            self.value.setText(text)

    def set_badge(self, text: str, tone: str = "idle") -> None:
        self._tone = tone
        self.badge.setVisible(bool(text))
        self.badge.setText(text)
        self.retheme()

    def retheme(self) -> None:
        bg, fg = self.TONES[self._tone]
        self.badge.setStyleSheet(
            f"QLabel {{ background: {_css(_color(getattr(theme, bg)))}; color: {getattr(theme, fg)}; "
            f"border-radius: 9px; padding: 1px 8px; font-size: 11px; font-weight: 500; }}")

    def _on_hover(self, v) -> None:
        self.value.setText(self._live if v is None else self.chart.formatter(v))

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        p.setBrush(_mix(theme.SURFACE, theme.MUTED, 0.35))
        p.setPen(QPen(QColor(theme.LINE), 1))
        p.drawRoundedRect(r, 14, 14)
        super().paintEvent(e)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(150, 140)


def _css(c: QColor) -> str:
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {c.alphaF():.3f})"


class Insights(QWidget):
    """Three live tiles while casting: how fast the speaker answers, how loud the audio is, and how steady the link is."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.latency = StatTile("Latency")
        self.latency.chart.formatter = lambda v: f"{v:.0f} ms"
        self.latency.chart.min_max = 80.0
        self.latency.set_color(theme.INFO)
        self.level = StatTile("Level")
        self.level.chart.fixed_max = 1.0
        self.level.chart.formatter = lambda v: f"{_db(v):.0f} dB"
        self.stability = StatTile("Stability", kind="bars")
        self.stability.chart.fixed_max = 4.0
        self.stability.chart.formatter = lambda v: f"{v:.0f} resent"
        self.stability.set_color(theme.OK)
        for t in (self.latency, self.level, self.stability):
            lay.addWidget(t, 1)
        self._recent: list[float] = []

    def clear(self) -> None:
        for t in (self.latency, self.level, self.stability):
            t.chart.clear()
        self._recent.clear()
        self.latency.set_value("—")
        self.level.set_value("—")
        self.stability.set_value("—")
        for t in (self.latency, self.level, self.stability):
            t.set_badge("")

    def tint(self, color: QColor | str) -> None:
        self.level.set_color(color)

    def feed(self, rtt_ms: float | None, level: float, lost: float) -> None:
        """One second of readings: the speaker's round trip, the loudest level, and packets resent or dropped."""
        if rtt_ms is not None:
            self.latency.chart.push(rtt_ms)
            self.latency.set_value(f"{rtt_ms:.0f} ms")
            tone = "ok" if rtt_ms < 60 else "warn" if rtt_ms < 150 else "bad"
            self.latency.set_badge({"ok": "Good", "warn": "Fair", "bad": "Slow"}[tone], tone)
        self.level.chart.push(level)
        self.level.set_value(f"{_db(level):.0f} dB" if level > 0.01 else "Silent")
        self.stability.chart.push(lost)
        self._recent = (self._recent + [lost])[-10:]
        bad = sum(self._recent)
        self.stability.set_value("Steady" if bad == 0 else "Recovering")
        self.stability.set_badge("" if bad == 0 else f"{bad:.0f} resent", "warn")


def _db(level: float) -> float:
    return -54.0 + 54.0 * min(1.0, max(0.0, level))


def unit_level(peak: float) -> float:
    """A linear level (0..1) on the meter's dB scale, -54 dBFS .. 0 dBFS, as 0..1."""
    import math

    db = 20 * math.log10(peak) if peak > 1e-6 else -54.0
    return min(1.0, max(0.0, (db + 54.0) / 54.0))
