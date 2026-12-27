"""Pretend Stripe, mail and time log, kept in our own database.

They let a fresh copy run with no accounts and no keys. They follow the same contracts as the real
adapters: one email per key, one replacement per key, and nothing is paid twice.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from uuid import uuid4

from pydantic import TypeAdapter
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from receivables.adapters.common import TRANSFER_ALERT, afternoon
from receivables.application.ports import (
    BankTransfer,
    BilledCustomer,
    BilledInvoice,
    BillingAlert,
    DemoCustomer,
    IncomingEmail,
    IncomingNotice,
    LoggedTime,
    OutgoingEmail,
    SentEmail,
    ServiceRefused,
)
from receivables.db.models import StandIn, StandInMail
from receivables.domain.bill import NewBill
from receivables.domain.kinds import Direction, InvoiceStatus

INBOX = "accounts@fernhill.example"


@dataclass(frozen=True)
class _Arrived:
    transfer: BankTransfer
    at: datetime


@dataclass(frozen=True)
class _Spent:
    customer_id: str
    cents: int


_INVOICE = TypeAdapter(BilledInvoice)
_ARRIVED = TypeAdapter(_Arrived)
_SPENT = TypeAdapter(_Spent)
_TIME = TypeAdapter(LoggedTime)


def _rows[T](session: Session, kind: str, shape: TypeAdapter[T]) -> list[T]:
    query = select(StandIn).where(StandIn.kind == kind).order_by(StandIn.seq)
    return [shape.validate_python(row.data) for row in session.scalars(query)]


def _save[T](session: Session, kind: str, key: str, shape: TypeAdapter[T], value: T) -> None:
    data = shape.dump_python(value, mode="json")
    session.execute(
        insert(StandIn)
        .values(id=key, kind=kind, data=data)
        .on_conflict_do_update(index_elements=["id"], set_={"data": data})
    )


class StandInBilling:
    name = "stand-in"

    def __init__(
        self, sessions: sessionmaker[Session], real_now: Callable[[], datetime], app_url: str
    ) -> None:
        self._sessions = sessions
        self._real_now = real_now
        self._app_url = app_url.rstrip("/")

    def open_invoices(self) -> Sequence[BilledInvoice]:
        return [i for i in self._invoices() if i.status is InvoiceStatus.OPEN]

    def paid_invoices(self, customer_id: str) -> Sequence[BilledInvoice]:
        return [
            invoice
            for invoice in self._invoices()
            if invoice.status is InvoiceStatus.PAID and invoice.customer.external_id == customer_id
        ]

    def _invoices(self) -> list[BilledInvoice]:
        with self._sessions() as session:
            return _rows(session, "invoice", _INVOICE)

    def invoice(self, external_id: str) -> BilledInvoice:
        with self._sessions() as session:
            return self._get(session, external_id)

    def _get(self, session: Session, external_id: str, *, lock: bool = False) -> BilledInvoice:
        row = session.get(StandIn, external_id, with_for_update=True if lock else None)
        if row is None or row.kind != "invoice":
            raise ServiceRefused("There is no such invoice")
        return _INVOICE.validate_python(row.data)

    def transfers_since(self, since: datetime) -> Sequence[BankTransfer]:
        with self._sessions() as session:
            arrived = _rows(session, "transfer", _ARRIVED)
        return [one.transfer for one in arrived if one.at >= since]

    def read_alert(self, payload: bytes, signature: str) -> BillingAlert:
        raise ServiceRefused("Payment alerts need a real Stripe account")

    def replace(
        self, external_id: str, bills: Sequence[NewBill], *, key: str
    ) -> Sequence[BilledInvoice]:
        with self._sessions.begin() as session:
            old = self._get(session, external_id, lock=True)
            everything = _rows(session, "invoice", _INVOICE)
            if made := [invoice for invoice in everything if invoice.made_for == key]:
                return made
            if old.status is not InvoiceStatus.OPEN:
                raise ServiceRefused(f"{old.number} is {old.status}")
            _save(
                session, "invoice", external_id, _INVOICE, replace(old, status=InvoiceStatus.VOID)
            )
            prefix = old.number.rpartition("-")[0]
            last = max(
                int(i.number.rpartition("-")[2]) for i in everything if i.number.startswith(prefix)
            )
            for number, bill in enumerate(bills, start=last + 1):
                new_id = f"in_{uuid4().hex[:14]}"
                new = replace(
                    old,
                    external_id=new_id,
                    number=f"{prefix}-{number:04d}",
                    description=bill.description,
                    amount_due=bill.cents,
                    issued_at=self._real_now(),
                    due_at=afternoon(bill.due_on),
                    lines=bill.lines,
                    pay_url=f"{self._app_url}/pay/{new_id}",
                    made_for=key,
                )
                _save(session, "invoice", new_id, _INVOICE, new)
                made.append(new)
            return made

    def add_order_number(self, external_id: str, number: str) -> BilledInvoice:
        with self._sessions.begin() as session:
            invoice = self._get(session, external_id, lock=True)
            if invoice.status is not InvoiceStatus.OPEN:
                raise ServiceRefused(f"{invoice.number} is {invoice.status}")
            changed = replace(invoice, order_number=number)
            _save(session, "invoice", external_id, _INVOICE, changed)
            return changed

    def place(self, external_id: str, *, key: str) -> BilledInvoice:
        with self._sessions.begin() as session:
            invoice = self._get(session, external_id, lock=True)
            if invoice.status is InvoiceStatus.PAID:
                return invoice
            customer_id = invoice.customer.external_id
            owed = invoice.amount_due - invoice.amount_paid
            arrived = sum(
                one.transfer.cents
                for one in _rows(session, "transfer", _ARRIVED)
                if one.transfer.customer_id == customer_id
            )
            spent = sum(
                one.cents
                for one in _rows(session, "spent", _SPENT)
                if one.customer_id == customer_id
            )
            if arrived - spent < owed:
                raise ServiceRefused("There isn’t enough money in this customer’s balance")
            _save(session, "spent", f"spent:{key}", _SPENT, _Spent(customer_id, owed))
            return self._paid(session, invoice)

    def mark_paid(self, external_id: str) -> BilledInvoice:
        with self._sessions.begin() as session:
            invoice = self._get(session, external_id, lock=True)
            return invoice if invoice.paid_at else self._paid(session, invoice)

    def _paid(self, session: Session, invoice: BilledInvoice) -> BilledInvoice:
        if invoice.status is not InvoiceStatus.OPEN:
            raise ServiceRefused(f"{invoice.number} is {invoice.status}")
        paid = replace(
            invoice,
            amount_paid=invoice.amount_due,
            status=InvoiceStatus.PAID,
            paid_at=self._real_now(),
        )
        _save(session, "invoice", invoice.external_id, _INVOICE, paid)
        return paid

    # The demo

    def restart_demo(self, customers: Sequence[DemoCustomer]) -> None:
        with self._sessions.begin() as session:
            session.execute(delete(StandIn).where(StandIn.kind != "time"))
            session.execute(delete(StandInMail))
            for demo in customers:
                self._add_customer(session, demo)

    def _add_customer(self, session: Session, demo: DemoCustomer) -> None:
        customer = BilledCustomer(f"cus_{uuid4().hex[:14]}", demo.name, demo.email)
        for index, new in enumerate(demo.invoices, start=1):
            external_id = f"in_{uuid4().hex[:14]}"
            cents = sum(line.cents for line in new.lines)
            invoice = BilledInvoice(
                external_id=external_id,
                customer=customer,
                number=f"{demo.prefix}-{index:04d}",
                description=new.description,
                amount_due=cents,
                amount_paid=cents if new.paid_on else 0,
                currency="usd",
                issued_at=afternoon(new.issued_on),
                due_at=afternoon(new.due_on),
                status=InvoiceStatus.PAID if new.paid_on else InvoiceStatus.OPEN,
                lines=new.lines,
                paid_at=afternoon(new.paid_on) if new.paid_on else None,
                pay_url=f"{self._app_url}/pay/{external_id}",
            )
            _save(session, "invoice", external_id, _INVOICE, invoice)

    def pay_by_card(self, external_id: str) -> BillingAlert:
        """What a customer paying by card does. Returns the alert Stripe would send."""
        with self._sessions.begin() as session:
            self._paid(session, self._get(session, external_id, lock=True))
        return BillingAlert(f"evt_{uuid4().hex[:14]}", "invoice.paid", external_id)

    def send_transfer(self, customer_id: str, cents: int, reference: str) -> BillingAlert:
        transfer = BankTransfer(f"ccsbtxn_{uuid4().hex[:14]}", customer_id, cents, "usd", reference)
        with self._sessions.begin() as session:
            arrived = _Arrived(transfer, self._real_now())
            _save(session, "transfer", transfer.external_id, _ARRIVED, arrived)
        return BillingAlert(transfer.external_id, TRANSFER_ALERT, transfer=transfer)


class StandInMailbox:
    name = "stand-in"
    address = INBOX

    def __init__(self, sessions: sessionmaker[Session], real_now: Callable[[], datetime]) -> None:
        self._sessions = sessions
        self._real_now = real_now

    def send(self, email: OutgoingEmail, *, key: str, tried_before: bool = False) -> SentEmail:
        """The key is unique in the table, so nothing extra is needed for a late retry."""
        with self._sessions.begin() as session:
            thread = None
            if email.answers:
                thread = session.get_one(StandInMail, email.answers).thread_id
            session.execute(
                insert(StandInMail)
                .values(
                    id=f"out-{uuid4().hex}",
                    key=key,
                    thread_id=thread or f"thread-{uuid4().hex}",
                    direction=Direction.OUT,
                    address=email.to,
                    subject=email.subject,
                    body=email.text,
                    at=self._real_now(),
                )
                .on_conflict_do_nothing(index_elements=["key"])
            )
            sent = session.scalars(select(StandInMail).where(StandInMail.key == key)).one()
            return SentEmail(sent.id, sent.thread_id)

    def received_since(self, since: datetime) -> Sequence[IncomingNotice]:
        query = (
            select(StandInMail)
            .where(StandInMail.direction == Direction.IN, StandInMail.at >= since)
            .order_by(StandInMail.at)
        )
        us = (self.address,)
        with self._sessions() as session:
            return [
                IncomingNotice(
                    mail.id,
                    mail.thread_id,
                    mail.address,
                    to=("team@fernhill.example",) if mail.copied else us,
                    cc=us if mail.copied else (),
                )
                for mail in session.scalars(query)
            ]

    def read(self, external_id: str) -> IncomingEmail:
        with self._sessions() as session:
            mail = session.get_one(StandInMail, external_id)
        return IncomingEmail(mail.id, mail.subject, mail.body, mail.at)

    def set_sender_name(self, name: str) -> None:
        """Nothing to rename."""

    def customer_writes(
        self,
        sender: str,
        text: str,
        *,
        answers: str | None = None,
        subject: str = "",
        copied: bool = False,
    ) -> str:
        """What a customer pressing "reply" does. `copied` is for project emails to the team."""
        with self._sessions.begin() as session:
            answered = session.get(StandInMail, answers) if answers else None
            if answered:
                known = answered.subject
                subject = known if known.lower().startswith("re:") else f"Re: {known}"
            mail = StandInMail(
                id=f"in-{uuid4().hex}",
                thread_id=answered.thread_id if answered else f"thread-{uuid4().hex}",
                direction=Direction.IN,
                address=sender,
                subject=subject,
                body=text,
                at=self._real_now(),
                copied=copied,
            )
            session.add(mail)
            return mail.id


class StandInTimeLog:
    name = "stand-in"

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def entries(self, since: date, until: date) -> Sequence[LoggedTime]:
        with self._sessions() as session:
            logged = _rows(session, "time", _TIME)
        return [entry for entry in logged if since <= entry.day <= until]

    def restart_demo(self, entries: Sequence[LoggedTime]) -> None:
        with self._sessions.begin() as session:
            session.execute(delete(StandIn).where(StandIn.kind == "time"))
            for entry in entries:
                _save(session, "time", f"time-{entry.external_id}", _TIME, entry)
