"""What the agent needs from the outside world. Adapters and stand-ins provide it."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from receivables.domain.bill import Line, NewBill
from receivables.domain.evidence import Investigation, Record
from receivables.domain.instructions import InstructionReading
from receivables.domain.kinds import InvoiceStatus, Purpose, Tone
from receivables.domain.reading import ReplyReading
from receivables.domain.wording import Words


class ServiceUnavailable(Exception):
    """A temporary problem outside our control. Trying again later may work."""


class ServiceRefused(Exception):
    """The outside service understood the request and said no. Trying again won't help."""


class ModelUnavailable(ServiceUnavailable):
    """The model gave no usable answer: out of quota, too slow, or not in the agreed shape."""


# Billing


@dataclass(frozen=True)
class BilledCustomer:
    external_id: str
    name: str
    email: str | None


@dataclass(frozen=True)
class BilledInvoice:
    external_id: str
    customer: BilledCustomer
    number: str
    description: str
    amount_due: int
    amount_paid: int
    currency: str
    issued_at: datetime
    due_at: datetime
    status: InvoiceStatus
    lines: tuple[Line, ...] = ()
    paid_at: datetime | None = None
    pay_url: str | None = None
    pdf_url: str | None = None
    order_number: str = ""
    made_for: str = ""  # the key of the work that created it, if the agent did


@dataclass(frozen=True)
class BankTransfer:
    external_id: str
    customer_id: str
    cents: int
    currency: str
    reference: str


@dataclass(frozen=True)
class BillingAlert:
    id: str
    kind: str
    invoice_id: str | None = None
    transfer: BankTransfer | None = None


@dataclass(frozen=True)
class DemoInvoice:
    description: str
    lines: tuple[Line, ...]
    issued_on: date
    due_on: date
    paid_on: date | None = None


@dataclass(frozen=True)
class DemoCustomer:
    name: str
    email: str
    prefix: str  # how their invoice numbers start
    invoices: tuple[DemoInvoice, ...]


class Billing(Protocol):
    name: str

    def open_invoices(self) -> Sequence[BilledInvoice]: ...
    def paid_invoices(self, customer_id: str) -> Sequence[BilledInvoice]: ...
    def invoice(self, external_id: str) -> BilledInvoice: ...
    def transfers_since(self, since: datetime) -> Sequence[BankTransfer]: ...
    def read_alert(self, payload: bytes, signature: str) -> BillingAlert: ...

    def replace(
        self, external_id: str, bills: Sequence[NewBill], *, key: str
    ) -> Sequence[BilledInvoice]:
        """Issue these in place of an old invoice. Safe to call again with the same key, also
        after a crash halfway: it finds what it made before and finishes the rest."""
        ...

    def add_order_number(self, external_id: str, number: str) -> BilledInvoice: ...

    def place(self, external_id: str, *, key: str) -> BilledInvoice:
        """Pay an open invoice from the money its customer sent by bank."""
        ...

    def mark_paid(self, external_id: str) -> BilledInvoice:
        """The money arrived somewhere else, and the owner has seen it."""
        ...

    # Only for the demo. Both are refused on a live Stripe key.

    def restart_demo(self, customers: Sequence[DemoCustomer]) -> None:
        """Cancel the demo's open invoices and create fresh ones."""
        ...

    def pay_by_card(self, external_id: str) -> BillingAlert: ...
    def send_transfer(self, customer_id: str, cents: int, reference: str) -> BillingAlert: ...


# Email


@dataclass(frozen=True)
class OutgoingEmail:
    to: str
    subject: str
    text: str
    html: str
    answers: str | None = None


@dataclass(frozen=True)
class SentEmail:
    external_id: str
    thread_id: str


@dataclass(frozen=True)
class IncomingNotice:
    """An email has arrived. Its text is only read if we know who it's from."""

    external_id: str
    thread_id: str
    sender: str
    to: tuple[str, ...] = ()
    cc: tuple[str, ...] = ()


@dataclass(frozen=True)
class IncomingEmail:
    external_id: str
    subject: str
    text: str
    received_at: datetime
    # False when the mail service flagged it as spam or couldn't confirm who sent it.
    trusted: bool = True
    # True for out-of-office messages and the like. They are never answered, so no loops.
    automatic: bool = False


class Mailbox(Protocol):
    name: str
    address: str

    def send(self, email: OutgoingEmail, *, key: str, tried_before: bool = False) -> SentEmail:
        """Send once. Calling again with the same key must not send a second copy, not even days
        later: then `tried_before` makes it look for the first one."""
        ...

    def received_since(self, since: datetime) -> Sequence[IncomingNotice]: ...
    def read(self, external_id: str) -> IncomingEmail: ...
    def set_sender_name(self, name: str) -> None: ...


@runtime_checkable
class PretendMailbox(Mailbox, Protocol):
    """A mailbox without real people behind it, so the demo has to play the customers."""

    def customer_writes(
        self,
        sender: str,
        text: str,
        *,
        answers: str | None = None,
        subject: str = "",
        copied: bool = False,
    ) -> str: ...


# The time log


@dataclass(frozen=True)
class LoggedTime:
    external_id: str
    client: str
    task: str
    person: str
    day: date
    hours: Decimal
    note: str


class TimeLog(Protocol):
    name: str

    def entries(self, since: date, until: date) -> Sequence[LoggedTime]: ...

    def restart_demo(self, entries: Sequence[LoggedTime]) -> None:
        """Log these hours for the demo's customers, if they aren't there yet."""
        ...


# The model


@dataclass(frozen=True)
class InvoiceFacts:
    number: str
    description: str
    owed: str
    due_on: date
    lines: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReplyContext:
    agency_name: str
    customer_name: str
    invoices: tuple[InvoiceFacts, ...]
    reply: str
    said_on: date
    our_last_email: str = ""


@dataclass(frozen=True)
class WritingContext:
    purpose: Purpose
    agency_name: str
    customer_name: str
    tone: Tone
    invoice_count: int
    step: int = 0
    customer_said: str = ""
    covers: tuple[str, ...] = field(default=())


@dataclass(frozen=True)
class InstructionContext:
    text: str
    customers: tuple[str, ...]
    invoices: tuple[str, ...]
    today: date


@dataclass(frozen=True)
class Dispute:
    """Everything an investigation starts with. The records are looked up one kind at a time."""

    agency_name: str
    customer_name: str
    invoice_number: str
    lines: tuple[Line, ...]
    said: tuple[str, ...]
    letter: str  # the customer's email
    records: tuple[Record, ...]


@dataclass(frozen=True)
class ModelCall:
    """One request to the model, kept so the owner can see what it cost and what it looked at."""

    model: str
    what: str
    seconds: float = 0
    tokens_in: int = 0
    tokens_out: int = 0
    looked_at: tuple[str, ...] = ()


type Trace = Callable[[ModelCall], None]


class LanguageModel(Protocol):
    name: str

    def read_reply(
        self, context: ReplyContext, trace: Trace, *, careful: bool = False
    ) -> ReplyReading: ...
    def write_words(self, context: WritingContext, trace: Trace) -> Words: ...
    def investigate(
        self, dispute: Dispute, trace: Trace, *, careful: bool = False
    ) -> Investigation: ...
    def read_instruction(self, context: InstructionContext, trace: Trace) -> InstructionReading: ...
