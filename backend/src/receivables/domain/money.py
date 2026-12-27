"""Money is always whole cents. Floats never hold an amount."""

_SYMBOLS = {"usd": "$"}


def format_money(cents: int, currency: str = "usd") -> str:
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    symbol = _SYMBOLS.get(currency.lower(), f"{currency.upper()} ")
    return f"{sign}{symbol}{whole:,}" + (f".{part:02d}" if part else "")
