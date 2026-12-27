"""Thousands of random weeks. Customers and owners do anything at any time, and the engine must
keep its promises: see `World._check` for the list."""

import os
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from receivables.domain.desk import NotPossible
from receivables.domain.events import GoalApproved, HoldChanged, InvoiceSeen, MailBounced
from receivables.domain.kinds import Area, CaseKind, CaseState, Choice, InvoiceStatus, PointKind
from receivables.domain.reading import Point
from receivables.domain.rules import Rules
from receivables.domain.state import Case, PlanData
from tests.domain.world import FREE, World, finds

SHARDS = 8
WEEKS = int(os.environ.get("RANDOM_WEEKS", "1000"))  # the full run uses 10,000

# Most things customers say lead somewhere. Only a few go straight to the owner.
KINDS = [
    *PointKind,
    *[PointKind.DISPUTE, PointKind.INSTALMENTS, PointKind.PROMISE, PointKind.ORDER_NUMBER] * 6,
    *[PointKind.ACCEPTS, PointKind.SPLIT, PointKind.PAYMENT_FOR, PointKind.WRONG_PERSON] * 2,
]
small = st.integers(0, 7)
amounts = st.sampled_from([50_000, 120_000, 120_000, 250_000, 600_000, 900_000])
points = st.tuples(st.sampled_from(KINDS), small, st.sampled_from([None, 1, 2, 5, 9, 20]))
actions = st.one_of(
    st.tuples(st.just("bill"), amounts, st.integers(-20, 40)),
    st.tuples(st.just("write"), st.lists(points, min_size=1, max_size=3), st.booleans()),
    st.tuples(st.just("pay"), small, small),
    st.tuples(st.just("transfer"), small, st.sampled_from(["", "ref", "sum", "less", "odd"])),
    st.tuples(st.just("decide"), small, small),
    st.tuples(st.just("agree"), small, small),
    *[st.tuples(st.just("go on"), small, small)] * 5,
    st.tuples(st.just("wait"), st.sampled_from([1, 3, 24, 24, 72, 168, 400]), small),
    st.tuples(st.just("wait"), st.sampled_from([1, 24, 72, 168]), small),
    st.tuples(st.just("hold"), small, st.sampled_from([None, 3, 15])),
    st.tuples(st.just("goal"), st.integers(3, 20), small),
    st.tuples(st.just("void"), small, small),
    st.tuples(st.just("fail"), small, small),
    st.tuples(st.just("bounce"), small, small),
)
trust = st.fixed_dictionaries({area: st.integers(1, 3) for area in Area})


@pytest.mark.parametrize("shard", range(SHARDS))
def test_the_promises_hold_whatever_happens(shard: int) -> None:
    @settings(
        max_examples=max(1, WEEKS // SHARDS),
        deadline=None,
        suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
        database=None,
    )
    @given(
        script=st.lists(actions, min_size=3, max_size=30),
        levels=trust,
        credit=st.sampled_from([0, 0, 20_000, 40_000]),
        unclear=st.booleans(),
        contract=st.booleans(),
    )
    def run(
        script: list[tuple[str, object, object]],
        levels: dict[Area, int],
        credit: int,
        unclear: bool,
        contract: bool,
    ) -> None:
        rules: Rules = replace(FREE, trust=levels, ask_above_cents=500_000)
        world = World(rules=rules)
        world.find = lambda _: finds(credit, unclear=unclear, contract=contract)
        for number, (name, one, two) in enumerate(script):
            with suppress(NotPossible):
                _do(world, name, one, two)
            if number % 3 != shard % 3:  # sometimes the work has to wait
                world.work()
        world.fails.clear()
        world.wait(days=3)

    run()


def _do(world: World, name: str, one: object, two: object) -> None:
    invoices = world.customer.open_invoices
    match name, one, two:
        case "bill", int(cents), int(late):
            world.bill(cents, late=late)
        case "write", list(said), bool(automatic) if invoices:
            world.writes(*(_point(world, *point) for point in said[: 1 + automatic]))
        case "pay", int(n), _ if invoices:
            invoice = invoices[n % len(invoices)]
            if world.bills[invoice.external_id].status is InvoiceStatus.OPEN:
                world.pays(invoice)
        case "transfer", int(n), str(how) if invoices:
            invoice = invoices[n % len(invoices)]
            cents = {"sum": sum(i.owed for i in invoices[:2]), "less": invoice.owed - 20_000}
            reference = invoice.number if how == "ref" else ""
            world.transfers(cents.get(how, 77_700 if how == "odd" else invoice.owed), reference)
        case "decide", int(n), int(m):
            _decide(world, n, m)
        case "agree", int(n), _:
            plans = [
                case
                for case in world.customer.open_cases
                if isinstance(case.data, PlanData) and case.data.offers
            ]
            if plans:
                world.agrees(plans[n % len(plans)])
        case "go on", int(n), int(m):
            _go_on(world, n, m)
        case "wait", int(hours), _:
            world.wait(hours=hours)
        case "hold", int(n), days:
            until = world.today + timedelta(days=days) if isinstance(days, int) else None
            about = invoices[n % len(invoices)].id if invoices and n % 2 else None
            world.happen(HoldChanged(until, "Asked", about))
        case "goal", int(days), _:
            world.happen(GoalApproved(world.today + timedelta(days=days)))
        case "void", int(n), _ if invoices:
            invoice = invoices[n % len(invoices)]
            bill = world.bills[invoice.external_id]
            if bill.status is InvoiceStatus.OPEN and not invoice.replacing:
                world.bills[invoice.external_id] = replace(bill, status=InvoiceStatus.VOID)
                world.happen(InvoiceSeen(world.bills[invoice.external_id]))
        case "fail", _, _:
            world.fails.append("It didn’t work.")
        case "bounce", _, _:
            world.happen(MailBounced("The address doesn’t exist."))
        case _:
            pass


def _point(world: World, kind: PointKind, which: int, days: int | None) -> Point:
    invoices = world.customer.open_invoices
    ids = tuple(i.id for i in invoices)
    if which < 4:
        ids = (invoices[which % len(invoices)].id,)
    dated = kind in (PointKind.PROMISE, PointKind.WAIT) and days is not None
    return Point(
        kind,
        ids,
        f"They say {kind}",
        day=world.today + timedelta(days=days or 0) if dated else None,
        contact="new@dune.example" if kind is PointKind.WRONG_PERSON and days else "",
        order_number=f"PO-{which}" if kind is PointKind.ORDER_NUMBER and days else "",
    )


def _go_on(world: World, n: int, m: int) -> None:
    """The obvious next step in one of the open cases, so that weeks go deep and not only wide."""
    cases = world.customer.open_cases
    if not cases and world.customer.open_invoices and n % 2:
        world.writes(_point(world, PointKind.PROMISE, 5, m))  # a day, and later perhaps another
        return
    if not cases:
        world.bill([120_000, 280_000, 600_000][n % 3], late=m)
        return
    case = cases[n % len(cases)]
    about = [i for i in world.customer.open_invoices if case.covers(i.id)]
    if case.state is CaseState.OWNER:
        _decide(world, world_index(world, case), m // 3)
    elif case.kind is CaseKind.PLAN and case.state is CaseState.CUSTOMER:
        world.agrees(case) if m < 5 else world.says(PointKind.INSTALMENTS, about[0])
    elif case.kind is CaseKind.PLAN and case.state is CaseState.RUNNING:
        world.pays(about[0]) if m < 4 else world.wait(days=20)
    elif case.kind is CaseKind.DISPUTE and case.state is CaseState.CUSTOMER:
        kinds = [PointKind.DISPUTE, PointKind.ACCEPTS, PointKind.INSTALMENTS, PointKind.SPLIT]
        world.says(kinds[m % 4], about[0]) if m < 6 else world.wait(days=8)
    elif case.kind is CaseKind.PAYMENT and case.state is CaseState.CUSTOMER and about:
        world.says(PointKind.PAYMENT_FOR, *about[: 1 + m % 3])
    elif case.state is CaseState.CUSTOMER and about:
        world.writes(_point(world, PointKind.PROMISE, 5, m)) if m < 4 else world.wait(days=8)
    else:
        world.work()


def world_index(world: World, case: Case) -> int:
    asked = [other for other in world.customer.open_cases if other.state is CaseState.OWNER]
    return asked.index(case)


def _decide(world: World, n: int, m: int) -> None:
    asked = [case for case in world.customer.open_cases if case.state is CaseState.OWNER]
    if not asked:
        return
    case = asked[n % len(asked)]
    assert case.question
    choice = case.question.choices[m % len(case.question.choices)]
    text = "new@dune.example" if case.kind is CaseKind.HANDOVER else "My own words"
    invoices = world.customer.open_invoices
    world.decides(
        case,
        choice,
        text=text if choice in (Choice.REPLY, Choice.CHANGE) else "",
        cents=30_000 if choice is Choice.CHANGE else None,
        day=world.today + timedelta(days=9) if choice is Choice.NEW_DATES else None,
        invoice_ids=tuple(i.id for i in invoices[: 1 + n % 2]) if choice is Choice.PLACE else (),
    )
