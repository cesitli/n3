"""Sahnenin cizimi: dogrulanmis kayittan SVG (tarayici) ve ayni geometriden duz sekiller (goruntu denetimi, picture.py).

Hareket SVG'nin kendi animasyonudur: betik ve satir ici stil yoktur, <img> icinde de calisir (CSP). Dongu 4 saniyedir
ve basa sarar. Adamin dirsegini ve dizini cekirdek buker; el ve ayak tuttugu parcayi izler.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from app.scenes.schema import H, W, Grup, Oyna, Sahne

INK, PAPER, RED, RED_BACK = "#1F1E1B", "#FAF9F6", "#E4362B", "#B32A21"
COLOR = {"koyu": INK, "acik": PAPER, "kirmizi": RED}      # kirmizi: isin biraktigi iz (surulen boya, ates)
LOOP = 4.0
VIEW = (-22, -26, W + 44, H + 14)      # hareket ederken tasan parcalara pay
HEAD, NECK, ARM, LEG = 27, 34, 38, 46
STEPS = 64
EYE = (4.7, 6.7)

Pt = tuple[float, float]


# --- hareket -------------------------------------------------------------------------------------
def _wave(m: Grup | Oyna, t: float) -> float:
    return math.sin(2 * math.pi * (t * m.tekrar + m.faz))


def _angle(g: Grup, t: float) -> float:
    return 360 * t * g.tekrar * (-1 if g.aci < 0 else 1) if g.tur == "don" else g.aci * _wave(g, t)


def _life(g: Grup, t: float) -> tuple[float, float]:
    """cik: yolun neresinde (0-1) ve ne kadar gorunur."""
    p = (t * g.tekrar + g.faz) % 1
    return p, max(0.0, min(1.0, p / .15, (1 - p) / .4))


def move(g: Grup | None, p: Pt, t: float) -> Pt:
    """Noktanin t anindaki yeri (t: dongunun 0-1 arasi)."""
    if g is None:
        return p
    if g.tur in ("don", "salla"):
        a, (cx, cy) = math.radians(_angle(g, t)), g.merkez
        x, y = p[0] - cx, p[1] - cy
        return cx + x * math.cos(a) - y * math.sin(a), cy + x * math.sin(a) + y * math.cos(a)
    k = _wave(g, t) if g.tur == "kay" else _life(g, t)[0]
    return p[0] + g.dx * k, p[1] + g.dy * k


def _limb(a: Pt, b: Pt, part: float, way: int) -> list[Pt]:
    """Iki esit parcali uzuv: a'dan b'ye; b uzaksa uzuv duz kalir."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    d = math.hypot(dx, dy) or 1.0
    if d > (most := 2 * part - .5):
        b, d = (a[0] + dx * most / d, a[1] + dy * most / d), most
    k = math.atan2(dy, dx) + way * math.acos(min(1.0, d / (2 * part)))
    return [a, (a[0] + part * math.cos(k), a[1] + part * math.sin(k)), b]


@dataclass
class Pose:
    head: Pt
    arms: list[list[Pt]]     # on, arka
    legs: list[list[Pt]]
    body: list[Pt]


def facing(s: Sahne) -> int:
    m = s.cizim.adam
    return 1 if sum(p[0] for p in m.eller) / len(m.eller) >= m.omuz[0] else -1


def pose(s: Sahne, t: float) -> Pose:
    m, play, groups, way = s.cizim.adam, s.hareket.adam, s.hareket.gruplar, facing(s)
    main = groups[play.grup] if play.grup is not None else None
    d = math.hypot(m.bas[0] - m.omuz[0], m.bas[1] - m.omuz[1]) or 1.0
    top = (m.omuz[0] + (m.bas[0] - m.omuz[0]) * NECK / d, m.omuz[1] + (m.bas[1] - m.omuz[1]) * NECK / d)

    def body(p: Pt) -> Pt:
        x, y = move(main, p, t)
        g = play.govde
        return (x + g.dx * _wave(g, t), y + g.dy * _wave(g, t)) if g else (x, y)

    def ends(points: list[Pt], plays: list) -> list[Pt]:
        out = []
        for i, p in enumerate(points):
            u = plays[i] if i < len(plays) else None
            x, y = move(main or (groups[u.grup] if u and u.grup is not None else None), p, t)
            out.append((x + u.dx * _wave(u, t), y + u.dy * _wave(u, t)) if u else (x, y))
        return [out[0], out[-1]]

    neck, hip = body(m.omuz), body(m.kalca)
    return Pose(head=body(top), body=[hip, neck],
                arms=[_limb(neck, p, ARM, way) for p in ends(m.eller, play.eller)],
                legs=[_limb(hip, p, LEG, -way) for p in ends(m.ayaklar, play.ayaklar)])


# --- parcalar --------------------------------------------------------------------------------------
def layers(s: Sahne) -> tuple[list, list]:
    """(arkadaki, ondeki) parcalar: (parca, grubu)."""
    of = {p: g for g in s.hareket.gruplar for p in g.parca}
    extra = [(f"e{i}", p) for i, p in enumerate(s.hareket.ek)]
    back = [(f"n{i}", p) for i, p in enumerate(s.cizim.nesne)] + [x for x in extra if x[1].yer == "nesne"]
    front = [(f"o{i}", p) for i, p in enumerate(s.cizim.on)] + [x for x in extra if x[1].yer == "on"]
    return [(p, of.get(k)) for k, p in back], [(p, of.get(k)) for k, p in front]


def ring(r: float) -> float:
    """Ici bos dairenin cizgisi: kucuk halka dolmasin."""
    return min(8.0, r * .55)


def curve(n: list[Pt]) -> list[tuple[Pt, Pt, Pt, Pt]]:
    """Kapali yumusak egri: noktalardan gecen kubik parcalar."""
    out, m = [], len(n)
    for i in range(m):
        a, b, c, d = n[i - 1], n[i], n[(i + 1) % m], n[(i + 2) % m]
        out.append((b, (b[0] + (c[0] - a[0]) / 6, b[1] + (c[1] - a[1]) / 6),
                    (c[0] - (d[0] - b[0]) / 6, c[1] - (d[1] - b[1]) / 6), c))
    return out


def top(s: Sahne) -> int:
    """Cizimin dongu boyunca ciktigi en ust nokta (payiyla): ustteki bosluk sayfada yer tutmaz."""
    back, front = layers(s)
    ys = []
    for t in (i / 16 for i in range(16)):
        ys.append(pose(s, t).head[1] - HEAD)
        for p, g in back + front:
            if p.t == "daire":
                ys.append(move(g, (p.x, p.y), t)[1] - p.r)
            else:
                n = [(p.x, p.y), (p.x + p.w, p.y), (p.x + p.w, p.y + p.h), (p.x, p.y + p.h)] if p.t == "kutu" else p.n
                ys += [move(g, q, t)[1] for q in n]
    return max(VIEW[1], math.floor(min(ys)) - 14)


# --- SVG -------------------------------------------------------------------------------------------
def _n(v: float) -> str:
    s = f"{v:.1f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _d(points: list[Pt]) -> str:
    return "M" + "L".join(f"{_n(x)} {_n(y)}" for x, y in points)


def _line(d: str, color: str, width: float, inner: str = "") -> str:
    return (f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{_n(width)}" stroke-linecap="round" '
            f'stroke-linejoin="round">{inner}</path>')


def _part(p) -> str:
    c = COLOR[p.renk]
    if p.t == "daire":
        paint = f'fill="{c}"' if p.dolu else f'fill="none" stroke="{c}" stroke-width="{_n(ring(p.r))}"'
        return f'<circle cx="{_n(p.x)}" cy="{_n(p.y)}" r="{_n(p.r)}" {paint}/>'
    if p.t == "kutu":
        turn = f' transform="rotate({_n(p.a)} {_n(p.x + p.w / 2)} {_n(p.y + p.h / 2)})"' if p.a else ""
        return (f'<rect x="{_n(p.x)}" y="{_n(p.y)}" width="{_n(p.w)}" height="{_n(p.h)}" '
                f'rx="{_n(min(p.r, p.w / 2, p.h / 2))}" fill="{c}"{turn}/>')
    if p.t == "cizgi":
        return _line(_d(p.n), c, p.k)
    if p.yumusak and len(p.n) > 2:
        d = f"M{_n(p.n[0][0])} {_n(p.n[0][1])}" + "".join(
            "C" + " ".join(f"{_n(x)} {_n(y)}" for x, y in seg[1:]) for seg in curve(p.n))
    else:
        d = _d(p.n)
    return f'<path d="{d}Z" fill="{c}"/>'


def _animate(attr: str, values: list[str], dur: float = LOOP, kind: str | None = None) -> str:
    if len(set(values)) == 1:
        return ""
    tag, extra = ("animateTransform", f' type="{kind}"') if kind else ("animate", "")
    return (f'<{tag} attributeName="{attr}"{extra} values="{";".join(values)}" dur="{dur:g}s" '
            'repeatCount="indefinite"/>')


def _group(g: Grup) -> str:
    dur, (cx, cy) = LOOP / g.tekrar, g.merkez
    at = f"{_n(cx)} {_n(cy)}"
    if g.tur == "don":
        return _animate("transform", [f"0 {at}", f"{-360 if g.aci < 0 else 360} {at}"], dur, "rotate")
    if g.tur == "salla":
        return _animate("transform", [f"{_angle(g, i / 16 / g.tekrar):.2f} {at}" for i in range(17)], dur, "rotate")
    steps = [i / 24 / g.tekrar for i in range(25)]
    go = _animate("transform", [" ".join(map(_n, move(g, (0, 0), t))) for t in steps], dur, "translate")
    return go if g.tur == "kay" else go + _animate("opacity", [f"{_life(g, t)[1]:.2f}" for t in steps], dur)


def _layer(parts: list, moving: bool) -> str:
    out, now = [], None
    for p, g in parts:
        if moving and g is not now:
            if now is not None:
                out.append("</g>")
            if g is not None:
                out.append(f"<g>{_group(g)}")
            now = g
        out.append(_part(p))
    return "".join(out) + ("</g>" if now is not None else "")


def eyes(way: int) -> list[Pt]:
    """Goz merkezleri (bas merkezine gore): adam baktigi yone doner."""
    return [(6.5 * way - 9.7, -3), (6.5 * way + 9.7, -3)]


def _face(way: int) -> str:
    look = "".join(f'<ellipse cx="{_n(x)}" cy="{_n(y)}" rx="{EYE[0]}" ry="{EYE[1]}"/>' for x, y in eyes(way))
    return f'<circle r="{HEAD}" fill="{RED}"/><g fill="{PAPER}">{look}</g>'


def svg(s: Sahne, *, moving: bool = True) -> str:
    """Tek basina SVG belgesi. moving=False: hareketi azalt tercihi icin duran hali."""
    frames = [pose(s, i / STEPS) for i in range(STEPS + 1)] if moving else [pose(s, 0)]

    def limb(pick, color: str, width: float) -> str:
        ds = [_d(pick(f)) for f in frames]
        return _line(ds[0], color, width, _animate("d", ds) if moving else "")

    heads = [f"{_n(f.head[0])} {_n(f.head[1])}" for f in frames]
    back, front = layers(s)
    body = [
        limb(lambda f: f.arms[1], RED_BACK, 11), limb(lambda f: f.legs[1], RED_BACK, 12), _layer(back, moving),
        limb(lambda f: f.legs[0], RED, 12), limb(lambda f: f.body, RED, 22), _layer(front, moving),
        f'<g transform="translate({heads[0]})">{_animate("transform", heads, kind="translate") if moving else ""}'
        f"{_face(facing(s))}</g>",
        limb(lambda f: f.arms[0], RED, 11)]
    x, y, w, h = VIEW
    h, y = h + y - top(s), top(s)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x} {y} {w} {h}" width="{w}" height="{h}">'
            f'{"".join(body)}</svg>')
