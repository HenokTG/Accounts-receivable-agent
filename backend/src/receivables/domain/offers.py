"""Payment plans: which offers fit the owner's limits. Plain arithmetic, so nobody can haggle
the agent past a limit."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta

from receivables.domain.calendar import is_working_day, next_working_day
from receivables.domain.rules import PlanLimits

_GAPS = (30, 45)  # days between payments
_WHOLE_DOLLAR = 100


@dataclass(frozen=True)
class Payment:
    due_on: date
    cents: int


@dataclass(frozen=True)
class Offer:
    payments: tuple[Payment, ...]

    @property
    def total_cents(self) -> int:
        return sum(payment.cents for payment in self.payments)

    @property
    def last_day(self) -> date:
        return self.payments[-1].due_on


def allowed_offers(total_cents: int, limits: PlanLimits, first_day: date) -> tuple[Offer, ...]:
    """Every offer inside the limits, shortest first. Empty if this invoice may not be split."""
    if total_cents > limits.largest_invoice_cents:
        return ()
    return tuple(sorted(_offers(total_cents, limits, first_day), key=lambda offer: offer.last_day))


def suggested_offer(total_cents: int, limits: PlanLimits, first_day: date) -> Offer | None:
    """The gentlest shape, whatever the size of the invoice. Only the owner may use this one."""
    return min(
        _offers(total_cents, limits, first_day), key=lambda offer: offer.last_day, default=None
    )


def _offers(total: int, limits: PlanLimits, first_day: date) -> Iterator[Offer]:
    for count in range(2, limits.most_payments + 1):
        percent = max(limits.least_first_percent, -(-100 // count))
        first = _to_whole_dollars(total, percent)
        rest = total - first
        if rest < count - 1:
            continue
        for gap in _GAPS:
            last_allowed = first_day + timedelta(days=limits.most_days)
            days = [first_day + timedelta(days=gap * n) for n in range(1, count)]
            if days[-1] > last_allowed:
                continue
            each = rest // (count - 1)
            shares = [each] * (count - 2) + [rest - each * (count - 2)]
            later = [
                Payment(_on_a_working_day(day, last_allowed), cents)
                for day, cents in zip(days, shares, strict=True)
            ]
            yield Offer((Payment(first_day, first), *later))


def _to_whole_dollars(total: int, percent: int) -> int:
    """That share of the total, rounded up, so the first payment never falls below the limit."""
    return -(-total * percent // (100 * _WHOLE_DOLLAR)) * _WHOLE_DOLLAR


def _on_a_working_day(day: date, last_allowed: date) -> date:
    if is_working_day(day):
        return day
    following = next_working_day(day)
    while following > last_allowed or not is_working_day(following):
        following -= timedelta(days=1)
    return following
