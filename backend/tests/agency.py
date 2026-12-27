"""A whole small agency for tests: the real code and a real database, with pretend services that can
fail on demand, a clock the test moves, and a power switch."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from receivables.adapters import stand_ins
from receivables.adapters.common import afternoon
from receivables.adapters.stand_ins import StandInBilling, StandInMailbox, StandInTimeLog
from receivables.application import books, runs
from receivables.application.decisions import Answer, CaseMoved, accept_plan, decide
from receivables.application.intake import take_alert
from receivables.application.ports import (
    BilledCustomer,
    BilledInvoice,
    LanguageModel,
    LoggedTime,
)
from receivables.application.services import Services, get_agency
from receivables.db.models import (
    Case,
    Customer,
    Effect,
    Email,
    Event,
    Goal,
    Invoice,
    Note,
    PlanLink,
    StandInMail,
)
from receivables.domain.bill import Line
from receivables.domain.calendar import next_working_day
from receivables.domain.kinds import (
    Area,
    CaseState,
    Choice,
    Direction,
    EmailState,
    InvoiceStatus,
)

NEW_YORK = ZoneInfo("America/New_York")
MONDAY = datetime(2027, 1, 11, 15, tzinfo=UTC)  # ten in the morning in New York
ATLAS = "Atlas Freight"
FREE = {Area.REMINDERS: 3, Area.ANSWERS: 3, Area.EXPLANATIONS: 2, Area.INSTALMENTS: 2}
_CALLS = {
    "billing": (
        "open_invoices",
        "paid_invoices",
        "invoice",
        "transfers_since",
        "replace",
        "add_order_number",
        "place",
        "mark_paid",
    ),
    "mailbox": ("send", "received_since", "read"),
    "time_log": ("entries",),
    "model": ("read_reply", "write_words", "investigate", "read_instruction"),
}


class PowerCut(BaseException):
    """The process dies. It's no Exception, so no error handling can catch it."""


@dataclass
class Power:
    """Counts every moment at which a real process could die, and can cut the power at one."""

    moments: int = 0
    cut_at: int | None = None

    def moment(self) -> None:
        self.moments += 1
        if self.moments == self.cut_at:
            raise PowerCut


@dataclass
class World:
    services: Services
    billing: StandInBilling
    mailbox: StandInMailbox
    time_log: StandInTimeLog
    model: LanguageModel
    raw: sessionmaker[Session]  # the pretend services' own connection: the power never fails there
    power: Power = field(default_factory=Power)
    now: datetime = MONDAY
    # The next failures of a call by its name, before or after it has done its work.
    before: dict[str, list[Exception]] = field(default_factory=lambda: defaultdict(list))
    after: dict[str, list[Exception]] = field(default_factory=lambda: defaultdict(list))
    calls: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        for part, names in _CALLS.items():
            service = getattr(self, part)
            for name in names:
                setattr(service, name, self._watched(name, getattr(service, name)))
        event.listen(self.services.sessions, "before_commit", lambda _: self.power.moment())
        event.listen(self.services.sessions, "after_commit", lambda _: self.power.moment())

    def _watched(self, name: str, call: Callable[..., Any]) -> Callable[..., Any]:
        def watched(*args: Any, **named: Any) -> Any:
            self.power.moment()
            self.calls.append(name)
            if self.before[name]:
                raise self.before[name].pop(0)
            result = call(*args, **named)
            if self.after[name]:
                raise self.after[name].pop(0)
            self.power.moment()
            return result

        return watched

    # Time

    def tick(self) -> datetime:
        """Time always goes on a little, so whatever happens second is later."""
        self.now += timedelta(milliseconds=1)
        return self.now

    def later(self, **by: float) -> None:
        self.now += timedelta(**by)

    def go_to(self, day: date, hour: int = 10) -> None:
        self.now = datetime.combine(day, time(hour), tzinfo=NEW_YORK).astimezone(UTC)

    @property
    def today(self) -> date:
        return self.now.astimezone(NEW_YORK).date()

    def next_days(self, count: int) -> None:
        """Working mornings, with a run on each of them."""
        for _ in range(count):
            self.go_to(next_working_day(self.today))
            self.run()

    # Stripe and the time log

    def bill(
        self,
        cents: int = 250_000,
        *,
        late: int = 1,
        customer: str = ATLAS,
        lines: Sequence[Line] = (),
        paid_after: int | None = None,
        **facts: Any,
    ) -> str:
        """An invoice in the pretend Stripe. Returns its number."""
        due = self.today - timedelta(days=late)
        lines = tuple(lines) or (Line("L1", "Design work", cents),)
        prefix = customer.split(maxsplit=1)[0].upper()
        known = [i for i in self.billing._invoices() if i.customer.name == customer]
        paid_on = due + timedelta(days=paid_after) if paid_after is not None else None
        total = sum(line.cents for line in lines)
        email = f"pay@{customer.split(maxsplit=1)[0].lower()}.example"
        external_id = f"in_{uuid4().hex[:14]}"
        invoice = BilledInvoice(
            external_id=external_id,
            customer=BilledCustomer(f"cus_{prefix.lower()}", customer, email),
            number=f"{prefix}-{len(known) + 1:04d}",
            description="Design work",
            amount_due=total,
            amount_paid=total if paid_on else 0,
            currency="usd",
            issued_at=afternoon(due - timedelta(days=30)),
            due_at=afternoon(due),
            status=InvoiceStatus.PAID if paid_on else InvoiceStatus.OPEN,
            lines=lines,
            paid_at=afternoon(paid_on) if paid_on else None,
            pay_url=f"http://localhost:8000/pay/{external_id}",
        )
        invoice = replace(invoice, **facts)
        self._store("invoice", external_id, stand_ins._INVOICE, invoice)
        return invoice.number

    def log(self, task: str, hours: float, day: date, *, customer: str = ATLAS) -> None:
        with self.raw() as session:
            number = len(stand_ins._rows(session, "time", stand_ins._TIME)) + 1
        entry = LoggedTime(str(number), customer, task, "Priya", day, Decimal(str(hours)), "")
        self._store("time", f"time-{number}", stand_ins._TIME, entry)

    def _store(self, kind: str, key: str, shape: Any, value: Any) -> None:
        with self.raw.begin() as session:
            stand_ins._save(session, kind, key, shape, value)

    def billed(self, number: str) -> BilledInvoice:
        return next(i for i in self.billing._invoices() if i.number == number)

    def pays(self, number: str, *, alert: bool = True) -> None:
        news = self.billing.pay_by_card(self.billed(number).external_id)
        if alert:
            self.hears(news)

    def transfers(self, cents: int, reference: str = "", *, customer: str = ATLAS) -> None:
        customer_id = self.customer(customer).external_id
        self.hears(self.billing.send_transfer(customer_id, cents, reference))

    def hears(self, alert: Any) -> None:
        customer_id = take_alert(self.services, alert)
        if customer_id:
            runs.carry_on(self.services, customer_id)

    # Emails

    def writes(self, text: str, *, customer: str = ATLAS, run: bool = True) -> None:
        """The customer answers our last email."""
        address = self.customer(customer).email or ""
        with self.raw() as session:
            last = session.scalars(
                select(StandInMail)
                .where(StandInMail.direction == Direction.OUT, StandInMail.address == address)
                .order_by(StandInMail.at.desc(), StandInMail.id)
            ).first()
        self.mailbox.customer_writes(address, text, answers=last.id if last else None)
        if run:
            self.run()

    @property
    def sent(self) -> list[StandInMail]:
        """Everything that reached a customer, in order."""
        with self.raw() as session:
            query = select(StandInMail).where(StandInMail.direction == Direction.OUT)
            return list(session.scalars(query.order_by(StandInMail.at)))

    @property
    def last_email(self) -> str:
        return self.sent[-1].body

    # The agent and its owner

    def run(self) -> runs.RunReport:
        return runs.run_agent(self.services, "test")

    def trust(self, **levels: int) -> None:
        self.set(trust={**dict.fromkeys(Area, 1), **{Area(a): n for a, n in levels.items()}})

    def let_it_work(self) -> None:
        self.set(trust={area.value: level for area, level in FREE.items()})

    def set(self, **settings: Any) -> None:
        with self.raw.begin() as session:
            for name, value in settings.items():
                setattr(get_agency(session), name, value)

    @property
    def question(self) -> Case:
        """The one thing the owner has to decide."""
        [case] = self.questions
        return case

    @property
    def questions(self) -> list[Case]:
        return [case for case in self.cases if case.state is CaseState.OWNER]

    def decides(self, choice: Choice, **more: Any) -> None:
        case = self.question
        answer = Answer(version=case.version, choice=choice, **{"seconds": 20} | more)
        runs.carry_on(self.services, decide(self.services, case.id, answer))

    def agrees(self, offer: int = 1) -> None:
        with self.raw() as session:
            token = session.scalars(select(PlanLink.token)).one()
        runs.carry_on(self.services, accept_plan(self.services, token, offer))

    # What is in the tables

    def _all(self, kind: Any, *order: Any) -> list[Any]:
        with self.raw() as session:
            return list(session.scalars(select(kind).order_by(*order)))

    def customer(self, name: str = ATLAS) -> Customer:
        return next(c for c in self._all(Customer, Customer.name) if c.name == name)

    @property
    def cases(self) -> list[Case]:
        return self._all(Case, Case.opened_at, Case.kind)

    @property
    def open_cases(self) -> list[Case]:
        return [case for case in self.cases if case.state is not CaseState.CLOSED]

    @property
    def invoices(self) -> dict[str, Invoice]:
        return {i.number: i for i in self._all(Invoice, Invoice.number)}

    @property
    def goals(self) -> list[Goal]:
        return self._all(Goal, Goal.created_at)

    @property
    def emails(self) -> list[Email]:
        return self._all(Email, Email.created_at)

    @property
    def notes(self) -> list[str]:
        return [note.title for note in self._all(Note, Note.id)]

    @property
    def events(self) -> list[Event]:
        return self._all(Event, Event.seq)

    @property
    def unfinished(self) -> list[Effect]:
        return [effect for effect in self._all(Effect, Effect.seq) if effect.done_at is None]

    # Starting again after a power cut

    def survive(self, what: Callable[[], object]) -> None:
        """Whoever was interrupted tries again, a few minutes after the power is back."""
        for _ in range(5):
            try:
                with suppress(CaseMoved):  # the first try got through before the power went
                    what()
            except PowerCut:
                self.later(minutes=4)
            else:
                return
        raise AssertionError("the power keeps failing")


def checked_save(save: Callable[[books.Books], None]) -> Callable[[books.Books], None]:
    """Saving a customer and loading them again has to give exactly the same state."""

    def by_id(state: Any) -> Any:
        ordered = {
            name: tuple(sorted(getattr(state, name), key=lambda item: item.id))
            for name in ("invoices", "promises", "transfers", "cases", "emails")
        }
        return replace(state, **ordered)

    def checked(self: books.Books) -> None:
        save(self)
        self._session.flush()
        [loaded] = books.load(self._session, [self.state.id]).values()
        assert by_id(loaded) == by_id(self.state)

    return checked


def outcome(world: World) -> dict[str, Any]:
    """What a customer and an accountant would see at the end."""
    return {
        "emails": sorted((mail.address, mail.subject) for mail in world.sent),
        "stripe": sorted(
            (i.number, i.amount_due, i.amount_paid, i.status.value, i.order_number)
            for i in world.billing._invoices()
        ),
        "cases": sorted((c.kind.value, c.state.value, c.outcome) for c in world.cases),
        "unsent": sorted(
            email.subject
            for email in world.emails
            if email.state not in (EmailState.SENT, EmailState.CANCELLED)
        ),
        "waiting": len(world.unfinished),
    }
