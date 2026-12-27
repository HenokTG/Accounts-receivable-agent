"""The everyday routine, promises, and what happens when nobody answers."""

from datetime import timedelta

import pytest

from receivables.domain.events import EmailOvertaken, GoalApproved, HoldChanged, InvoiceSeen
from receivables.domain.kinds import (
    Area,
    CaseKind,
    Choice,
    PointKind,
    PromiseStatus,
    Purpose,
    QuestionKind,
)
from receivables.domain.rules import Rules
from tests.domain.world import World


def purposes(world: World) -> list[Purpose]:
    return [sent.email.purpose for sent in world.sent]


def test_two_reminders_a_week_apart_then_a_question_then_the_owner() -> None:
    world = World()
    world.bill(late=0)  # due today, a Monday
    days = []
    for _ in range(30):
        before = len(world.sent)
        world.wait(days=1)
        if len(world.sent) > before:
            days.append((world.today - world.invoice("DUNE-0001").due_on).days)
    assert purposes(world) == [Purpose.REMINDER, Purpose.REMINDER, Purpose.ASK_WHY]
    assert days == [1, 8, 15]
    assert world.question() is QuestionKind.NEXT_STEP
    assert "Is something wrong with the invoice" in world.last.text


def test_one_email_covers_every_late_invoice() -> None:
    world = World()
    world.bill(120_000, late=9)
    world.bill(250_000, late=2)
    world.bill(90_000, late=-3)
    world.wait(hours=1)
    assert len(world.sent) == 1
    assert "DUNE-0001" in world.last.text
    assert "DUNE-0002" in world.last.text
    assert "DUNE-0003" not in world.last.text
    assert "Total: $3,700" in world.last.text


def test_nothing_goes_out_at_the_weekend_or_at_night() -> None:
    world = World()
    world.wait(days=4, hours=12)  # Friday, nine in the evening
    world.bill(late=5)
    world.work()
    assert not world.sent
    world.wait(days=3)
    assert world.last.at.isoformat() == "2027-01-25T09:00:00-05:00"


def test_a_payment_in_the_last_minute_stops_the_email() -> None:
    world = World()
    invoice = world.bill()
    world.bills[invoice.external_id] = world.bills[invoice.external_id]
    world._pay(invoice.external_id)  # the customer pays, and Stripe's alert is still on its way
    world.wait(hours=1)
    assert not world.sent
    assert not world.customer.open_invoices


def test_a_promise_stops_reminders_until_the_working_day_after_it() -> None:
    world = World()
    invoice = world.bill()
    world.wait(hours=1)
    friday = world.today + timedelta(days=4)
    world.says(PointKind.PROMISE, invoice, day=friday)
    world.wait(hours=1)
    assert "we’ve noted that you’ll pay on Friday 22 January" in world.last.text
    world.wait(days=6)
    assert purposes(world) == [Purpose.REMINDER, Purpose.REPLY]
    world.wait(days=1)  # Monday
    assert world.last.email.purpose is Purpose.MISSED_PROMISE


def test_a_new_day_takes_the_place_of_the_old_one() -> None:
    world = World()
    invoice = world.bill()
    for days in (3, 5):
        world.says(PointKind.PROMISE, invoice, day=world.today + timedelta(days=days))
        world.work()
    statuses = [promise.status for promise in world.customer.promises]
    assert statuses == [PromiseStatus.REPLACED, PromiseStatus.OPEN]


def test_a_second_broken_promise_goes_to_the_owner() -> None:
    world = World()
    invoice = world.bill()
    world.says(PointKind.PROMISE, invoice, day=world.today + timedelta(days=1))
    world.wait(days=3)
    assert world.last.email.purpose is Purpose.MISSED_PROMISE
    world.says(PointKind.PROMISE, invoice, day=world.today + timedelta(days=1))
    world.wait(days=5)
    assert world.question() is QuestionKind.NEXT_STEP
    assert "and the money never came" in world.case(CaseKind.HANDOVER).question.why  # type: ignore[union-attr]
    assert purposes(world).count(Purpose.MISSED_PROMISE) == 1


def test_a_kept_promise_is_remembered() -> None:
    world = World()
    invoice = world.bill()
    world.says(PointKind.PROMISE, invoice, day=world.today + timedelta(days=2))
    world.wait(days=2)
    world.pays(invoice)
    assert [p.status for p in world.customer.promises] == [PromiseStatus.KEPT]
    assert world.notes[-1].detail.startswith("They kept their promise")


def test_nobody_is_chased_while_we_read_their_email() -> None:
    world = World(rules=Rules())  # the owner approves everything
    world.bill()
    world.wait(hours=1)
    assert world.question() is QuestionKind.SEND_EMAIL
    world.says(PointKind.PROMISE, day=world.today + timedelta(days=2))
    assert not world.customer.unsent
    assert not world.sent


def test_the_owner_can_send_change_or_refuse_a_draft() -> None:
    for choice, sent in [(Choice.APPROVE, 1), (Choice.CHANGE, 1), (Choice.REFUSE, 0)]:
        world = World(rules=Rules())
        world.bill()
        world.wait(hours=1)
        text = "In my own words." if choice is Choice.CHANGE else ""
        world.decides(world.case(CaseKind.EMAIL), choice, text=text)
        world.work()
        assert len(world.sent) == sent
        assert world.invoice("DUNE-0001").reminders == 1  # a refused one isn't back at once
        if text:
            assert world.last.text == text


def test_above_the_limit_even_a_trusted_agent_asks() -> None:
    world = World(rules=Rules(trust={Area.REMINDERS: 2}, ask_above_cents=100_000))
    world.bill(250_000)
    world.wait(hours=1)
    question = world.case(CaseKind.EMAIL).question
    assert question
    assert "above your $1,000 limit" in question.why


def test_a_goal_brings_the_next_reminder_forward_but_not_too_soon() -> None:
    world = World()
    world.bill()
    world.wait(days=1)
    world.happen(GoalApproved(world.today + timedelta(days=9)))
    world.work()
    assert len(world.sent) == 1  # the first one went out yesterday
    world.wait(days=1)
    world.happen(GoalApproved(world.today + timedelta(days=8)))
    world.work()
    assert len(world.sent) == 2


@pytest.mark.parametrize("whole_customer", [True, False])
def test_a_pause_lasts_until_its_day(whole_customer: bool) -> None:
    world = World()
    invoice = world.bill()
    until = world.today + timedelta(days=8)
    world.happen(HoldChanged(until, "Asked", None if whole_customer else invoice.id))
    world.wait(days=7)
    assert not world.sent
    world.wait(days=1)
    assert len(world.sent) == 1


def test_large_invoices_get_a_question_a_week_before_they_are_due() -> None:
    world = World()
    world.pays(world.bill(100_000, late=60))  # no longer a new customer
    world.bill(100_000, late=-21)
    world.bill(900_000, late=-21)
    world.wait(days=13)
    assert not world.sent
    world.wait(days=1)
    assert purposes(world) == [Purpose.EARLY_CHECK]
    assert "DUNE-0003" in world.last.text
    assert "DUNE-0002" not in world.last.text


def test_a_draft_overtaken_by_events_is_planned_again_with_fresh_facts() -> None:
    world = World(rules=Rules())
    invoice = world.bill()
    world.wait(hours=1)
    draft = world.customer.unsent[0]
    world.happen(EmailOvertaken(draft.id, "It changed"))
    world.work()
    assert [email.id for email in world.customer.unsent] != [draft.id]
    assert not world.case(CaseKind.EMAIL).covers(invoice.id) or world.customer.unsent


def test_old_news_from_stripe_changes_nothing() -> None:
    world = World()
    invoice = world.bill()
    old = world.bills[invoice.external_id]
    world.pays(invoice)
    paid = world.customer
    world.happen(InvoiceSeen(old))
    assert world.customer == paid
