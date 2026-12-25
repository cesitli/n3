"""Sahnenin tek karesi, PNG olarak: model cizime bakip ne gordugunu soyler (worker.py). Geometri draw.py ile aynidir;
burada yalniz duz sekiller boyanir. Pillow yalniz arka plan gorevinde gerekir, site onsuz calisir."""
from __future__ import annotations

import io
import math

from PIL import Image, ImageDraw

from app.scenes import draw
from app.scenes.schema import Sahne

SCALE, SMOOTH = 2, 2       # cikti olcegi ve kenar yumusatma


def _corners(p) -> list[draw.Pt]:
    """Koseleri yuvarlak, donuk kutunun cevresi."""
    r, cx, cy, a = min(p.r, p.w / 2, p.h / 2), p.x + p.w / 2, p.y + p.h / 2, math.radians(p.a)
    out = []
    for qx, qy, start in ((p.x + p.w - r, p.y + r, -90), (p.x + p.w - r, p.y + p.h - r, 0),
                          (p.x + r, p.y + p.h - r, 90), (p.x + r, p.y + r, 180)):
        for i in range(7):
            k = math.radians(start + 15 * i)
            x, y = qx + r * math.cos(k) - cx, qy + r * math.sin(k) - cy
            out.append((cx + x * math.cos(a) - y * math.sin(a), cy + x * math.sin(a) + y * math.cos(a)))
    return out


def _smooth(n: list[draw.Pt]) -> list[draw.Pt]:
    out = []
    for a, b, c, d in draw.curve(n):
        for i in range(12):
            t = i / 12
            u = 1 - t
            out.append(tuple(u**3 * a[j] + 3 * u * u * t * b[j] + 3 * u * t * t * c[j] + t**3 * d[j] for j in (0, 1)))
    return out


def png(s: Sahne, t: float = .22) -> bytes:
    k, (x0, y0, w, h) = SCALE * SMOOTH, draw.VIEW
    img = Image.new("RGB", (w * k, h * k), draw.PAPER)
    pen = ImageDraw.Draw(img)

    def at(n) -> list[draw.Pt]:
        return [((x - x0) * k, (y - y0) * k) for x, y in n]

    def dot(c: draw.Pt, rx: float, ry: float, color: str) -> None:
        (x, y), = at([c])
        pen.ellipse((x - rx * k, y - ry * k, x + rx * k, y + ry * k), fill=color)

    def line(n: list[draw.Pt], width: float, color: str) -> None:
        pen.line(at(n), fill=color, width=max(1, round(width * k)), joint="curve")
        for p in n:
            dot(p, width / 2, width / 2, color)

    def part(p, g) -> None:
        if g is not None and g.tur == "cik" and draw._life(g, t)[1] < .5:   # sonmekte olan: gorunmez say
            return
        c = draw.COLOR[p.renk]
        if p.t == "daire":
            centre = draw.move(g, (p.x, p.y), t)
            if p.dolu:
                dot(centre, p.r, p.r, c)
            else:
                (x, y), = at([centre])
                r = (p.r + draw.ring(p.r) / 2) * k
                pen.ellipse((x - r, y - r, x + r, y + r), outline=c, width=max(1, round(draw.ring(p.r) * k)))
        elif p.t == "cizgi":
            line([draw.move(g, q, t) for q in p.n], p.k, c)
        else:
            n = _corners(p) if p.t == "kutu" else _smooth(p.n) if p.yumusak and len(p.n) > 2 else p.n
            if len(n) > 2:
                pen.polygon(at([draw.move(g, q, t) for q in n]), fill=c)

    f, (back, front) = draw.pose(s, t), draw.layers(s)
    line(f.arms[1], 11, draw.RED_BACK)
    line(f.legs[1], 12, draw.RED_BACK)
    for x in back:
        part(*x)
    line(f.legs[0], 12, draw.RED)
    line(f.body, 22, draw.RED)
    for x in front:
        part(*x)
    dot(f.head, draw.HEAD, draw.HEAD, draw.RED)
    for ex, ey in draw.eyes(draw.facing(s)):
        dot((f.head[0] + ex, f.head[1] + ey), *draw.EYE, draw.PAPER)
    line(f.arms[0], 11, draw.RED)
    out = io.BytesIO()
    img.resize((w * SCALE, h * SCALE), Image.LANCZOS).save(out, "PNG")
    return out.getvalue()
