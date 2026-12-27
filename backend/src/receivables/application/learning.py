"""Once a week the agent writes down where each open invoice stands. A week later it looks whether
the money came, and that corrects the chances that were set by hand."""

from collections import Counter
from datetime import date, timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from receivables.application.books import load
from receivables.application.services import Services, clock_ahead, get_agency, local_day
from receivables.db.models import Agency, Invoice, Sample
from receivables.domain.forecast import Situation, estimate
from receivables.domain.kinds import InvoiceStatus

WEEK = timedelta(days=7)


def learn(services: Services) -> int:
    """Returns the number of guesses that were checked."""
    with services.sessions.begin() as session:
        agency = get_agency(session)
        today = local_day(agency, services.real_now() + clock_ahead(agency))
        checked = _check_old(session, today)
        if checked:
            agency.learned = _add_up(session)
        last = session.scalar(select(func.max(Sample.day)))
        if last is None or last + WEEK <= today:
            _write_down(session, agency, today)
        return checked


def _check_old(session: Session, today: date) -> int:
    waiting = session.scalars(
        select(Sample).where(Sample.paid.is_(None), Sample.day <= today - WEEK)
    ).all()
    for sample in waiting:
        sample.paid = _was_paid(session, sample.invoice_id, sample.day + WEEK)
    return len(waiting)


def _was_paid(session: Session, invoice_id: object, by: date) -> bool:
    """A corrected invoice counts for the one it replaced. Of a plan, the first part does."""
    invoice = session.get_one(Invoice, invoice_id)
    if invoice.status is InvoiceStatus.VOID:
        followers = session.scalars(select(Invoice).where(Invoice.replaces == invoice.id)).all()
        first = min(followers, key=lambda one: (one.due_on, one.number), default=None)
        return first is not None and _was_paid(session, first.id, by)
    return invoice.paid_on is not None and invoice.paid_on <= by


def _write_down(session: Session, agency: Agency, today: date) -> None:
    open_ones = select(Invoice.customer_id).where(Invoice.status == InvoiceStatus.OPEN)
    for customer in load(session, set(session.scalars(open_ones))).values():
        for invoice in customer.open_invoices:
            situation = estimate(customer, invoice, today=today, by=today + WEEK).situation
            if situation is not Situation.LATER:
                guess = {"invoice_id": invoice.id, "situation": situation, "day": today}
                session.execute(insert(Sample).values(id=uuid4(), **guess).on_conflict_do_nothing())


def _add_up(session: Session) -> dict[str, dict[str, int]]:
    seen, paid = Counter[str](), Counter[str]()
    for sample in session.scalars(select(Sample).where(Sample.paid.is_not(None))):
        seen[sample.situation] += 1
        paid[sample.situation] += bool(sample.paid)
    return {name: {"count": count, "paid": paid[name]} for name, count in seen.items()}
