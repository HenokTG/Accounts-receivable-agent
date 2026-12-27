"""An invoice as Stripe describes it, before the engine adds what it remembers."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from receivables.domain.kinds import InvoiceStatus


@dataclass(frozen=True)
class Line:
    """One line of an invoice. Work billed by the hour also says how many, and at what rate."""

    id: str
    text: str
    cents: int
    hours: Decimal | None = None
    rate_cents: int | None = None
    task: str = ""  # what the time log calls this work
    worked_from: date | None = None
    worked_to: date | None = None


@dataclass(frozen=True)
class Bill:
    external_id: str
    number: str
    description: str
    cents: int
    paid_cents: int
    currency: str
    issued_on: date
    due_on: date
    status: InvoiceStatus = InvoiceStatus.OPEN
    lines: tuple[Line, ...] = ()
    pay_url: str | None = None
    pdf_url: str | None = None
    order_number: str = ""
    paid_on: date | None = None
    made_for: str = ""  # the key of the work that created it, if the agent did


@dataclass(frozen=True)
class NewBill:
    """An invoice the agent wants Stripe to issue in place of an old one."""

    description: str
    lines: tuple[Line, ...]
    due_on: date
    late_since: date  # what lateness is counted from, which can be before the due date

    @property
    def cents(self) -> int:
        return sum(line.cents for line in self.lines)
