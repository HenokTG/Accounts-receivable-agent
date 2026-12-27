"""The power goes out at every single moment of every workflow: before and after each call to an
outside service, and before and after each write to the database. After a restart the story has to
end exactly as it does without a power cut: no email twice, no invoice replaced twice, nothing
forgotten.
"""

import os
from collections.abc import Callable
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine

from receivables.domain.bill import Line
from receivables.domain.kinds import Choice
from tests.agency import World, outcome
from tests.conftest import empty, make_world

# Every moment by default. A larger step makes a quick check quicker still.
EVERY = int(os.environ.get("POWER_CUT_EVERY", "1"))
NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))
PHOTOS = Line("L1", "Photo editing", 220_000, Decimal(22), 10_000, "Photo editing", *NOVEMBER)


def says(world: World, text: str) -> None:
    """The customer's own email isn't ours to lose, but our run that reads it may die."""
    world.writes(text, run=False)
    world.survive(world.run)


def next_day(world: World) -> None:
    before = world.today
    while world.today == before:
        world.later(hours=1)
    world.go_to(world.today)
    world.survive(world.run)


def pays(world: World, number: str) -> None:
    world.pays(number, alert=False)
    world.survive(world.run)


def reminder_and_promise(world: World) -> None:
    number = world.bill(late=1)
    world.survive(world.run)
    says(world, "Sorry, we'll pay on Wednesday.")
    next_day(world)
    pays(world, number)


def dispute(world: World) -> None:
    world.bill(late=10, lines=(PHOTOS,))
    world.log("Photo editing", 18, date(2026, 11, 5))
    world.survive(world.run)
    says(world, "Hi, the photo editing didn't take 22 hours.")
    if world.questions:
        world.survive(lambda: world.questions and world.decides(Choice.APPROVE))
    world.survive(world.run)
    pays(world, "ATLAS-0002")


def payment_plan(world: World) -> None:
    world.bill(600_000, late=8)
    world.survive(world.run)
    says(world, "This month is tight. Could we split it?")
    world.survive(world.agrees)
    world.survive(world.run)
    pays(world, "ATLAS-0002")
    pays(world, "ATLAS-0003")


def order_number_and_transfer(world: World) -> None:
    world.bill(480_000, late=8)
    world.survive(world.run)
    says(world, "We need our order number on the invoice: PO-7741.")
    world.billing.send_transfer(world.customer().external_id, 480_000, "")
    world.survive(world.run)


def paid_another_way(world: World) -> None:
    world.bill(late=8)
    world.survive(world.run)
    says(world, "We already paid this by cheque last week.")
    world.survive(lambda: world.questions and world.decides(Choice.APPROVE))
    world.survive(world.run)


def new_contact(world: World) -> None:
    world.bill(late=8)
    world.survive(world.run)
    says(world, "Please send this to finance@atlas.example, they handle invoices.")
    world.survive(lambda: world.questions and world.decides(Choice.APPROVE))
    world.survive(world.run)


STORIES = (
    reminder_and_promise,
    dispute,
    payment_plan,
    order_number_and_transfer,
    paid_another_way,
    new_contact,
)
PARTS = 3  # so that a machine with several cores can share the work


def play(engine: Engine, story: Callable[[World], None], cut_at: int | None = None) -> World:
    empty(engine)
    world = make_world(engine)
    world.let_it_work()
    world.power.cut_at = cut_at
    story(world)
    return world


@pytest.mark.parametrize("part", range(PARTS))
@pytest.mark.parametrize("story", STORIES, ids=lambda story: story.__name__)
def test_a_power_cut_changes_nothing(
    engine: Engine, story: Callable[[World], None], part: int
) -> None:
    whole = play(engine, story)
    expected, moments = outcome(whole), whole.power.moments
    assert expected["waiting"] == 0
    assert moments > 40
    for cut_at in range(1 + part, moments + 1, PARTS * EVERY):
        world = play(engine, story, cut_at)
        assert outcome(world) == expected, f"after a power cut at moment {cut_at} of {moments}"
