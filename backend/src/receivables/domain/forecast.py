"""How likely it is that enough money arrives in time.

This is arithmetic, not AI, so the owner can see where each number comes from. The first chances
are set by hand. Real payments correct them.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
from uuid import UUID

from receivables.domain.calendar import previous_working_day
from receivables.domain.kinds import (
    CaseKind,
    CaseState,
    InvoiceStatus,
    PromiseStatus,
    QuestionKind,
)
from receivables.domain.state import (
    Case,
    Customer,
    DisputeData,
    Invoice,
    PlanData,
    StuckData,
)

PAYOUT_DAYS = 2  # Stripe takes about two working days to pay out
_WEIGHT = 5  # how many real payments it takes to count as much as the number set by hand
_COMBINE_EXACTLY = 16


class Situation(StrEnum):
    PROMISED = "promised"
    PART_DUE = "part_due"
    MONEY_HERE = "money_here"
    CORRECTED = "corrected"
    UNBLOCKED = "unblocked"
    OFFERED = "offered"
    EXPLAINED = "explained"
    STUCK = "stuck"
    CREDIT_WAITS = "credit_waits"
    CHECKING = "checking"
    WITH_OWNER = "with_owner"
    BROKEN_PROMISE = "broken_promise"
    LATER = "later"
    NOT_DUE = "not_due"
    LATE_DAYS = "late_days"
    LATE_WEEKS = "late_weeks"
    LATE_MONTHS = "late_months"
    LATE_LONG = "late_long"


BY_HAND: Mapping[Situation, int] = {
    Situation.MONEY_HERE: 99,
    Situation.PROMISED: 95,
    Situation.PART_DUE: 95,
    Situation.UNBLOCKED: 85,
    Situation.CORRECTED: 80,
    Situation.OFFERED: 70,
    Situation.EXPLAINED: 60,
    Situation.LATE_DAYS: 60,
    Situation.NOT_DUE: 50,
    Situation.LATE_WEEKS: 45,
    Situation.STUCK: 40,
    Situation.BROKEN_PROMISE: 35,
    Situation.CREDIT_WAITS: 30,
    Situation.CHECKING: 30,
    Situation.LATE_MONTHS: 25,
    Situation.WITH_OWNER: 20,
    Situation.LATE_LONG: 10,
    Situation.LATER: 0,
}
# Where an invoice would stand if the owner said yes to each kind of question.
_AFTER_YES: Mapping[QuestionKind, Situation] = {
    QuestionKind.CREDIT: Situation.CORRECTED,
    QuestionKind.EXPLAIN: Situation.EXPLAINED,
    QuestionKind.CONTACT: Situation.UNBLOCKED,
    QuestionKind.PLACE_MONEY: Situation.MONEY_HERE,
    QuestionKind.PAID_ELSEWHERE: Situation.MONEY_HERE,
    QuestionKind.BIG_PLAN: Situation.OFFERED,
    QuestionKind.HAGGLING: Situation.OFFERED,
}
_BY_HISTORY = (
    Situation.NOT_DUE,
    Situation.LATE_DAYS,
    Situation.LATE_WEEKS,
    Situation.LATE_MONTHS,
    Situation.LATE_LONG,
)


@dataclass(frozen=True)
class Seen:
    """How often invoices in one situation really were paid within a week."""

    count: int
    paid: int


@dataclass(frozen=True)
class Estimate:
    invoice_id: UUID
    cents: int  # what would arrive, after any credit
    percent: int
    situation: Situation


def last_useful_day(needed_on: date) -> date:
    """Money that customers pay after this day reaches the bank too late."""
    day = needed_on
    for _ in range(PAYOUT_DAYS):
        day = previous_working_day(day)
    return day


def collect_by(needed_on: date) -> date:
    """What the agent aims for: a day earlier, so the money is there a day before it's needed."""
    return previous_working_day(last_useful_day(needed_on))


def blend(own_share: float, count: int, average: float) -> float:
    """A few real cases move the average a little, many replace it."""
    return (count * own_share + _WEIGHT * average) / (count + _WEIGHT)


def estimate(
    customer: Customer,
    invoice: Invoice,
    *,
    today: date,
    by: date,
    learned: Mapping[Situation, Seen] | None = None,
) -> Estimate:
    situation, cents = _situation(customer, invoice, today, by)
    chance = BY_HAND[situation] / 100
    if learned and (seen := learned.get(situation)) and seen.count:
        chance = blend(seen.paid / seen.count, seen.count, chance)
    if situation in _BY_HISTORY:
        chance = _with_history(customer, invoice, by, chance)
        if _waits_for_ok(customer, invoice):
            chance /= 2  # they haven't heard from us yet
    return Estimate(invoice.id, cents, round(chance * 100), situation)


def estimate_after_yes(
    customer: Customer, invoice: Invoice, case: Case, *, today: date, by: date
) -> Estimate:
    """The same estimate, as it would be if the owner approved this case's question."""
    now = estimate(customer, invoice, today=today, by=by)
    question = case.question
    if question is None or now.situation is Situation.LATER:
        return now
    if question.kind is QuestionKind.SEND_EMAIL:
        cases = tuple(c for c in customer.cases if c.id != case.id)
        return estimate(replace(customer, cases=cases), invoice, today=today, by=by)
    situation = _AFTER_YES.get(question.kind)
    if situation is None:
        return now
    return replace(now, percent=max(now.percent, BY_HAND[situation]), situation=situation)


def chance_of(needed_cents: int, estimates: Iterable[Estimate]) -> float:
    """Adds up every combination of payments that would be enough."""
    if needed_cents <= 0:
        return 1.0
    open_ones = [e for e in estimates if e.percent > 0 and e.cents > 0]
    unit = 1 if len(open_ones) <= _COMBINE_EXACTLY else max(1, needed_cents // 2_000)
    needed = -(-needed_cents // unit)
    sums = {0: 1.0}
    for one in open_ones:
        following: defaultdict[int, float] = defaultdict(float)
        chance = one.percent / 100
        for total, so_far in sums.items():
            following[min(needed, total + one.cents // unit)] += so_far * chance
            following[total] += so_far * (1 - chance)
        sums = following
    return sums.get(needed, 0.0)


def _situation(
    customer: Customer, invoice: Invoice, today: date, by: date
) -> tuple[Situation, int]:
    cases = [case for case in customer.open_cases if case.invoice_ids and case.covers(invoice.id)]
    for case in cases:
        if case.kind is CaseKind.PLAN and isinstance(case.data, PlanData):
            return _in_a_plan(case.data, invoice, by)
        if case.kind is CaseKind.DISPUTE and isinstance(case.data, DisputeData):
            return _in_a_dispute(case, case.data, invoice)
    promise = next(
        (
            p
            for p in customer.promises
            if p.invoice_id == invoice.id and p.status is PromiseStatus.OPEN
        ),
        None,
    )
    if promise:
        in_time = promise.day <= by
        return (Situation.PROMISED if in_time else Situation.LATER), invoice.owed
    for case in cases:
        if case.kind is CaseKind.STUCK and isinstance(case.data, StuckData):
            fixed = bool(case.data.order_number) and case.state is CaseState.CUSTOMER
            return (Situation.UNBLOCKED if fixed else Situation.STUCK), invoice.owed
    if any(case.state is CaseState.OWNER and case.kind is not CaseKind.EMAIL for case in cases):
        return Situation.WITH_OWNER, invoice.owed
    if any(
        p.invoice_id == invoice.id and p.status is PromiseStatus.MISSED for p in customer.promises
    ):
        return Situation.BROKEN_PROMISE, invoice.owed
    if invoice.late_since > by:
        return Situation.LATER, invoice.owed
    late = invoice.days_late(today)
    if late == 0:
        return Situation.NOT_DUE, invoice.owed
    for limit, situation in (
        (7, Situation.LATE_DAYS),
        (30, Situation.LATE_WEEKS),
        (60, Situation.LATE_MONTHS),
    ):
        if late <= limit:
            return situation, invoice.owed
    return Situation.LATE_LONG, invoice.owed


def _in_a_plan(data: PlanData, invoice: Invoice, by: date) -> tuple[Situation, int]:
    if data.accepted_on is None:
        first = data.offers[-1].payments[0].cents if data.offers else invoice.owed
        return Situation.OFFERED, first
    if invoice.due_on <= by:
        return Situation.PART_DUE, invoice.owed
    return Situation.LATER, invoice.owed


def _in_a_dispute(case: Case, data: DisputeData, invoice: Invoice) -> tuple[Situation, int]:
    if data.answered:
        corrected = invoice.replaces is not None
        return (Situation.CORRECTED if corrected else Situation.EXPLAINED), invoice.owed
    if case.state is CaseState.OWNER:
        waits = case.question is not None and case.question.kind is QuestionKind.CREDIT
        situation = Situation.CREDIT_WAITS if waits else Situation.WITH_OWNER
        return situation, invoice.owed - data.credit_cents
    return Situation.CHECKING, invoice.owed


def _with_history(customer: Customer, invoice: Invoice, by: date, average: float) -> float:
    """A new customer starts at the average. Their own habits count for more with each payment."""
    days = (by - invoice.late_since).days
    past = [
        (old.paid_on - old.late_since).days
        for old in customer.invoices
        if old.status is InvoiceStatus.PAID and old.paid_on
    ]
    if not past:
        return average
    own = sum(taken <= days for taken in past) / len(past)
    return blend(own, len(past), average)


def _waits_for_ok(customer: Customer, invoice: Invoice) -> bool:
    return any(
        case.kind is CaseKind.EMAIL and case.covers(invoice.id) for case in customer.open_cases
    )
