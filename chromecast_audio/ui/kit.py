"""Qt versions of Knowns UI compositions, each built from the kit item of the same name.

* ``paint_cover``              - Now Playing's gradient cover: a stable face drawn from the speaker's name.
* ``SpeakerSelect``            - Team Switcher: cover, name over subtitle, up/down chevron; rows to match in the list.
* ``Empty`` / ``Spinner``      - Empty (icon tile, title, text, dashed edge) with the kit's linear spinner.
* ``LiveActivity``             - Live Activity: avatar, title, detail, value and a status Badge; the edge tints on a problem.
                                 Its detail line doubles as Save State (applying ... applied).
* ``Alert``                    - Alert: a plain card where only the icon carries the tone; the action sits under the text.
* ``AccordionTrigger``         - Accordion: a hairline row with a chevron that turns.
* ``card_header``              - Card header: a title and a one-line description.
"""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from . import motion, theme
from .motion import MOTION, SPRING, Spring
from .widgets import Combo, LevelMeter, StatusPill, W, _alpha, _focus_ring, _mix, icon_pixmap


# ------------------------------------------------------------------------------------------ cover
def oklch(lightness: float, chroma: float, hue: float) -> QColor:
    """An oklch() colour as sRGB (clamped to the gamut), so the kit's cover colours match."""
    a = chroma * math.cos(math.radians(hue))
    b = chroma * math.sin(math.radians(hue))
    l_ = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    rgb = (4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
           -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
           -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_)

    def encode(x: float) -> int:
        x = max(0.0, min(1.0, x))
        x = 12.92 * x if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055
        return round(x * 255)

    return QColor(*(encode(v) for v in rgb))


# Now Playing's five clearly different families (orange, violet-blue, teal, rose, green): hue pairs.
FAMILIES = [(48, 22), (268, 232), (182, 205), (345, 312), (145, 118)]


def _hash(text: str) -> int:
    h = 2166136261
    for ch in text:
        h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    return h


def cover_colors(seed: str) -> tuple[QColor, QColor, float]:
    """The kit's coverGradient: two colours and an angle, all from the seed, so a speaker always looks the same."""
    h = _hash(seed)
    a, b = FAMILIES[h % len(FAMILIES)]
    return oklch(0.74, 0.17, a), oklch(0.58, 0.20, b), 120 + ((h >> 17) % 90)


def paint_cover(p: QPainter, rect: QRectF, seed: str, radius: float, glyph: str, dpr: float) -> None:
    c1, c2, angle = cover_colors(seed)
    rad = math.radians(angle)                                  # CSS angle: 0 = up, clockwise
    length = abs(rect.width() * math.sin(rad)) + abs(rect.height() * math.cos(rad))
    centre = rect.center()
    dx, dy = math.sin(rad) * length / 2, -math.cos(rad) * length / 2
    grad = QLinearGradient(centre.x() - dx, centre.y() - dy, centre.x() + dx, centre.y() + dy)
    grad.setColorAt(0, c1)
    grad.setColorAt(1, c2)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(grad))
    p.drawRoundedRect(rect, radius, radius)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(255, 255, 255, 40), 1))                # a hairline of light around the edge
    p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
    size = round(rect.width() * 0.52)
    pm = icon_pixmap(glyph, "#FFFFFF", size, dpr)
    p.drawPixmap(QPointF(centre.x() - size / 2, centre.y() - size / 2), pm)


def glyph_for(is_group: bool) -> str:
    return "ph.speaker-simple-high-fill" if is_group else "ph.speaker-high-fill"


# ------------------------------------------------------------------------------- speaker select
class _SwitcherRows(QStyledItemDelegate):
    """The list's rows, as Team Switcher draws them: cover, name over subtitle, a check on the current one."""

    ROW = 40            # kit: min-h-10 rows, gap-2.5, rounded-[8px], px-2 py-1.5

    def __init__(self, combo: SpeakerSelect):
        super().__init__(combo)
        self._combo = combo

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(option.rect.width(), self.ROW)

    def paint(self, p: QPainter, option, index) -> None:
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        row = QRectF(option.rect).adjusted(0, 1, 0, -1)
        hot = bool(option.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected))
        if hot:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.MUTED))
            p.drawRoundedRect(row, 8, 8)
        name = index.data(Qt.ItemDataRole.DisplayRole) or ""
        sub = index.data(SpeakerSelect.SUB_ROLE) or ""
        group = bool(index.data(SpeakerSelect.GROUP_ROLE))
        dpr = self._combo.devicePixelRatioF()
        cover = QRectF(row.left() + 8, row.center().y() - 14, 28, 28)
        paint_cover(p, cover, name, 8, glyph_for(group), dpr)
        x = cover.right() + 10
        right = row.right() - (30 if index.row() == self._combo.currentIndex() else 8)
        name_font, sub_font = theme.font_px(13, W.Medium), theme.font_px(11.5)
        nm, sm = QFontMetrics(name_font), QFontMetrics(sub_font)
        total = nm.height() + (sm.height() if sub else 0)
        top = row.center().y() - total / 2
        p.setFont(name_font)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(x, top, right - x, nm.height()), Qt.AlignmentFlag.AlignVCenter,
                   nm.elidedText(name, Qt.TextElideMode.ElideRight, int(right - x)))
        if sub:
            p.setFont(sub_font)
            p.setPen(QColor(theme.TEXT_2))
            p.drawText(QRectF(x, top + nm.height(), right - x, sm.height()), Qt.AlignmentFlag.AlignVCenter, sub)
        if index.row() == self._combo.currentIndex():
            pm = icon_pixmap("ph.check-bold", theme.TEXT, 14, dpr)
            p.drawPixmap(QPointF(row.right() - 22, row.center().y() - 7), pm)
        p.restore()


class SpeakerSelect(Combo):
    """The speaker picker, drawn as Team Switcher: a cover, the speaker's name over a subtitle, and an up/down
    chevron. It is still a QComboBox (same items, signals and enabled state); a row carries its subtitle in
    ``SUB_ROLE`` and whether it is a speaker group in ``GROUP_ROLE``. The cover pops when the speaker changes."""

    SUB_ROLE = Qt.ItemDataRole.UserRole
    GROUP_ROLE = Qt.ItemDataRole.UserRole + 1
    HEIGHT = 44          # kit trigger: h-11, borderless, px-1.5, rounded-[10px]

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setItemDelegate(_SwitcherRows(self))
        self.setFixedHeight(self.HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._hover = 0.0
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(MOTION["fast"])
        self._fade.setEasingCurve(motion.ease_out())
        self._fade.valueChanged.connect(self._on_hover)
        self._pop = Spring(1.0, SPRING["pop"], self, lambda _v: self.update())
        self._shown = ""
        self.currentTextChanged.connect(self._on_text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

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
        super().leaveEvent(e)

    def _on_text(self, text: str) -> None:
        """The cover pops when one speaker is swapped for another, never when the list first fills."""
        if text and self._shown and text != self._shown and not motion.reduced():
            self._pop.value = 0.82
            self._pop.set(1.0)
        self._shown = text
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(280, self.HEIGHT)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.isEnabled()
        if not enabled:
            p.setOpacity(0.5)
        w, h = self.width(), self.height()
        r = QRectF(0, 0, w, h)
        focus = self.hasFocus()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_alpha(theme.MUTED, 0.6 * self._hover))             # hover:bg-muted/60
        p.drawRoundedRect(r, 10, 10)
        name = self.currentText()
        group = bool(self.currentData(self.GROUP_ROLE))
        sub = self.currentData(self.SUB_ROLE) or ""
        size = 32                                                     # mark md: size-8 rounded-[9px]
        cover = QRectF(6, (h - size) / 2, size, size)
        if name:
            c = cover.center()
            p.save()
            p.translate(c)
            p.scale(self._pop.value, self._pop.value)
            p.translate(-c)
            paint_cover(p, cover, name, 9, glyph_for(group), self.devicePixelRatioF())
            p.restore()
        x, right = cover.right() + 10, w - 32
        name_font, sub_font = theme.font_px(13, W.DemiBold), theme.font_px(11.5)
        nm, sm = QFontMetrics(name_font), QFontMetrics(sub_font)
        total = nm.height() + (sm.height() if sub else 0)
        top = (h - total) / 2
        p.setFont(name_font)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRectF(x, top, right - x, nm.height()), Qt.AlignmentFlag.AlignVCenter,
                   nm.elidedText(name, Qt.TextElideMode.ElideRight, int(right - x)))
        if sub:
            p.setFont(sub_font)
            p.setPen(QColor(theme.TEXT_2))
            p.drawText(QRectF(x, top + nm.height(), right - x, sm.height()), Qt.AlignmentFlag.AlignVCenter,
                       sm.elidedText(sub, Qt.TextElideMode.ElideRight, int(right - x)))
        # the up/down chevron
        cx, cy = w - 6 - 8, h / 2             # size-4 chevron, 6 px from the edge
        path = QPainterPath()
        path.moveTo(cx - 4, cy - 2.5)
        path.lineTo(cx, cy - 6.5)
        path.lineTo(cx + 4, cy - 2.5)
        path.moveTo(cx - 4, cy + 2.5)
        path.lineTo(cx, cy + 6.5)
        path.lineTo(cx + 4, cy + 2.5)
        pen = QPen(QColor(theme.TEXT_3), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(pen)
        p.drawPath(path)
        if focus:
            _focus_ring(p, r.adjusted(0.75, 0.75, -0.75, -0.75), 10)


# ------------------------------------------------------------------------------- spinner + empty
class Spinner(QWidget):
    """The kit's Spinner: a ring with one bright quarter, turning at a constant rate (a progress signal, so linear)."""

    def __init__(self, size: int = 18, parent: QWidget | None = None):
        super().__init__(parent)
        self._angle = 0.0
        self._spin = QVariantAnimation(self)
        self._spin.setDuration(1000)
        self._spin.setStartValue(0.0)
        self._spin.setEndValue(360.0)
        self._spin.setLoopCount(-1)
        self._spin.valueChanged.connect(self._on_angle)
        self.setFixedSize(size, size)

    def _on_angle(self, v) -> None:
        self._angle = float(v)
        self.update()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if not motion.reduced():
            self._spin.start()

    def hideEvent(self, e) -> None:  # noqa: N802
        self._spin.stop()
        super().hideEvent(e)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1.5, 1.5, self.width() - 3, self.height() - 3)
        pen = QPen(_alpha(theme.TEXT_2, 0.25), 2)
        p.setPen(pen)
        p.drawEllipse(r)
        pen = QPen(QColor(theme.TEXT), 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(r, int(-self._angle * 16), -90 * 16)


class Empty(QFrame):
    """The kit's Empty: an icon tile, a title and a line of help inside a dashed edge. The tile can hold a
    Spinner while something is being looked for."""

    def __init__(self, title: str, description: str, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.setSpacing(6)
        self.setMinimumHeight(150)
        self.tile = QFrame()
        self.tile.setFixedSize(40, 40)
        tl = QHBoxLayout(self.tile)
        tl.setContentsMargins(0, 0, 0, 0)
        self.spinner = Spinner(20)
        tl.addWidget(self.spinner, 0, Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.tile, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(4)
        self.title = QLabel(title)
        self.title.setProperty("role", "empty-title")                         # kit Empty title, sm: 14 px
        self.title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(self.title)
        self.text = QLabel(description)
        self.text.setProperty("role", "secondary")
        self.text.setWordWrap(True)
        self.text.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.text.setFont(theme.font_px(13.5))
        self.text.setMinimumHeight(QFontMetrics(self.text.font()).height() * 2 + 2)   # room for two lines
        lay.addWidget(self.text)
        lay.addStretch(1)
        self.retheme()

    def retheme(self) -> None:
        self.tile.setStyleSheet(f"QFrame {{ background: {theme.MUTED}; border-radius: 12px; }}")           # size-10 rounded-xl bg-muted

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(theme.LINE_STRONG), 1, Qt.PenStyle.CustomDashLine)
        pen.setDashPattern([4, 4])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1, self.height() - 1), 12, 12)
        super().paintEvent(e)


# ------------------------------------------------------------------------------------- spectrum
class Spectrum(LevelMeter):
    """A live waveform of the audio being cast: one bar per moment, newest on the right, mirrored about the
    midline and tinted with the speaker's cover colours. Silent or idle it rests as a row of small dots."""

    PITCH, BAR = 6, 3

    def __init__(self, source=None, parent: QWidget | None = None):
        super().__init__(source, 4, parent)
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        self.setFixedHeight(44)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip("")
        self._hist: list[float] = []
        self._c1 = self._c2 = QColor(theme.ACCENT)            # until set_colors gives it the speaker's
        self._tinted = False

    def retheme(self) -> None:
        if not self._tinted:
            self._c1 = self._c2 = QColor(theme.ACCENT)

    def set_colors(self, c1: QColor, c2: QColor) -> None:
        self._c1, self._c2 = QColor(c1), QColor(c2)
        self._tinted = True
        self.update()

    def set_active(self, on: bool) -> None:
        self._hist.clear()
        super().set_active(on)

    def _tick(self) -> None:
        levels = list(self.source()) if self.source else []
        peak = max(levels[-4:], default=0.0)
        db = 20 * math.log10(peak) if peak > 1e-6 else self.FLOOR_DB
        t = min(1.0, max(0.0, (db - self.FLOOR_DB) / -self.FLOOR_DB))
        cur = self._hist[-1] if self._hist else 0.0
        self._hist.append(t if t > cur else cur * 0.82 + t * 0.18)       # fast attack, slow release
        del self._hist[:-160]
        self.level.emit(max(self._hist[-6:]))
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        w, h = self.width(), self.height()
        n = max(1, int((w + self.PITCH - self.BAR) // self.PITCH))
        x0 = w - ((n - 1) * self.PITCH + self.BAR)                       # right-aligned: the newest bar sits at the edge
        hist = ([0.0] * n + self._hist)[-n:] if self.active else [0.0] * n
        for i, v in enumerate(hist):
            x = x0 + i * self.PITCH
            f = i / max(1, n - 1)
            if self.active and v > 0.02:
                c = _mix(self._c1, self._c2, f)
                c.setAlphaF(0.30 + 0.70 * f)
                bh = max(4.0, h * (0.10 + 0.90 * v))
            else:
                c = _alpha(theme.TEXT_3, 0.35)
                bh = 3.0
            p.setBrush(c)
            p.drawRoundedRect(QRectF(x, (h - bh) / 2, self.BAR, bh), self.BAR / 2, self.BAR / 2)


# ---------------------------------------------------------------------------------- live activity
class LiveActivity(QFrame):
    """The hero capsule, after the kit's Now Playing / Live Activity: a status badge, the speaker, a headline with
    the time cast, a live waveform, and the controls. The edge tints on a problem (red), and a glow in the
    speaker's cover colours rises behind it while it is live.

    ``title`` is the headline the window writes its status into (``avatar`` is kept for it and is not shown).
    The detail line is also Save State: ``show_apply`` reads "Applying changes" then "Changes applied" when a
    setting is sent to a speaker that is casting. ``top``, ``select_slot`` and ``controls`` are layouts the
    window fills.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Activity")
        self._tint = QColor(theme.LINE)
        self._tint_anim = QVariantAnimation(self)
        self._tint_anim.setDuration(MOTION["base"])
        self._tint_anim.setEasingCurve(motion.ease_out())
        self._tint_anim.valueChanged.connect(self._on_tint)
        self._from = self._to = QColor(theme.LINE)
        self._glow = Spring(0.0, SPRING["glide"], self, lambda _v: self.update())
        self._glow_colors = cover_colors("")[:2]
        self.state = "idle"
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)
        self.avatar = QLabel(self)
        self.avatar.hide()
        self.top = QHBoxLayout()
        self.top.setSpacing(8)
        self.pill = StatusPill()                 # the kit's Badge, with the dot and its ping
        self.top.addWidget(self.pill)
        self.top.addStretch(1)
        lay.addLayout(self.top)
        self.select_slot = QVBoxLayout()
        self.select_slot.setSpacing(0)
        lay.addLayout(self.select_slot)
        head = QHBoxLayout()
        head.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(3)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setProperty("role", "activity")
        col.addWidget(self.title)
        self.detail = QLabel()
        self.detail.setProperty("role", "muted")
        self.detail.setWordWrap(True)
        col.addWidget(self.detail)
        head.addLayout(col, 1)
        self.value = QLabel()
        self.value.setFont(theme.tabular_font(10))             # tabular figures; the size comes from the "stat" role
        self.value.setProperty("role", "stat")
        self.value.hide()
        head.addWidget(self.value, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(head)
        self.spectrum = Spectrum()
        lay.addWidget(self.spectrum)
        self.controls = QGridLayout()                     # Start/Stop and the volume: side by side, stacked when narrow
        self.controls.setHorizontalSpacing(14)
        self.controls.setVerticalSpacing(12)
        lay.addLayout(self.controls)
        self._action: QWidget | None = None
        self._volume: QHBoxLayout | None = None
        self._stacked: bool | None = None
        self._detail_text = ""
        self._revert = QTimer(self)
        self._revert.setSingleShot(True)
        self._revert.timeout.connect(self._show_detail)

    NARROW = 470

    def set_controls(self, action: QWidget, volume: QHBoxLayout) -> None:
        """The Start/Stop button and the volume row. The button keeps a fixed width beside the volume and
        takes the whole row, with the volume under it, when the window is narrow."""
        self._action, self._volume = action, volume
        self._place_controls()

    def _place_controls(self) -> None:
        if self._action is None or self._volume is None:
            return
        stacked = self.width() < self.NARROW
        if stacked == self._stacked:
            return
        self._stacked = stacked
        self.controls.removeWidget(self._action)
        self.controls.removeItem(self._volume)
        if stacked:
            self._action.setMinimumWidth(0)
            self._action.setMaximumWidth(16777215)
            self.controls.addWidget(self._action, 0, 0)
            self.controls.addLayout(self._volume, 1, 0)
            self.controls.setColumnStretch(0, 1)
            self.controls.setColumnStretch(1, 0)
        else:
            self._action.setFixedWidth(168)
            self.controls.addWidget(self._action, 0, 0, Qt.AlignmentFlag.AlignTop)
            self.controls.addLayout(self._volume, 0, 1)
            self.controls.setColumnStretch(0, 0)
            self.controls.setColumnStretch(1, 1)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._place_controls()

    # -- state
    def _edge(self) -> QColor:
        return _alpha(theme.ERROR, 0.45) if self.state == "error" else QColor(theme.LINE)

    def retheme(self) -> None:
        self._tint_anim.stop()
        self._tint = self._from = self._to = self._edge()

    def set_state(self, state: str) -> None:
        """idle | starting | casting | error"""
        self.state = state
        self.pill.set_state(state)
        self._glow.set({"casting": 1.0, "starting": 0.35}.get(state, 0.0))
        target = self._edge()
        self._from = QColor(self._tint)
        self._to = target
        self._tint_anim.stop()
        self._tint_anim.setStartValue(0.0)
        self._tint_anim.setEndValue(1.0)
        if motion.reduced():
            self._tint = target
            self.update()
        else:
            self._tint_anim.start()

    def set_tint(self, seed: str) -> None:
        """Colour the glow and the waveform after the speaker (the same colours as its cover)."""
        c1, c2, _angle = cover_colors(seed)
        self._glow_colors = (c1, c2)
        self.spectrum.set_colors(c1, c2)
        self.update()

    def _on_tint(self, t) -> None:
        t = float(t)
        a, b = self._from, self._to
        self._tint = QColor(round(motion.lerp(a.red(), b.red(), t)), round(motion.lerp(a.green(), b.green(), t)),
                            round(motion.lerp(a.blue(), b.blue(), t)), round(motion.lerp(a.alpha(), b.alpha(), t)))
        self.update()

    def set_value(self, text: str | None) -> None:
        """The time cast, in tabular figures; hidden when nothing is being cast."""
        self.value.setVisible(bool(text))
        if text:
            self.value.setText(text)

    # -- detail line (and Save State)
    def set_detail(self, text: str) -> None:
        self._detail_text = text
        if not self._revert.isActive():
            self.detail.setText(text)

    def show_apply(self, kind: str) -> None:
        """Save State on the detail line: 'saving' (Applying changes...), 'saved' (Changes applied), or 'idle'."""
        self._revert.stop()
        if kind == "saving":
            self.detail.setText("Applying changes…")
        elif kind == "saved":
            self.detail.setText("✓  Changes applied")
            self._revert.start(2200)
        else:
            self.detail.setText(self._detail_text)
            return
        motion.fade_in(self.detail, start=0.5)

    def _show_detail(self) -> None:
        self.detail.setText(self._detail_text)
        motion.fade_in(self.detail, start=0.5)

    def paintEvent(self, e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        radius = 20
        p.setBrush(QColor(theme.SURFACE))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(r, radius, radius)
        glow = min(1.0, max(0.0, self._glow.value))
        if glow > 0.01:                                       # the speaker's colours, rising behind the content
            clip = QPainterPath()
            clip.addRoundedRect(r, radius, radius)
            p.save()
            p.setClipPath(clip)
            c1, c2 = self._glow_colors
            for centre, color, k in ((QPointF(r.width() * 0.12, 0), c1, 1.0),
                                     (QPointF(r.width() * 0.95, r.height()), c2, 0.7)):
                g = QRadialGradient(centre, r.width() * 0.75)
                a = QColor(color)
                a.setAlphaF((0.20 if theme.MODE == "dark" else 0.16) * glow * k)
                g.setColorAt(0.0, a)
                a.setAlphaF(0.0)
                g.setColorAt(1.0, a)
                p.setBrush(QBrush(g))
                p.drawRect(r)
            p.restore()
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(self._tint, 1))
        p.drawRoundedRect(r, radius, radius)
        super().paintEvent(e)


# --------------------------------------------------------------------------------- tabbed pages
class FadeStack(QWidget):
    """Pages of which one shows at a time (the kit's Tabs panels): the new page fades in, and the window
    is only as tall as the page on show."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._pages: list[QWidget] = []
        self.index = 0

    def add(self, page: QWidget) -> None:
        self._pages.append(page)
        self._lay.addWidget(page)
        page.setVisible(len(self._pages) == 1)

    def set_index(self, i: int, animate: bool = True) -> None:
        if not (0 <= i < len(self._pages)) or i == self.index:
            return
        self._pages[self.index].hide()
        page = self._pages[i]
        page.show()
        self.index = i
        if animate and not motion.reduced() and self.isVisible():
            motion.fade_in(page, MOTION["base"])


def desc_label(text: str) -> QLabel:
    """The kit's CardDescription: a muted line that introduces a group of settings."""
    d = QLabel(text)
    d.setProperty("role", "desc")
    d.setWordWrap(True)
    return d


# --------------------------------------------------------------------------------------- alert
class Alert(QFrame):
    """The kit's Alert: a plain card with a hairline edge where only the icon carries the tone, a title,
    a line of text and the action under it. ``tone`` names a theme colour: "WARN_ICON", "INFO_ICON"..."""

    def __init__(self, icon_name: str, tone: str, title: str, text: str, action: QWidget | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("AlertCard")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(12)
        self.icon = QLabel()
        self.icon.setFixedSize(20, 20)
        self._mark = (icon_name, tone)
        self.retheme()
        lay.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        self.action = action
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = QLabel(title)
        self.title.setProperty("role", "alert-title")
        self.title.setWordWrap(True)
        col.addWidget(self.title)
        self.text = QLabel(text)
        self.text.setProperty("role", "secondary")
        self.text.setWordWrap(True)
        self.text.setFont(theme.font_px(13.5))
        col.addWidget(self.text)
        if action is not None:
            col.addSpacing(10)
            col.addWidget(action, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addLayout(col, 1)

    def set_content(self, icon_name: str, tone: str, title: str, text: str) -> None:
        self._mark = (icon_name, tone)
        self.retheme()
        self.title.setText(title)
        self.text.setText(text)

    def retheme(self) -> None:
        name, tone = self._mark
        self.icon.setPixmap(icon_pixmap(name, getattr(theme, tone), 20, self.devicePixelRatioF()))


# ------------------------------------------------------------------------------------- accordion
class AccordionTrigger(QAbstractButton):
    """The kit's Accordion trigger: a hairline above, the label, and a chevron that turns over when it opens."""

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setText(text)
        self._open = False
        self._angle = 0.0
        self._turn = QVariantAnimation(self)
        self._turn.setDuration(MOTION["base"])
        self._turn.setEasingCurve(motion.ease_out())
        self._turn.valueChanged.connect(self._on_turn)
        self._hover = 0.0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(42)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(200, 42)

    def _on_turn(self, v) -> None:
        self._angle = float(v)
        self.update()

    def set_open(self, open_: bool, animate: bool = True) -> None:
        self._open = open_
        target = 180.0 if open_ else 0.0
        self._turn.stop()
        if animate and not motion.reduced():
            self._turn.setStartValue(self._angle)
            self._turn.setEndValue(target)
            self._turn.start()
        else:
            self._angle = target
            self.update()

    def enterEvent(self, e) -> None:  # noqa: N802
        self._hover = 1.0
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e) -> None:  # noqa: N802
        self._hover = 0.0
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(theme.LINE), 1))
        p.drawLine(0, 0, self.width(), 0)
        p.setFont(theme.font_px(13.5, W.Medium))
        p.setPen(QColor(theme.TEXT if self._hover or self._open else theme.TEXT_2))
        p.drawText(QRectF(0, 0, self.width() - 28, self.height()), Qt.AlignmentFlag.AlignVCenter, self.text())
        c = QPointF(self.width() - 12, self.height() / 2)
        p.translate(c)
        p.rotate(self._angle)
        p.drawPixmap(QPointF(-8, -8), icon_pixmap("ph.caret-down", theme.TEXT_3, 16, self.devicePixelRatioF()))
        p.resetTransform()
        if self.hasFocus():
            _focus_ring(p, QRectF(1, 3, self.width() - 2, self.height() - 6), 8)


# ----------------------------------------------------------------------------------- card header
def card_header(title: str, description: str = "", trailing: QWidget | None = None) -> QWidget:
    """The kit's CardHeader: a title, a one-line description under it, and an optional control at the right."""
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(12)
    col = QVBoxLayout()
    col.setSpacing(2)
    t = QLabel(title)
    t.setProperty("role", "title")
    col.addWidget(t)
    if description:
        d = QLabel(description)
        d.setProperty("role", "desc")
        d.setWordWrap(True)
        col.addWidget(d)
    lay.addLayout(col, 1)
    if trailing is not None:
        lay.addWidget(trailing, 0, Qt.AlignmentFlag.AlignTop)
    return box


def field(label: str, widget: QWidget, hint: str = "") -> QWidget:
    """A labelled control stacked the way the kit's Field is: the label above it, an optional line of help below."""
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    t = QLabel(label)
    t.setProperty("role", "field")
    lay.addWidget(t)
    lay.addWidget(widget)
    if hint:
        h = QLabel(hint)
        h.setProperty("role", "muted")
        h.setWordWrap(True)
        lay.addWidget(h)
    widget.setAccessibleName(label)
    return box


def split_label(text: str) -> tuple[str, str]:
    """"1080p - sharp" -> ("1080p", "sharp"): the settings' long labels become a name and a line of help."""
    title, _sep, sub = text.partition(" - ")
    return title, sub
