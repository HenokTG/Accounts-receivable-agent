"""Shapes that several screens use."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from receivables.db.models import Customer, Email, Message, Note
from receivables.domain.evidence import Record
from receivables.domain.kinds import Actor, Direction, InvoiceStatus, RecordKind
from receivables.domain.state import Invoice


class LineView(BaseModel):
    text: str
    hours: float | None
    rate_cents: int | None
    cents: int


class InvoiceView(BaseModel):
    id: UUID
    number: str
    description: str
    cents: int
    owed_cents: int
    currency: str
    issued_on: date
    due_on: date
    days_late: int
    status: InvoiceStatus
    paid_on: date | None
    order_number: str
    pay_url: str | None
    pdf_url: str | None
    replaces: str | None
    lines: list[LineView]


class RecordView(BaseModel):
    """One piece of evidence, with everything the owner needs to check it."""

    ref: str
    kind: RecordKind
    day: date
    title: str
    text: str
    hours: float | None
    person: str
    from_customer: bool
    private_note: str


class EmailText(BaseModel):
    direction: Direction
    address: str
    subject: str
    body: str


class NoteView(BaseModel):
    """One line of the story, and the email it's about."""

    id: int
    at: datetime
    actor: Actor
    title: str
    detail: str
    customer_id: UUID | None
    customer_name: str | None
    case_id: UUID | None
    email: EmailText | None


def invoice_view(invoice: Invoice, today: date, numbers: Mapping[UUID, str]) -> InvoiceView:
    return InvoiceView(
        id=invoice.id,
        number=invoice.number,
        description=invoice.description,
        cents=invoice.cents,
        owed_cents=invoice.owed,
        currency=invoice.currency,
        issued_on=invoice.issued_on,
        due_on=invoice.due_on,
        days_late=invoice.days_late(today) if invoice.is_open else 0,
        status=invoice.status,
        paid_on=invoice.paid_on,
        order_number=invoice.order_number,
        pay_url=invoice.pay_url if invoice.is_open else None,
        pdf_url=invoice.pdf_url,
        replaces=numbers.get(invoice.replaces) if invoice.replaces else None,
        lines=[
            LineView(
                text=line.text,
                hours=float(line.hours) if line.hours is not None else None,
                rate_cents=line.rate_cents,
                cents=line.cents,
            )
            for line in invoice.lines
        ],
    )


def record_view(record: Record) -> RecordView:
    text = record.text
    if record.kind is RecordKind.INVOICE:
        text = "\n".join([record.text, *(line.text for line in record.lines)])
    return RecordView(
        ref=record.ref,
        kind=record.kind,
        day=record.day,
        title=record.title,
        text=text,
        hours=float(record.hours) if record.hours is not None else None,
        person=record.person,
        from_customer=record.from_customer,
        private_note=record.private_note,
    )


def email_text(message: Message) -> EmailText:
    return EmailText(
        direction=message.direction,
        address=message.address,
        subject=message.subject,
        body=message.body,
    )


def note_views(session: Session, rows: Sequence[Note]) -> list[NoteView]:
    """Notes with their customer's name and the email they're about, in a few queries."""
    names = _names(session, {row.customer_id for row in rows if row.customer_id})
    received = {
        message.id: email_text(message)
        for message in _by_id(session, Message, {row.message_id for row in rows if row.message_id})
    }
    written = {
        email.id: EmailText(
            direction=Direction.OUT,
            address=names.get(email.customer_id, ""),
            subject=email.subject,
            body=email.body or email.text,
        )
        for email in _by_id(session, Email, {row.email_id for row in rows if row.email_id})
    }

    def email_of(row: Note) -> EmailText | None:
        if row.message_id:
            return received.get(row.message_id)
        return written.get(row.email_id) if row.email_id else None

    return [
        NoteView(
            id=row.id,
            at=row.at,
            actor=row.actor,
            title=row.title,
            detail=row.detail,
            customer_id=row.customer_id,
            customer_name=names.get(row.customer_id) if row.customer_id else None,
            case_id=row.case_id,
            email=email_of(row),
        )
        for row in rows
    ]


def _names(session: Session, ids: Iterable[UUID]) -> dict[UUID, str]:
    query = select(Customer.id, Customer.name).where(Customer.id.in_(list(ids)))
    return {row.id: row.name for row in session.execute(query)}


def _by_id[R: (Message, Email)](
    session: Session, kind: type[R], ids: Iterable[UUID]
) -> Sequence[R]:
    return session.scalars(select(kind).where(kind.id.in_(list(ids)))).all()
