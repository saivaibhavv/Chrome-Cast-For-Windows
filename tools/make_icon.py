"""Renders assets/icon.png and assets/icon.ico from the Phosphor "speaker-high"
glyph in the Chromecast Audio colours (signal mint on graphite).

    python tools/make_icon.py
"""

import io
import os
import sys

from PIL import Image
from PySide6.QtCore import QBuffer, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QApplication

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INK, LINE, YELLOW = "#0B0C0F", "#262A30", "#3EE6A8"   # graphite tile, signal-mint glyph


def render(size: int = 1024) -> Image.Image:
    import qtawesome as qta

    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    inset = size * 0.04
    rect = QRectF(inset, inset, size - 2 * inset, size - 2 * inset)
    path = QPainterPath()
    path.addRoundedRect(rect, size * 0.22, size * 0.22)
    p.fillPath(path, QColor(INK))
    p.setPen(QColor(LINE))
    p.drawPath(path)
    glyph = size * 0.62
    off = (size - glyph) / 2
    nudge = size * 0.025          # optical centring: the glyph's mass sits left of its box
    qta.icon("ph.speaker-high-fill", color=YELLOW).paint(p, int(off + nudge), int(off), int(glyph), int(glyph))
    p.end()
    buf = QBuffer()
    buf.open(QBuffer.OpenModeFlag.ReadWrite)
    img.save(buf, "PNG")
    return Image.open(io.BytesIO(bytes(buf.data()))).convert("RGBA")


def main() -> None:
    QApplication(sys.argv[:1])
    big = render(1024)
    big.resize((256, 256), Image.LANCZOS).save(os.path.join(ROOT, "assets", "icon.png"))
    big.save(os.path.join(ROOT, "assets", "icon.ico"),
             sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


if __name__ == "__main__":
    main()
