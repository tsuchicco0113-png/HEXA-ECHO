#!/usr/bin/env python3
"""HEXA ECHO のランチャー用アイコン: 光るライムの六角形に、鼓動と広がる電波
usage: python3 make_icon.py OUT.png [SIZE | REFERENCE.png]"""
import math
import sys

from PIL import Image, ImageDraw, ImageFilter

ACC, FG = (206, 240, 70, 255), (235, 238, 245, 255)


def hexpts(cx, cy, r):
    return [(cx + r * math.cos(math.radians(60 * i + 30)), cy + r * math.sin(math.radians(60 * i + 30))) for i in range(6)]


def make(size):
    s = size * 4
    u = s / 100
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    pts = hexpts(50 * u, 50 * u, 44 * u)
    ImageDraw.Draw(glow).line(pts + [pts[0]], fill=ACC[:3] + (200,), width=int(10 * u))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(4 * u)))
    d = ImageDraw.Draw(img)
    d.polygon(pts, fill=(22, 26, 14, 255))
    d.line(pts + [pts[0]], fill=ACC, width=int(4 * u), joint="curve")
    for r in (12, 20):                                       # 電波
        for a in (-50, 130):
            d.arc((50 * u - r * u, 34 * u - r * u, 50 * u + r * u, 34 * u + r * u), a, a + 100, fill=ACC, width=int(4 * u))
    d.ellipse((45 * u, 29 * u, 55 * u, 39 * u), fill=FG)
    beat = [(20, 66), (37, 66), (43, 56), (51, 78), (58, 60), (63, 66), (80, 66)]
    d.line([(x * u, y * u) for x, y in beat], fill=FG, width=int(5 * u), joint="curve")
    return img.resize((size, size), Image.LANCZOS)


def main():
    out, size = sys.argv[1], 64
    if len(sys.argv) > 2:
        arg = sys.argv[2]
        if arg.lower().endswith(".png"):
            try:
                size = Image.open(arg).size[0]
            except OSError:
                pass
        else:
            size = int(arg)
    make(size).save(out)
    print(f"icon {size}x{size} -> {out}")


if __name__ == "__main__":
    main()
