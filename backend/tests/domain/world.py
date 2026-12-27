"""A small pretend world around the real engine: a Stripe, an inbox and an owner, all in memory.

After every step it checks the promises that must always hold, whatever anybody does.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid5

from receivables.domain.bill import Bill, Line
from receivables.domain.desk import ANSWERS, Note, NotPossible
from receivables.domain.effects import (
    AddOrderNumber,
    ConfirmPaid,
    Effect,
    Investigate,
    PlaceMoney,
    ReadMail,
    ReplaceInvoice,
    SendEmail,
    WriteEmail,
)
from receivables.domain.engine import advance
from receivables.domain.events import (
    Decided,
    EmailOvertaken,
    EmailSent,
    EmailWritten,
    Event,
    Happening,
    Investigated,
    InvoiceReplaced,
    InvoiceSeen,
    MailArrived,
    MailRead,
    MoneyArrived,
    MoneyPlaced,
    OfferAccepted,
    OrderNumberAdded,
    TimePassed,
    WorkFailed,
)
from receivables.domain.evidence import Finding
from receivables.domain.kinds import (
    Area,
    CaseKind,
    CaseState,
    Choice,
    EmailState,
    InvoiceStatus,
    PointKind,
    PromiseStatus,
    QuestionKind,
    Verdict,
)
from receivables.domain.reading import Point
from receivables.domain.rules import Rules
from receivables.domain.state import Case, Customer, Email, Invoice, PlanData
from receivables.domain.workflows.mail import CHASING

NAMES = UUID("8f1c4c52-3a53-4d44-9a5e-0d6c4f3f6a11")
MONDAY = datetime(2027, 1, 18, 14, 0, tzinfo=UTC)  # nine in the morning in New York
FREE = Rules(
    trust={Area.REMINDERS: 3, Area.ANSWERS: 3, Area.EXPLANATIONS: 2, Area.INSTALMENTS: 2},
    ask_above_cents=1_000_000_00,
)


@dataclass(frozen=True)
class Sent:
    email: Email
    at: datetime
    to: str | None

    @property
    def text(self) -> str:
        return self.email.text or "\n\n".join(block.text for block in self.email.blocks)


@dataclass
class World:
    rules: Rules = FREE
    now: datetime = MONDAY
    customer: Customer = field(
        default_factory=lambda: Customer(uuid5(NAMES, "dune"), "Dune Hotels", "pay@dune.example")
    )
    bills: dict[str, Bill] = field(default_factory=dict)
    outbox: list[Effect] = field(default_factory=list)
    sent: list[Sent] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    credits: dict[UUID, int] = field(default_factory=dict)  # what the owner approved, per case
    readings: dict[UUID, tuple[Point, ...]] = field(default_factory=dict)
    fails: list[str] = field(default_factory=list)  # reasons for the next pieces of work to fail
    find: Callable[[Invoice], Investigated] | None = None
    wake_at: datetime | None = None
    _count: int = 0

    # Things that happen

    def happen(self, what: Happening) -> None:
        event = Event(self.new_id("event"), what)
        before = self.customer
        step = advance(before, event, self.rules, self.now)
        assert step == advance(before, event, self.rules, self.now), "not the same twice"
        self.customer, self.wake_at = step.customer, step.wake_at
        self.outbox.extend(step.effects)
        self.notes.extend(step.notes)
        self._check(before)

    def new_id(self, what: str) -> UUID:
        self._count += 1
        return uuid5(NAMES, f"{what} {self._count}")

    def bill(
        self,
        cents: int = 250_000,
        *,
        late: int = 1,
        lines: Iterable[Line] = (),
        issued: int = 30,
        **facts: object,
    ) -> Invoice:
        number = f"DUNE-{len(self.bills) + 1:04}"
        due = self.today - timedelta(days=late)
        lines = tuple(lines) or (Line("L1", "Design work", cents),)
        bill = Bill(
            external_id=f"in_{number}",
            number=number,
            description="Design work",
            cents=sum(line.cents for line in lines),
            paid_cents=0,
            currency="usd",
            issued_on=due - timedelta(days=issued),
            due_on=due,
            lines=lines,
            pay_url=f"https://pay.example/{number}",
        )
        self.bills[bill.external_id] = replace(bill, **facts)  # type: ignore[arg-type]
        self.happen(InvoiceSeen(self.bills[bill.external_id]))
        return self.invoice(number)

    def writes(self, *points: Point) -> UUID:
        message_id = self.new_id("message")
        self.readings[message_id] = points
        self.happen(MailArrived(message_id))
        return message_id

    def says(self, kind: PointKind, *invoices: Invoice, **facts: object) -> UUID:
        """The customer writes one thing, about these invoices or about all of them."""
        about = tuple(i.id for i in invoices) or tuple(i.id for i in self.customer.open_invoices)
        return self.writes(Point(kind, about, f"about {kind}", **facts))  # type: ignore[arg-type]

    def pays(self, invoice: Invoice) -> None:
        self._pay(invoice.external_id)
        self.happen(InvoiceSeen(self.bills[invoice.external_id]))

    def _pay(self, external_id: str) -> None:
        bill = self.bills[external_id]
        assert bill.status is InvoiceStatus.OPEN, "Stripe refuses this"
        self.bills[external_id] = replace(
            bill, status=InvoiceStatus.PAID, paid_cents=bill.cents, paid_on=self.today
        )

    def transfers(self, cents: int, reference: str = "") -> None:
        number = self.new_id("transfer")
        self.happen(MoneyArrived(number, f"ccsbtxn_{number}", cents, "usd", reference))

    def decides(self, case: Case, choice: Choice, **facts: object) -> None:
        kind = case.question.kind if case.question else None
        what = Decided(case.id, choice, **facts)  # type: ignore[arg-type]
        before = self.credits.copy()
        if kind is QuestionKind.CREDIT and choice is Choice.APPROVE:
            self.credits[case.id] = case.data.credit_cents  # type: ignore[union-attr]
        elif case.kind is CaseKind.DISPUTE and choice is Choice.CHANGE:
            self.credits[case.id] = what.cents or 0
        try:
            self.happen(what)
        except NotPossible:
            self.credits = before
            raise

    def agrees(self, case: Case) -> None:
        assert isinstance(case.data, PlanData)
        self.happen(OfferAccepted(case.id, len(case.data.offers)))

    # Work and time

    def work(self) -> None:
        """Do everything that may be done now, including what comes out of it."""
        for _ in range(200):
            due = next(
                (e for e in self.outbox if not e.not_before or e.not_before <= self.now), None
            )
            if due is None:
                return
            self.outbox.remove(due)
            if self.fails:
                self.happen(WorkFailed(due.work, self.fails.pop()))
            else:
                self._perform(due)
        raise AssertionError("the work never ends")

    def wait(self, **time: float) -> None:
        """Let time pass, stopping at every moment the engine asked for."""
        until = self.now + timedelta(**time)
        self.work()
        for _ in range(500):
            starts = [e.not_before for e in self.outbox if e.not_before]
            moment = min([*starts, *([self.wake_at] if self.wake_at else [])], default=None)
            if moment is None or moment > until:
                break
            self.now = max(self.now, moment)
            self.happen(TimePassed())
            self.work()
        else:
            raise AssertionError("it keeps waking up")
        self.now = until
        self.happen(TimePassed())
        self.work()

    def _perform(self, effect: Effect) -> None:
        match effect.work:
            case ReadMail(message_id):
                points = self.readings[message_id]
                self.happen(MailRead(message_id, "Reminder", "They wrote something", points))
            case WriteEmail(email_id):
                self.happen(EmailWritten(email_id))
            case SendEmail(email_id):
                self._send(email_id)
            case Investigate(case_id, invoice_id, round_number):
                assert self.find, "nobody said what the investigation finds"
                found = self.find(self.customer_invoice(invoice_id))
                self.happen(replace(found, case_id=case_id, round=round_number))
            case ReplaceInvoice() as work:
                self._replace(effect.id, work)
            case AddOrderNumber(case_id, number):
                case = next((c for c in self.customer.open_cases if c.id == case_id), None)
                about = [self.customer_invoice(i) for i in case.invoice_ids] if case else []
                for invoice in about:
                    if self.bills[invoice.external_id].status is InvoiceStatus.OPEN:
                        bill = replace(self.bills[invoice.external_id], order_number=number)
                        self.bills[invoice.external_id] = bill
                bills = tuple(self.bills[invoice.external_id] for invoice in about)
                self.happen(OrderNumberAdded(case_id, bills))
            case PlaceMoney(transfer_id, invoice_ids):
                ids = [self.customer_invoice(i).external_id for i in invoice_ids]
                if any(self.bills[i].status is not InvoiceStatus.OPEN for i in ids):
                    self.happen(WorkFailed(effect.work, "One of them is already paid."))
                    return
                for external_id in ids:
                    self._pay(external_id)
                self.happen(MoneyPlaced(transfer_id, tuple(self.bills[i] for i in ids)))
            case ConfirmPaid(_, invoice_id):
                external_id = self.customer_invoice(invoice_id).external_id
                if self.bills[external_id].status is InvoiceStatus.OPEN:
                    self._pay(external_id)
                self.happen(InvoiceSeen(self.bills[external_id]))

    def _send(self, email_id: UUID) -> None:
        email = next((e for e in self.customer.unsent if e.id == email_id), None)
        if email is None or email.state is not EmailState.READY:
            return  # cancelled, or being written again
        about = [self.customer_invoice(i) for i in email.invoice_ids]
        changed = [i for i in about if self.bills[i.external_id].status is not i.status]
        if email.purpose in CHASING and changed:
            for invoice in changed:
                self.happen(InvoiceSeen(self.bills[invoice.external_id]))
            self.happen(EmailOvertaken(email_id, "It changed in Stripe"))
            return
        if email.purpose in CHASING:
            assert all(invoice.is_open for invoice in about), "chased a closed invoice"
            assert not self.customer.unread, "chased somebody who had just written"
        if email.answers is None and not email.approved:
            day = self.rules.today(self.now)
            assert day.weekday() < 5, "wrote at the weekend"
            others = [
                s
                for s in self.sent
                if s.email.answers is None
                and not s.email.approved
                and self.rules.today(s.at) == day
            ]
            assert not others, "wrote twice in a day"
        self.sent.append(Sent(email, self.now, self.customer.email))
        self.happen(EmailSent(email_id))

    def _replace(self, key: UUID, work: ReplaceInvoice) -> None:
        old = self.customer_invoice(work.invoice_id)
        bill = self.bills[old.external_id]
        assert sum(new.cents for new in work.bills) + work.credit_cents == old.cents
        assert work.credit_cents == 0 or self.credits.get(work.case_id) == work.credit_cents, (
            "a credit nobody approved"
        )
        assert all(new.due_on >= self.today for new in work.bills), "Stripe refuses past dates"
        assert all(new.cents > 0 for new in work.bills), "Stripe can't bill nothing"
        if bill.status is not InvoiceStatus.OPEN:
            self.happen(WorkFailed(work, "It’s already paid."))
            return
        self.bills[old.external_id] = replace(bill, status=InvoiceStatus.VOID)
        self.happen(InvoiceSeen(self.bills[old.external_id]))  # Stripe's alerts are often first
        made = []
        for new in work.bills:
            number = f"DUNE-{len(self.bills) + 1:04}"
            made.append(
                replace(
                    bill,
                    external_id=f"in_{number}",
                    number=number,
                    cents=new.cents,
                    lines=new.lines,
                    due_on=new.due_on,
                    issued_on=self.today,
                    pay_url=f"https://pay.example/{number}",
                    made_for=str(key),
                )
            )
            self.bills[f"in_{number}"] = made[-1]
            self.happen(InvoiceSeen(made[-1]))
        late = tuple(new.late_since for new in work.bills)
        self.happen(InvoiceReplaced(work.case_id, work.invoice_id, tuple(made), late))

    # Looking things up

    @property
    def today(self) -> date:
        return self.rules.today(self.now)

    def invoice(self, number: str) -> Invoice:
        return next(i for i in self.customer.invoices if i.number == number)

    def customer_invoice(self, invoice_id: UUID) -> Invoice:
        return next(i for i in self.customer.invoices if i.id == invoice_id)

    def case(self, kind: CaseKind) -> Case:
        cases = [case for case in self.customer.open_cases if case.kind is kind]
        assert len(cases) == 1, f"{len(cases)} open cases of kind {kind}"
        return cases[0]

    def question(self) -> QuestionKind:
        asked = [case.question for case in self.customer.open_cases if case.question]
        assert len(asked) == 1, f"{len(asked)} questions are open"
        return asked[0].kind

    @property
    def last(self) -> Sent:
        return self.sent[-1]

    # What must always be true

    def _check(self, before: Customer) -> None:
        customer = self.customer
        for case in customer.open_cases:
            assert case.wake_at, "an open case nobody would look at again"
            assert (case.state is CaseState.OWNER) == (case.question is not None), case
            if case.question:
                assert case.question.choices == tuple(ANSWERS[case.question.kind])
            refund = case.question is not None and case.question.kind is QuestionKind.REFUND
            alive = [i for i in case.invoice_ids if self.customer_invoice(i).is_open]
            assert alive or refund or not case.invoice_ids, f"an open {case.kind} about nothing"
            if isinstance(case.data, PlanData):
                self._check_offers(case, case.data)
        kinds = [(case.kind, case.subject_id) for case in customer.open_cases]
        assert len(kinds) == len(set(kinds)), "two cases about the same thing"
        promised = [p.invoice_id for p in customer.promises if p.status is PromiseStatus.OPEN]
        assert len(promised) == len(set(promised)), "two open promises for one invoice"
        versions = {case.id: case.version for case in before.cases}
        for case in customer.cases:
            assert case.version >= versions.get(case.id, 0)
        placed: defaultdict[UUID, int] = defaultdict(int)
        for transfer in customer.transfers:
            if not transfer.placed:
                for invoice_id in transfer.chosen:
                    placed[invoice_id] += 1
        assert all(count == 1 for count in placed.values()), "two transfers for one invoice"
        if customer.open_invoices or customer.open_cases:
            assert self.wake_at, "nobody would look at this customer again"
        if self.wake_at:
            assert self.wake_at > self.now
        idle = Event(uuid5(NAMES, "idle"), TimePassed())
        again = advance(customer, idle, self.rules, self.now)
        assert (again.customer, again.effects, again.notes) == (customer, (), ()), (
            "busy for nothing"
        )

    def _check_offers(self, case: Case, data: PlanData) -> None:
        limits = self.rules.plans
        asked = case.question is not None and case.question.kind is QuestionKind.BIG_PLAN
        for offer in data.offers:
            total = offer.total_cents
            assert len(offer.payments) <= limits.most_payments
            assert offer.payments[0].cents * 100 >= total * limits.least_first_percent
            days = (offer.payments[-1].due_on - offer.payments[0].due_on).days
            assert days <= limits.most_days
            assert all(payment.cents > 0 for payment in offer.payments)
        if len(data.offers) > 1 and not asked:
            assert data.offers[-1].total_cents <= limits.largest_invoice_cents


def finds(credit: int = 0, *, unclear: bool = False, contract: bool = False) -> Investigated:
    """What an investigation reports, without the model."""
    verdict = Verdict.BILLED_CORRECTLY
    if credit:
        verdict = Verdict.HOURS_TOO_HIGH
    if unclear:
        verdict = Verdict.CANNOT_TELL
    finding = Finding(
        "L1", "Design work", verdict, ("T1",), "Design work: as logged.", credit, contract
    )
    return Investigated(NAMES, 1, (finding,))
