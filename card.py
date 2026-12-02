"""Shareable 24h portfolio card (1200x675). In-memory PNG; never invents numbers."""
from __future__ import annotations

import io
import logging
from datetime import datetime, timezone
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"
LOGO_PATH = ASSETS / "logo.png"
FONT_DIR = ASSETS / "fonts"

W, H = 1200, 675
NAVY = (27, 16, 80)
PANEL = (36, 24, 110)
YELLOW_A = (255, 225, 77)  # #FFE14D
YELLOW_B = (255, 194, 26)  # #FFC21A
GREEN = (14, 159, 90)  # #0E9F5A
RED = (226, 59, 74)  # #E23B4A
WHITE = (255, 255, 255)
MUTED = (168, 160, 204)
LABEL = (196, 188, 220)
FOOTER = (140, 132, 184)
NAVY_TEXT = (27, 16, 80)
_DEJAVU = Path("/usr/share/fonts/truetype/dejavu")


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


def _font(ImageFont, size: int, bold: bool = False):
    names = ("Inter-Bold.ttf", "Inter-Regular.ttf") if bold else ("Inter-Regular.ttf",)
    paths = [FONT_DIR / n for n in names]
    if bold:
        paths.append(_DEJAVU / "DejaVuSans-Bold.ttf")
    else:
        paths.append(_DEJAVU / "DejaVuSans.ttf")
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
        return LABEL
    return GREEN if v > 0 else RED


def _gradient_bar(Image, width: int, height: int):
    bar = Image.new("RGB", (width, height), YELLOW_A)
    px = bar.load()
    for x in range(width):
        t = x / max(width - 1, 1)
        c = tuple(int(a + (b - a) * t) for a, b in zip(YELLOW_A, YELLOW_B))
        for y in range(height):
            px[x, y] = c
    return bar


def _rounded_logo(Image, ImageDraw, size: int, radius: int):
    if not LOGO_PATH.exists():
        return None
    im = Image.open(LOGO_PATH).convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(im, (0, 0))
    out.putalpha(mask)
    return out


def _draw(Image, ImageDraw, ImageFont, data: dict, holdings: list, sample: bool, now: datetime | None) -> bytes:
    when = now or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    else:
        when = when.astimezone(timezone.utc)
    stamp = when.strftime("%d %b %Y %H:%M UTC")

    img = Image.new("RGB", (W, H), NAVY)
    img.paste(_gradient_bar(Image, W, 10), (0, 0))
    img.paste(_gradient_bar(Image, W, 8), (0, H - 8))
    draw = ImageDraw.Draw(img)

    pad = 56
    logo_size = 88
    logo = _rounded_logo(Image, ImageDraw, logo_size, 18)
    logo_x, logo_y = pad, 36
    if logo is not None:
        img.paste(logo, (logo_x, logo_y), logo)

    title_font = _font(ImageFont, 42, bold=True)
    title_x = logo_x + logo_size + 22 if logo is not None else pad
    title_cy = logo_y + logo_size / 2
    draw.text((title_x, title_cy), "My xStocks", font=title_font, fill=WHITE, anchor="lm")

    addr_font = _font(ImageFont, 22, bold=False)
    addr = short_address(str(data.get("address") or ""))
    if addr:
        draw.text((W - pad, title_cy), addr, font=addr_font, fill=MUTED, anchor="rm")

    if sample:
        badge_font = _font(ImageFont, 16, bold=True)
        label = "SAMPLE"
        tw = draw.textlength(label, font=badge_font)
        bx = W - pad - tw - 28
        by = 18
        draw.rounded_rectangle((bx, by, bx + tw + 20, by + 28), radius=6, fill=YELLOW_A)
        draw.text((bx + 10, by + 14), label, font=badge_font, fill=NAVY_TEXT, anchor="lm")

    # Totals
    total = data.get("total_value_usd")
    if total is None:
        total = sum(h["value_usd"] for h in holdings)
    d_usd, d_pct = change_24h(holdings, data)

    label_font = _font(ImageFont, 16, bold=True)
    value_font = _font(ImageFont, 64, bold=True)
    chg_font = _font(ImageFont, 32, bold=True)
    chg_sub = _font(ImageFont, 22, bold=True)

    y_lab = 156
    draw.text((pad, y_lab), "TOTAL VALUE", font=label_font, fill=MUTED, anchor="lt")
    draw.text((pad, y_lab + 28), _usd(total), font=value_font, fill=WHITE, anchor="lt")

    # 24h block, right-aligned — label makes clear this is not lifetime PnL
    draw.text((W - pad, y_lab), "24h", font=label_font, fill=MUTED, anchor="rt")
    chg_color = _tone(d_usd if d_usd is not None else d_pct)
    draw.text((W - pad, y_lab + 40), _usd(d_usd, signed=True), font=chg_font, fill=chg_color, anchor="rt")
    draw.text((W - pad, y_lab + 84), _pct(d_pct), font=chg_sub, fill=chg_color, anchor="rt")

    # Holdings panel (up to 5)
    top = holdings[:5]
    panel_top = 290
    panel_bot = H - 70
    draw.rounded_rectangle((pad, panel_top, W - pad, panel_bot), radius=18, fill=PANEL)

    row_font = _font(ImageFont, 26, bold=True)
    row_val = _font(ImageFont, 24, bold=False)
    row_h = (panel_bot - panel_top) / max(len(top), 1)
    inner_l, inner_r = pad + 32, W - pad - 32
    for i, h in enumerate(top):
        cy = panel_top + row_h * (i + 0.5)
        if i:
            yline = panel_top + row_h * i
            draw.line((inner_l, yline, inner_r, yline), fill=(55, 42, 140), width=1)
        ticker = str(h.get("ticker") or "—")
        draw.text((inner_l, cy), ticker, font=row_font, fill=WHITE, anchor="lm")
        draw.text((inner_r - 200, cy), _usd(h.get("value_usd")), font=row_val, fill=LABEL, anchor="rm")
        p = h.get("change_24h_pct")
        draw.text((inner_r, cy), _pct(p), font=row_font, fill=_tone(p), anchor="rm")

    foot = _font(ImageFont, 16, bold=False)
    footer_y = H - 34
    draw.text((pad, footer_y), "Prices: CoinGecko • t.me/stockgecko_bot", font=foot, fill=FOOTER, anchor="lm")
    draw.text((W - pad, footer_y), stamp, font=foot, fill=FOOTER, anchor="rm")

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
