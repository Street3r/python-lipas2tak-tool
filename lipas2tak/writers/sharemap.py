"""Overview map for the share pages: where each area is.

An inline SVG of Finland drawn from the region (maakunta) boundaries, with a
dot for every park, wilderness area and state hiking area and its name at the
side of the map, joined to the dot by a leader line. Region names are drawn
inside their (thin) boundaries. Every name links to the area's card on its
category page. On narrow screens the side labels would be too small, so the
map shows numbered dots and an alphabetical list instead.

Pure Python, no extra dependencies; the page has no external requests.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from html import escape

from .. import geo

REGION_CATEGORY = "maakunnat"

# Text and dot colours per category (light, dark). Others get FALLBACK_COLORS.
COLORS = {
    "kansallispuistot": ("#1f6f4a", "#5cc28f"),
    "eramaat": ("#8a5300", "#e0a640"),
    "valtion_retkeilyalueet": ("#1d5fa8", "#79b2f2"),
    REGION_CATEGORY: ("#6a4c93", "#b79be0"),
}
FALLBACK_COLORS = [("#a1336b", "#ee8fc0"), ("#3d6b7a", "#86c3d6")]

# Layout of the wide map (SVG user units)
W, H = 980, 900
MAP_X0, MAP_X1 = 240, 740      # map column; labels go left and right of it
TOP, BOTTOM = 20, 20
LABEL_GAP = 25.5               # vertical distance between side labels
LABEL_OFFSET = 50              # from the map column to the label text
ELBOW = 24                     # horizontal part of a leader line
NUM_R = 8.5                    # radius of a numbered dot (narrow layout)
SIMPLIFY_M = 1200              # region outlines: ~1 px at this scale
MIN_RING_PX2 = 6.0             # drop islands smaller than this (px²)


@dataclass
class MapArea:
    key: str           # category/slug
    category: str
    slug: str
    name: str          # full name (tooltip)
    label: str         # short name on the map
    geometry: dict


def _tm(lon: float, lat: float) -> tuple[float, float]:
    """Spherical transverse Mercator around 27°E (as ETRS-TM35FIN), unit sphere."""
    p, d = math.radians(lat), math.radians(lon - 27.0)
    return math.atanh(math.cos(p) * math.sin(d)), math.atan2(math.tan(p), math.cos(d))


def _polygons(geom: dict) -> list:
    if geom.get("type") == "Polygon":
        return [geom["coordinates"]]
    if geom.get("type") == "MultiPolygon":
        return list(geom["coordinates"])
    return []


def _ring_area(pts: list) -> float:
    return 0.5 * sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]))


def _centroid(pts: list) -> tuple[float, float]:
    a = _ring_area(pts)
    if abs(a) < 1e-12:
        return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
    cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]):
        f = x0 * y1 - x1 * y0
        cx += (x0 + x1) * f
        cy += (y0 + y1) * f
    return cx / (6 * a), cy / (6 * a)


def _inside(pt, ring) -> bool:
    x, y = pt
    inside = False
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            inside = not inside
    return inside


def _anchor(rings: list) -> tuple[float, float]:
    """A point for the area: centroid of its largest part, moved inside if it falls outside."""
    big = max(rings, key=lambda r: abs(_ring_area(r)))
    c = _centroid(big)
    if _inside(c, big):
        return c
    # concave shape: take the middle of the widest horizontal run through the centroid row
    xs = []
    for (x0, y0), (x1, y1) in zip(big, big[1:] + big[:1]):
        if (y0 > c[1]) != (y1 > c[1]):
            xs.append((x1 - x0) * (c[1] - y0) / (y1 - y0) + x0)
    xs.sort()
    runs = [(xs[i], xs[i + 1]) for i in range(0, len(xs) - 1, 2)]
    if runs:
        a, b = max(runs, key=lambda r: r[1] - r[0])
        return (a + b) / 2, c[1]
    return big[0]


class _Projection:
    def __init__(self, polys: list):
        xs, ys = [], []
        for poly in polys:
            for lon, lat in poly[0]:
                x, y = _tm(lon, lat)
                xs.append(x)
                ys.append(y)
        self.x0, self.x1, self.y0, self.y1 = min(xs), max(xs), min(ys), max(ys)
        self.s = min((MAP_X1 - MAP_X0) / (self.x1 - self.x0), (H - TOP - BOTTOM) / (self.y1 - self.y0))
        self.cx = (MAP_X0 + MAP_X1) / 2
        # map centred in the column and vertically
        self.top = TOP + ((H - TOP - BOTTOM) - (self.y1 - self.y0) * self.s) / 2
        half = (self.x1 - self.x0) * self.s / 2
        # pixel box of the map: (x0, y0, x1, y1)
        self.box = (self.cx - half, self.top, self.cx + half, self.top + (self.y1 - self.y0) * self.s)

    def __call__(self, lon: float, lat: float) -> tuple[float, float]:
        x, y = _tm(lon, lat)
        return self.cx + (x - (self.x0 + self.x1) / 2) * self.s, self.top + (self.y1 - y) * self.s


def _spread(items: list[dict]) -> None:
    """Give each label a y ('ly') near its dot without overlaps, inside the map height."""
    items.sort(key=lambda i: i["y"])
    top, bottom = TOP + 6, H - BOTTOM - 6
    gap = min(LABEL_GAP, (bottom - top) / max(len(items) - 1, 1))
    for i in items:
        i["ly"] = min(max(i["y"], top), bottom)
    # Relax overlapping neighbours towards their dots ...
    for _ in range(100):
        moved = False
        for a, b in zip(items, items[1:]):
            d = b["ly"] - a["ly"]
            if d < gap - 1e-6:
                push = (gap - d) / 2
                a["ly"] -= push
                b["ly"] += push
                moved = True
        if not moved:
            break
    # ... then enforce the gap and the bounds exactly (down, then up)
    prev = top - gap
    for i in items:
        i["ly"] = max(i["ly"], prev + gap)
        prev = i["ly"]
    nxt = bottom + gap
    for i in reversed(items):
        i["ly"] = min(i["ly"], nxt - gap)
        nxt = i["ly"]


def _separate(dots: list[dict], dist: float) -> None:
    """Numbered dots ('nx', 'ny') pushed apart until no two overlap; each moves as little as possible."""
    for d in dots:
        d["nx"], d["ny"] = d["x"], d["y"]
    for _ in range(200):
        moved = False
        for i, a in enumerate(dots):
            for b in dots[i + 1:]:
                dx, dy = b["nx"] - a["nx"], b["ny"] - a["ny"]
                gap = math.hypot(dx, dy)
                if gap >= dist - 1e-6:
                    continue
                if gap < 1e-6:   # same spot: split along the line between the true positions, or sideways
                    dx, dy = (b["x"] - a["x"], b["y"] - a["y"]) if (b["x"], b["y"]) != (a["x"], a["y"]) else (1.0, 0.0)
                    gap = math.hypot(dx, dy)
                push = (dist - math.hypot(b["nx"] - a["nx"], b["ny"] - a["ny"])) / 2 + 0.01
                ux, uy = dx / gap, dy / gap
                a["nx"] -= ux * push
                a["ny"] -= uy * push
                b["nx"] += ux * push
                b["ny"] += uy * push
                moved = True
        if not moved:
            break


def _crosses(p1, p2, p3, p4) -> bool:
    def o(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    return o(p1, p2, p3) * o(p1, p2, p4) < 0 and o(p3, p4, p1) * o(p3, p4, p2) < 0


def _uncross(col: list[dict], ex: float) -> None:
    """Swap label slots while two leader lines cross (bounded number of rounds)."""
    col.sort(key=lambda i: i["ly"])
    for _ in range(200):
        changed = False
        for i in range(len(col)):
            for j in range(i + 1, len(col)):
                a, b = col[i], col[j]
                if _crosses((ex, a["ly"]), (a["x"], a["y"]), (ex, b["ly"]), (b["x"], b["y"])):
                    a["ly"], b["ly"] = b["ly"], a["ly"]
                    col[i], col[j] = b, a
                    changed = True
        if not changed:
            break


def _sort_key(name: str) -> str:
    """Finnish alphabetical order: å, ä and ö after z, other accents ignored."""
    import unicodedata
    out = []
    for ch in name.casefold():
        if ch in "åäö":
            out.append({"å": "{", "ä": "|", "ö": "}"}[ch])
        else:
            out.append("".join(c for c in unicodedata.normalize("NFD", ch) if not unicodedata.combining(c)))
    return "".join(out)


def _f(v: float) -> str:
    return f"{v:.1f}".rstrip("0").rstrip(".")


def colors_css(categories: list[str]) -> str:
    light, dark = [], []
    extra = iter(FALLBACK_COLORS * 4)
    for c in categories:
        lc, dc = COLORS.get(c) or next(extra)
        light.append(f".c-{c}{{--c:{lc}}}")
        dark.append(f".c-{c}{{--c:{dc}}}")
    return "".join(light) + "@media (prefers-color-scheme:dark){" + "".join(dark) + "}"


MAP_CSS = (
    ".fimap{width:100%;height:auto;display:block;margin:8px 0}"
    ".fimap .sea{fill:var(--card)}"
    ".fimap .rg path{fill:var(--bg);stroke:var(--muted);stroke-width:.6;stroke-linejoin:round}"
    ".fimap .rg:hover path{fill:color-mix(in srgb,var(--c) 12%,var(--bg))}"
    ".fimap .rg text{font-size:11px;fill:var(--c);opacity:.85;text-anchor:middle;"
    "paint-order:stroke;stroke:var(--bg);stroke-width:3px}"
    ".fimap .ar polyline{fill:none;stroke:var(--c);stroke-width:1;opacity:.6}"
    ".fimap .ar circle{fill:var(--c);stroke:var(--bg);stroke-width:1.5}"
    ".fimap .ar text{font-size:13px;font-weight:600;fill:var(--c)}"
    ".fimap .ar circle.pin{stroke:none}"
    ".fimap .ar text.num{font-size:10px;font-weight:700;fill:var(--bg);text-anchor:middle}"
    ".fimap a:hover polyline,.fimap a:focus polyline{opacity:1;stroke-width:2}"
    ".fimap a:hover text,.fimap a:focus text{text-decoration:underline}"
    ".legend{display:flex;gap:6px 16px;flex-wrap:wrap;font-size:.92em;margin:8px 0}"
    ".legend span{color:var(--c);font-weight:600}"
    ".dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:var(--c);margin-right:6px}"
    ".narrow{display:none}@media (max-width:700px){.wide{display:none}.narrow{display:block}}"
    "ol.narrow{columns:2 150px;font-size:.92em;padding-left:2em;margin:8px 0}"
    "ol.narrow li{margin:2px 0;break-inside:avoid}ol.narrow a{color:var(--c);font-weight:600}"
)


def render(areas: list[MapArea], titles: dict[str, str], pages: dict[str, str]) -> str:
    """HTML of the map (legend, wide SVG, narrow SVG and list). Empty without region boundaries.

    titles: {category: localized title} in display order; pages: {category: page file}.
    """
    regions = [a for a in areas if a.category == REGION_CATEGORY and _polygons(a.geometry)]
    if not regions:
        return ""
    proj = _Projection([p for r in regions for p in _polygons(r.geometry)])

    def ring_px(ring) -> list:
        return [proj(lon, lat) for lon, lat in geo.simplify([tuple(c[:2]) for c in ring], SIMPLIFY_M)]

    def path_d(rings_px: list) -> str:
        return "".join("M" + "L".join(f"{_f(x)},{_f(y)}" for x, y in r) + "Z" for r in rings_px)

    def link(a: MapArea, inner: str, cls: str) -> str:
        return (f"<a href='{escape(pages[a.category])}#{escape(a.slug)}' class='{cls} c-{a.category}'>"
                f"<title>{escape(a.name)}</title>{inner}</a>")

    # Base map: regions, each a link with its name inside
    bx0, by0, bx1, by1 = proj.box
    pad = 14
    sea = (bx0 - pad, by0 - pad, bx1 - bx0 + 2 * pad, by1 - by0 + 2 * pad)
    base = [f"<rect class='sea' x='{_f(sea[0])}' y='{_f(sea[1])}' width='{_f(sea[2])}' height='{_f(sea[3])}' rx='12'/>"]
    region_names = []
    for r in sorted(regions, key=lambda r: r.slug):
        rings = []
        for poly in _polygons(r.geometry):
            for ring in poly:
                px = ring_px(ring)
                if len(px) >= 3 and abs(_ring_area(px)) >= MIN_RING_PX2:
                    rings.append(px)
        if not rings:
            continue
        outer = [ring_px(p[0]) for p in _polygons(r.geometry)]
        lx, ly = _anchor([o for o in outer if len(o) >= 3] or rings)
        base.append(link(r, f"<path d='{path_d(rings)}' fill-rule='evenodd'/>", "rg"))
        region_names.append(link(r, f"<text x='{_f(lx)}' y='{_f(ly + 4)}'>{escape(r.label)}</text>", "rg"))

    # Area dots
    dots = []
    for a in areas:
        if a.category == REGION_CATEGORY:
            continue
        polys = _polygons(a.geometry)
        if not polys:
            continue
        x, y = _anchor([[proj(lon, lat) for lon, lat, *_ in p[0]] for p in polys])
        dots.append({"a": a, "x": x, "y": y})

    # Wide layout: labels left and right of the map
    mid = (MAP_X0 + MAP_X1) / 2
    left = [d for d in dots if d["x"] < mid]
    right = [d for d in dots if d["x"] >= mid]
    # Each dot keeps the side nearer to it (shorter lines); move dots across
    # only when a column has more labels than fit in the map height.
    cap = int((H - TOP - BOTTOM - 12) / LABEL_GAP) + 1
    while len(left) > cap and len(left) - len(right) > 1:
        m = max(left, key=lambda d: d["x"])
        left.remove(m)
        right.append(m)
    while len(right) > cap and len(right) - len(left) > 1:
        m = min(right, key=lambda d: d["x"])
        right.remove(m)
        left.append(m)
    wide = []
    for side, col in (("l", left), ("r", right)):
        _spread(col)
        tx = MAP_X0 - LABEL_OFFSET if side == "l" else MAP_X1 + LABEL_OFFSET
        sx = tx + 6 if side == "l" else tx - 6          # leader line starts next to the text
        ex = sx + ELBOW if side == "l" else sx - ELBOW  # ... and bends here
        _uncross(col, ex)
        for d in col:
            a = d["a"]
            wide.append(link(a,
                             f"<polyline points='{_f(sx)},{_f(d['ly'])} {_f(ex)},{_f(d['ly'])} "
                             f"{_f(d['x'])},{_f(d['y'])}'/>"
                             f"<circle cx='{_f(d['x'])}' cy='{_f(d['y'])}' r='4.5'/>"
                             f"<text x='{_f(tx)}' y='{_f(d['ly'] + 4.5)}' "
                             f"text-anchor='{'end' if side == 'l' else 'start'}'>{escape(a.label)}</text>", "ar"))

    # Narrow layout: dots numbered in alphabetical order and a list
    order = sorted(dots, key=lambda d: _sort_key(d["a"].label))
    _separate(order, 2 * NUM_R + 1)
    narrow = []
    for n, d in enumerate(order, 1):
        x, y = d["nx"], d["ny"]
        moved = abs(x - d["x"]) + abs(y - d["y"]) > 1
        narrow.append(link(d["a"], (f"<polyline points='{_f(d['x'])},{_f(d['y'])} {_f(x)},{_f(y)}'/>"
                                    f"<circle class='pin' cx='{_f(d['x'])}' cy='{_f(d['y'])}' r='2'/>" if moved else "")
                           + f"<circle cx='{_f(x)}' cy='{_f(y)}' r='{NUM_R}'/>"
                           f"<text class='num' x='{_f(x)}' y='{_f(y + 3.5)}'>{n}</text>", "ar"))
    items = "".join(f"<li class='c-{d['a'].category}'><a href='{escape(pages[d['a'].category])}#"
                    f"{escape(d['a'].slug)}'>{escape(d['a'].label)}</a></li>" for d in order)

    present = {a.category for a in areas}
    legend = "".join(f"<span class='c-{c}'><i class='dot'></i>{escape(t)}</span>"
                     for c, t in titles.items() if c in present)
    base_svg = "".join(base) + "".join(region_names)
    view_narrow = " ".join(_f(v) for v in sea)
    return (f"<div class='legend'>{legend}</div>"
            f"<svg class='fimap wide' viewBox='0 0 {W} {H}' role='img'>{base_svg}{''.join(wide)}</svg>"
            f"<svg class='fimap narrow' viewBox='{view_narrow}' role='img'>{base_svg}{''.join(narrow)}</svg>"
            f"<ol class='narrow'>{items}</ol>")
