"""How the owner steers the agent: settings, trust, and requests in plain words."""

from datetime import date, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from receivables.api.views.settings import area_views
from receivables.application.owner import (
    AgencySettings,
    confirm_instruction,
    mark_seen,
    propose_instruction,
    update_settings,
)
from receivables.application.ports import ModelUnavailable, ServiceUnavailable
from receivables.application.runs import carry_on
from receivables.application.services import NotFound, get_agency
from receivables.db.models import Agency, Instruction
from receivables.domain.calendar import next_working_day
from receivables.domain.instructions import InstructionKind
from receivables.domain.kinds import Area, CaseKind, Choice, QuestionKind, Tone
from tests.agency import ATLAS, World


def agency(world: World) -> Agency:
    with world.raw() as session:
        return get_agency(session)


def saved(world: World, **changes: object) -> None:
    current = AgencySettings.model_validate(agency(world)).model_dump()
    wanted = AgencySettings.model_validate({**current, **changes})
    carry_on(world.services, *update_settings(world.services, wanted))


def ask(world: World, text: str, *, apply: bool = True) -> Instruction:
    wish = propose_instruction(world.services, text)
    carry_on(world.services, *confirm_instruction(world.services, wish, apply=apply))
    with world.raw() as session:
        return session.get_one(Instruction, wish)


# Settings


@pytest.mark.parametrize(
    "wrong",
    [
        {"timezone": "Mars/Base"},
        {"sending_opens": 17, "sending_closes": 9},
        {"reminder_days": [8, 8, 15]},
        {"reminder_days": [1, 8]},
        {"plan_first_percent": 5},
        {"trust": {Area.REMINDERS: 3}},
        {"trust": dict.fromkeys(Area, 3)},  # plans and explanations stop at level 2
        {"ask_above_cents": -1},
        {"name": ""},
    ],
)
def test_settings_that_make_no_sense_are_refused(world: World, wrong: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        saved(world, **wrong)


def test_one_switch_pauses_everything(free: World) -> None:
    number = free.bill(late=1)
    free.run()
    free.writes("We'll pay on Wednesday.", run=False)
    saved(free, paused=True)
    sent = len(free.sent)
    free.run()
    free.next_days(5)
    assert len(free.sent) == sent
    assert free.billed(number).order_number == ""

    saved(free, paused=False)
    free.run()
    assert "You paused the agent" in free.notes
    assert "You started the agent again" in free.notes
    assert len(free.sent) > sent  # it goes on where it stopped


def test_an_email_that_was_waiting_follows_the_new_rules(free: World) -> None:
    free.later(hours=12)  # ten in the evening
    free.bill(late=1)
    free.run()
    assert free.sent == []
    saved(free, trust={**agency(free).trust, Area.REMINDERS: 1})
    free.next_days(1)
    assert free.sent == []
    assert free.question.kind is CaseKind.EMAIL


def test_a_new_name_reaches_the_inbox_even_if_the_mail_service_is_down(world: World) -> None:
    world.mailbox.set_sender_name = fail  # type: ignore[method-assign]
    saved(world, name="Birch Studio")
    assert agency(world).name == "Birch Studio"


def fail(_name: str) -> None:
    raise ServiceUnavailable("AgentMail isn’t answering")


# Trust


def test_ten_real_approvals_over_two_weeks_earn_the_question(world: World) -> None:
    def reminders() -> tuple[int, bool]:
        with world.raw() as session:
            views = {view.area: view for view in area_views(session, get_agency(session))}
        return views[Area.REMINDERS].approvals, views[Area.REMINDERS].ready

    for count in range(10):
        number = world.bill(late=1, customer=f"Customer{count} Ltd")
        world.run()
        world.decides(Choice.APPROVE)
        assert reminders() == (count + 1, count == 9)  # the tenth comes after 18 days
        world.pays(number)
        world.go_to(next_working_day(world.today + timedelta(days=1)))

    world.bill(late=1, customer="Last Ltd")
    world.run()
    world.decides(Choice.CHANGE, text="My own words.")
    assert reminders() == (0, False)


def test_a_quick_click_sends_the_email_but_is_no_proof(world: World) -> None:
    world.bill(late=1)
    world.run()
    world.decides(Choice.APPROVE, seconds=1.5)
    assert len(world.sent) == 1
    with world.raw() as session:
        [reminders, *_] = area_views(session, get_agency(session))
    assert reminders.approvals == 0


def test_one_correction_and_the_agent_asks_again(free: World) -> None:
    free.trust(reminders=2)
    free.set(ask_above_cents=100_000)  # so this one comes to the owner
    free.bill(late=1)
    free.run()
    assert free.question.question is not None
    assert free.question.question["kind"] == QuestionKind.SEND_EMAIL
    free.decides(Choice.CHANGE, text="A friendlier version.")
    assert agency(free).trust[Area.REMINDERS] == 1
    assert "I’ll ask you about reminders again" in free.notes


# Requests in plain words


def test_nothing_changes_before_the_owner_confirms(free: World) -> None:
    free.bill(late=1, customer=ATLAS)
    free.run()
    wish = propose_instruction(free.services, "Leave Atlas Freight alone until 25 January")
    assert free.customer().hold_until is None
    confirm_instruction(free.services, wish, apply=False)
    assert free.customer().hold_until is None
    # Changing one's mind later means asking again.
    assert confirm_instruction(free.services, wish, apply=True) == []
    assert free.customer().hold_until is None


def test_a_customer_is_left_alone_until_the_day(free: World) -> None:
    free.bill(late=1)
    free.run()
    done = ask(free, "Leave Atlas Freight alone until 25 January")
    assert done.summary == "Don’t chase Atlas Freight until Monday 25 January"
    sent = len(free.sent)
    free.go_to(date(2027, 1, 22))
    free.run()
    assert len(free.sent) == sent
    free.go_to(date(2027, 1, 25))
    free.run()
    assert len(free.sent) == sent + 1


def test_chasing_starts_again_when_the_owner_says_so(free: World) -> None:
    free.bill(late=8)
    free.run()
    ask(free, "Leave Atlas Freight alone until 1 March")
    ask(free, "Start chasing Atlas again")
    assert free.customer().hold_until is None


def test_one_invoice_can_be_left_alone(free: World) -> None:
    first, second = free.bill(late=1), free.bill(late=1)
    ask_on = "2027-02-01"
    free.run()
    ask(free, f"Don't chase {first} until 1 February")
    assert str(free.invoices[first].hold_until) == ask_on
    assert free.invoices[second].hold_until is None


@pytest.mark.parametrize(
    ("text", "name", "value"),
    [
        ("Ask me before anything over $500", "ask_above_cents", 50_000),
        ("Be more direct please", "tone", Tone.DIRECT),
    ],
)
def test_limits_and_tone(world: World, text: str, name: str, value: object) -> None:
    ask(world, text)
    assert getattr(agency(world), name) == value


def test_a_goal_in_plain_words(world: World) -> None:
    ask(world, "I need $12,000 for payroll next Wednesday")
    [goal] = world.goals
    assert (goal.cents, goal.needed_on) == (1_200_000, date(2027, 1, 20))
    assert goal.approved_at is None  # the plan is a decision of its own


def test_what_the_agent_cannot_do_is_said_and_never_done(world: World) -> None:
    wish = ask(world, "Sue them all")
    assert wish.kind is InstructionKind.NOT_SUPPORTED
    assert wish.applied_at is None


def test_the_rules_read_a_request_when_the_model_is_away(world: World) -> None:
    world.before["read_instruction"].append(ModelUnavailable("Gemini isn’t answering"))
    assert ask(world, "Be more direct").kind is InstructionKind.SET_TONE


def test_an_unknown_request(world: World) -> None:
    with pytest.raises(NotFound):
        confirm_instruction(world.services, uuid4(), apply=True)


def test_news_starts_from_the_moment_the_owner_looked(world: World) -> None:
    before = world.now
    mark_seen(world.services)
    seen = agency(world).last_seen_at
    assert seen is not None
    assert seen > before
