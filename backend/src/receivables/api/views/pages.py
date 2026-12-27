"""Pages that don't need the owner's password: signing in, a payment plan and the pretend shop."""

from datetime import date, datetime

from pydantic import BaseModel
from sqlalchemy.orm import Session

from receivables.api.views.cases import OfferView, PaymentDue
from receivables.application.books import case_state, load
from receivables.application.ports import BilledInvoice
from receivables.application.services import NotFound, get_agency, local_day
from receivables.db import models
from receivables.domain.kinds import CaseState, InvoiceStatus
from receivables.domain.state import PlanData
from receivables.domain.workflows.plans import is_expired


class SessionView(BaseModel):
    signed_in: bool
    login_needed: bool
    agency_name: str
    stand_ins: list[str]
    now: datetime
    clock_moved: bool
    timezone: str


class PartView(BaseModel):
    """One payment of an agreed plan. It has an invoice of its own."""

    number: str
    cents: int
    due_on: date
    paid: bool
    pay_url: str | None


class PlanPageView(BaseModel):
    """What the customer sees. Nothing here comes from another customer."""

    agency_name: str
    customer_name: str
    invoice_number: str
    description: str
    total_cents: int
    currency: str
    offer_number: int
    offer: OfferView
    can_agree: bool
    agreed_on: date | None
    parts: list[PartView]


class PaymentView(BaseModel):
    agency_name: str
    customer_name: str
    number: str
    description: str
    order_number: str
    outstanding_cents: int
    currency: str
    paid: bool
    void: bool


def plan_page(session: Session, token: str, now: datetime) -> PlanPageView:
    link = session.get(models.PlanLink, token)
    if link is None:
        raise NotFound
    agency = get_agency(session)
    case = case_state(session.get_one(models.Case, link.case_id))
    customer = load(session, [link.customer_id])[link.customer_id]
    if not isinstance(case.data, PlanData) or case.data.offer is None:
        raise NotFound
    offer = case.data.offer
    first = next(invoice for invoice in customer.invoices if invoice.id == case.subject_id)
    parts = [i for i in customer.invoices if i.id in case.invoice_ids and i.id != first.id]
    can_agree = (
        case.state is CaseState.CUSTOMER
        and case.data.accepted_on is None
        and not is_expired(offer, local_day(agency, now))
    )
    return PlanPageView(
        agency_name=agency.name,
        customer_name=customer.name,
        invoice_number=first.number,
        description=first.description,
        total_cents=offer.total_cents,
        currency=first.currency,
        offer_number=len(case.data.offers),
        offer=OfferView(
            payments=[PaymentDue(due_on=p.due_on, cents=p.cents) for p in offer.payments]
        ),
        can_agree=can_agree,
        agreed_on=case.data.accepted_on,
        parts=[
            PartView(
                number=part.number,
                cents=part.cents,
                due_on=part.due_on,
                paid=part.status is InvoiceStatus.PAID,
                pay_url=part.pay_url if part.is_open else None,
            )
            for part in sorted(parts, key=lambda part: part.due_on)
        ],
    )


def payment_page(session: Session, invoice: BilledInvoice) -> PaymentView:
    return PaymentView(
        agency_name=get_agency(session).name,
        customer_name=invoice.customer.name,
        number=invoice.number,
        description=invoice.description,
        order_number=invoice.order_number,
        outstanding_cents=invoice.amount_due - invoice.amount_paid,
        currency=invoice.currency,
        paid=invoice.status is InvoiceStatus.PAID,
        void=invoice.status in (InvoiceStatus.VOID, InvoiceStatus.UNCOLLECTIBLE),
    )
