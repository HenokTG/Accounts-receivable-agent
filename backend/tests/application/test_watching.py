"""What the agent tells about itself: the daily email, the alarms, the trace, and what it learns."""

from dataclasses import replace
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from receivables.application.digest import is_worth_a_mention
from receivables.application.goals import approve_goal, set_goal
from receivables.application.health import Shift, alarms
from receivables.application.ports import ModelCall, ServiceUnavailable
from receivables.application.services import Delivery, get_agency
from receivables.application.tracing import trace_of
from receivables.db.models import Run, Sample
from receivables.domain.kinds import CaseKind, Choice
from tests.agency import World

OWNER = "owner@fernhill.example"
HOUR = timedelta(hours=1)


@pytest.fixture
def told(free: World) -> World:
    """The owner gets a daily email."""
    free.services = replace(free.services, delivery=Delivery(anyone=True, owner=OWNER))
    return free


def digests(world: World) -> list[str]:
    return [mail.body for mail in world.sent if mail.address == OWNER]


# The daily email


def test_a_quiet_day_sends_nothing(told: World) -> None:
    told.next_days(3)
    assert digests(told) == []


def test_it_comes_once_a_day_and_never_counts_an_email_twice(told: World) -> None:
    told.bill(late=1)
    told.run()
    [first] = digests(told)
    assert "I sent 1 reminder." in first
    told.run()
    assert len(digests(told)) == 1

    told.bill(late=1, customer="Birch Clinic")
    told.later(hours=1)
    told.run()  # goes out after today's email
    told.next_days(1)
    [_, second] = digests(told)
    assert "I sent 1 reminder." in second
    told.next_days(1)
    assert len(digests(told)) == 2


def test_an_open_decision_comes_with_its_money_and_its_date(told: World) -> None:
    told.bill(late=8)
    told.run()
    told.writes("Could you give us a discount?")
    told.next_days(1)
    latest = digests(told)[-1]
    assert "Waiting for your decision:" in latest
    assert "Atlas Freight, $2,500" in latest


def test_the_goal_is_part_of_it(told: World) -> None:
    told.bill(250_000, late=3)
    told.run()
    set_goal(told.services, 250_000, date(2027, 1, 20))
    approve_goal(told.services, told.goals[0].id)
    told.next_days(1)
    assert "$0 of your $2,500 has arrived." in digests(told)[-1]


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (date(2027, 1, 12), True),  # the next day
        (date(2027, 1, 13), False),
        (date(2027, 1, 14), True),  # a day before the customer was promised an answer
        (date(2027, 1, 15), False),
        (date(2027, 1, 19), True),  # then every week
        (date(2027, 1, 20), False),
        (date(2027, 1, 25), True),
    ],
)
def test_an_old_question_is_repeated_but_not_every_day(today: date, expected: bool) -> None:
    asked, answer_by = date(2027, 1, 11), date(2027, 1, 15)
    since = {date(2027, 1, 12): asked, date(2027, 1, 19): date(2027, 1, 15)}.get(
        today, today - timedelta(days=1)
    )
    if today == date(2027, 1, 25):
        since = date(2027, 1, 22)
    assert is_worth_a_mention(asked, answer_by, today, since) is expected


# Alarms


def look(
    world: World, every: timedelta = HOUR, awake_for: timedelta = timedelta(days=30)
) -> list[str]:
    with world.raw() as session:
        shift = Shift(every, world.services.real_now() - awake_for)
        return alarms(world.services, session, shift)


def test_no_alarm_on_a_normal_day(free: World) -> None:
    free.bill(late=1)
    free.run()
    assert look(free) == []


def test_work_that_keeps_failing_is_reported(free: World) -> None:
    free.bill(late=1)
    free.before["send"] += [ServiceUnavailable("AgentMail isn’t answering")] * 20
    for _ in range(5):
        assert look(free, timedelta(0)) == []
        free.run()
        free.later(minutes=61)
    assert look(free, timedelta(0)) == ["One piece of work has failed 5 times. I keep trying."]


def test_a_missed_run_is_reported(free: World) -> None:
    free.run()
    free.later(hours=3)
    assert look(free) == ["The hourly run hasn’t started when it should have."]
    free.set(paused=True)
    assert look(free) == []


def test_an_app_that_was_asleep_gets_time_to_catch_up(free: World) -> None:
    free.bill(late=8)
    free.run()
    free.later(days=3)
    assert look(free, awake_for=timedelta(minutes=1)) == []
    assert "The hourly run hasn’t started when it should have." in look(
        free, awake_for=timedelta(minutes=6)
    )


def test_a_forgotten_case_is_reported(free: World) -> None:
    free.bill(late=8)
    free.run()
    free.writes("Could you give us a discount?")
    assert free.question.kind is CaseKind.HANDOVER
    with free.raw.begin() as session:
        session.get_one(type(free.question), free.question.id).wake_at = free.now - 2 * 24 * HOUR
    assert look(free) == ["One case should have been looked at since yesterday."]


def test_every_run_leaves_a_record_of_its_problems(free: World) -> None:
    free.before["received_since"].append(ServiceUnavailable("AgentMail isn’t answering"))
    report = free.run()
    assert report.problems == ["AgentMail isn’t answering."]
    with free.raw() as session:
        [run] = session.scalars(select(Run)).all()
    assert run.finished_at is not None
    assert run.problems == "AgentMail isn’t answering."


# The trace of a case


def test_a_case_keeps_every_step_and_what_it_cost(free: World) -> None:
    read = free.model.read_reply

    def with_a_bill(context, trace, **how):  # type: ignore[no-untyped-def]
        trace(ModelCall("gemini-3.5-flash-lite", "read the reply", 1.2, 2_000, 100))
        return read(context, trace, **how)

    free.model.read_reply = with_a_bill  # type: ignore[method-assign]
    free.bill(late=8)
    free.run()
    free.writes("Could you give us a discount?")
    with free.raw() as session:
        trace = trace_of(session, free.question)
    assert trace.model_calls == 1
    assert (trace.tokens_in, trace.tokens_out) == (2_000, 100)
    # $0.30 and $2.50 for a million tokens
    assert trace.dollars == pytest.approx(2_000 * 0.30 / 1e6 + 100 * 2.50 / 1e6)
    assert [step.at for step in trace.steps] == sorted(step.at for step in trace.steps)


# Learning


def test_each_week_real_payments_correct_the_chances(free: World) -> None:
    paid, unpaid = free.bill(late=3), free.bill(late=3, customer="Birch Clinic")
    free.run()
    with free.raw() as session:
        assert {sample.paid for sample in session.scalars(select(Sample))} == {None}
        assert agency_learned(session) == {}
    free.later(days=2)
    free.pays(paid)
    free.go_to(date(2027, 1, 19))
    free.run()
    with free.raw() as session:
        learned = agency_learned(session)
    assert sum(one["count"] for one in learned.values()) == 2
    assert sum(one["paid"] for one in learned.values()) == 1
    assert free.invoices[unpaid].paid_on is None


def test_a_corrected_invoice_counts_for_the_one_it_replaced(free: World) -> None:
    free.bill(late=8)
    free.run()
    free.writes("We need our order number on the invoice: PO-1.")
    free.later(days=1)
    for number, invoice in free.invoices.items():
        if invoice.paid_on is None and invoice.status == "open":
            free.pays(number)
    free.go_to(date(2027, 1, 19))
    free.run()
    with free.raw() as session:
        learned = agency_learned(session)
    assert sum(one["paid"] for one in learned.values()) == 1


def agency_learned(session):  # type: ignore[no-untyped-def]
    return get_agency(session).learned


def test_an_unread_choice_does_not_count_as_real(world: World) -> None:
    world.bill(late=1)
    world.run()
    world.decides(Choice.APPROVE, seconds=0)
    assert len(world.sent) == 1
