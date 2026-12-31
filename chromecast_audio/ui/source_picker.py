"""The "what to show" picker: a grid of pictures of your displays and windows, like Alt+Tab."""

from __future__ import annotations

from PySide6.QtCore import QFileInfo, QPropertyAnimation, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFileIconProvider,
    QFrame,
    QGridLayout,
    QLabel,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import screen, thumbnails
from . import motion, theme

THUMB = QSize(232, 130)
COLUMNS = 3


def to_pixmap(thumb) -> QPixmap | None:
    """A GDI thumbnail ``(w, h, bgra)`` as a pixmap."""
    if thumb is None:
        return None
    w, h, data = thumb
    return QPixmap.fromImage(QImage(data, w, h, w * 4, QImage.Format.Format_RGB32).copy())


def tile_picture(info: screen.SourceInfo, provider: QFileIconProvider) -> QPixmap:
    """The picture on a tile: the thumbnail centred on a dark card, with the program's icon on windows."""
    canvas = QPixmap(THUMB)
    canvas.fill(QColor("#0A0A0A"))
    x, y, w, h = info.rect
    try:
        grabbed = (thumbnails.grab_window(info.hwnd, w, h, THUMB.width(), THUMB.height())
                   if info.kind == "window" else
                   thumbnails.grab_region(x, y, w, h, THUMB.width(), THUMB.height()))
    except Exception:
        grabbed = None
    picture = to_pixmap(grabbed)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    icon = provider.icon(QFileInfo(info.exe)) if info.exe else QIcon()
    if picture is not None:
        scaled = picture.scaled(THUMB, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        painter.drawPixmap((THUMB.width() - scaled.width()) // 2, (THUMB.height() - scaled.height()) // 2, scaled)
    elif not icon.isNull():                   # no picture (minimised, protected): the program's icon, large
        painter.drawPixmap((THUMB.width() - 48) // 2, (THUMB.height() - 48) // 2, icon.pixmap(48, 48))
    if info.kind == "window" and not icon.isNull():
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 150))
        painter.drawRoundedRect(6, THUMB.height() - 30, 28, 24, 6, 6)
        painter.drawPixmap(8, THUMB.height() - 28, icon.pixmap(20, 20))
    painter.end()
    return canvas


class SourcePicker(QDialog):
    """Pick a display or window to show on the TV. ``chosen`` is the source spec, or None."""

    def __init__(self, parent: QWidget | None, current: str):
        super().__init__(parent)
        self.setWindowTitle("Choose what to show")
        self.setModal(True)
        self.chosen: str | None = None
        self._current = current
        self._provider = QFileIconProvider()

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)
        heading = QLabel("Choose what to show on the TV")
        heading.setFont(theme.font(12, QFont.Weight.DemiBold))
        root.addWidget(heading)
        scroller = QScrollArea()
        scroller.setWidgetResizable(True)
        scroller.setFrameShape(QFrame.Shape.NoFrame)
        scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        self._grid = QGridLayout(body)
        self._grid.setContentsMargins(0, 0, 8, 0)
        self._grid.setSpacing(12)
        scroller.setWidget(body)
        root.addWidget(scroller, 1)
        hint = QLabel("A window shows only that program. The screen shows everything on it, including other windows.")
        hint.setProperty("role", "muted")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.tiles: dict[str, QToolButton] = {}
        infos = screen.list_source_infos()
        row = 0
        for title, kinds in (("Screen", ("display",)), ("Windows", ("window",))):
            group = [i for i in infos if i.kind in kinds]
            if not group:
                continue
            label = QLabel(title.upper())
            label.setProperty("role", "caption")
            self._grid.addWidget(label, row, 0, 1, COLUMNS)
            row += 1
            for n, info in enumerate(group):
                self._grid.addWidget(self._tile(info), row + n // COLUMNS, n % COLUMNS)
            row += (len(group) + COLUMNS - 1) // COLUMNS
        self._grid.setRowStretch(row, 1)
        self.retheme()
        tile_w = THUMB.width() + 26
        self.resize(min(COLUMNS * (tile_w + 12) + 60, 900), 560)
        self._shown_once = False

    def retheme(self) -> None:
        self.setStyleSheet(self._style())

    def showEvent(self, e) -> None:  # noqa: N802
        """Opening is something the user just did: fade the dialog in and bring the tiles in one after another."""
        super().showEvent(e)
        if self._shown_once:
            return
        self._shown_once = True
        if motion.reduced():
            return
        self.setWindowOpacity(0.0)
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(motion.MOTION["base"])
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(motion.ease_out())
        self._fade.start()
        motion.reveal(list(self.tiles.values()))

    def _tile(self, info: screen.SourceInfo) -> QToolButton:
        tile = QToolButton()
        tile.setProperty("tile", True)
        tile.setProperty("current", info.spec == self._current)
        tile.setIcon(QIcon(tile_picture(info, self._provider)))
        tile.setIconSize(THUMB)
        tile.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        tile.setCursor(Qt.CursorShape.PointingHandCursor)
        metrics = QFontMetrics(tile.font())
        text = info.title + (f"\n{info.detail}" if info.detail else "")
        lines = [metrics.elidedText(line, Qt.TextElideMode.ElideRight, THUMB.width()) for line in text.split("\n")]
        tile.setText("\n".join(lines))
        tile.setToolTip(info.title + (f"\n{info.detail}" if info.detail else ""))
        tile.setFixedWidth(THUMB.width() + 26)
        tile.clicked.connect(lambda _=False, spec=info.spec: self._choose(spec))
        self.tiles[info.spec] = tile
        return tile

    def _choose(self, spec: str) -> None:
        self.chosen = spec
        self.accept()

    @staticmethod
    def _style() -> str:
        return f"""
        QDialog {{ background: {theme.BG}; }}
        QLabel {{ color: {theme.TEXT}; }}
        QLabel[role="muted"] {{ color: {theme.TEXT_3}; }}
        QLabel[role="caption"] {{ color: {theme.TEXT_3}; font-size: 11px; font-weight: 600; padding-top: 4px; }}
        QToolButton[tile="true"] {{ background: {theme.SURFACE}; border: 1px solid {theme.LINE};
            border-radius: {theme.RADIUS_L - 4}px; padding: 10px 6px 8px 6px; color: {theme.TEXT}; }}
        QToolButton[tile="true"]:hover {{ border-color: {theme.RING}; background: {theme.RAISED}; }}
        QToolButton[tile="true"][current="true"] {{ border: 2px solid {theme.ACCENT}; }}
        QScrollBar:vertical {{ background: transparent; width: 10px; margin: 4px 2px 4px 0; }}
        QScrollBar::handle:vertical {{ background: {theme.LINE_STRONG}; border-radius: 4px; min-height: 40px; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
        """
