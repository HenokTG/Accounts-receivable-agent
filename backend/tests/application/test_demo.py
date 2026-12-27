"""The Fernhill week from the design document. The same numbers have to come out every time."""

from datetime import timedelta

import pytest

from receivables.application.demo import WEEK, move_clock, play_next, start_demo
from receivables.application.goals import approve_goal, outlook
from receivables.application.owner import confirm_instruction, propose_instruction
from receivables.application.runs import carry_on
from receivables.application.services import get_agency, local_day
from receivables.db.models import Goal
from receivables.domain.desk import NotPossible
from receivables.domain.kinds import CaseKind, CaseState, Choice, InvoiceStatus, Outcome
from tests.agency import World


def goal_of(world: World) -> Goal:
    [goal] = world.goals
    return goal


def chance(world: World) -> int:
    with world.raw() as session:
        agency = get_agency(session)
        found = outlook(session, agency, local_day(agency, world.services.now()))
    assert found is not None
    return round(found.chance * 100)


def start(world: World) -> None:
    """The owner's first two decisions: the goal, and the plan for it."""
    start_demo(world.services)
    wish = propose_instruction(world.services, "I need $12,000 for payroll next Wednesday")
    confirm_instruction(world.services, wish, apply=True)
    carry_on(world.services, *approve_goal(world.services, goal_of(world).id))


def play(world: World, scene: str) -> None:
    with world.raw() as session:
        assert WEEK[get_agency(session).demo_step].title.startswith(scene)
    play_next(world.services)


def test_the_week_goes_as_the_design_says(world: World) -> None:
    start(world)
    assert chance(world) == 31
    play(world, "Monday afternoon")
    assert chance(world) == 62
    play(world, "Tuesday morning")
    assert chance(world) == 19
    play(world, "Tuesday afternoon")
    assert chance(world) == 26
    play(world, "Wednesday")
    assert chance(world) == 27

    question = world.question  # the only one of the whole week
    assert question.kind is CaseKind.DISPUTE
    assert question.data["credit_cents"] == 40_000
    world.decides(Choice.APPROVE)
    assert chance(world) == 72

    play(world, "Thursday")
    play(world, "Friday")
    began = goal_of(world).created_at.date()
    paid = [i.paid_cents for i in world.invoices.values() if i.paid_on and i.paid_on > began]
    assert sum(paid) == 1_310_000
    assert "You have the $12,000 you needed" in world.notes

    play(world, "A month later")
    assert world.open_cases == []
    assert world.unfinished == []
    assert all(invoice.status is not InvoiceStatus.OPEN for invoice in world.invoices.values())
    plan = next(case for case in world.cases if case.kind is CaseKind.PLAN)
    assert plan.outcome is Outcome.PAID
    assert goal_of(world).ended_at is not None


def test_the_story_can_be_told_again(world: World) -> None:
    start(world)
    play(world, "Monday afternoon")
    start(world)
    assert chance(world) == 31
    assert world.cases == []
    play(world, "Monday afternoon")
    assert chance(world) == 62


def test_after_the_last_scene_there_is_nothing_left_to_play(world: World) -> None:
    start_demo(world.services)
    for _ in WEEK:
        play_next(world.services)
        if world.questions:
            world.decides(Choice.APPROVE)
    with pytest.raises(NotPossible, match="over"):
        play_next(world.services)


def test_nobody_decides_for_the_owner_however_long_it_takes(world: World) -> None:
    start(world)
    play(world, "Monday afternoon")
    play(world, "Tuesday morning")
    for _ in range(15):
        move_clock(world.services, timedelta(days=1))
    dispute = next(case for case in world.questions if case.kind is CaseKind.DISPUTE)
    assert dispute.state is CaseState.OWNER
    assert world.billed("ATLAS-0002").status is InvoiceStatus.OPEN
    assert any("We need a little longer" in mail.body for mail in world.sent)
