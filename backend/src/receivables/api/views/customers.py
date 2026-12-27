"""Customers: what they owe, how they usually pay, and what is on file about them."""

from collections import defaultdict
from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from receivables.api.views.cases import CaseSummary, summary
from receivables.api.views.shared import (
    InvoiceView,
    NoteView,
    RecordView,
    invoice_view,
    note_views,
)
from receivables.application.books import load
from receivables.application.services import NotFound, get_agency, local_day, rules_of
from receivables.db import models
from receivables.domain.kinds import CaseState, InvoiceStatus, PromiseStatus, RecordKind
from receivables.domain.next_step import for_invoice
from receivables.domain.state import Customer

_MOST_NOTES = 100
_MOST_RECORDS = 200


class CustomerSummary(BaseModel):
    id: UUID
    name: str
    email: str | None
    owed_cents: int
    late_cents: int
    days_late: int
    open_cases: int
    next_step: str


class HabitsView(BaseModel):
    """What their past says. This is also what their own part of the chances comes from."""

    paid_invoices: int
    usual_days_late: int | None
    promises_kept: int
    promises_missed: int


class PromiseView(BaseModel):
    invoice_number: str
    day: date
    quote: str
    status: PromiseStatus


class OwedInvoice(InvoiceView):
    next_step: str


class ScopeView(BaseModel):
    name: str
    signed_on: date
    clauses: list[str]


class CustomerDetail(CustomerSummary):
    known_emails: list[str]
    hold_until: date | None
    hold_reason: str
    habits: HabitsView
    invoices: list[OwedInvoice]
    promises: list[PromiseView]
    cases: list[CaseSummary]
    scopes: list[ScopeView]
    emails_on_file: list[RecordView]
    hours_on_file: list[RecordView]
    timeline: list[NoteView]


def customer_list(session: Session, now: datetime) -> list[CustomerSummary]:
    """The ones who owe the most for the longest come first."""
    ids = session.scalars(select(models.Customer.id)).all()
    views = [_summary(session, one, now) for one in load(session, ids).values()]
    return sorted(views, key=lambda view: (-view.late_cents, -view.owed_cents, view.name))


def _summary(session: Session, customer: Customer, now: datetime) -> CustomerSummary:
    agency = get_agency(session)
    today, rules = local_day(agency, now), rules_of(agency)
    owed = customer.open_invoices
    late = [invoice for invoice in owed if invoice.days_late(today)]
    return CustomerSummary(
        id=customer.id,
        name=customer.name,
        email=customer.email,
        owed_cents=sum(invoice.owed for invoice in owed),
        late_cents=sum(invoice.owed for invoice in late),
        days_late=max((invoice.days_late(today) for invoice in late), default=0),
        open_cases=len(customer.open_cases),
        next_step=for_invoice(customer, owed[0], rules, now) if owed else "Nothing is open",
    )


def customer_detail(session: Session, customer_id: UUID, now: datetime) -> CustomerDetail:
    customer = load(session, [customer_id]).get(customer_id)
    if customer is None:
        raise NotFound
    agency = get_agency(session)
    today, rules = local_day(agency, now), rules_of(agency)
    numbers = {invoice.id: invoice.number for invoice in customer.invoices}
    records = _records(session, customer_id)
    notes = session.scalars(
        select(models.Note)
        .where(models.Note.customer_id == customer_id)
        .order_by(models.Note.id.desc())
        .limit(_MOST_NOTES)
    ).all()
    cases = session.scalars(
        select(models.Case)
        .where(models.Case.customer_id == customer_id)
        .order_by((models.Case.state == CaseState.CLOSED), models.Case.opened_at.desc())
    ).all()
    newest_first = sorted(customer.invoices, key=lambda i: (not i.is_open, -i.due_on.toordinal()))
    return CustomerDetail(
        **dict(_summary(session, customer, now)),
        known_emails=list(customer.known_emails),
        hold_until=customer.hold_until,
        hold_reason=customer.hold_reason,
        habits=_habits(customer),
        invoices=[
            OwedInvoice(
                **dict(invoice_view(invoice, today, numbers)),
                next_step=for_invoice(customer, invoice, rules, now),
            )
            for invoice in newest_first
        ],
        promises=[
            PromiseView(
                invoice_number=numbers[promise.invoice_id],
                day=promise.day,
                quote=promise.quote,
                status=promise.status,
            )
            for promise in sorted(customer.promises, key=lambda one: one.day, reverse=True)
        ],
        cases=[summary(row, customer, today, agency) for row in cases],
        scopes=_scopes(records[RecordKind.CLAUSE]),
        emails_on_file=list(map(_record, records[RecordKind.EMAIL])),
        hours_on_file=list(map(_record, records[RecordKind.TIME])),
        timeline=note_views(session, notes),
    )


def _habits(customer: Customer) -> HabitsView:
    waited = sorted(
        (invoice.paid_on - invoice.late_since).days
        for invoice in customer.invoices
        if invoice.status is InvoiceStatus.PAID and invoice.paid_on
    )
    statuses = [promise.status for promise in customer.promises]
    return HabitsView(
        paid_invoices=len(waited),
        usual_days_late=waited[len(waited) // 2] if waited else None,
        promises_kept=statuses.count(PromiseStatus.KEPT),
        promises_missed=statuses.count(PromiseStatus.MISSED),
    )


def _records(session: Session, customer_id: UUID) -> dict[RecordKind, list[models.Record]]:
    found: defaultdict[RecordKind, list[models.Record]] = defaultdict(list)
    rows = session.scalars(
        select(models.Record)
        .where(models.Record.customer_id == customer_id)
        .order_by(models.Record.day.desc(), models.Record.source_id)
        .limit(_MOST_RECORDS)
    )
    for row in rows:
        found[row.kind].append(row)
    return found


def _record(row: models.Record) -> RecordView:
    return RecordView(
        ref=row.ref,
        kind=row.kind,
        day=row.day,
        title=row.title,
        text=row.text,
        hours=float(row.hours) if row.hours is not None else None,
        person=row.person,
        from_customer=row.from_customer,
        private_note=row.private_note,
    )


def _scopes(clauses: list[models.Record]) -> list[ScopeView]:
    """The clauses of one file belong together, in the order they were written."""
    files: defaultdict[str, list[models.Record]] = defaultdict(list)
    for clause in clauses:
        files[clause.source_id.partition(":")[0]].append(clause)
    return [
        ScopeView(
            name=parts[0].title,
            signed_on=parts[0].day,
            clauses=[
                part.text for part in sorted(parts, key=lambda p: int(p.source_id.split(":")[1]))
            ],
        )
        for parts in files.values()
    ]
