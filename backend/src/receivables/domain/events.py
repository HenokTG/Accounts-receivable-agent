"""Everything that can happen to a customer. Each event is saved before anyone acts on it."""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from receivables.domain.bill import Bill
from receivables.domain.effects import Work
from receivables.domain.evidence import Finding
from receivables.domain.kinds import Choice
from receivables.domain.reading import Point


@dataclass(frozen=True)
class InvoiceSeen:
    """An invoice, read fresh from Stripe."""

    bill: Bill


@dataclass(frozen=True)
class MoneyArrived:
    transfer_id: UUID
    external_id: str
    cents: int
    currency: str
    reference: str


@dataclass(frozen=True)
class MailArrived:
    message_id: UUID
    automatic: bool = False
    problem: str = ""  # why nobody but the owner should act on it


@dataclass(frozen=True)
class MailRead:
    message_id: UUID
    subject: str
    summary: str
    points: tuple[Point, ...] = ()
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class MailBounced:
    """Their mail server sent our email back."""

    why: str


@dataclass(frozen=True)
class Investigated:
    case_id: UUID
    round: int
    findings: tuple[Finding, ...] = ()
    problem: str = ""


@dataclass(frozen=True)
class EmailWritten:
    email_id: UUID


@dataclass(frozen=True)
class EmailSent:
    email_id: UUID


@dataclass(frozen=True)
class EmailOvertaken:
    """Something changed in the last moment before it was sent."""

    email_id: UUID
    why: str


@dataclass(frozen=True)
class InvoiceReplaced:
    case_id: UUID
    invoice_id: UUID
    bills: tuple[Bill, ...]
    late_since: tuple[date, ...]


@dataclass(frozen=True)
class OrderNumberAdded:
    case_id: UUID
    bills: tuple[Bill, ...]


@dataclass(frozen=True)
class MoneyPlaced:
    transfer_id: UUID
    bills: tuple[Bill, ...]


@dataclass(frozen=True)
class WorkFailed:
    """Tried again and again, or refused outright."""

    work: Work
    why: str


@dataclass(frozen=True)
class Decided:
    """The owner answered a question."""

    case_id: UUID
    choice: Choice
    text: str = ""
    cents: int | None = None
    day: date | None = None
    invoice_ids: tuple[UUID, ...] = ()


@dataclass(frozen=True)
class OfferAccepted:
    """The customer agreed on the plan's own page, not in an email."""

    case_id: UUID
    offer_number: int


@dataclass(frozen=True)
class HoldChanged:
    """The owner asked to leave this customer, or one invoice, alone. No day means carry on."""

    until: date | None
    reason: str = ""
    invoice_id: UUID | None = None


@dataclass(frozen=True)
class RulesChanged:
    """The owner gave the agent more or less freedom."""


@dataclass(frozen=True)
class GoalApproved:
    """The owner needs money by a day, so nobody waits for the next step of the routine."""

    collect_by: date


@dataclass(frozen=True)
class TimePassed:
    pass


type Happening = (
    InvoiceSeen
    | MoneyArrived
    | MailArrived
    | MailRead
    | MailBounced
    | Investigated
    | EmailWritten
    | EmailSent
    | EmailOvertaken
    | InvoiceReplaced
    | OrderNumberAdded
    | MoneyPlaced
    | WorkFailed
    | Decided
    | OfferAccepted
    | HoldChanged
    | RulesChanged
    | GoalApproved
    | TimePassed
)


@dataclass(frozen=True)
class Event:
    id: UUID
    what: Happening
