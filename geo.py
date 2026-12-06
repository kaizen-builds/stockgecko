"""US block for real trading. Tokenized stocks are not offered to US persons or people in the US.

Two layers:
- the bot asks once, before any real-money step, that the user is outside the US and not a US person;
- the web pages that link a wallet or prepare a buy refuse visitors whose connection Vercel places in
  the US or a US territory (x-vercel-ip-country header).
Research, alerts and practice stay open to everyone."""
from __future__ import annotations

US = {"US", "PR", "GU", "VI", "AS", "MP", "UM"}  # the US and its territories
MESSAGE = ("Real trading isn't available in the US. Tokenized stocks aren't offered to US persons "
           "or people in the US. Research and practice in the bot stay open.")


def country(headers) -> str:
    try:
        return (headers.get("x-vercel-ip-country") or "").strip().upper()
    except Exception:
        return ""


def blocked(headers) -> bool:
    """True when the connection comes from the US. Unknown country (local runs, missing header) is allowed;
    the bot's own confirmation still applies."""
    return country(headers) in US
