"""The everyday routine through the real database: who gets an email, when, and never twice."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest

from receivables.application.ports import ServiceRefused, ServiceUnavailable
from receivables.application.runs import run_agent
from receivables.domain.kinds import Choice, EmailState, QuestionKind
from tests.agency import World


def test_a_new_agency_sees_every_email_first(world: World) -> None:
    number = world.bill(late=1)
    world.run()
    assert world.sent == []
    assert world.question.question is not None
    assert world.question.question["kind"] == QuestionKind.SEND_EMAIL
    world.decides(Choice.APPROVE)
    [email] = world.sent
    assert number in email.body
    assert "$2,500" in email.body


def test_the_owners_own_version_is_what_goes_out(world: World) -> None:
    world.bill(late=1)
    world.run()
    world.decides(Choice.CHANGE, text="Hi Dana, a quick one about that invoice. Thanks!")
    assert world.last_email == "Hi Dana, a quick one about that invoice. Thanks!"


def test_a_refused_email_is_not_written_again_the_next_day(world: World) -> None:
    world.bill(late=1)
    world.run()
    world.decides(Choice.REFUSE)
    world.next_days(3)
    assert world.sent == []
    assert world.questions == []


def test_reminders_follow_the_calendar_and_then_ask_why(free: World) -> None:
    free.bill(late=1)
    free.next_days(12)
    assert [mail.subject.split(":")[0] for mail in free.sent] == [
        "Reminder",
        "Second reminder",
        "Can we help with ATLAS-0001?",
    ]


def test_one_email_covers_every_late_invoice(free: World) -> None:
    first, second = free.bill(late=3), free.bill(120_000, late=1)
    free.run()
    [email] = free.sent
    assert first in email.body
    assert second in email.body
    assert "$3,700" in email.body


def test_four_runs_at_once_send_one_email(free: World) -> None:
    free.bill(late=1)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: run_agent(free.services, "test"), range(4)))
    free.run()
    assert len(free.sent) == 1


def test_an_invoice_paid_a_moment_before_sending_is_not_chased(free: World) -> None:
    number = free.bill(late=1)
    write = free.model.write_words

    def paid_while_the_email_is_written(*args: object, **named: object) -> object:
        free.pays(number, alert=False)
        return write(*args, **named)  # type: ignore[arg-type]

    free.model.write_words = paid_while_the_email_is_written  # type: ignore[method-assign,assignment]
    free.run()
    assert free.sent == []
    assert [email.state for email in free.emails] == [EmailState.CANCELLED]


def test_a_reply_that_arrives_before_sending_stops_the_reminder(free: World) -> None:
    free.bill(late=1)
    free.run()
    free.go_to(date(2027, 1, 19), hour=7)  # before the office opens
    free.run()  # the second reminder is written, and waits for nine o'clock
    assert free.emails[-1].state is EmailState.READY
    free.writes("We'll pay on Friday.", run=False)
    free.later(hours=3)
    free.run()
    assert [mail.subject for mail in free.sent] == [
        "Reminder: ATLAS-0001 is past due",
        "Re: Reminder: ATLAS-0001 is past due",
    ]


def test_an_answer_lost_on_the_way_back_does_not_send_a_second_copy(free: World) -> None:
    free.bill(late=1)
    free.after["send"] = [ServiceUnavailable("AgentMail did not answer in time")]
    free.run()
    assert len(free.sent) == 1
    assert free.emails[0].state is EmailState.READY  # as far as we know
    free.later(minutes=2)
    free.run()
    assert len(free.sent) == 1
    assert free.emails[0].state is EmailState.SENT


def test_a_mail_service_that_is_away_is_tried_again_with_longer_pauses(free: World) -> None:
    free.bill(late=1)
    free.before["send"] = [ServiceUnavailable("AgentMail is not answering")] * 3
    tries = []
    for _ in range(30):
        free.calls.clear()
        free.run()
        tries.append(free.calls.count("send"))
        free.later(minutes=1)
    assert len(free.sent) == 1
    assert [minute for minute, count in enumerate(tries) if count] == [0, 1, 6, 21]


def test_an_address_that_refuses_mail_goes_to_the_owner(free: World) -> None:
    free.bill(late=1)
    free.before["send"] = [ServiceRefused("AgentMail refused the email")]
    free.run()
    assert free.question.question is not None
    assert free.question.question["kind"] == QuestionKind.UNREACHABLE
    free.decides(Choice.CHANGE, text="ap@atlas.example")
    assert [mail.address for mail in free.sent] == ["ap@atlas.example"]


def test_nothing_goes_out_at_night_or_at_the_weekend(free: World) -> None:
    free.bill(late=1)
    free.go_to(free.today, hour=7)
    free.run()
    assert free.sent == []
    free.go_to(free.today, hour=20)
    free.run()
    assert free.sent == []
    free.later(days=5)  # Saturday evening
    free.run()
    assert free.sent == []
    free.next_days(1)
    assert len(free.sent) == 1


def test_a_paused_agent_does_nothing(free: World) -> None:
    free.bill(late=1)
    free.set(paused=True)
    report = free.run()
    assert report.problems == ["The agent is paused"]
    assert free.calls == []
    free.set(paused=False)
    free.run()
    assert len(free.sent) == 1


@pytest.mark.parametrize("service", ["open_invoices", "received_since", "transfers_since"])
def test_one_service_being_away_does_not_stop_the_others(free: World, service: str) -> None:
    free.bill(late=1)
    free.run()
    free.next_days(2)
    free.writes("We'll pay on Friday.", run=False)
    free.before[service] = [ServiceUnavailable("It is not answering")]
    report = free.run()
    assert report.problems == ["It is not answering."]
    free.run()
    assert len(free.sent) == 2


def test_a_promise_is_checked_the_day_after(free: World) -> None:
    free.bill(late=1)
    free.run()
    free.writes("Sorry! We'll pay on Wednesday.")
    assert "Wednesday 13 January" in free.last_email
    free.next_days(2)
    assert len(free.sent) == 2
    free.next_days(1)
    assert "didn’t arrive" in free.last_email or "hasn’t" in free.last_email
    free.next_days(5)
    assert len(free.sent) == 3


def test_a_kept_promise_is_noted(free: World) -> None:
    number = free.bill(late=1)
    free.run()
    free.writes("Sorry! We'll pay on Wednesday.")
    free.next_days(2)
    free.pays(number)
    free.next_days(5)
    assert len(free.sent) == 2
    assert f"Atlas Freight paid {number}, $2,500" in free.notes
