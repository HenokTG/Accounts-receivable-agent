"""Everything the engine knows about one customer. It reads this, and returns the next one.

All of it is immutable, so an old state can never change behind someone's back.
"""

from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from receivables.domain.bill import Line
from receivables.domain.evidence import Finding
from receivables.domain.kinds import (
    Area,
    CaseKind,
    CaseState,
    Choice,
    EmailState,
    InvoiceStatus,
    Outcome,
    PromiseStatus,
    Purpose,
    QuestionKind,
)
from receivables.domain.offers import Offer


@dataclass(frozen=True)
class Invoice:
    id: UUID
    external_id: str
    number: str
    description: str
    cents: int
    paid_cents: int
    currency: str
    issued_on: date
    due_on: date
    late_since: date  # the first due date: a corrected invoice is as late as the one it replaced
    status: InvoiceStatus = InvoiceStatus.OPEN
    lines: tuple[Line, ...] = ()
    pay_url: str | None = None
    pdf_url: str | None = None
    order_number: str = ""
    paid_on: date | None = None
    replaces: UUID | None = None
    reminders: int = 0  # how many steps of the everyday routine have been taken
    written_on: date | None = None  # the last day an email about it went out
    checked_early: bool = False
    replacing: bool = False  # Stripe is being asked to issue new invoices in its place
    hold_until: date | None = None
    hold_reason: str = ""

    @property
    def owed(self) -> int:
        return self.cents - self.paid_cents if self.is_open else 0

    @property
    def is_open(self) -> bool:
        return self.status is InvoiceStatus.OPEN

    def days_late(self, today: date) -> int:
        return max(0, (today - self.late_since).days)


@dataclass(frozen=True)
class Promise:
    id: UUID
    invoice_id: UUID
    day: date
    quote: str
    status: PromiseStatus = PromiseStatus.OPEN


@dataclass(frozen=True)
class Transfer:
    """Money from this customer that isn't linked to an invoice yet."""

    id: UUID
    external_id: str
    cents: int
    currency: str
    reference: str
    arrived_on: date
    chosen: tuple[UUID, ...] = ()  # the invoices it's for, once the agent knows
    placed: bool = False  # Stripe has been told

    @property
    def is_free(self) -> bool:
        return not self.chosen and not self.placed


@dataclass(frozen=True)
class Block:
    """A paragraph written by code, and the invoices it's about."""

    text: str
    about: tuple[UUID, ...] = ()


@dataclass(frozen=True)
class Email:
    """An email to this customer that hasn't gone out yet."""

    id: UUID  # also the key the mail service gets, so a retry can't send a second copy
    purpose: Purpose
    area: Area
    subject: str
    blocks: tuple[Block, ...]
    why: str
    state: EmailState = EmailState.WRITING
    answers: UUID | None = None  # the message this replies to
    said: str = ""  # what the customer wrote, in one sentence
    case_ids: tuple[UUID, ...] = ()
    takes_step: tuple[UUID, ...] = ()  # invoices for which this is the next step of the routine
    step: int = 0  # first reminder, second reminder…
    approved: bool = False
    send_after: datetime | None = None
    text: str = ""  # the owner's own version, if they changed it

    @property
    def invoice_ids(self) -> tuple[UUID, ...]:
        return tuple(dict.fromkeys(i for block in self.blocks for i in block.about))


@dataclass(frozen=True)
class Reply:
    """An answer that is being put together. One email with two problems gets one answer."""

    message_id: UUID
    subject: str
    said: str
    send_by: datetime  # don't keep them waiting longer than this for an investigation
    blocks: tuple[Block, ...] = ()
    areas: tuple[Area, ...] = ()
    case_ids: tuple[UUID, ...] = ()
    waiting_for: tuple[UUID, ...] = ()


# What each kind of case remembers


@dataclass(frozen=True)
class DisputeData:
    message_id: UUID
    said: tuple[str, ...]
    answer_by: date  # what the customer was told
    round: int = 1
    findings: tuple[Finding, ...] = ()
    credit_cents: int = 0
    asked: bool = False  # the one question we may ask them has been used
    answered: bool = False  # they have our explanation or a corrected invoice
    wants_plan: bool = False  # instalments are agreed after the dispute, never before
    before_split: "Question | None" = None  # asked again once the accepted lines are apart
    covered: int = 0  # how much of what they said has been looked into, or decided on

    @property
    def has_more(self) -> bool:
        return len(self.said) > self.covered


@dataclass(frozen=True)
class PlanData:
    message_id: UUID
    said: str
    offers: tuple[Offer, ...] = ()  # the last one counts
    accepted_on: date | None = None
    noted: tuple[UUID, ...] = ()  # parts we've sent a friendly note about
    changing: tuple[UUID, ...] = ()  # parts that are getting a new due date in Stripe
    ending: bool = False

    @property
    def offer(self) -> Offer | None:
        return self.offers[-1] if self.offers else None


@dataclass(frozen=True)
class StuckData:
    message_id: UUID
    said: str
    needs: str  # "order_number", "contact" or "approval"
    order_number: str = ""
    contact: str = ""


@dataclass(frozen=True)
class PaymentData:
    transfer_id: UUID
    waits_for: UUID | None = None  # a dispute whose credit would make the amount fit


@dataclass(frozen=True)
class UnansweredData:
    asked: str  # "why" or "new_date" or "which_day"


@dataclass(frozen=True)
class HandoverData:
    said: str = ""
    message_id: UUID | None = None


@dataclass(frozen=True)
class EmailData:
    email_id: UUID


type CaseData = (
    DisputeData | PlanData | StuckData | PaymentData | UnansweredData | HandoverData | EmailData
)


@dataclass(frozen=True)
class Question:
    """What the owner has to decide. Their answer is one of the choices."""

    kind: QuestionKind
    why: str
    asked_at: datetime
    choices: tuple[Choice, ...]
    answer_by: date | None = None  # a day the customer was promised
    put_off: int = 0  # how often we've asked the customer for more time since


@dataclass(frozen=True)
class Case:
    id: UUID
    kind: CaseKind
    subject_id: UUID  # one open case of each kind per subject: an invoice, a transfer, an email…
    state: CaseState
    data: CaseData
    opened_at: datetime
    invoice_ids: tuple[UUID, ...] = ()  # empty means everything this customer owes
    version: int = 1
    workflow: int = 1  # the version of the rules this case started on
    wake_at: datetime | None = None
    question: Question | None = None
    outcome: Outcome | None = None

    @property
    def is_open(self) -> bool:
        return self.state is not CaseState.CLOSED

    def covers(self, invoice_id: UUID) -> bool:
        return not self.invoice_ids or invoice_id in self.invoice_ids


@dataclass(frozen=True)
class Customer:
    id: UUID
    name: str
    email: str | None
    known_emails: tuple[str, ...] = ()  # earlier addresses, so their emails are still recognised
    invoices: tuple[Invoice, ...] = ()
    promises: tuple[Promise, ...] = ()
    transfers: tuple[Transfer, ...] = ()
    cases: tuple[Case, ...] = ()
    emails: tuple[Email, ...] = ()
    reply: Reply | None = None
    unread: tuple[UUID, ...] = ()  # messages the model is still reading
    wrote_on: date | None = None  # the last day we wrote without being asked
    hold_until: date | None = None
    hold_reason: str = ""
    got_stuck: bool = False  # an invoice of theirs once waited for an order number or a person

    @property
    def open_invoices(self) -> tuple[Invoice, ...]:
        found = (invoice for invoice in self.invoices if invoice.is_open)
        return tuple(sorted(found, key=lambda i: (i.late_since, i.number)))

    @property
    def open_cases(self) -> tuple[Case, ...]:
        return tuple(case for case in self.cases if case.is_open)

    @property
    def unsent(self) -> tuple[Email, ...]:
        waiting = (EmailState.WRITING, EmailState.ASKING, EmailState.READY)
        return tuple(email for email in self.emails if email.state in waiting)

    @property
    def is_new(self) -> bool:
        return not any(invoice.status is InvoiceStatus.PAID for invoice in self.invoices)
