"""What only a person can answer. The customer hears by when, and the owner writes the answer."""

from dataclasses import replace
from datetime import date, timedelta

import pytest

from receivables.domain.events import MailArrived, WorkFailed
from receivables.domain.kinds import Area, CaseKind, Choice, PointKind, Purpose, QuestionKind
from receivables.domain.reading import Point
from receivables.domain.workflows.handover import MOST_DELAYS
from tests.domain.world import FREE, World, finds

THURSDAY = date(2027, 1, 21)  # the world starts on a Monday
BY_THURSDAY = "A person on our team will answer you by Thursday 21 January."


@pytest.mark.parametrize("kind", [PointKind.PERSON, PointKind.OTHER])
def test_they_hear_by_when_a_person_answers_and_then_the_person_does(kind: PointKind) -> None:
    world = World()
    world.says(kind, world.bill())
    world.work()
    assert BY_THURSDAY in world.last.text
    case = world.case(CaseKind.HANDOVER)
    assert case.question
    assert (case.question.kind, case.question.answer_by) == (QuestionKind.ANSWER, THURSDAY)
    world.decides(case, Choice.REPLY, text="I’ll call you at three.")
    world.work()
    assert world.last.text == "I’ll call you at three."


def test_they_are_told_once_however_often_they_write() -> None:
    world = World()
    for _ in range(3):
        world.says(PointKind.OTHER, *world.customer.open_invoices or (world.bill(),))
        world.work()
        world.wait(hours=2)
    assert len(world.sent) == 1


def test_the_rest_of_their_email_is_answered_all_the_same() -> None:
    world = World()
    invoice = world.bill()
    world.writes(
        Point(PointKind.OTHER, (), "And could we have ten percent off?"),
        Point(
            PointKind.PROMISE,
            (invoice.id,),
            "We’ll pay on Friday.",
            day=THURSDAY + timedelta(days=1),
        ),
    )
    world.work()
    assert "Friday 22 January" in world.last.text
    assert BY_THURSDAY in world.last.text
    assert len(world.sent) == 1


def test_an_owner_who_approves_every_answer_writes_this_one_right_away() -> None:
    world = World(rules=replace(FREE, trust={**FREE.trust, Area.ANSWERS: 1}))
    world.says(PointKind.OTHER, world.bill())
    world.work()
    assert not world.sent
    assert [case.kind for case in world.customer.open_cases] == [CaseKind.HANDOVER]


def test_an_answer_that_takes_too_long_is_put_off_once_more() -> None:
    world = World()
    world.says(PointKind.OTHER, world.bill())
    world.wait(days=3, hours=8)
    assert world.last.email.purpose is Purpose.MORE_TIME
    assert world.last.email.subject == "About your email"
    assert "We said you’d have an answer by today" in world.last.text
    assert world.question() is QuestionKind.ANSWER


def test_they_are_asked_for_more_time_twice_at_most() -> None:
    world = World()
    world.says(PointKind.OTHER, world.bill())
    world.wait(days=30)
    assert _more_time(world) == MOST_DELAYS
    assert world.question() is QuestionKind.ANSWER  # nobody else can answer it
    world.says(PointKind.OTHER)
    world.work()
    assert "A person on our team will answer you by" in world.last.text  # a new promise
    world.wait(days=6)
    assert _more_time(world) == MOST_DELAYS + 1


def _more_time(world: World) -> int:
    return sum(sent.email.purpose is Purpose.MORE_TIME for sent in world.sent)


def test_nobody_answers_a_doubtful_sender_but_the_real_one_still_hears_from_us() -> None:
    world = World()
    world.find = lambda _: finds(40_000)
    invoice = world.bill()
    world.wait(hours=1)
    world.sent.clear()
    world.says(PointKind.DISPUTE, invoice)
    world._perform(world.outbox.pop())  # the answer waits for the investigation
    world.happen(MailArrived(world.new_id("message"), problem="We can’t tell who sent this."))
    world.work()
    assert [sent.email.purpose for sent in world.sent] == [Purpose.REPLY]
    assert "You’ll hear from us by Thursday 21 January" in world.last.text


def test_an_email_nobody_could_read_goes_to_the_owner_without_a_word_to_them() -> None:
    world = World()
    world.bill()
    world.writes()
    read = world.outbox.pop()
    world.happen(WorkFailed(read.work, "Gemini is away."))
    assert world.question() is QuestionKind.ANSWER
    assert not world.customer.reply
