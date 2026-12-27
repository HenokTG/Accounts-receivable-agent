"""What Stripe and its stand-in have in common."""

from datetime import UTC, date, datetime, time

TRANSFER_ALERT = "customer_cash_balance_transaction.created"


def afternoon(day: date) -> datetime:
    """17:00 UTC, which is the same calendar day everywhere in the Americas and Europe."""
    return datetime.combine(day, time(17), tzinfo=UTC)
