"""Everything that comes in: invoices, transfers, emails and logged hours.

It only writes down what happened. What to do about it is decided later, by the engine. Every
event has a key from the outside service, so hearing about something twice changes nothing.
"""

import re
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.utils import parseaddr
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from receivables.application.books import invoice_state, post
from receivables.application.ports import (
    BankTransfer,
    BilledCustomer,
    BilledInvoice,
    BillingAlert,
    IncomingEmail,
    IncomingNotice,
    LoggedTime,
)
from receivables.application.services import Services, clock_ahead, get_agency, local_day
from receivables.db.models import (
    Agency,
    Customer,
    Event,
    Invoice,
    Message,
    Note,
    Record,
)
from receivables.domain.bill import Bill
from receivables.domain.events import InvoiceSeen, MailArrived, MoneyArrived
from receivables.domain.kinds import Actor, Direction, InvoiceStatus, RecordKind

_OVERLAP = timedelta(hours=1)
_TRANSFERS = UUID("5b0d9f0e-6a0b-4d0e-9a53-0f3a4c1c7a10")
_LOG_DAYS = timedelta(days=150)
_SIDE_BY_SIDE = 6
# Everybody has these, so sharing one doesn't mean two people work at the same company.
_PUBLIC_MAIL = {
    "gmail.com",
    "googlemail.com",
    "outlook.com",
    "hotmail.com",
    "yahoo.com",
    "icloud.com",
}


# Invoices


def bill_of(billed: BilledInvoice, agency: Agency, *, history: bool = False) -> Bill:
    """The same invoice in the agency's own calendar. In a demo its clock runs ahead."""
    ahead = timedelta(0) if history else clock_ahead(agency)
    return Bill(
        external_id=billed.external_id,
        number=billed.number,
        description=billed.description,
        cents=billed.amount_due,
        paid_cents=billed.amount_paid,
        currency=billed.currency,
        issued_on=local_day(agency, billed.issued_at),
        due_on=local_day(agency, billed.due_at),
        status=billed.status,
        lines=billed.lines,
        pay_url=billed.pay_url,
        pdf_url=billed.pdf_url,
        order_number=billed.order_number,
        paid_on=local_day(agency, billed.paid_at + ahead) if billed.paid_at else None,
        made_for=billed.made_for,
    )


def fetch_invoices(services: Services) -> int:
    """Read what is open in Stripe, and look again at everything we thought was open."""
    billed = services.billing.open_invoices()
    listed = {invoice.external_id for invoice in billed}
    with services.sessions() as session:
        gone = session.scalars(
            select(Invoice.external_id).where(
                Invoice.status == InvoiceStatus.OPEN,
                Invoice.replacing.is_(False),
                Invoice.external_id.not_in(listed),
            )
        ).all()
        known = set(session.scalars(select(Customer.external_id)))
    closed = side_by_side(services.billing.invoice, gone)
    new = sorted({invoice.customer.external_id for invoice in billed} - known)
    past = [one for page in side_by_side(services.billing.paid_invoices, new) for one in page]
    with services.sessions.begin() as session:
        agency = get_agency(session)
        saved = 0
        for invoice in past:
            saved += _post_invoice(
                services, session, invoice, bill_of(invoice, agency, history=True)
            )
        for invoice in [*billed, *closed]:
            saved += _post_invoice(services, session, invoice, bill_of(invoice, agency))
        return saved


def _post_invoice(services: Services, session: Session, billed: BilledInvoice, bill: Bill) -> int:
    """Only news becomes an event, so an hourly look doesn't fill the table."""
    customer_id = customer_for(session, billed.customer)
    row = session.scalars(select(Invoice).where(Invoice.external_id == bill.external_id)).first()
    if row and _facts(row) == _facts(bill):
        return 0
    key = f"look:{uuid4()}"
    return post(session, customer_id, InvoiceSeen(bill), key=key, real_now=services.real_now())


def _facts(invoice: Invoice | Bill) -> tuple[object, ...]:
    lines = invoice.lines if isinstance(invoice, Bill) else invoice_state(invoice).lines
    return (
        invoice.number,
        invoice.description,
        invoice.cents,
        invoice.paid_cents,
        invoice.due_on,
        invoice.status,
        invoice.order_number,
        lines,
    )


def customer_for(session: Session, billed: BilledCustomer) -> UUID:
    """Our row for a Stripe customer. An address the owner approved here wins over Stripe's,
    until somebody changes it in Stripe."""
    email = billed.email.lower() if billed.email else None
    session.execute(
        insert(Customer)
        .values(
            id=uuid4(),
            external_id=billed.external_id,
            name=billed.name,
            email=email,
            billed_email=email,
            known_emails=[],
            unread=[],
        )
        .on_conflict_do_nothing(index_elements=["external_id"])
    )
    row = session.scalars(select(Customer).where(Customer.external_id == billed.external_id)).one()
    if row.name != billed.name or row.billed_email != email:
        session.refresh(row, with_for_update=True)
        row.name = billed.name
        if row.billed_email != email:
            row.known_emails = list(dict.fromkeys([*row.known_emails, *filter(None, [row.email])]))
            row.email = row.billed_email = email
    return row.id


# Alerts


def take_alert(services: Services, alert: BillingAlert) -> UUID | None:
    """Stripe says that something changed. The alert is only a hint: the facts are read fresh."""
    with services.sessions() as session:
        if session.scalar(select(Event.id).where(Event.key == alert.id)):
            return None
    if alert.transfer:
        return _post_transfer(services, alert.transfer)
    if alert.invoice_id is None:
        return None
    billed = services.billing.invoice(alert.invoice_id)
    with services.sessions.begin() as session:
        agency = get_agency(session)
        customer_id = customer_for(session, billed.customer)
        seen = InvoiceSeen(bill_of(billed, agency))
        post(session, customer_id, seen, key=alert.id, real_now=services.real_now())
        return customer_id


# Transfers


def fetch_transfers(services: Services) -> int:
    """Alerts can get lost, so every run asks for the ones that were missed."""
    started = services.real_now()
    with services.sessions() as session:
        agency = get_agency(session)
        since = _since(agency, agency.money_checked_at or started - timedelta(days=3))
    found = services.billing.transfers_since(since)
    saved = sum(_post_transfer(services, transfer) is not None for transfer in found)
    with services.sessions.begin() as session:
        get_agency(session).money_checked_at = started
    return saved


def _since(agency: Agency, last: datetime) -> datetime:
    """A little earlier than the last look, so nothing falls in between."""
    earlier = last - _OVERLAP
    return max(earlier, agency.started_at) if agency.started_at else earlier


def _post_transfer(services: Services, transfer: BankTransfer) -> UUID | None:
    with services.sessions.begin() as session:
        customer_id = session.scalar(
            select(Customer.id).where(Customer.external_id == transfer.customer_id)
        )
        if customer_id is None:
            return None  # somebody who has never had an invoice to chase
        what = MoneyArrived(
            uuid5(_TRANSFERS, transfer.external_id),
            transfer.external_id,
            transfer.cents,
            transfer.currency,
            transfer.reference,
        )
        key, now = transfer.external_id, services.real_now()
        return customer_id if post(session, customer_id, what, key=key, real_now=now) else None


# Emails


def fetch_mail(services: Services) -> int:
    started = services.real_now()
    with services.sessions() as session:
        agency = get_agency(session)
        since = _since(agency, agency.mail_checked_at or started)
    notices = services.mailbox.received_since(since)
    with services.sessions() as session:
        ids = [notice.external_id for notice in notices]
        known = set(
            session.scalars(select(Message.external_id).where(Message.external_id.in_(ids)))
        )
        known |= set(session.scalars(select(Record.source_id).where(Record.source_id.in_(ids))))
    new = [notice for notice in notices if notice.external_id not in known]
    mails = side_by_side(lambda notice: services.mailbox.read(notice.external_id), new)
    for notice, mail in zip(new, mails, strict=True):
        with services.sessions.begin() as session:
            _store_mail(services, session, notice, mail)
    with services.sessions.begin() as session:
        get_agency(session).mail_checked_at = started
    return len(new)


def _store_mail(
    services: Services, session: Session, notice: IncomingNotice, mail: IncomingEmail
) -> None:
    agency = get_agency(session)
    at = mail.received_at + clock_ahead(agency)
    ours = address_in(services.mailbox.address)
    in_thread = session.scalar(
        select(Message.customer_id).where(
            Message.thread_id == notice.thread_id, Message.customer_id.is_not(None)
        )
    )
    if in_thread is None and ours not in map(address_in, notice.to):
        _file_project_email(session, notice, mail, at)
        return
    sender = address_in(notice.sender)
    customer = session.get(Customer, in_thread) if in_thread else _by_address(session, [sender])
    message_id = uuid4()
    saved = session.execute(
        insert(Message)
        .values(
            id=message_id,
            customer_id=customer.id if customer else None,
            direction=Direction.IN,
            external_id=mail.external_id,
            thread_id=notice.thread_id,
            address=notice.sender,
            subject=mail.subject,
            body=mail.text,
            at=at,
        )
        .on_conflict_do_nothing(index_elements=["external_id"])
        .returning(Message.id)
    ).scalar()
    if saved is None:
        return  # another worker was faster
    if customer is None:
        if mail.trusted and not mail.automatic:
            _note_stranger(session, sender, mail, at, message_id)
        return
    problem = ""
    on_file = {customer.email, *customer.known_emails, services.delivery.redirect_to}
    if not mail.trusted:
        problem = "The mail service couldn’t confirm who sent this email."
    elif sender not in {address.lower() for address in on_file if address}:
        problem = f"This came from {sender}, which isn’t an address we have on file."
    what = MailArrived(message_id, automatic=mail.automatic, problem=problem)
    key = f"mail:{mail.external_id}"
    post(session, customer.id, what, key=key, real_now=services.real_now())


def _note_stranger(
    session: Session, sender: str, mail: IncomingEmail, at: datetime, message_id: UUID
) -> None:
    session.add(
        Note(
            at=at,
            actor=Actor.AGENT,
            title=f"An email from {sender} arrived",
            detail=f"I don’t know this address, so I haven’t answered. Subject: {mail.subject}",
            message_id=message_id,
        )
    )


def _file_project_email(
    session: Session, notice: IncomingNotice, mail: IncomingEmail, at: datetime
) -> None:
    """The agent was only copied in. It keeps the email, in case somebody disputes the work."""
    everyone = [address_in(one) for one in (notice.sender, *notice.to, *notice.cc)]
    customer = _by_address(session, everyone)
    if customer is None or not mail.trusted:
        return
    from_them = _belongs_to(customer, everyone[0])
    add_record(
        session,
        customer.id,
        RecordKind.EMAIL,
        mail.external_id,
        day=local_day(get_agency(session), at),
        title=mail.subject,
        text=mail.text,
        from_customer=from_them,
        person=notice.sender,
    )


def _by_address(session: Session, addresses: Iterable[str]) -> Customer | None:
    """The one customer these people belong to: by address, or by their company's domain."""
    wanted = list(addresses)
    everyone = session.scalars(select(Customer)).all()
    found = {customer.id: customer for customer in everyone for one in wanted if _is(customer, one)}
    if not found:
        found = {c.id: c for c in everyone for one in wanted if _belongs_to(c, one)}
    return next(iter(found.values())) if len(found) == 1 else None


def _is(customer: Customer, address: str) -> bool:
    return address in {one.lower() for one in (customer.email, *customer.known_emails) if one}


def _belongs_to(customer: Customer, address: str) -> bool:
    if _is(customer, address):
        return True
    domain = address.rpartition("@")[2]
    own = (customer.email or "").rpartition("@")[2]
    return bool(domain) and domain == own and domain not in _PUBLIC_MAIL


def address_in(text: str) -> str:
    """ "Dana <dana@atlas.example>" is dana@atlas.example."""
    return parseaddr(text)[1].lower() or text.strip().lower()


# Records


def fetch_time(services: Services) -> int:
    """Copy the hours the team logged. A corrected entry replaces the old copy."""
    with services.sessions() as session:
        agency = get_agency(session)
        today = local_day(agency, services.real_now() + clock_ahead(agency))
    since = today - _LOG_DAYS
    entries = services.time_log.entries(since, today)
    clients = {name_key(entry.client) for entry in entries}
    changed = 0
    with services.sessions.begin() as session:
        customers = session.scalars(select(Customer).order_by(Customer.id).with_for_update()).all()
        for customer in customers:
            if name_key(customer.name) in clients:
                own = [e for e in entries if name_key(e.client) == name_key(customer.name)]
                changed += _save_time(session, customer.id, own, since)
        get_agency(session).time_checked_at = services.real_now()
    return changed


def _save_time(
    session: Session, customer_id: UUID, entries: Sequence[LoggedTime], since: object
) -> int:
    rows = {
        row.source_id: row
        for row in session.scalars(
            select(Record).where(
                Record.customer_id == customer_id,
                Record.kind == RecordKind.TIME,
                Record.day >= since,
            )
        )
    }
    changed = 0
    for entry in sorted(entries, key=lambda e: (e.day, e.external_id)):
        facts = {
            "day": entry.day,
            "task": entry.task,
            "hours": entry.hours,
            "person": entry.person,
            "private_note": entry.note,
        }
        row = rows.pop(entry.external_id, None)
        if row is None:
            add_record(
                session, customer_id, RecordKind.TIME, entry.external_id, title=entry.task, **facts
            )
            changed += 1
        elif any(getattr(row, name) != value for name, value in facts.items()):
            for name, value in facts.items():
                setattr(row, name, value)
            changed += 1
    for deleted in rows.values():
        session.delete(deleted)
        changed += 1
    return changed


_LETTERS = {RecordKind.TIME: "T", RecordKind.CLAUSE: "C", RecordKind.EMAIL: "M"}


def add_record(
    session: Session, customer_id: UUID, kind: RecordKind, source_id: str, **facts: object
) -> None:
    """Every record gets a short name, so the model can point at it: T3, C2, M1."""
    session.execute(select(Customer.id).where(Customer.id == customer_id).with_for_update())
    of_this_kind = (Record.customer_id == customer_id, Record.kind == kind)
    if session.scalar(select(Record.id).where(*of_this_kind, Record.source_id == source_id)):
        return
    letter = _LETTERS[kind]
    refs = session.scalars(select(Record.ref).where(*of_this_kind)).all()
    number = max((int(re.sub(r"\D", "", ref)) for ref in refs), default=0) + 1
    session.add(
        Record(
            customer_id=customer_id,
            kind=kind,
            source_id=source_id,
            ref=f"{letter}{number}",
            **facts,
        )
    )
    session.flush()


def name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def side_by_side[T, R](what: Callable[[T], R], items: Sequence[T]) -> list[R]:
    """Several requests at once, but never more than an outside service would mind."""
    if len(items) < 2:
        return [what(item) for item in items]
    with ThreadPoolExecutor(max_workers=_SIDE_BY_SIDE) as pool:
        return list(pool.map(what, items))


def has_unhandled_mail(session: Session, customer_id: UUID) -> bool:
    waiting = select(func.count()).where(
        Event.customer_id == customer_id,
        Event.done_at.is_(None),
        Event.what["type"].astext == "MailArrived",
    )
    return bool(session.scalar(waiting))
