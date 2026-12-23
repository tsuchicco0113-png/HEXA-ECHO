"""GPS のレーダー図。北が上、中心が自分。距離は対数寄りに縮めて、近くも遠くも1枚に入れる"""
import math

from PIL import Image, ImageDraw, ImageFilter

import he_gps as G

RINGS = [(20, 100, 300), (100, 500, 1000), (500, 2000, 5000), (1000, 5000, 20000), (5000, 20000, 100000)]     # 輪の距離 (m)
AT = (0.32, 0.66, 1.0)                                 # 輪の半径の割合
SS = 3                                                 # なめらかにするため、大きく描いて縮める
_bg, _dot = {}, {}


def pick(far):
    """いちばん遠い相手が入る輪の組。相手がいなければ 100m / 500m / 1km"""
    if not far:
        return 1
    return next((i for i, r in enumerate(RINGS) if far <= r[2] * 0.97), len(RINGS) - 1)


def frac(m, rings):
    """距離 → 中心からの割合 (1 を超えたら範囲の外)"""
    a, b, c = rings
    if m <= a:
        return m / a * AT[0]
    if m <= b:
        return AT[0] + math.log(m / a) / math.log(b / a) * (AT[1] - AT[0])
    return AT[1] + math.log(m / b) / math.log(c / b) * (AT[2] - AT[1])


def spot_xy(me, pos, rings, cx, cy, r):
    """((x, y), 範囲内か, 距離m, 方角)。範囲の外は縁に寄せる"""
    m = G.distance(me, pos)
    deg = G.bearing(me, pos) if m > 0.5 else 0.0
    k = frac(m, rings)
    q, w = min(k, 1.0) * r, math.radians(deg)
    return (cx + q * math.sin(w), cy - q * math.cos(w)), k <= 1.0, m, deg


def name(m):
    return f"{m}m" if m < 1000 else f"{m // 1000}km"


def background(r, live, bg):
    """目盛りの下地。r は半径"""
    key = (r, live)
    if key not in _bg:
        n = (r + 3) * 2 * SS
        img = Image.new("RGB", (n, n), bg)
        d, c, big = ImageDraw.Draw(img), n / 2, r * SS
        top = (26, 38, 12) if live else (20, 23, 30)
        for i in range(40):                             # 中心ほど明るい
            k = 1 - i / 40
            q = big * k
            d.ellipse((c - q, c - q, c + q, c + q), fill=tuple(int(b + (t - b) * (1 - k)) for t, b in zip(top, (12, 17, 13))))
        line = (74, 94, 30) if live else (52, 58, 70)
        dim = tuple(x * 5 // 8 for x in line)
        d.line((c - big, c, c + big, c), fill=dim, width=2)
        d.line((c, c - big, c, c + big), fill=dim, width=2)
        for deg in range(0, 360, 15):
            w, q = math.radians(deg), big * (0.92 if deg % 45 == 0 else 0.96)
            d.line((c + q * math.sin(w), c - q * math.cos(w), c + big * math.sin(w), c - big * math.cos(w)), fill=line, width=SS)
        for k in AT:
            q = big * k
            d.ellipse((c - q, c - q, c + q, c + q), outline=line if k == 1 else dim, width=SS + (k == 1))
        _bg[key] = img.resize((n // SS, n // SS), Image.LANCZOS)
    return _bg[key]


def dot(img, x, y, col, r=3, hollow=False, glow=True):
    """光る点"""
    key = (col, r, hollow, glow)
    if key not in _dot:
        n = 24 * SS
        c, q = n / 2, r * SS
        m = Image.new("L", (n, n), 0)
        d = ImageDraw.Draw(m)
        if glow:
            d.ellipse((c - q * 2, c - q * 2, c + q * 2, c + q * 2), fill=130)
            m = m.filter(ImageFilter.GaussianBlur(q * 0.8))
            d = ImageDraw.Draw(m)
        if hollow:
            d.ellipse((c - q, c - q, c + q, c + q), fill=0, outline=255, width=int(SS * 1.5))
        else:
            d.ellipse((c - q, c - q, c + q, c + q), fill=255)
        _dot[key] = m.resize((24, 24), Image.LANCZOS)
    img.paste(Image.new("RGB", (24, 24), col), (round(x) - 12, round(y) - 12), _dot[key])


def arrow(img, x, y, deg, col, size=8):
    """進む向きの矢印 (自分の印)"""
    n = 24 * SS
    m = Image.new("L", (n, n), 0)
    w, s = math.radians(deg), size * SS
    ImageDraw.Draw(m).polygon([(n / 2 + s * k * math.sin(w + a), n / 2 - s * k * math.cos(w + a))
                               for a, k in ((0, 1), (2.5, 0.85), (math.pi, 0.35), (-2.5, 0.85))], fill=255)
    img.paste(Image.new("RGB", (24, 24), col), (round(x) - 12, round(y) - 12), m.resize((24, 24), Image.LANCZOS))


def fade(col, k, bg=(12, 17, 13)):
    return tuple(int(b + (c - b) * k) for c, b in zip(col, bg))
