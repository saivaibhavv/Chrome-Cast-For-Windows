"""Draws assets/icon.png and assets/icon.ico (needs Pillow): python tools/make_icon.py"""

import os

from PIL import Image, ImageDraw

S = 1024
HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")


def gradient(size, top, bottom):
    img = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(img)
    for y in range(size):
        t = y / (size - 1)
        d.line([(0, y), (size, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom, strict=False)))
    return img


def main():
    bg = gradient(S, (26, 115, 232), (124, 77, 255))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([40, 40, S - 40, S - 40], radius=220, fill=255)
    icon = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    icon.paste(bg, (0, 0), mask)

    d = ImageDraw.Draw(icon)
    white = (255, 255, 255, 255)
    # speaker: box + cone
    d.rounded_rectangle([200, 400, 330, 624], radius=24, fill=white)
    d.polygon([(320, 410), (500, 280), (500, 744), (320, 614)], fill=white)
    # sound / cast waves
    cx, cy = 460, 512
    for r, w in ((140, 54), (255, 54), (370, 54)):
        d.arc([cx - r, cy - r, cx + r, cy + r], start=-48, end=48, fill=white, width=w)

    icon.resize((256, 256), Image.LANCZOS).save(os.path.join(HERE, "icon.png"))
    icon.save(os.path.join(HERE, "icon.ico"),
              sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])


if __name__ == "__main__":
    main()
