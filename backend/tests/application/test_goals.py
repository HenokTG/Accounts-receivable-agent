"""The cash goal: set, planned, watched, reached or missed."""

from datetime import date, timedelta

import pytest

from receivables.application.goals import (
    Outlook,
    approve_goal,
    end_goal,
    outlook,
    plan_lines,
    set_goal,
)
from receivables.application.runs import carry_on
from receivables.application.services import NotFound, get_agency
from receivables.domain.desk import NotPossible
from receivables.domain.kinds import Choice
from tests.agency import World

NEXT_WEDNESDAY = date(2027, 1, 20)


def look(world: World) -> Outlook:
    with world.raw() as session:
        found = outlook(session, get_agency(session), world.today)
    assert found is not None
    return found


def test_the_day_customers_have_to_pay_by_is_counted_back(free: World) -> None:
    set_goal(free.services, 500_000, NEXT_WEDNESDAY)
    [goal] = free.goals
    assert goal.collect_by == date(2027, 1, 15)  # two working days to pay out, one to spare


def test_a_goal_that_new_payments_cannot_reach_is_refused(free: World) -> None:
    with pytest.raises(NotPossible, match="too soon"):
        set_goal(free.services, 500_000, free.today + timedelta(days=1))
    assert free.goals == []


def test_the_plan_starts_the_next_step_for_everyone_who_is_late(free: World) -> None:
    free.bill(late=3)
    free.bill(late=4, customer="Birch Clinic")
    free.run()
    before = len(free.sent)
    free.go_to(date(2027, 1, 13))
    free.run()
    assert len(free.sent) == before  # the routine would still wait
    set_goal(free.services, 500_000, NEXT_WEDNESDAY)
    [goal] = free.goals
    carry_on(free.services, *approve_goal(free.services, goal.id))
    assert len(free.sent) == before + 2
    assert approve_goal(free.services, goal.id) == []  # clicked twice


def test_a_new_goal_replaces_the_old_one(free: World) -> None:
    set_goal(free.services, 500_000, NEXT_WEDNESDAY)
    set_goal(free.services, 700_000, NEXT_WEDNESDAY)
    assert [(goal.cents, goal.ended_at is None) for goal in free.goals] == [
        (500_000, False),
        (700_000, True),
    ]
    with pytest.raises(NotFound):
        approve_goal(free.services, free.goals[0].id)


def test_only_money_that_came_since_the_goal_counts(free: World) -> None:
    free.bill(100_000, late=20, paid_after=2)
    new = free.bill(250_000, late=3)
    free.run()
    set_goal(free.services, 250_000, NEXT_WEDNESDAY)
    assert look(free).paid_cents == 0
    free.go_to(date(2027, 1, 12))
    free.pays(new)
    free.run()
    assert look(free).paid_cents == 250_000
    assert free.notes.count("You have the $2,500 you needed") == 1
    free.run()
    assert free.notes.count("You have the $2,500 you needed") == 1


def test_a_missed_goal_is_said_plainly(free: World) -> None:
    free.bill(250_000, late=3)
    free.run()
    set_goal(free.services, 250_000, NEXT_WEDNESDAY)
    free.go_to(date(2027, 1, 21))
    free.run()
    assert "Your goal was missed: $0 of $2,500 came in time" in free.notes
    assert free.goals[0].ended_at is not None


def test_the_owner_hears_early_that_it_looks_hard_and_only_once(free: World) -> None:
    free.bill(250_000, late=3)
    free.run()
    set_goal(free.services, 900_000, NEXT_WEDNESDAY)
    free.run()
    free.run()
    assert free.notes.count("Your goal looks hard to reach") == 1


def test_a_yes_shows_what_it_does_for_the_goal(world: World) -> None:
    world.bill(250_000, late=3)
    world.run()
    set_goal(world.services, 250_000, NEXT_WEDNESDAY)
    found = look(world)
    [customer] = found.customers.values()
    [case] = customer.open_cases
    lift = found.after_yes(customer, case)
    assert lift is not None
    before, after, goal = lift
    assert after.percent > before.percent
    assert goal > found.chance
    [line] = plan_lines(found)
    assert (line.cents, line.percent) == (250_000, before.percent)
    world.decides(Choice.APPROVE)
    assert look(world).chance == pytest.approx(goal, abs=0.02)


def test_a_goal_can_be_dropped(free: World) -> None:
    set_goal(free.services, 500_000, NEXT_WEDNESDAY)
    end_goal(free.services, free.goals[0].id)
    free.run()
    assert not any("goal" in note for note in free.notes)
