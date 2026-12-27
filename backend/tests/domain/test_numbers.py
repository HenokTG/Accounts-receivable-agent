"""Offers, matching, chances and trust: arithmetic the owner has to be able to rely on."""

from datetime import UTC, date, datetime, timedelta
from itertools import product
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from receivables.domain.forecast import Estimate, Situation, blend, chance_of, collect_by
from receivables.domain.offers import allowed_offers, suggested_offer
from receivables.domain.rules import PlanLimits, SendingHours
from receivables.domain.trust import PastDecision, streak

THURSDAY = date(2027, 1, 21)
LIMITS = PlanLimits()


@given(st.integers(1, 750_000), st.integers(2, 4), st.integers(10, 90), st.integers(30, 180))
def test_every_offer_stays_inside_the_limits(
    total: int, most: int, percent: int, days: int
) -> None:
    limits = PlanLimits(most, percent, days, 750_000)
    offers = allowed_offers(total, limits, THURSDAY)
    for offer in offers:
        assert offer.total_cents == total
        assert 2 <= len(offer.payments) <= most
        assert offer.payments[0].cents * 100 >= total * percent
        assert (offer.last_day - THURSDAY).days <= days
        assert all(payment.due_on.weekday() < 5 for payment in offer.payments)
        assert all(payment.cents > 0 for payment in offer.payments)
    assert [o.last_day for o in offers] == sorted(o.last_day for o in offers)


def test_the_first_offers_for_six_thousand_dollars() -> None:
    first, second, third, *_ = allowed_offers(600_000, LIMITS, THURSDAY)
    assert [p.cents for p in first.payments] == [300_000, 300_000]
    assert [p.cents for p in second.payments] == [300_000, 300_000]
    assert [p.cents for p in third.payments] == [240_000, 180_000, 180_000]
    assert (first.last_day - THURSDAY).days == 32  # thirty days later is a Saturday


def test_a_large_invoice_gets_a_suggestion_for_the_owner_but_no_offer() -> None:
    assert allowed_offers(900_000, LIMITS, THURSDAY) == ()
    offer = suggested_offer(900_000, LIMITS, THURSDAY)
    assert offer
    assert offer.total_cents == 900_000


def test_the_money_must_be_paid_three_working_days_before_it_is_needed() -> None:
    assert collect_by(date(2027, 1, 27)) == date(2027, 1, 22)  # a Wednesday, and the Friday before


@given(
    st.lists(st.tuples(st.integers(1, 9_000), st.integers(0, 100)), max_size=8),
    st.integers(1, 20_000),
)
def test_the_chance_adds_up_every_combination(invoices: list[tuple[int, int]], needed: int) -> None:
    exact = 0.0
    for paid in product([True, False], repeat=len(invoices)):
        if sum(cents for (cents, _), yes in zip(invoices, paid, strict=True) if yes) >= needed:
            chance = 1.0
            for (_, percent), yes in zip(invoices, paid, strict=True):
                chance *= percent / 100 if yes else 1 - percent / 100
            exact += chance
    estimates = [Estimate(uuid4(), cents, percent, Situation.LATER) for cents, percent in invoices]
    assert chance_of(needed, estimates) == pytest.approx(exact)


def test_the_week_from_the_design_document() -> None:
    """Dune 95%, Cedar's first half 95%, Atlas 30% now and 80% once its credit is approved."""

    def chance(atlas: int) -> int:
        sums = [(480_000, 95), (300_000, 95), (280_000, atlas)]
        return round(
            chance_of(950_000, [Estimate(uuid4(), c, p, Situation.LATER) for c, p in sums]) * 100
        )

    assert (chance(30), chance(80)) == (27, 72)


def test_real_payments_slowly_replace_the_number_set_by_hand() -> None:
    assert blend(1.0, 0, 0.6) == pytest.approx(0.6)
    assert blend(1.0, 5, 0.6) == pytest.approx(0.8)
    assert blend(1.0, 95, 0.6) == pytest.approx(0.98)


def decisions(count: int, *, apart: float, seconds: float = 20) -> list[PastDecision]:
    start = datetime(2027, 1, 4, tzinfo=UTC)
    return [
        PastDecision(start + timedelta(days=apart * n), unchanged=True, seconds=seconds)
        for n in range(count)
    ]


def test_more_freedom_takes_ten_approvals_over_two_weeks() -> None:
    assert streak(decisions(10, apart=2)).ready
    assert not streak(decisions(9, apart=2)).ready
    assert not streak(decisions(10, apart=1)).ready
    assert not streak(decisions(40, apart=1, seconds=1)).ready  # clicked without reading


def test_one_correction_starts_the_count_again() -> None:
    past = decisions(12, apart=2)
    past.append(PastDecision(past[-1].at + timedelta(days=1), unchanged=False, seconds=60))
    assert streak(past).approvals == 0


@pytest.mark.parametrize(
    ("now", "opens"),
    [
        (datetime(2027, 1, 18, 14, 0, tzinfo=UTC), datetime(2027, 1, 18, 14, 0, tzinfo=UTC)),
        (datetime(2027, 1, 18, 10, 0, tzinfo=UTC), datetime(2027, 1, 18, 14, 0, tzinfo=UTC)),
        (datetime(2027, 1, 18, 23, 0, tzinfo=UTC), datetime(2027, 1, 19, 14, 0, tzinfo=UTC)),
        (datetime(2027, 1, 23, 15, 0, tzinfo=UTC), datetime(2027, 1, 25, 14, 0, tzinfo=UTC)),
    ],
)
def test_emails_wait_for_the_sending_hours(now: datetime, opens: datetime) -> None:
    assert SendingHours().next_opening(now) == opens
