"""Selection controls for the settings, used where a drop-down would feel like a form.

* ``StepSlider``   - a slider with stops: drag or click, the thumb springs to the nearest stop and its name and
                     value show above the track (the kit's Slider with a value bubble).
* ``ChoiceCards``  - a row of cards with an icon or picture, a name and a line of help; the selection ring glides
                     from card to card on the glide spring (the kit's Segmented thumb, as a card).
* ``ChipGroup``    - pill chips that wrap, the chosen one filled (the kit's chip Buttons as a radio group), with
                     the chosen option's help line under them.

All three are a drop-in for the ``QComboBox`` they replace: ``addItem``, ``clear``, ``count``, ``currentIndex``,
``setCurrentIndex``, ``currentText`` and ``currentIndexChanged``; and ``index``/``changed``/``_select`` as the
SegmentedControl has them.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import motion, theme
from .motion import MOTION, SPRING, Spring
from .widgets import _PRESS, W, _alpha, _focus_ring, _mix, icon_pixmap

Picture = Callable[[QPainter, QRectF, QColor], None]


class Chooser(QWidget):
    """What the three controls share: a list of (title, help, picture) items and one chosen index."""

    currentIndexChanged = Signal(int)
    changed = Signal(int)                       # only when the user changes it (like SegmentedControl.changed)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.items: list[tuple[str, str, str | Picture]] = []
        self._index = 0
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    # -- QComboBox-style API
    def addItem(self, title: str, sub: str = "", picture: str | Picture = "") -> None:  # noqa: N802
        self.items.append((title, sub, picture))
        self._items_changed()

    def clear(self) -> None:
        self.items.clear()
        self._index = 0
        self._items_changed()

    def count(self) -> int:
        return len(self.items)

    def currentIndex(self) -> int:  # noqa: N802
        return self._index

    @property
    def index(self) -> int:
        return self._index

    def currentText(self) -> str:  # noqa: N802
        return self.items[self._index][0] if self.items else ""

    def setCurrentIndex(self, i: int) -> None:  # noqa: N802
        self._select(i, emit=False)

    def setIndex(self, i: int) -> None:  # noqa: N802
        self._select(i, emit=False)

    def _select(self, i: int, emit: bool = True) -> None:
        if not (0 <= i < len(self.items)) or i == self._index:
            return
        self._index = i
        self._selected(i)
        self.currentIndexChanged.emit(i)
        if emit:
            self.changed.emit(i)

    # -- hooks
    def _items_changed(self) -> None:
        self.updateGeometry()
        self.update()

    def _selected(self, i: int) -> None:
        self.update()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        step = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(e.key())
        if step and self.isEnabled():
            self._select(self._index + step)
        elif e.key() == Qt.Key.Key_Home and self.isEnabled():
            self._select(0)
        elif e.key() == Qt.Key.Key_End and self.isEnabled():
            self._select(len(self.items) - 1)
        else:
            super().keyPressEvent(e)


# --------------------------------------------------------------------------------------- step slider
class StepSlider(Chooser):
    """A slider that rests on named stops. The chosen stop's name is on the left above the track, its value on
    the right; captions under the ends say which way is which (``setEnds``)."""

    PAD, THUMB, TRACK = 9, 18, 6

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._pos = Spring(0.0, SPRING["glide"], self, lambda _v: self.update())
        self._scale = Spring(1.0, _PRESS, self, lambda _v: self.update())
        self._hover = False
        self._drag = False
        self._ends = ("", "")
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def setEnds(self, left: str, right: str) -> None:  # noqa: N802
        self._ends = (left, right)
        self.setFixedHeight(self.sizeHint().height())

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(280, 74 if any(self._ends) else 54)

    def _items_changed(self) -> None:
        self._pos.set(float(self._index), instant=True)
        super()._items_changed()

    def _selected(self, i: int) -> None:
        self._pos.set(float(i))
        self.update()

    def _x(self, i: float) -> float:
        span = self.width() - 2 * self.PAD
        return self.PAD + span * (i / max(1, len(self.items) - 1))

    def _nearest(self, x: float) -> int:
        span = max(1.0, self.width() - 2 * self.PAD)
        return round(min(1.0, max(0.0, (x - self.PAD) / span)) * max(0, len(self.items) - 1))

    def _grow(self) -> None:
        self._scale.set(0.9 if self._drag else 1.08 if self._hover else 1.0)

    def enterEvent(self, e) -> None:  # noqa: N802
        self._hover = True
        self._grow()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hover = False
        self._grow()
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.isEnabled() and e.button() == Qt.MouseButton.LeftButton:
            self._drag = True
            self._grow()
            self._select(self._nearest(e.position().x()))
            self.setFocus(Qt.FocusReason.MouseFocusReason)

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        if self._drag:
            self._select(self._nearest(e.position().x()))

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        self._drag = False
        self._grow()

    def paintEvent(self, _e) -> None:  # noqa: N802
        if not self.items:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.5)
        w = self.width()
        title, sub, _pic = self.items[self._index]
        p.setPen(QColor(theme.TEXT))
        p.setFont(theme.font_px(13.5, W.DemiBold))
        p.drawText(QRectF(0, 0, w * 0.6, 20), Qt.AlignmentFlag.AlignVCenter, title)
        p.setPen(QColor(theme.TEXT_2))
        p.setFont(theme.tabular_font(12.5 * 0.75, W.Medium))
        p.drawText(QRectF(w * 0.4, 0, w * 0.6, 20), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, sub)
        cy = 20 + 8 + self.THUMB / 2
        track = QRectF(0, cy - self.TRACK / 2, w, self.TRACK)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.TRACK))
        p.drawRoundedRect(track, self.TRACK / 2, self.TRACK / 2)
        x = self._x(self._pos.value)
        p.setBrush(QColor(theme.ACCENT))
        p.drawRoundedRect(QRectF(0, track.top(), x, self.TRACK), self.TRACK / 2, self.TRACK / 2)
        for i in range(len(self.items)):                           # the stops
            tx = self._x(i)
            lit = tx <= x + 0.5
            p.setBrush(_alpha(theme.ON_ACCENT, 0.55) if lit else _alpha(theme.TEXT_3, 0.6))
            p.drawEllipse(QPointF(tx, cy), 1.6, 1.6)
        d = self.THUMB * self._scale.value
        thumb = QRectF(x - d / 2, cy - d / 2, d, d)
        p.setBrush(QColor(0, 0, 0, 46))
        p.drawEllipse(thumb.translated(0, 1))
        p.setBrush(QColor(theme.SURFACE))
        p.setPen(QPen(_mix(theme.SURFACE, theme.TEXT, 0.18), 1))
        p.drawEllipse(thumb.adjusted(0.5, 0.5, -0.5, -0.5))
        if any(self._ends):
            p.setFont(theme.font_px(11.5))
            p.setPen(QColor(theme.TEXT_2))
            y = cy + self.THUMB / 2 + 6
            p.drawText(QRectF(0, y, w / 2, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._ends[0])
            p.drawText(QRectF(w / 2, y, w / 2, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       self._ends[1])
        if self.hasFocus():
            _focus_ring(p, QRectF(thumb.adjusted(-2.5, -2.5, 2.5, 2.5)), d)


# --------------------------------------------------------------------------------------- choice cards
class ChoiceCards(Chooser):
    """Cards in a row. Each has a picture (a Phosphor icon name, or a function that paints one), a name and a
    line of help. The ring that marks the choice glides between cards, and a tick fades in on the chosen one."""

    GAP, HEIGHT, RADIUS = 8, 88, 12

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._pos = Spring(0.0, SPRING["glide"], self, lambda _v: self.update())
        self._hot = -1
        self.setMouseTracking(True)
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(100 * max(1, len(self.items)), self.HEIGHT)

    def _items_changed(self) -> None:
        self._pos.set(float(self._index), instant=True)
        super()._items_changed()

    def _selected(self, i: int) -> None:
        self._pos.set(float(i))
        self.update()

    def _card(self, i: float) -> QRectF:
        n = max(1, len(self.items))
        cw = (self.width() - self.GAP * (n - 1)) / n
        return QRectF(i * (cw + self.GAP), 0, cw, self.height())

    def _at(self, x: float) -> int:
        n = max(1, len(self.items))
        return min(n - 1, max(0, int(x / (self.width() / n))))

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        hot = self._at(e.position().x())
        if hot != self._hot:
            self._hot = hot
            self.update()

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hot = -1
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.isEnabled() and e.button() == Qt.MouseButton.LeftButton:
            self._select(self._at(e.position().x()))

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.5)
        r = self.RADIUS
        for i, (title, sub, pic) in enumerate(self.items):
            card = self._card(i).adjusted(0.5, 0.5, -0.5, -0.5)
            near = max(0.0, 1.0 - abs(self._pos.value - i))               # how much of the selection is on this card
            fill = _mix(theme.RAISED, theme.MUTED, 0.5 if i == self._hot and near < 0.5 else 0.0)
            p.setBrush(_mix(fill, _mix(theme.RAISED, theme.ACCENT, 0.07), near))
            p.setPen(QPen(QColor(theme.LINE_STRONG), 1))
            p.drawRoundedRect(card, r, r)
            fg = _mix(theme.TEXT_2, theme.TEXT, near)
            pic_rect = QRectF(card.left() + 12, card.top() + 11, 38, 26)
            if callable(pic):
                pic(p, pic_rect, fg)
            elif pic:
                p.drawPixmap(QPointF(card.left() + 13, card.top() + 12), icon_pixmap(pic, fg.name(), 22, self.devicePixelRatioF()))
            p.setPen(fg)
            p.setFont(theme.font_px(13, W.DemiBold))
            p.drawText(QRectF(card.left() + 12, card.top() + 44, card.width() - 20, 18),
                       Qt.AlignmentFlag.AlignVCenter, title)
            p.setPen(QColor(theme.TEXT_2))
            p.setFont(theme.font_px(11.5))
            fm = QFontMetrics(p.font())
            p.drawText(QRectF(card.left() + 12, card.top() + 62, card.width() - 20, 16), Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(sub, Qt.TextElideMode.ElideRight, int(card.width() - 20)))
            if near > 0.02:                                                # the tick
                c = QPointF(card.right() - 15, card.top() + 15)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(_alpha(theme.ACCENT, near))
                p.drawEllipse(c, 8 * (0.6 + 0.4 * near), 8 * (0.6 + 0.4 * near))
                pm = icon_pixmap("ph.check-bold", theme.ON_ACCENT, 10, self.devicePixelRatioF())
                p.setOpacity(near)
                p.drawPixmap(QPointF(c.x() - 5, c.y() - 5), pm)
                p.setOpacity(1.0)
        ring = self._card(self._pos.value).adjusted(0.75, 0.75, -0.75, -0.75)        # the ring glides
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(theme.ACCENT), 1.5))
        p.drawRoundedRect(ring, r, r)
        if self.hasFocus():
            _focus_ring(p, self._card(self._index).adjusted(-1.5, -1.5, 1.5, 1.5), r + 1)


def fit_picture(kind: str) -> Picture:
    """A little TV showing how the picture sits on it: ``fit`` (bars), ``fill`` (cropped) or ``stretch`` (distorted)."""

    def draw(p: QPainter, r: QRectF, color: QColor) -> None:
        p.save()
        p.setPen(QPen(_alpha(color, 0.9), 1.4))
        p.setBrush(_alpha(color, 0.10))
        p.drawRoundedRect(r, 4, 4)
        inner = r.adjusted(2, 2, -2, -2)
        p.setClipRect(inner)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_alpha(color, 0.9))
        c = inner.center()
        if kind == "fit":
            pic = QRectF(0, 0, inner.height() * 4 / 3, inner.height())          # a 4:3 picture, bars at the sides
            pic.moveCenter(c)
            p.setBrush(_alpha(color, 0.28))
            p.drawRect(pic)
            p.setBrush(_alpha(color, 0.95))
            p.drawEllipse(c, inner.height() * 0.28, inner.height() * 0.28)
        elif kind == "fill":
            p.setBrush(_alpha(color, 0.28))
            p.drawRect(inner)
            p.setBrush(_alpha(color, 0.95))
            p.drawEllipse(c, inner.height() * 0.5, inner.height() * 0.5)         # cropped by the edges
        else:
            p.setBrush(_alpha(color, 0.28))
            p.drawRect(inner)
            p.setBrush(_alpha(color, 0.95))
            p.drawEllipse(c, inner.width() * 0.36, inner.height() * 0.3)         # stretched sideways
        p.restore()

    return draw


def card_picture(kind: str) -> Picture:
    """A little TV with one of the Now Playing looks: ``poster``, ``flow`` or ``pulse``."""

    def draw(p: QPainter, r: QRectF, color: QColor) -> None:
        def box(x: float, y: float, w: float, h: float, strength: float, radius: float = 0.8) -> None:
            p.setBrush(_alpha(color, strength))
            p.drawRoundedRect(QRectF(r.left() + x, r.top() + y, w, h), radius, radius)

        p.save()
        p.setPen(QPen(_alpha(color, 0.9), 1.4))
        p.setBrush(_alpha(color, 0.10))
        p.drawRoundedRect(r, 4, 4)
        p.setPen(Qt.PenStyle.NoPen)
        if kind == "poster":
            box(20, 2, 16, 22, 0.55, 2.5)                       # the cover fills one side
            for i, h in enumerate((3, 5, 2.5, 4)):
                box(5 + i * 2.6, 10 - h, 1.5, h, 0.7)
            box(5, 12.5, 11, 3.4, 0.95)
            box(5, 18.5, 28, 1.4, 0.8)
        elif kind == "flow":
            box(5, 4.5, 11, 11, 0.6, 2)
            box(19, 7, 13, 2.6, 0.95)
            box(19, 12, 9, 1.6, 0.6)
            p.setBrush(Qt.BrushStyle.NoBrush)
            for up in (2.4, -2.4):
                p.setPen(QPen(_alpha(color, 0.8), 1.1))
                line = QPainterPath(QPointF(r.left() + 3, r.top() + 20))
                line.cubicTo(r.left() + 13, r.top() + 20 - up * 1.6, r.left() + 25, r.top() + 20 + up * 1.6,
                             r.left() + 35, r.top() + 20)
                p.drawPath(line)
        else:
            c = QPointF(r.center().x(), r.top() + 10)
            p.setBrush(_alpha(color, 0.6))
            p.drawEllipse(c, 4.2, 4.2)
            p.setPen(QPen(_alpha(color, 0.9), 1.1))
            for i in range(14):
                a = i / 14 * 2 * math.pi
                p.drawLine(QPointF(c.x() + 5.8 * math.cos(a), c.y() + 5.8 * math.sin(a)),
                           QPointF(c.x() + 7.6 * math.cos(a), c.y() + 7.6 * math.sin(a)))
            p.setPen(Qt.PenStyle.NoPen)
            box(r.width() / 2 - 7, 20, 14, 2, 0.95)
        p.restore()

    return draw


# --------------------------------------------------------------------------------------- chip group
class ChipGroup(Chooser):
    """Pill chips in a wrapping row; the chosen one is filled with the primary colour, fading as the choice moves.
    The chosen option's help line shows under the chips."""

    CHIP_H, GAP, HINT_H = 28, 6, 22

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._hot = -1
        self._from = 0
        self._blend = 1.0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(MOTION["base"])
        self._fade.setEasingCurve(motion.ease_out())
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.valueChanged.connect(self._on_fade)
        self.setMouseTracking(True)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _on_fade(self, v) -> None:
        self._blend = float(v)
        self.update()

    def _selected(self, i: int) -> None:
        self._from = self._prev
        if motion.reduced():
            self._blend = 1.0
        else:
            self._fade.stop()
            self._fade.start()
        self.update()

    def _select(self, i: int, emit: bool = True) -> None:
        self._prev = self._index
        super()._select(i, emit)

    _prev = 0

    def _items_changed(self) -> None:
        self._prev = self._from = self._index
        self._blend = 1.0
        super()._items_changed()

    def _font(self):
        return theme.font_px(12.5, W.Medium)

    def _layout(self, width: int) -> tuple[list[QRectF], int]:
        fm = QFontMetrics(self._font())
        rects, x, y = [], 0.0, 0.0
        for title, _s, _p in self.items:
            cw = fm.horizontalAdvance(title) + 26
            if x > 0 and x + cw > width:
                x, y = 0.0, y + self.CHIP_H + self.GAP
            rects.append(QRectF(x, y, cw, self.CHIP_H))
            x += cw + self.GAP
        return rects, int(y + self.CHIP_H)

    def _hint(self) -> str:
        return self.items[self._index][1] if self.items else ""

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, w: int) -> int:  # noqa: N802
        return self._layout(max(1, w))[1] + (self.HINT_H if self._hint() else 0)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(320, self.heightForWidth(320))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(120, self.CHIP_H)

    def _at(self, pos: QPointF) -> int:
        for i, r in enumerate(self._layout(self.width())[0]):
            if r.contains(pos):
                return i
        return -1

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        hot = self._at(e.position())
        if hot != self._hot:
            self._hot = hot
            self.update()

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hot = -1
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if self.isEnabled() and e.button() == Qt.MouseButton.LeftButton:
            i = self._at(e.position())
            if i >= 0:
                self._select(i)
                self.setFocus(Qt.FocusReason.MouseFocusReason)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.5)
        rects, bottom = self._layout(self.width())
        p.setFont(self._font())
        for i, (title, _s, _p) in enumerate(self.items):
            r = rects[i]
            on = (1.0 if i == self._index else 0.0)
            if self._blend < 1.0:                                           # ease between the old and the new choice
                on = self._blend if i == self._index else (1 - self._blend if i == self._from else 0.0)
            body = _mix(_mix(theme.SECONDARY, theme.SECONDARY_HOVER, 1.0 if i == self._hot else 0.0), theme.ACCENT, on)
            p.setBrush(body)
            p.setPen(QPen(_mix(theme.LINE_STRONG, theme.ACCENT, on), 1))
            p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), r.height() / 2, r.height() / 2)
            p.setPen(_mix(theme.TEXT, theme.ON_ACCENT, on))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, title)
            if self.hasFocus() and i == self._index:
                _focus_ring(p, r.adjusted(-1.5, -1.5, 1.5, 1.5), r.height() / 2 + 1.5)
        hint = self._hint()
        if hint:
            p.setPen(QColor(theme.TEXT_2))
            p.setFont(theme.font_px(12))
            p.drawText(QRectF(2, bottom + 4, self.width() - 4, self.HINT_H - 4),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, hint)
