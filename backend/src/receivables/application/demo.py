"""The Fernhill week: four made-up customers, a clock that can move, and what they do each day.

Stripe refuses due dates in the past, so the demo's invoices are due over the next days, and the
agent's own clock then moves past them.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from receivables.application.decisions import accept_plan
from receivables.application.intake import add_record, fetch_mail, take_alert
from receivables.application.ports import (
    DemoCustomer,
    DemoInvoice,
    LoggedTime,
    PretendMailbox,
    ServiceRefused,
)
from receivables.application.runs import carry_on, run_agent
from receivables.application.scopes import add_scope
from receivables.application.services import Services, get_agency
from receivables.db import models
from receivables.domain.bill import Line
from receivables.domain.calendar import is_working_day
from receivables.domain.desk import NotPossible
from receivables.domain.kinds import (
    Area,
    CaseKind,
    CaseState,
    Direction,
    InvoiceStatus,
    RecordKind,
)
from receivables.domain.rules import ALONE, WITHIN_LIMITS

ELM, DUNE, ATLAS, CEDAR = "Elm Dental", "Dune Hotels", "Atlas Freight", "Cedar & Co"
_START = timedelta(days=12)  # far enough ahead that every invoice can be late by then
_REMINDED = timedelta(days=5)  # the first reminders went out the Wednesday before
_RATE = 10_000
# Two months in, the owner lets it write to customers and agree small plans by itself.
_TRUST = {
    Area.REMINDERS: ALONE,
    Area.ANSWERS: ALONE,
    Area.EXPLANATIONS: WITHIN_LIMITS,
    Area.INSTALMENTS: WITHIN_LIMITS,
}
_SCOPE = """\
Statement of work for Atlas Freight

1. Photo editing, billed by the hour at $100 an hour.
2. Landing page with two rounds of revisions, billed by the hour at $100 an hour.
3. More than 24 hours of photo editing in a month needs written approval.
4. Work that isn’t listed here needs the customer’s written approval first.

Signed on {signed}
"""

_EVERYTHING = (  # children first, so foreign keys are never left dangling
    models.Sample,
    models.PlanLink,
    models.Decision,
    models.Replacement,
    models.Promise,
    models.Transfer,
    models.Record,
    models.Note,
    models.Effect,
    models.Event,
    models.Email,
    models.Message,
    models.Case,
    models.Invoice,
    models.Customer,
    models.Instruction,
    models.Goal,
    models.Run,
)


# What the customers do


@dataclass(frozen=True)
class Writes:
    customer: str
    text: str


@dataclass(frozen=True)
class Agrees:
    """Accepts the payment plan on its own page."""

    customer: str


@dataclass(frozen=True)
class Pays:
    """By card, whatever is due by now and isn't being discussed."""

    customer: str
    in_parts: bool = False  # never the whole invoice, because they said they can't


@dataclass(frozen=True)
class Transfers:
    """By bank, and without saying what it's for."""

    customer: str


type Action = Writes | Agrees | Pays | Transfers


@dataclass(frozen=True)
class Scene:
    title: str
    days: int  # after the Monday the week starts on
    at: time
    actions: tuple[Action, ...]


WEEK = (
    Scene(
        "Monday afternoon: Elm Dental and Dune Hotels answer",
        0,
        time(14),
        (
            Writes(ELM, "Hi, sorry, this slipped through! We’ll pay on Wednesday."),
            Writes(
                DUNE,
                "Hi, our finance team needs our order number on the invoice: PO-7741. "
                "We’ll send a bank transfer on Thursday.",
            ),
        ),
    ),
    Scene(
        "Tuesday morning: Atlas Freight and Cedar & Co answer",
        1,
        time(9, 30),
        (
            Writes(
                ATLAS,
                "Hi, we’ve looked at your invoice with the project team. We don’t think the "
                "photo editing took 22 hours. We also never asked for another round of changes "
                "on the landing page.",
            ),
            Writes(
                CEDAR,
                "Hello, this month is tight, so we can’t pay all of it at once. Could we split it?",
            ),
        ),
    ),
    Scene("Tuesday afternoon: Cedar & Co agrees to the plan", 1, time(14), (Agrees(CEDAR),)),
    Scene("Wednesday morning: Elm Dental pays by card", 2, time(9, 30), (Pays(ELM),)),
    Scene(
        "Thursday: Dune Hotels sends a bank transfer without a reference",
        3,
        time(10),
        (Transfers(DUNE),),
    ),
    Scene(
        "Friday: Atlas Freight and Cedar & Co pay",
        4,
        time(10),
        (Pays(ATLAS), Pays(CEDAR, in_parts=True)),
    ),
    Scene(
        "A month later: Cedar & Co pays the second part",
        35,
        time(10),
        (Pays(CEDAR, in_parts=True),),
    ),
)


# Starting


def customers_for(monday: date) -> tuple[DemoCustomer, ...]:
    """Everyone here is made up. ".example" addresses can never receive real email."""
    issued = monday - timedelta(days=40)
    work = _months_before(issued, 1)
    earlier = _months_before(issued, 2)

    def one(text: str, dollars: int) -> tuple[Line, ...]:
        return (Line("L1", text, dollars * 100),)

    def hours(ref: str, text: str, count: int, month: date) -> Line:
        end = _months_before(month, -1) - timedelta(days=1)
        return Line(ref, text, count * _RATE, Decimal(count), _RATE, text, month, end)

    def past(description: str, lines: tuple[Line, ...], days_late: int) -> DemoInvoice:
        sent = _working_day_of(work, 1)
        due = sent + timedelta(days=30)
        return DemoInvoice(description, lines, sent, due, due + timedelta(days=days_late))

    def late(description: str, lines: tuple[Line, ...], days: int) -> DemoInvoice:
        return DemoInvoice(description, lines, issued, monday - timedelta(days=days))

    return (
        DemoCustomer(
            ELM,
            "accounts@elmdental.example",
            "ELM",
            (
                past("Search ads, setup", one("Search ads, setup", 1_800), 2),
                late("Search ads, monthly care", one("Search ads, monthly care", 2_500), 6),
            ),
        ),
        DemoCustomer(
            DUNE,
            "finance@dunehotels.example",
            "DUNE",
            (
                past("Photo shoot", one("Photo shoot, two days", 2_200), 9),
                late("Booking page redesign", one("Booking page redesign", 4_800), 11),
            ),
        ),
        DemoCustomer(
            ATLAS,
            "dana@atlasfreight.example",
            "ATLAS",
            (
                past(f"Work in {earlier:%B}", (hours("L1", "Homepage copy", 6, earlier),), 4),
                late(
                    f"Work in {work:%B}",
                    (
                        hours("L1", "Photo editing", 22, work),
                        hours("L2", "Landing page revisions", 10, work),
                    ),
                    10,
                ),
            ),
        ),
        DemoCustomer(
            CEDAR,
            "office@cedarandco.example",
            "CEDAR",
            (
                past("Logo and colours", one("Logo and colours", 1_500), 6),
                late("Website redesign", one("Website redesign, final payment", 6_000), 7),
            ),
        ),
    )


def hours_for(monday: date) -> tuple[LoggedTime, ...]:
    """What Fernhill's team logged for Atlas Freight. Four hours fewer than it billed."""
    work = _months_before(monday - timedelta(days=40), 1)
    earlier = _months_before(work, 1)
    rows = (
        (earlier, 10, "Homepage copy", 6, "Homepage copy, final"),
        (work, 2, "Photo editing", 8, "First 40 photos"),
        (work, 4, "Photo editing", 6, "Next 30 photos"),
        (work, 7, "Photo editing", 4, "Retouching. Client is picky about skin tones"),
        (work, 9, "Landing page revisions", 5, "Round 1: hero and pricing"),
        (work, 13, "Landing page revisions", 5, "Round 3, asked for by Dana"),
    )
    return tuple(
        LoggedTime(
            external_id=str(number),
            client=ATLAS,
            task=task,
            person="Priya Shah",
            day=_working_day_of(month, nth),
            hours=Decimal(count),
            note=note,
        )
        for number, (month, nth, task, count, note) in enumerate(rows, start=1)
    )


def start_demo(services: Services) -> None:
    """Forget any earlier demo, create fresh invoices, and play the days before the week."""
    zone = _zone(services)
    monday = (services.real_now().astimezone(zone) + _START).date()
    while monday.weekday():
        monday += timedelta(days=1)
    services.billing.restart_demo(customers_for(monday))
    services.time_log.restart_demo(hours_for(monday))
    with services.sessions.begin() as session:
        for table in _EVERYTHING:
            session.execute(delete(table))
        agency = get_agency(session)
        agency.started_at = services.real_now()
        agency.paused = False
        agency.trust = {area.value: level for area, level in _TRUST.items()}
        agency.learned = {}
        agency.demo_monday, agency.demo_step = monday, 0
        agency.clock_ahead_seconds = 0
        for name in ("last_seen_at", "digest_at", "mail_checked_at", "money_checked_at"):
            setattr(agency, name, None)
    _go_to(services, monday - _REMINDED, time(10))
    run_agent(services, "demo")
    _add_records(services, monday)
    _go_to(services, monday, time(10))
    run_agent(services, "demo")


def _add_records(services: Services, monday: date) -> None:
    """What the owner has uploaded, and a project email the agent was copied in on."""
    work = _months_before(monday - timedelta(days=40), 1)
    signed = _working_day_of(_months_before(work, 1), 14)
    with services.sessions() as session:
        atlas = session.scalars(
            select(models.Customer).where(models.Customer.name == ATLAS)
        ).first()
    if atlas is None:
        raise ServiceRefused("The demo’s invoices haven’t arrived from Stripe")
    scope = _SCOPE.format(signed=f"{signed.day} {signed:%B %Y}")
    add_scope(services, atlas.id, "Signed scope, Atlas Freight.txt", scope.encode())
    with services.sessions.begin() as session:
        add_record(
            session,
            atlas.id,
            RecordKind.EMAIL,
            "demo-project-email",
            day=_working_day_of(work, 12),
            title="Landing page",
            text="Hi Priya, could you do one more round on the landing page? "
            "Happy to pay for the extra time. Dana",
            from_customer=True,
            person="Dana Cole <dana@atlasfreight.example>",
        )


def _months_before(day: date, count: int) -> date:
    """The first of the month, so many months earlier."""
    index = day.year * 12 + day.month - 1 - count
    return date(index // 12, index % 12 + 1, 1)


def _working_day_of(month: date, nth: int) -> date:
    day = month - timedelta(days=1)
    for _ in range(nth):
        day += timedelta(days=1)
        while not is_working_day(day):
            day += timedelta(days=1)
    return day


# Playing


def next_scene(agency: models.Agency) -> Scene | None:
    if agency.demo_monday is None or agency.demo_step >= len(WEEK):
        return None
    return WEEK[agency.demo_step]


def play_next(services: Services) -> None:
    """The customers do what they do next. With a real inbox, the emails are up to real people."""
    with services.sessions.begin() as session:
        agency = get_agency(session)
        scene, monday = next_scene(agency), agency.demo_monday
        if scene is None or monday is None:
            raise NotPossible("The story is over. Start the demo again to replay it.")
        agency.demo_step += 1
    day = monday + timedelta(days=scene.days)
    _go_to(services, day, scene.at)
    for action in scene.actions:
        with services.sessions() as session:
            customer = session.scalars(
                select(models.Customer).where(models.Customer.name == action.customer)
            ).first()
        if customer:
            _play(services, action, customer, day)
    run_agent(services, "demo")


def _play(services: Services, action: Action, customer: models.Customer, day: date) -> None:
    match action:
        case Writes(_, text):
            _write(services, customer, text)
        case Agrees():
            _agree(services, customer)
        case Pays(_, in_parts):
            for external_id in _payable(services, customer, day, in_parts=in_parts):
                take_alert(services, services.billing.pay_by_card(external_id))
        case Transfers():
            with services.sessions() as session:
                owed = sum(i.owed for i in _open_invoices(session, customer))
            if owed:
                sent = services.billing.send_transfer(customer.external_id, owed, "")
                take_alert(services, sent)
    carry_on(services, customer.id)


def _write(services: Services, customer: models.Customer, text: str) -> None:
    mailbox = services.mailbox
    if not isinstance(mailbox, PretendMailbox):
        return
    with services.sessions() as session:
        last = session.scalars(
            select(models.Message)
            .where(
                models.Message.customer_id == customer.id,
                models.Message.direction == Direction.OUT,
            )
            .order_by(models.Message.at.desc())
        ).first()
    mailbox.customer_writes(
        customer.email or "", text, answers=last.external_id if last else None, subject="Invoice"
    )
    fetch_mail(services)


def _agree(services: Services, customer: models.Customer) -> None:
    with services.sessions() as session:
        found = session.execute(
            select(models.PlanLink.token, models.Case)
            .join(models.Case, models.PlanLink.case_id == models.Case.id)
            .where(models.Case.customer_id == customer.id, models.Case.state == CaseState.CUSTOMER)
        ).first()
    if found:
        token, case = found
        accept_plan(services, token, len(case.data["offers"]))


def _payable(
    services: Services, customer: models.Customer, day: date, *, in_parts: bool
) -> list[str]:
    with services.sessions() as session:
        cases = session.scalars(
            select(models.Case).where(
                models.Case.customer_id == customer.id, models.Case.state != CaseState.CLOSED
            )
        ).all()
        busy = {
            invoice_id
            for case in cases
            if case.state in (CaseState.AGENT, CaseState.OWNER)
            for invoice_id in case.invoice_ids
        }
        parts = {
            invoice_id
            for case in cases
            if case.kind is CaseKind.PLAN and case.state is CaseState.RUNNING
            for invoice_id in case.invoice_ids
        }
        return [
            invoice.external_id
            for invoice in _open_invoices(session, customer)
            if invoice.due_on <= day
            and invoice.id not in busy
            and (invoice.id in parts or not in_parts)
        ]


def _open_invoices(session: Session, customer: models.Customer) -> Sequence[models.Invoice]:
    return session.scalars(
        select(models.Invoice).where(
            models.Invoice.customer_id == customer.id,
            models.Invoice.status == InvoiceStatus.OPEN,
        )
    ).all()


# The clock


def move_clock(services: Services, by: timedelta) -> None:
    """Move forward, landing on a working morning so emails can go out straight away."""
    day = (services.now().astimezone(_zone(services)) + by).date()
    while not is_working_day(day):
        day += timedelta(days=1)
    _go_to(services, day, time(10))
    run_agent(services, "demo")


def _go_to(services: Services, day: date, at: time) -> None:
    """Never backwards: things have happened already."""
    zone = _zone(services)
    wanted = datetime.combine(day, at, tzinfo=zone).astimezone(UTC)
    with services.sessions.begin() as session:
        agency = get_agency(session)
        ahead = int((wanted - services.real_now()).total_seconds())
        agency.clock_ahead_seconds = max(ahead, agency.clock_ahead_seconds)


def _zone(services: Services) -> ZoneInfo:
    with services.sessions() as session:
        return ZoneInfo(get_agency(session).timezone)
