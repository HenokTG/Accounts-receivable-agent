"""Paying in parts: offers stay inside the owner's limits, however hard a customer haggles."""

from datetime import timedelta

import pytest

from receivables.domain.desk import NotPossible
from receivables.domain.events import OfferAccepted
from receivables.domain.kinds import (
    CaseKind,
    CaseState,
    Choice,
    InvoiceStatus,
    PointKind,
    Purpose,
    QuestionKind,
)
from receivables.domain.state import Case, PlanData
from tests.domain.world import World, finds


def asked(cents: int = 600_000) -> World:
    world = World()
    invoice = world.bill(cents, late=3)
    world.wait(hours=1)
    world.says(PointKind.INSTALMENTS, invoice)
    world.work()
    return world


def plan(world: World) -> tuple[Case, PlanData]:
    case = world.case(CaseKind.PLAN)
    assert isinstance(case.data, PlanData)
    return case, case.data


def test_the_first_offer_is_half_now_and_half_in_thirty_days() -> None:
    world = asked()
    assert "• $3,000 by Thursday 21 January" in world.last.text
    assert "• $3,000 by Monday 22 February" in world.last.text
    assert "If a payment is missed, the rest falls due at once." in world.last.text


def test_two_counter_rounds_then_the_owner() -> None:
    world = asked()
    seen = []
    for _ in range(3):
        _, data = plan(world)
        assert data.offer
        seen.append(data.offer.last_day)
        world.says(PointKind.INSTALMENTS)
        world.work()
    assert seen == sorted(set(seen))  # each offer gives them longer than the one before
    assert world.question() is QuestionKind.HAGGLING
    assert "A person on our team will answer you" in world.last.text


def test_agreeing_happens_on_the_plans_page_and_splits_the_invoice() -> None:
    world = asked()
    world.says(PointKind.ACCEPTS)
    world.work()
    assert "please confirm it on its own page" in world.last.text
    case, _ = plan(world)
    assert case.state is CaseState.CUSTOMER  # an email alone agrees to nothing
    world.agrees(case)
    world.work()
    parts = [world.invoice("DUNE-0002"), world.invoice("DUNE-0003")]
    assert [part.owed for part in parts] == [300_000, 300_000]
    assert world.invoice("DUNE-0001").status is InvoiceStatus.VOID
    assert plan(world)[0].state is CaseState.RUNNING
    assert "one for each payment" in world.last.text


def test_an_old_or_expired_offer_cannot_be_accepted() -> None:
    world = asked()
    case, _ = plan(world)
    world.says(PointKind.INSTALMENTS)
    world.work()
    with pytest.raises(NotPossible, match="has changed"):
        world.happen(OfferAccepted(case.id, 1))
    world.wait(days=4)
    with pytest.raises(NotPossible, match="has passed"):
        world.agrees(plan(world)[0])


def test_ninety_days_of_a_plan_that_goes_well() -> None:
    world = asked()
    world.agrees(plan(world)[0])
    world.work()
    before = len(world.sent)
    for number in ("DUNE-0002", "DUNE-0003"):
        due = world.invoice(number).due_on
        world.wait(days=(due - world.today).days)
        world.pays(world.invoice(number))
    world.wait(days=60)
    assert not world.customer.open_cases
    assert len(world.sent) == before  # nobody who pays on time hears from us


def test_a_late_payment_gets_a_note_and_then_the_owner_decides() -> None:
    world = asked()
    world.agrees(plan(world)[0])
    world.work()
    world.wait(days=8)
    assert world.last.email.purpose is Purpose.MISSED_PAYMENT
    world.wait(days=9)
    assert world.question() is QuestionKind.BROKEN_PLAN


def broken() -> World:
    world = asked()
    world.agrees(plan(world)[0])
    world.work()
    world.wait(days=18)
    return world


def test_new_dates_move_every_payment_that_is_left() -> None:
    world = broken()
    day = world.today + timedelta(days=7)
    with pytest.raises(NotPossible):
        world.decides(plan(world)[0], Choice.NEW_DATES, day=world.today)
    world.decides(plan(world)[0], Choice.NEW_DATES, day=day)
    world.work()
    first, second = world.customer.open_invoices
    assert first.due_on == day
    assert second.due_on > day + timedelta(days=25)
    assert plan(world)[0].state is CaseState.RUNNING
    assert "These are the new dates for your plan" in world.last.text


def test_ending_the_plan_makes_the_rest_due_and_the_routine_goes_on() -> None:
    world = broken()
    world.decides(plan(world)[0], Choice.END_PLAN)
    world.work()
    assert sum(invoice.owed for invoice in world.customer.open_invoices) == 600_000
    assert max(i.due_on for i in world.customer.open_invoices) <= world.today + timedelta(days=3)
    assert "the plan has ended" in world.last.text
    world.wait(days=14)
    assert world.last.email.purpose in (Purpose.REMINDER, Purpose.ASK_WHY)


def test_above_the_limit_the_agent_only_suggests() -> None:
    world = asked(900_000)
    case, data = plan(world)
    assert case.question
    assert case.question.kind is QuestionKind.BIG_PLAN
    assert "$7,500 limit" in case.question.why
    assert "$4,500" not in world.last.text  # the customer hasn't seen the suggestion
    world.decides(case, Choice.APPROVE)
    world.work()
    assert "• $4,500 by" in world.last.text
    assert data.offers


def test_asking_again_while_the_owner_decides_gets_no_second_answer() -> None:
    world = asked(900_000)
    before = len(world.sent)
    world.says(PointKind.INSTALMENTS)
    world.work()
    assert len(world.sent) == before
    assert world.question() is QuestionKind.BIG_PLAN


def test_saying_no_to_a_plan_tells_the_customer() -> None:
    world = asked(900_000)
    world.decides(plan(world)[0], Choice.REFUSE)
    world.work()
    assert "we can’t split this one into payments" in world.last.text


def test_a_plan_waits_until_the_dispute_is_over() -> None:
    world = World()
    world.find = lambda _: finds(40_000)
    invoice = world.bill(600_000)
    world.wait(hours=1)
    world.says(PointKind.DISPUTE, invoice)
    world.work()
    world.says(PointKind.INSTALMENTS, invoice)
    world.work()
    assert "as soon as your question about it is settled" in world.last.text
    world.decides(world.case(CaseKind.DISPUTE), Choice.APPROVE)
    world.work()
    world.wait(days=8)  # they don't object to the corrected invoice
    assert "We can split" in world.last.text or "we can split the $5,600" in world.last.text
