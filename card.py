"""Shareable 24h portfolio card (1200x675). Banknote / copperplate style.

Decor is generated procedurally with Pillow and math (no numpy), cached
per process, and drawn in memory only. Never invents numbers.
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
SCALE = 2  # draw decor (+ optionally the full card) sharp, then downscale

# Paper and ink — cream banknote, dark engraving ink
PAPER = (233, 228, 210)
PAPER_LITE = (238, 233, 216)
INK = (32, 34, 30)
GREEN = (31, 96, 58)
RED = (132, 40, 42)
MUTED = (90, 88, 78)
RULE = (70, 68, 60)

# Layout in 1x pixels
MED_CX, MED_CY = 170, 300
MED_RX, MED_RY = 118, 150
FRAME = 16
INNER = 40

_DECOR: object | None = None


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
) -> bytes | None:
    """Return a 1200x675 PNG, or None if the wallet has no xStocks holdings."""
    if not data or data.get("error"):
        return None
    holdings = [h for h in (data.get("holdings") or []) if h.get("value_usd") is not None]
    if not holdings:
        return None
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        logging.exception("Pillow is not installed; skipping portfolio card")
        return None
    try:
        return _draw(Image, ImageDraw, ImageFont, data, holdings, sample, now)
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
    body = f"{n:.4f}".rstrip("0").rstrip(".")
    return f"{sign}${body}"


def _pct(v) -> str:
    if v is None:
        return "n/a"
    n = float(v)
    sign = "+" if n > 0 else ("−" if n < 0 else "")
    return f"{sign}{abs(n):.2f}%"


def _tone(v) -> tuple[int, int, int]:
    if v is None or v == 0:
        return INK
    return GREEN if v > 0 else RED


# --- procedural engraving (2x, then cached at 1x) --------------------------------

def _ink(a: int) -> tuple[int, int, int, int]:
    return (INK[0], INK[1], INK[2], max(0, min(255, a)))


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
    # Outer and inner rings
    for rad, a, w in (
        (scale * 1.02, alpha, 1),
        (scale * 0.96, int(alpha * 0.75), 1),
        (scale * 0.20, alpha, 1),
        (scale * 0.14, int(alpha * 0.8), 1),
    ):
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=_ink(a), width=w)
    # 5-petal rose + a slightly smaller phase-shifted copy
    draw.line(_rose(cx, cy, scale, 5, 0.62, 0.34, steps), fill=_ink(alpha), width=1)
    draw.line(_rose(cx, cy, scale * 0.86, 5, 0.58, 0.36, steps), fill=_ink(int(alpha * 0.7)), width=1)
    # Closed hypotrochoid (R/r = 5/2) — a classic 5-lobe guilloche, few revolutions
    R, r, d = scale * 0.72, scale * 0.288, scale * 0.30
    draw.line(_hypotrochoid(cx, cy, R, r, d, revs=5, steps=steps), fill=_ink(int(alpha * 0.85)), width=1)
    draw.line(
        _hypotrochoid(cx, cy, R * 0.78, r * 0.78, d * 0.7, revs=5, steps=steps),
        fill=_ink(int(alpha * 0.6)),
        width=1,
    )
    # short radial ticks
    for i in range(16):
        t = 2 * math.pi * i / 16
        x1 = cx + scale * 0.96 * math.cos(t)
        y1 = cy + scale * 0.96 * math.sin(t)
        x2 = cx + scale * 1.08 * math.cos(t)
        y2 = cy + scale * 1.08 * math.sin(t)
        draw.line([(x1, y1), (x2, y2)], fill=_ink(int(alpha * 0.85)), width=1)


def _wavy_rect(draw, box, amp, lobes, steps, alpha, width=1):
    l, t, r, b = box
    # perimeter length roughly
    peri = 2 * ((r - l) + (b - t))
    n = max(steps, int(peri / 3))
    pts = []
    # walk the rectangle, offset along the outward normal by a sine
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
        draw.line(pts, fill=_ink(alpha), width=width)


def _wave_field(draw, w, h, spacing, amp, lam, alpha, phase=0.0, step=5):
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
        draw.line(pts, fill=_ink(alpha), width=1)
        y += spacing
        i += 1


def _ornate_oval(draw, cx, cy, rx, ry, lobes, amp, alpha, width=1, steps=360):
    pts = []
    for i in range(steps + 1):
        t = 2 * math.pi * i / steps
        a = amp * math.sin(lobes * t)
        pts.append((cx + (rx + a) * math.cos(t), cy + (ry + a) * math.sin(t)))
    draw.line(pts, fill=_ink(alpha), width=width)


def _fibers(draw, w, h, n=160):
    rng = random.Random(11)
    for _ in range(n):
        x, y = rng.uniform(0, w), rng.uniform(0, h)
        ang = rng.uniform(-0.4, 0.4) + (0 if rng.random() < 0.7 else math.pi / 2)
        length = rng.uniform(8, 26)
        a = rng.randint(14, 28)
        x2 = x + length * math.cos(ang)
        y2 = y + length * math.sin(ang)
        draw.line([(x, y), (x2, y2)], fill=_ink(a), width=1)


def _engrave_logo(Image, ImageDraw, width: int, height: int):
    """Redraw the gecko as copperplate hatch lines inside an oval, on transparent."""
    if not LOGO_PATH.exists():
        return None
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

    # Slightly curved horizontal hatch — thickness follows darkness
    spacing = 2
    amp = 1.8
    for i, y0 in enumerate(range(0, height, spacing)):
        ph = i * 0.18
        run = None  # (x_start, widths-or-just start)
        x = 0
        while x < width:
            yy = y0 + amp * math.sin(x / 8.5 + ph)
            if inside(x, yy) and dark(x, yy) >= 0.10:
                if run is None:
                    run = x
            else:
                if run is not None:
                    _flush_hatch(draw, run, x - 1, y0, ph, amp, dark)
                    run = None
            x += 1
        if run is not None:
            _flush_hatch(draw, run, width - 1, y0, ph, amp, dark)

    # Cross-hatch only the darkest ink (the arrow, gecko edges)
    spacing2 = 5
    amp2 = 1.6
    for i, y0 in enumerate(range(0, height, spacing2)):
        ph = 1.3 + i * 0.11
        run = None
        x = 0
        while x < width:
            # 35°-ish: shift y as we move x, sampled on a slanted row
            yy = y0 + 0.65 * x / 10.0 + amp2 * math.sin(x / 11.0 + ph)
            if inside(x, yy) and dark(x, yy) >= 0.62:
                if run is None:
                    run = x
            else:
                if run is not None and x - run >= 2:
                    pts = [(xx, y0 + 0.65 * xx / 10.0 + amp2 * math.sin(xx / 11.0 + ph))
                           for xx in range(run, x)]
                    draw.line(pts, fill=_ink(220), width=1)
                run = None
            x += 1

    return canvas


def _flush_hatch(draw, x0, x1, y0, ph, amp, dark_fn):
    if x1 - x0 < 1:
        return
    # split into short strokes so weight can vary
    x = x0
    while x <= x1:
        x2 = min(x1, x + 10)
        mid = (x + x2) / 2.0
        yy_mid = y0 + amp * math.sin(mid / 8.5 + ph)
        d = dark_fn(mid, yy_mid)
        if d >= 0.10:
            pts = [(xx, y0 + amp * math.sin(xx / 8.5 + ph)) for xx in range(x, x2 + 1)]
            w = 2 if d >= 0.70 else 1
            a = 155 + int(90 * min(d, 1.0))
            draw.line(pts, fill=_ink(a), width=w)
        x = x2 + 1


def _build_decor(Image, ImageDraw):
    """Cream paper, guilloche, ornate frame, engraved gecko medallion. Cached."""
    global _DECOR
    if _DECOR is not None:
        return _DECOR

    w, h = W * SCALE, H * SCALE
    paper = Image.new("RGBA", (w, h), PAPER + (255,))
    # slightly lighter central panel, to keep data readable
    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    _wave_field(d, w, h, spacing=8, amp=9, lam=210, alpha=28, phase=0.2, step=6)
    _wave_field(d, w, h, spacing=22, amp=5, lam=340, alpha=16, phase=1.4, step=8)
    _fibers(d, w, h, n=180)
    paper = Image.alpha_composite(paper, ov)

    # Treasury-style seal in the open field to the right of the denomination
    # (kept above the holdings table so figures stay readable)
    seal = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(seal)
    _rosette(sd, 1008 * SCALE, 168 * SCALE, scale=86 * SCALE, alpha=64)
    paper = Image.alpha_composite(paper, seal)

    # Ornate rectangular frame
    fr = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fd = ImageDraw.Draw(fr)
    # outer heavy + inner lines
    for inset, width, alpha in (
        (14 * SCALE, 3, 200),
        (18 * SCALE, 1, 160),
        (22 * SCALE, 1, 120),
        (36 * SCALE, 1, 160),
        (40 * SCALE, 2, 200),
    ):
        fd.rectangle((inset, inset, w - 1 - inset, h - 1 - inset), outline=_ink(alpha), width=width)
    # wavy guilloche band between the two frame groups
    for i, amp in enumerate((3.2 * SCALE, 5.0 * SCALE, 3.2 * SCALE)):
        inset = (26 + i * 3) * SCALE
        _wavy_rect(fd, (inset, inset, w - 1 - inset, h - 1 - inset),
                   amp=amp, lobes=28 + i * 4, steps=900, alpha=90 - i * 12, width=1)
    paper = Image.alpha_composite(paper, fr)

    # Corner rosettes sit on top of the frame, tucked into the border so
    # they don't collide with the holdings table or serial.
    corners = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    cd = ImageDraw.Draw(corners)
    off = 36 * SCALE
    for cx, cy in ((off, off), (w - off, off), (off, h - off), (w - off, h - off)):
        _rosette(cd, cx, cy, scale=28 * SCALE, alpha=170)
    paper = Image.alpha_composite(paper, corners)

    # Medallion: even paper oval, fine contour ground, engraved gecko, ornate rings
    mx, my = MED_CX * SCALE, MED_CY * SCALE
    rx, ry = MED_RX * SCALE, MED_RY * SCALE
    med = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    md = ImageDraw.Draw(med)
    md.ellipse((mx - rx, my - ry, mx + rx, my + ry), fill=PAPER + (255,))
    # Fine even ground (curved horizontals), then clipped to the oval
    ground = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(ground)
    _wave_field(gd, w, h, spacing=5, amp=3.2, lam=70, alpha=40, phase=0.6, step=4)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).ellipse((mx - rx + 2, my - ry + 2, mx + rx - 2, my + ry - 2), fill=255)
    # keep only the oval portion of the ground
    ga = ground.split()[3].point(lambda a: a)
    from PIL import ImageChops
    ground.putalpha(ImageChops.multiply(ga, mask))
    med = Image.alpha_composite(med, ground)
    paper = Image.alpha_composite(paper, med)

    hatch = _engrave_logo(Image, ImageDraw, int(2 * rx * 0.94), int(2 * ry * 0.94))
    if hatch is not None:
        hx, hy = hatch.size
        paper.paste(hatch, (int(mx - hx / 2), int(my - hy / 2)), hatch)

    # Ornate oval frames on top of the portrait
    rings = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rd = ImageDraw.Draw(rings)
    _ornate_oval(rd, mx, my, rx + 2 * SCALE, ry + 2 * SCALE, lobes=14, amp=3.5 * SCALE, alpha=200, width=2, steps=420)
    _ornate_oval(rd, mx, my, rx + 8 * SCALE, ry + 8 * SCALE, lobes=18, amp=4.5 * SCALE, alpha=160, width=1, steps=460)
    _ornate_oval(rd, mx, my, rx - 5 * SCALE, ry - 5 * SCALE, lobes=1, amp=0, alpha=170, width=1, steps=320)
    _ornate_oval(rd, mx, my, rx + 14 * SCALE, ry + 14 * SCALE, lobes=22, amp=3.0 * SCALE, alpha=110, width=1, steps=500)
    # small pearl ticks around the oval
    for i in range(48):
        t = 2 * math.pi * i / 48
        r1, r2 = (rx + 8 * SCALE, ry + 8 * SCALE), (rx + 13 * SCALE, ry + 13 * SCALE)
        x1 = mx + r1[0] * math.cos(t)
        y1 = my + r1[1] * math.sin(t)
        x2 = mx + r2[0] * math.cos(t)
        y2 = my + r2[1] * math.sin(t)
        rd.line([(x1, y1), (x2, y2)], fill=_ink(150), width=1)
    paper = Image.alpha_composite(paper, rings)

    rgb = paper.convert("RGB").resize((W, H), Image.Resampling.LANCZOS)
    _DECOR = rgb
    return rgb


def _draw(Image, ImageDraw, ImageFont, data: dict, holdings: list, sample: bool, now: datetime | None) -> bytes:
    when = now or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    else:
        when = when.astimezone(timezone.utc)
    stamp = when.strftime("%d %b %Y %H:%M UTC")

    img = _build_decor(Image, ImageDraw).copy()
    draw = ImageDraw.Draw(img)

    total = data.get("total_value_usd")
    if total is None:
        total = sum(h["value_usd"] for h in holdings)
    d_usd, d_pct = change_24h(holdings, data)

    def _tracked(xy, text, font, fill, anchor="lt", tracking=2.6):
        widths = [draw.textlength(ch, font=font) for ch in text]
        total = sum(widths) + tracking * (len(text) - 1)
        x, y = xy
        if "r" in anchor:
            x -= total
        for ch, tw in zip(text, widths):
            draw.text((x, y), ch, font=font, fill=fill, anchor="lt" if "t" in anchor else "lm")
            x += tw + tracking

    # Header: bank name left, serial right
    name_font = _font(ImageFont, 15, serif=True, bold=True)
    serial_font = _font(ImageFont, 15, bold=False, serif=False)
    _tracked((70, 28), "STOCKGECKO", name_font, INK, anchor="lt", tracking=3.2)
    addr = short_address(str(data.get("address") or ""))
    if addr:
        serial = f"No.  {addr}"
        draw.text((W - 70, 28), serial, font=serial_font, fill=INK, anchor="rt")

    # Title + denomination to the right of the medallion
    tx = 330
    title_font = _font(ImageFont, 28, serif=True, italic=True)
    draw.text((tx, 88), "My xStocks", font=title_font, fill=INK, anchor="lt")

    denom_font = _font(ImageFont, 78, serif=True, bold=True)
    draw.text((tx, 118), _usd(total), font=denom_font, fill=INK, anchor="lt")

    lab_font = _font(ImageFont, 14, serif=True, italic=True)
    chg_font = _font(ImageFont, 28, serif=True, bold=True)
    pct_font = _font(ImageFont, 24, serif=True, bold=True)
    draw.text((tx, 214), "24h", font=lab_font, fill=MUTED, anchor="lt")
    chg_color = _tone(d_usd if d_usd is not None else d_pct)
    draw.text((tx + 42, 206), _usd(d_usd, signed=True), font=chg_font, fill=chg_color, anchor="lt")
    # percent to the right of the dollar change
    dx = tx + 42 + draw.textlength(_usd(d_usd, signed=True), font=chg_font) + 18
    draw.text((dx, 208), _pct(d_pct), font=pct_font, fill=chg_color, anchor="lt")

    if sample:
        badge_font = _font(ImageFont, 13, serif=True, bold=True)
        label = "SAMPLE"
        tw = draw.textlength(label, font=badge_font)
        bx, by = W - INNER - tw - 28, 48
        draw.rounded_rectangle((bx, by, bx + tw + 16, by + 22), radius=3, outline=INK, width=1)
        draw.text((bx + 8, by + 11), label, font=badge_font, fill=INK, anchor="lm")

    # Holdings ledger, right of the medallion, under the denomination
    top = holdings[:5]
    table_top, table_bot = 268, H - 70
    left, right = 330, W - INNER - 8
    # double rule at the top of the ledger
    draw.line((left, table_top, right, table_top), fill=RULE, width=2)
    draw.line((left, table_top + 4, right, table_top + 4), fill=RULE, width=1)
    head_font = _font(ImageFont, 12, serif=True, italic=True)
    draw.text((left, table_top + 16), "Holdings", font=head_font, fill=MUTED, anchor="lm")
    draw.text((right - 170, table_top + 16), "Value", font=head_font, fill=MUTED, anchor="rm")
    draw.text((right, table_top + 16), "24h", font=head_font, fill=MUTED, anchor="rm")
    draw.line((left, table_top + 28, right, table_top + 28), fill=RULE, width=1)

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
            draw.line((left, yline, right, yline), fill=(180, 175, 160), width=1)
        ticker = str(hdg.get("ticker") or "—")
        draw.text((left, cy), ticker, font=row_name, fill=INK, anchor="lm")
        draw.text((right - 170, cy), _usd(hdg.get("value_usd")), font=row_val, fill=INK, anchor="rm")
        p = hdg.get("change_24h_pct")
        draw.text((right, cy), _pct(p), font=row_pct, fill=_tone(p), anchor="rm")
    draw.line((left, table_bot, right, table_bot), fill=RULE, width=1)
    draw.line((left, table_bot + 3, right, table_bot + 3), fill=RULE, width=2)

    foot = _font(ImageFont, 13, serif=True, italic=True)
    footer_y = H - 28
    draw.text((INNER + 8, footer_y), "Prices: CoinGecko • t.me/stockgecko_bot",
              font=foot, fill=MUTED, anchor="lm")
    draw.text((W - INNER - 8, footer_y), stamp, font=foot, fill=MUTED, anchor="rm")

    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()
