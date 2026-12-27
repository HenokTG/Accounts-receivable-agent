"""Work the engine asks for. A worker does it, then reports back with an event."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from receivables.domain.bill import NewBill


@dataclass(frozen=True)
class ReadMail:
    message_id: UUID


@dataclass(frozen=True)
class WriteEmail:
    email_id: UUID


@dataclass(frozen=True)
class SendEmail:
    email_id: UUID


@dataclass(frozen=True)
class Investigate:
    case_id: UUID
    invoice_id: UUID
    round: int


@dataclass(frozen=True)
class ReplaceInvoice:
    """The one way to change what a customer owes. New invoices plus credit equal the old one."""

    case_id: UUID
    invoice_id: UUID
    bills: tuple[NewBill, ...]
    credit_cents: int = 0


@dataclass(frozen=True)
class AddOrderNumber:
    """To every open invoice of the case, because it may have been split in the meantime."""

    case_id: UUID
    order_number: str


@dataclass(frozen=True)
class PlaceMoney:
    transfer_id: UUID
    invoice_ids: tuple[UUID, ...]


@dataclass(frozen=True)
class ConfirmPaid:
    """The owner found the payment at their bank, so Stripe is told."""

    case_id: UUID
    invoice_id: UUID


type Work = (
    ReadMail
    | WriteEmail
    | SendEmail
    | Investigate
    | ReplaceInvoice
    | AddOrderNumber
    | PlaceMoney
    | ConfirmPaid
)


@dataclass(frozen=True)
class Effect:
    id: UUID  # also the idempotency key outside services get, so a retry can't act twice
    work: Work
    not_before: datetime | None = None
