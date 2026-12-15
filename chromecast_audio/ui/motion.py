"""Motion for the Qt UI, ported from the Knowns UI motion core (lib/knowns/motion-utils).

Durations and curves are the library's tokens. Qt stylesheets cannot animate, so the springs and
transitions live here and the painted widgets in widgets.py drive them.

* ``MOTION``  - the library's duration scale (ms): fast 120, base 180, slow 280, glide 410, pop 670.
* ``SPRING``  - ``glide`` (settles without overshoot) and ``pop`` (a little overshoot).
* ``Spring``  - a damped spring solved in closed form, so a slow frame lands exactly where two
  quick ones would. It can be retargeted mid-flight and keeps its speed.
* ``ease_out`` / ``ease_in_out`` - the library's cubic-bezier curves as ``QEasingCurve``.
* ``reveal``, ``fade_in`` and ``Collapse`` - cards that rise in, a changed line that fades in,
  and a section that folds open and shut.

Everything is instant when Windows has animation effects turned off (the reduced-motion setting).
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QElapsedTimer,
    QObject,
    QPointF,
    QPropertyAnimation,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

MOTION = {"fast": 120, "base": 180, "slow": 280, "travel": 420, "glide": 410, "pop": 670}


@dataclass(frozen=True)
class SpringConfig:
    stiffness: float
    damping: float
    mass: float = 1.0


SPRING = {
    "glide": SpringConfig(380, 34),
    "pop": SpringConfig(500, 18),
}

_reduced: bool | None = None


def reduced() -> bool:
    """True when the user has turned off animations (Windows: Settings > Accessibility > Visual effects)."""
    global _reduced
    if _reduced is None:
        if os.environ.get("CHROMECAST_AUDIO_REDUCED_MOTION"):
            _reduced = os.environ["CHROMECAST_AUDIO_REDUCED_MOTION"] == "1"
        else:
            try:
                import ctypes

                flag = ctypes.c_int(1)
                ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(flag), 0)  # SPI_GETCLIENTAREAANIMATION
                _reduced = bool(ok) and not flag.value
            except Exception:
                _reduced = False
    return _reduced


def _bezier(x1: float, y1: float, x2: float, y2: float) -> QEasingCurve:
    curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
    curve.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1, 1))
    return curve


def ease_out() -> QEasingCurve:
    """cubic-bezier(.22, 1, .36, 1): quick start, long soft landing. The default for state changes."""
    return _bezier(0.22, 1, 0.36, 1)


def ease_in_out() -> QEasingCurve:
    """cubic-bezier(.65, 0, .35, 1): for things that travel (a section opening)."""
    return _bezier(0.65, 0, 0.35, 1)


def step_spring(x: float, v: float, target: float, dt_ms: float, cfg: SpringConfig) -> tuple[float, float]:
    """Advance a damped spring by ``dt_ms`` exactly (closed form, so it never depends on the frame rate)."""
    t = max(0.0, dt_ms) / 1000.0
    if t == 0:
        return x, v
    w0 = math.sqrt(cfg.stiffness / cfg.mass)
    zeta = cfg.damping / (2 * math.sqrt(cfg.stiffness * cfg.mass))
    x0 = x - target
    if abs(zeta - 1) < 1e-6:                                   # critically damped
        e = math.exp(-w0 * t)
        b = v + w0 * x0
        return target + e * (x0 + b * t), e * (b - w0 * (x0 + b * t))
    if zeta < 1:                                               # underdamped: overshoots and rings out
        wd = w0 * math.sqrt(1 - zeta * zeta)
        a = zeta * w0
        e = math.exp(-a * t)
        c, s = math.cos(wd * t), math.sin(wd * t)
        b = (v + a * x0) / wd
        pos = e * (x0 * c + b * s)
        vel = e * (-a * (x0 * c + b * s) + (-x0 * wd * s + b * wd * c))
        return target + pos, vel
    root = math.sqrt(zeta * zeta - 1)                          # overdamped: creeps in
    r1, r2 = -w0 * (zeta - root), -w0 * (zeta + root)
    c2 = (v - r1 * x0) / (r2 - r1)
    c1 = x0 - c2
    e1, e2 = math.exp(r1 * t), math.exp(r2 * t)
    return target + c1 * e1 + c2 * e2, c1 * r1 * e1 + c2 * r2 * e2


class Spring(QObject):
    """A value that chases a target on a spring. ``changed(value)`` fires every frame it moves."""

    def __init__(self, value: float = 0.0, config: SpringConfig | None = None, parent: QObject | None = None,
                 on_change: Callable[[float], None] | None = None, rest: float = 0.002):
        super().__init__(parent)
        self.value = float(value)
        self.target = float(value)
        self.velocity = 0.0
        self.config = config or SPRING["glide"]
        self.rest = rest
        self._on_change = on_change
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(15)
        self._timer.timeout.connect(self._tick)

    @property
    def moving(self) -> bool:
        return self._timer.isActive()

    def set(self, target: float, instant: bool = False) -> None:
        """Aim at ``target``. A spring already in flight keeps its speed, so a new target turns it smoothly."""
        self.target = float(target)
        if instant or reduced():
            self._timer.stop()
            self.value, self.velocity = self.target, 0.0
            self._emit()
            return
        if not self._timer.isActive():
            self._clock.start()
            self._timer.start()

    def _tick(self) -> None:
        dt = min(64, self._clock.restart())               # a stalled frame must not fling the value
        self.value, self.velocity = step_spring(self.value, self.velocity, self.target, dt, self.config)
        if abs(self.value - self.target) < self.rest and abs(self.velocity) < self.rest * 20:
            self._timer.stop()
            self.value, self.velocity = self.target, 0.0
        self._emit()

    def _emit(self) -> None:
        if self._on_change:
            self._on_change(self.value)


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


# --------------------------------------------------------------------------------------- transitions
def fade_in(widget: QWidget, ms: int = MOTION["base"], delay: int = 0, start: float = 0.0) -> None:
    """Ease a widget up to full opacity (a status line that changed). ``start`` keeps the new text from being
    blank for a frame. The effect is dropped afterwards so text stays crisp."""
    if reduced() or not widget.isVisible():
        return
    old = getattr(widget, "_fade_anim", None)
    if old is not None:
        old.stop()
    effect = QGraphicsOpacityEffect(widget)
    effect.setOpacity(start)
    widget.setGraphicsEffect(effect)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(ms)
    anim.setStartValue(start)
    anim.setEndValue(1.0)
    anim.setEasingCurve(ease_out())
    widget._fade_anim = anim

    def done() -> None:
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)
        widget._fade_anim = None

    anim.finished.connect(done)
    if delay:
        QTimer.singleShot(delay, anim.start)
    else:
        anim.start()


def reveal(widgets: list[QWidget], stagger: int = 40, ms: int = MOTION["base"]) -> None:
    """Bring in what an action just revealed (a picker's tiles), in the order its cause reaches them.

    The kit's causal stagger: up to 55 ms a step, squeezed so the whole spread stays within 240 ms. Never used
    on first paint: the window opens ready, with nothing hidden waiting to fade in.
    """
    if reduced() or not widgets:
        return
    stagger = min(stagger, 55, 240 // max(1, len(widgets) - 1))      # the 240 ms cap wins over the step size
    for i, w in enumerate(widgets):
        effect = QGraphicsOpacityEffect(w)
        effect.setOpacity(0.0)
        w.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", w)
        anim.setDuration(ms)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(ease_out())

        def done(w=w, effect=effect) -> None:
            if w.graphicsEffect() is effect:
                w.setGraphicsEffect(None)

        anim.finished.connect(done)
        QTimer.singleShot(i * stagger, anim.start)
        w._reveal_anim = anim


class Collapse(QObject):
    """Folds a section open and shut by moving its height, so what is below it glides with it.

    Open travels on the glide spring (it can be turned around mid-flight, from wherever it is); shut is quick
    (120 ms, ease-out), since an exit never springs and runs shorter than the enter.
    """

    def __init__(self, widget: QWidget, parent: QObject | None = None):
        super().__init__(parent or widget)
        self.widget = widget
        self._opening = False
        self._spring = Spring(0.0, SPRING["glide"], self, self._on_height, rest=0.5)
        self._close = QVariantAnimation(self)
        self._close.setDuration(MOTION["fast"])
        self._close.setEasingCurve(ease_out())
        self._close.valueChanged.connect(lambda h: self._on_height(float(h)))
        self._close.finished.connect(self._closed)

    def _natural_height(self) -> int:
        w = self.widget
        lay = w.layout()
        if lay is not None and lay.hasHeightForWidth() and w.width() > 0:
            return lay.totalHeightForWidth(w.width())
        return w.sizeHint().height()

    def _on_height(self, h: float) -> None:
        self.widget.setMaximumHeight(max(0, int(h)))
        if self._opening and not self._spring.moving:
            self.widget.setMaximumHeight(16777215)      # settled: let it size itself again

    def set_open(self, open_: bool, animate: bool = True) -> None:
        w = self.widget
        self._spring._timer.stop()
        self._close.stop()
        self._opening = open_
        if not animate or reduced():
            w.setMaximumHeight(16777215)
            w.setVisible(open_)
            return
        start = float(w.height()) if w.isVisible() else 0.0
        if open_:
            w.setMaximumHeight(int(start))
            w.show()
            self._spring.value, self._spring.velocity = start, 0.0
            self._spring.set(float(self._natural_height()))
        else:
            self._close.setStartValue(start)
            self._close.setEndValue(0.0)
            self._close.start()

    def _closed(self) -> None:
        if not self._opening:
            self.widget.hide()
            self.widget.setMaximumHeight(16777215)

    @property
    def running(self) -> bool:
        return self._spring.moving or self._close.state() == QAbstractAnimation.State.Running
