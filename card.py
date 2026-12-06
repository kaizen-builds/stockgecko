"""Shareable 24h portfolio card (1200x675). Banknote / copperplate style.

Decor is generated procedurally with Pillow and math (no numpy), cached
per process and colorway, and drawn in memory only. Never invents numbers.
"""
from __future__ import annotations

import io
import logging
import math
import random
from datetime import datetime, timezone
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"
LOGO_PATH = ASSETS / "logo.png"
FONT_DIR = ASSETS / "fonts"
_DEJAVU = Path("/usr/share/fonts/truetype/dejavu")
_LIBERATION = Path("/usr/share/fonts/truetype/liberation")

W, H = 1200, 675
SCALE = 2  # draw decor sharp, then downscale

# Layout in 1x pixels
MED_CX, MED_CY = 170, 300
MED_RX, MED_RY = 118, 150
FRAME = 16
INNER = 40  # inner frame inset; text stays inside this with extra padding

# Brand colorways. "emerald" (greenback + gold) is the default the bot sends.
# "navy" remains available via colorway="navy".
THEMES: dict[str, dict] = {
    "navy": {
        "paper": (27, 16, 80),       # #1B1050
        "paper_lite": (48, 32, 118),
        "ink": (255, 225, 77),       # #FFE14D
        "ink2": (255, 194, 26),      # #FFC21A
        "gecko": (14, 159, 90),      # #0E9F5A
        "text": (255, 248, 230),
        "denom": (255, 225, 77),
        "muted": (210, 190, 120),
        "rule": (212, 170, 50),
        "rowline": (92, 72, 150),
        "green": (46, 208, 128),  # brighter than the gecko so 24h type pops on navy
        "red": (255, 107, 90),
        "wave0": 44,
        "wave1": 24,
        "seal": 86,
    },
    "emerald": {
        "paper": (11, 54, 40),
        "paper_lite": (18, 78, 58),
        "ink": (255, 225, 77),
        "ink2": (255, 194, 26),
        "gecko": (255, 225, 77),     # gold gecko on green paper
        "text": (255, 248, 230),
        "denom": (255, 225, 77),
        "muted": (210, 195, 130),
        "rule": (212, 170, 50),
        "rowline": (40, 96, 72),
        "green": (90, 220, 150),     # lighter than the paper
        "red": (255, 107, 90),
        "wave0": 44,
        "wave1": 24,
        "seal": 86,
    },
}

_CURRENT: dict = THEMES["emerald"]
_DECOR: dict[str, object] = {}


def short_address(addr: str) -> str:
    a = (addr or "").strip()
    if len(a) <= 10:
        return a
    return f"{a[:4]}…{a[-4:]}"


def change_24h(holdings: list, data: dict | None = None) -> tuple[float | None, float | None]:
    """Portfolio 24h dollar and percent change from CoinGecko 24h percentages.

    Holdings without a 24h percent are skipped. Returns (None, None) if it
    cannot be computed. This is not lifetime PnL — there is no cost basis.
    If data already has change_24h_usd and change_24h_pct (from the full
    portfolio), those win so a top-5-only view stays accurate.
    """
    if data is not None:
        d_usd, d_pct = data.get("change_24h_usd"), data.get("change_24h_pct")
        if d_usd is not None and d_pct is not None:
            return float(d_usd), float(d_pct)
    now = 0.0
    past = 0.0
    any_ = False
    for h in holdings or []:
        v = h.get("value_usd")
        p = h.get("change_24h_pct")
        if v is None or p is None:
            continue
        denom = 1.0 + (p / 100.0)
        if denom <= 0:
            continue
        any_ = True
        now += float(v)
        past += float(v) / denom
    if not any_ or past <= 0:
        return None, None
    delta = now - past
    return delta, (delta / past) * 100.0


def render_portfolio_card(
    data: dict,
    *,
    sample: bool = False,
    now: datetime | None = None,
    colorway: str = "emerald",
) -> bytes | None:
    """Return a 1200x675 PNG, or None if the wallet has no xStocks holdings."""
    if not data or data.get("error"):
        return None
    holdings = [h for h in (data.get("holdings") or []) if h.get("value_usd") is not None]
    if not holdings:
        return None
    if colorway not in THEMES:
        colorway = "emerald"
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        logging.exception("Pillow is not installed; skipping portfolio card")
        return None
    try:
        return _draw(Image, ImageDraw, ImageFont, data, holdings, sample, now, colorway)
    except Exception:
        logging.exception("portfolio card render failed")
        return None


def _font(ImageFont, size: int, *, bold: bool = False, italic: bool = False, serif: bool = False):
    size = max(1, int(round(size)))
    paths: list[Path] = []
    if serif:
        if italic:
            paths.append(FONT_DIR / "PlayfairDisplay-Italic.ttf")
        paths.append(FONT_DIR / ("PlayfairDisplay-Bold.ttf" if bold else "PlayfairDisplay-Regular.ttf"))
        paths.append(_DEJAVU / ("DejaVuSerif-Bold.ttf" if bold else "DejaVuSerif.ttf"))
        paths.append(_LIBERATION / ("LiberationSerif-Bold.ttf" if bold else "LiberationSerif-Regular.ttf"))
    else:
        paths.append(FONT_DIR / ("Inter-Bold.ttf" if bold else "Inter-Regular.ttf"))
        paths.append(_DEJAVU / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"))
    for p in paths:
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _usd(v, *, signed: bool = False) -> str:
    if v is None:
        return "n/a"
    n = float(v)
    sign = ""
    if signed:
        if n > 0:
            sign = "+"
        elif n < 0:
            sign = "−"
        n = abs(n)
    if n >= 1_000_000_000:
        return f"{sign}${n / 1_000_000_000:,.2f}B"
    if n >= 1_000_000:
        return f"{sign}${n / 1_000_000:,.2f}M"
    if n >= 1:
        return f"{sign}${n:,.2f}"
    if n == 0 or n >= 0.01:
        return f"{sign}${n:,.2f}"  # $0.00, $0.35
    body = f"{n:.4f}".rstrip("0").rstrip(".")
    return f"{sign}${body}"


def _pct(v) -> str:
    if v is None:
        return "n/a"
    n = float(v)
    sign = "+" if n > 0 else ("−" if n < 0 else "")
    return f"{sign}{abs(n):.2f}%"


def _tone(v) -> tuple[int, int, int]:
    pal = _CURRENT
    if v is None or v == 0:
        return pal["text"]
    return pal["green"] if v > 0 else pal["red"]


# --- procedural engraving (2x, then cached at 1x) --------------------------------

def _ink(a: int, rgb: tuple[int, int, int] | None = None) -> tuple[int, int, int, int]:
    c = rgb or _CURRENT["ink"]
    return (c[0], c[1], c[2], max(0, min(255, a)))


def _hypotrochoid(cx, cy, R, r, d, revs, steps):
    pts = []
    tmax = 2.0 * math.pi * revs
    k = (R - r) / r if r else 0.0
    for i in range(steps + 1):
        t = tmax * i / steps
        x = cx + (R - r) * math.cos(t) + d * math.cos(k * t)
        y = cy + (R - r) * math.sin(t) - d * math.sin(k * t)
        pts.append((x, y))
    return pts


def _rose(cx, cy, scale, petals, a, b, steps=360):
    """Closed rhodonea (rose) curve."""
    pts = []
    for i in range(steps + 1):
        t = 2 * math.pi * i / steps
        r = scale * (a + b * math.cos(petals * t))
        pts.append((cx + r * math.cos(t), cy + r * math.sin(t)))
    return pts


def _rosette(draw, cx, cy, scale, alpha=140, rings=3):
    """A tight engine-turned flower: a few closed curves, not a scribble."""
    steps = max(280, int(10 * scale))
    gold = _CURRENT["ink"]
    gold2 = _CURRENT["ink2"]
    for rad, a, w, col in (
        (scale * 1.02, alpha, 1, gold2),
        (scale * 0.96, int(alpha * 0.75), 1, gold),
        (scale * 0.20, alpha, 1, gold2),
        (scale * 0.14, int(alpha * 0.8), 1, gold),
    ):
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=_ink(a, col), width=w)
    draw.line(_rose(cx, cy, scale, 5, 0.62, 0.34, steps), fill=_ink(alpha, gold), width=1)
    draw.line(_rose(cx, cy, scale * 0.86, 5, 0.58, 0.36, steps), fill=_ink(int(alpha * 0.7), gold2), width=1)
    R, r, d = scale * 0.72, scale * 0.288, scale * 0.30
    draw.line(_hypotrochoid(cx, cy, R, r, d, revs=5, steps=steps), fill=_ink(int(alpha * 0.85), gold), width=1)
    draw.line(
        _hypotrochoid(cx, cy, R * 0.78, r * 0.78, d * 0.7, revs=5, steps=steps),
        fill=_ink(int(alpha * 0.6), gold2),
        width=1,
    )
    for i in range(16):
        t = 2 * math.pi * i / 16
        x1 = cx + scale * 0.96 * math.cos(t)
        y1 = cy + scale * 0.96 * math.sin(t)
        x2 = cx + scale * 1.08 * math.cos(t)
        y2 = cy + scale * 1.08 * math.sin(t)
        draw.line([(x1, y1), (x2, y2)], fill=_ink(int(alpha * 0.85), gold2), width=1)


def _wavy_rect(draw, box, amp, lobes, steps, alpha, width=1, rgb=None):
    l, t, r, b = box
    peri = 2 * ((r - l) + (b - t))
    n = max(steps, int(peri / 3))
    pts = []
    segs = [
        ((l, t), (r, t), (0, -1)),
        ((r, t), (r, b), (1, 0)),
        ((r, b), (l, b), (0, 1)),
        ((l, b), (l, t), (-1, 0)),
    ]
    dist = 0.0
    for (x0, y0), (x1, y1), (nx, ny) in segs:
        length = math.hypot(x1 - x0, y1 - y0)
        k = max(2, int(n * length / peri))
        for i in range(k):
            u = i / k
            x = x0 + (x1 - x0) * u
            y = y0 + (y1 - y0) * u
            off = amp * math.sin(2 * math.pi * lobes * (dist + length * u) / max(peri, 1))
            pts.append((x + nx * off, y + ny * off))
        dist += length
    if pts:
        pts.append(pts[0])
        draw.line(pts, fill=_ink(alpha, rgb), width=width)


def _wave_field(draw, w, h, spacing, amp, lam, alpha, phase=0.0, step=5, rgb=None):
    y = -amp - 2.0
    i = 0
    while y < h + amp + 2:
        ph = phase + i * 0.37
        pts = []
        x = 0
        while x <= w:
            yy = y + amp * math.sin((x / lam) * 2 * math.pi + ph)
            yy += 0.28 * amp * math.sin((x / (lam * 0.41)) * 2 * math.pi + ph * 1.6)
            pts.append((x, yy))
            x += step
        draw.line(pts, fill=_ink(alpha, rgb), width=1)
        y += spacing
        i += 1


def _ornate_oval(draw, cx, cy, rx, ry, lobes, amp, alpha, width=1, steps=360, rgb=None):
    pts = []
    for i in range(steps + 1):
        t = 2 * math.pi * i / steps
        a = amp * math.sin(lobes * t)
        pts.append((cx + (rx + a) * math.cos(t), cy + (ry + a) * math.sin(t)))
    draw.line(pts, fill=_ink(alpha, rgb), width=width)


def _fibers(draw, w, h, n=160):
    rng = random.Random(11)
    gold = _CURRENT["ink"]
    gold2 = _CURRENT["ink2"]
    for _ in range(n):
        x, y = rng.uniform(0, w), rng.uniform(0, h)
        ang = rng.uniform(-0.4, 0.4) + (0 if rng.random() < 0.7 else math.pi / 2)
        length = rng.uniform(8, 26)
        a = rng.randint(28, 52)
        col = gold if rng.random() < 0.6 else gold2
        x2 = x + length * math.cos(ang)
        y2 = y + length * math.sin(ang)
        draw.line([(x, y), (x2, y2)], fill=_ink(a, col), width=1)


def _paper_gradient(Image, w: int, h: int, c0: tuple, c1: tuple):
    """Fast vertical gradient (1-pixel column, resized)."""
    col = Image.new("RGB", (1, h))
    px = col.load()
    for y in range(h):
        t = y / max(h - 1, 1)
        px[0, y] = tuple(int(a + (b - a) * t) for a, b in zip(c0, c1))
    return col.resize((w, h), Image.Resampling.BILINEAR).convert("RGBA")


def _engrave_logo(Image, ImageDraw, width: int, height: int, rgb=None):
    """Redraw the gecko as copperplate hatch lines inside an oval, on transparent."""
    if not LOGO_PATH.exists():
        return None
    rgb = rgb or _CURRENT["gecko"]
    side = int(min(width, height) * 0.96)
    src = Image.open(LOGO_PATH).convert("RGB").resize((side, side), Image.Resampling.LANCZOS)
    lum = src.convert("L")
    lp = lum.load()
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    ox = (width - side) // 2
    oy = (height - side) // 2
    cx, cy = width / 2.0, height / 2.0
    rx, ry = width / 2.0 - 1.5, height / 2.0 - 1.5

    def inside(x, y) -> bool:
        return ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1.0

    def dark(x, y) -> float:
        lx, ly = int(x) - ox, int(y) - oy
        if lx < 0 or ly < 0 or lx >= side or ly >= side:
            return 0.0
        v = lp[lx, ly]
        if v >= 208:
            return 0.0
        if v <= 36:
            return 1.0
        return (208 - v) / (208 - 36)

    spacing = 2
    amp = 1.8
    for i, y0 in enumerate(range(0, height, spacing)):
        ph = i * 0.18
        run = None
        x = 0
        while x < width:
            yy = y0 + amp * math.sin(x / 8.5 + ph)
            if inside(x, yy) and dark(x, yy) >= 0.10:
                if run is None:
                    run = x
            else:
                if run is not None:
                    _flush_hatch(draw, run, x - 1, y0, ph, amp, dark, rgb)
                    run = None
            x += 1
        if run is not None:
            _flush_hatch(draw, run, width - 1, y0, ph, amp, dark, rgb)

    spacing2 = 5
    amp2 = 1.6
    for i, y0 in enumerate(range(0, height, spacing2)):
        ph = 1.3 + i * 0.11
        run = None
        x = 0
        while x < width:
            yy = y0 + 0.65 * x / 10.0 + amp2 * math.sin(x / 11.0 + ph)
            if inside(x, yy) and dark(x, yy) >= 0.62:
                if run is None:
                    run = x
            else:
                if run is not None and x - run >= 2:
                    pts = [(xx, y0 + 0.65 * xx / 10.0 + amp2 * math.sin(xx / 11.0 + ph))
                           for xx in range(run, x)]
                    draw.line(pts, fill=_ink(230, rgb), width=1)
                run = None
            x += 1

    return canvas


def _flush_hatch(draw, x0, x1, y0, ph, amp, dark_fn, rgb):
    if x1 - x0 < 1:
        return
    x = x0
    while x <= x1:
        x2 = min(x1, x + 10)
        mid = (x + x2) / 2.0
        yy_mid = y0 + amp * math.sin(mid / 8.5 + ph)
        d = dark_fn(mid, yy_mid)
        if d >= 0.10:
            pts = [(xx, y0 + amp * math.sin(xx / 8.5 + ph)) for xx in range(x, x2 + 1)]
            w = 2 if d >= 0.70 else 1
            a = 200 + int(55 * min(d, 1.0))
            draw.line(pts, fill=_ink(a, rgb), width=w)
        x = x2 + 1


def _build_decor(Image, ImageDraw, colorway: str):
    """Themed paper, guilloche, ornate frame, engraved gecko medallion. Cached."""
    cached = _DECOR.get(colorway)
    if cached is not None:
        return cached

    pal = THEMES[colorway]
    global _CURRENT
    _CURRENT = pal

    w, h = W * SCALE, H * SCALE
    paper = _paper_gradient(Image, w, h, pal["paper"], pal["paper_lite"])
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    _wave_field(d, w, h, spacing=8, amp=9, lam=210, alpha=pal["wave0"], phase=0.2, step=6,
                rgb=pal["ink"])
    _wave_field(d, w, h, spacing=22, amp=5, lam=340, alpha=pal["wave1"], phase=1.4, step=8,
                rgb=pal["ink2"])
    _fibers(d, w, h, n=180)
    paper = Image.alpha_composite(paper, ov)

    # Treasury-style seal in the open field to the right of the denomination
    seal = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(seal)
    _rosette(sd, 1008 * SCALE, 168 * SCALE, scale=86 * SCALE, alpha=pal["seal"])
    paper = Image.alpha_composite(paper, seal)

    # Ornate rectangular frame (gold)
    fr = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fd = ImageDraw.Draw(fr)
    for inset, width, alpha, col in (
        (14 * SCALE, 3, 230, pal["ink2"]),
        (18 * SCALE, 1, 190, pal["ink"]),
        (22 * SCALE, 1, 140, pal["ink2"]),
        (36 * SCALE, 1, 190, pal["ink"]),
        (40 * SCALE, 2, 230, pal["ink2"]),
    ):
        fd.rectangle((inset, inset, w - 1 - inset, h - 1 - inset), outline=_ink(alpha, col), width=width)
    for i, amp in enumerate((3.2 * SCALE, 5.0 * SCALE, 3.2 * SCALE)):
        inset = (26 + i * 3) * SCALE
        col = pal["ink"] if i % 2 == 0 else pal["ink2"]
        _wavy_rect(fd, (inset, inset, w - 1 - inset, h - 1 - inset),
                   amp=amp, lobes=28 + i * 4, steps=900, alpha=130 - i * 14, width=1, rgb=col)
    paper = Image.alpha_composite(paper, fr)

    # Corner rosettes sit on top of the frame, tucked into the border
    corners = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    cd = ImageDraw.Draw(corners)
    off = 36 * SCALE
    for cx, cy in ((off, off), (w - off, off), (off, h - off), (w - off, h - off)):
        _rosette(cd, cx, cy, scale=28 * SCALE, alpha=200)
    paper = Image.alpha_composite(paper, corners)

    # Medallion: slightly lifted paper oval, fine gold ground, engraved gecko, gold rings
    mx, my = MED_CX * SCALE, MED_CY * SCALE
    rx, ry = MED_RX * SCALE, MED_RY * SCALE
    med = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    md = ImageDraw.Draw(med)
    md.ellipse((mx - rx, my - ry, mx + rx, my + ry), fill=pal["paper_lite"] + (255,))
    ground = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(ground)
    _wave_field(gd, w, h, spacing=5, amp=3.2, lam=70, alpha=55, phase=0.6, step=4, rgb=pal["ink"])
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).ellipse((mx - rx + 2, my - ry + 2, mx + rx - 2, my + ry - 2), fill=255)
    ga = ground.split()[3].point(lambda a: a)
    from PIL import ImageChops
    ground.putalpha(ImageChops.multiply(ga, mask))
    med = Image.alpha_composite(med, ground)
    paper = Image.alpha_composite(paper, med)

    hatch = _engrave_logo(Image, ImageDraw, int(2 * rx * 0.94), int(2 * ry * 0.94), rgb=pal["gecko"])
    if hatch is not None:
        hx, hy = hatch.size
        paper.paste(hatch, (int(mx - hx / 2), int(my - hy / 2)), hatch)

    rings = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rings)
    gold, gold2 = pal["ink"], pal["ink2"]
    _ornate_oval(rd, mx, my, rx + 2 * SCALE, ry + 2 * SCALE, lobes=14, amp=3.5 * SCALE,
                 alpha=230, width=2, steps=420, rgb=gold2)
    _ornate_oval(rd, mx, my, rx + 8 * SCALE, ry + 8 * SCALE, lobes=18, amp=4.5 * SCALE,
                 alpha=190, width=1, steps=460, rgb=gold)
    _ornate_oval(rd, mx, my, rx - 5 * SCALE, ry - 5 * SCALE, lobes=1, amp=0,
                 alpha=200, width=1, steps=320, rgb=gold2)
    _ornate_oval(rd, mx, my, rx + 14 * SCALE, ry + 14 * SCALE, lobes=22, amp=3.0 * SCALE,
                 alpha=140, width=1, steps=500, rgb=gold)
    for i in range(48):
        t = 2 * math.pi * i / 48
        r1, r2 = (rx + 8 * SCALE, ry + 8 * SCALE), (rx + 13 * SCALE, ry + 13 * SCALE)
        x1 = mx + r1[0] * math.cos(t)
        y1 = my + r1[1] * math.sin(t)
        x2 = mx + r2[0] * math.cos(t)
        y2 = my + r2[1] * math.sin(t)
        rd.line([(x1, y1), (x2, y2)], fill=_ink(200, gold2), width=1)
    paper = Image.alpha_composite(paper, rings)

    rgb = paper.convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    _DECOR[colorway] = rgb
    return rgb


def _draw(Image, ImageDraw, ImageFont, data: dict, holdings: list, sample: bool,
          now: datetime | None, colorway: str) -> bytes:
    global _CURRENT
    _CURRENT = THEMES[colorway]
    pal = _CURRENT

    when = now or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    else:
        when = when.astimezone(timezone.utc)
    stamp = when.strftime("%d %b %Y %H:%M UTC")

    img = _build_decor(Image, ImageDraw, colorway).copy()
    draw = ImageDraw.Draw(img)

    total = data.get("total_value_usd")
    if total is None:
        total = sum(h["value_usd"] for h in holdings)
    d_usd, d_pct = change_24h(holdings, data)
    head_label, col_label, row_key = data.get("head_label", "24h"), data.get("col_label", "24h"), data.get("row_key", "change_24h_pct")
    if "head_usd" in data:  # P&L cards pass their own headline numbers
        d_usd, d_pct = data["head_usd"], data.get("head_pct")

    def _tracked(xy, text, font, fill, anchor="lt", tracking=2.6):
        widths = [draw.textlength(ch, font=font) for ch in text]
        total_w = sum(widths) + tracking * (len(text) - 1)
        x, y = xy
        if "r" in anchor:
            x -= total_w
        for ch, tw in zip(text, widths):
            draw.text((x, y), ch, font=font, fill=fill, anchor="lt" if "t" in anchor else "lm")
            x += tw + tracking

    # Header sits inside the inner frame (inset 40) with padding — not on the border
    name_font = _font(ImageFont, 15, serif=True, bold=True)
    serial_font = _font(ImageFont, 15, bold=False, serif=False)
    _tracked((70, 52), "STOCKGECKO", name_font, pal["ink"], anchor="lt", tracking=3.2)
    addr = short_address(str(data.get("address") or ""))
    if addr and not data.get("badge"):  # a badge (e.g. PRACTICE) takes that corner
        serial = f"No.  {addr}"
        draw.text((W - 70, 52), serial, font=serial_font, fill=pal["ink"], anchor="rt")

    # Title + denomination to the right of the medallion
    tx = 330
    title_font = _font(ImageFont, 28, serif=True, italic=True)
    draw.text((tx, 96), data.get("title", "My xStocks"), font=title_font, fill=pal["text"], anchor="lt")

    denom_font = _font(ImageFont, 78, serif=True, bold=True)
    draw.text((tx, 124), _usd(total), font=denom_font, fill=pal["denom"], anchor="lt")

    lab_font = _font(ImageFont, 14, serif=True, italic=True)
    chg_font = _font(ImageFont, 28, serif=True, bold=True)
    pct_font = _font(ImageFont, 24, serif=True, bold=True)
    draw.text((tx, 220), head_label, font=lab_font, fill=pal["muted"], anchor="lt")
    chg_color = _tone(d_usd if d_usd is not None else d_pct)
    lx = tx + max(42, draw.textlength(head_label, font=lab_font) + 12)
    draw.text((lx, 212), _usd(d_usd, signed=True), font=chg_font, fill=chg_color, anchor="lt")
    dx = lx + draw.textlength(_usd(d_usd, signed=True), font=chg_font) + 18
    draw.text((dx, 214), _pct(d_pct), font=pct_font, fill=chg_color, anchor="lt")

    if sample or data.get("badge"):
        badge_font = _font(ImageFont, 13, serif=True, bold=True)
        label = "SAMPLE" if sample else data["badge"]
        tw = draw.textlength(label, font=badge_font)
        bx, by = W - INNER - tw - 28, 52
        draw.rounded_rectangle((bx, by, bx + tw + 16, by + 22), radius=3, outline=pal["ink"], width=1)
        draw.text((bx + 8, by + 11), label, font=badge_font, fill=pal["ink"], anchor="lm")

    # Holdings ledger
    top = holdings[:5]
    table_top, table_bot = 276, H - 88
    left, right = 330, W - INNER - 8
    draw.line((left, table_top, right, table_top), fill=pal["rule"], width=2)
    draw.line((left, table_top + 4, right, table_top + 4), fill=pal["rule"], width=1)
    head_font = _font(ImageFont, 12, serif=True, italic=True)
    draw.text((left, table_top + 16), "Holdings", font=head_font, fill=pal["muted"], anchor="lm")
    draw.text((right - 170, table_top + 16), "Value", font=head_font, fill=pal["muted"], anchor="rm")
    draw.text((right, table_top + 16), col_label, font=head_font, fill=pal["muted"], anchor="rm")
    draw.line((left, table_top + 28, right, table_top + 28), fill=pal["rule"], width=1)

    row_name = _font(ImageFont, 22, serif=True, bold=True)
    row_val = _font(ImageFont, 18, bold=False, serif=False)
    row_pct = _font(ImageFont, 18, serif=True, bold=True)
    body_top, body_bot = table_top + 32, table_bot - 8
    n = max(len(top), 1)
    row_h = (body_bot - body_top) / n
    for i, hdg in enumerate(top):
        cy = body_top + row_h * (i + 0.5)
        if i:
            yline = body_top + row_h * i
            draw.line((left, yline, right, yline), fill=pal["rowline"], width=1)
        ticker = str(hdg.get("ticker") or "—")
        draw.text((left, cy), ticker, font=row_name, fill=pal["text"], anchor="lm")
        draw.text((right - 170, cy), _usd(hdg.get("value_usd")), font=row_val, fill=pal["text"], anchor="rm")
        p = hdg.get(row_key)
        draw.text((right, cy), _pct(p), font=row_pct, fill=_tone(p), anchor="rm")
    draw.line((left, table_bot, right, table_bot), fill=pal["rule"], width=1)
    draw.line((left, table_bot + 3, right, table_bot + 3), fill=pal["rule"], width=2)

    # Footer inside the inner frame, with padding (inner inset is 40px)
    foot = _font(ImageFont, 13, serif=True, italic=True)
    footer_y = H - 56
    draw.text((70, footer_y), "Prices: CoinGecko • t.me/stockgecko_bot",
              font=foot, fill=pal["muted"], anchor="lm")
    draw.text((W - 70, footer_y), stamp, font=foot, fill=pal["muted"], anchor="rm")

    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()
