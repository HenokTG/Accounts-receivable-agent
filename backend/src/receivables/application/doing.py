"""Does what the engine asks for. Each piece of work can be repeated safely with the same key."""

import logging
import re
import secrets
from collections.abc import Sequence
from datetime import timedelta
from functools import partial
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from receivables.application import intake
from receivables.application.asking import choose_words, look_into, understand
from receivables.application.books import case_state, invoice_state
from receivables.application.ports import (
    BilledInvoice,
    Dispute,
    InvoiceFacts,
    ModelCall,
    OutgoingEmail,
    ReplyContext,
    ServiceRefused,
    WritingContext,
)
from receivables.application.services import (
    Services,
    clock_ahead,
    get_agency,
    local_day,
    rules_of,
)
from receivables.application.worker import Claim, NotNow, Outcome, Overtaken
from receivables.db import models
from receivables.db.codec import BLOCKS
from receivables.domain.bill import Line
from receivables.domain.effects import (
    AddOrderNumber,
    ConfirmPaid,
    Investigate,
    PlaceMoney,
    ReadMail,
    ReplaceInvoice,
    SendEmail,
    WriteEmail,
)
from receivables.domain.events import (
    EmailOvertaken,
    EmailSent,
    EmailWritten,
    Happening,
    Investigated,
    InvoiceReplaced,
    InvoiceSeen,
    MailRead,
    MoneyPlaced,
    OrderNumberAdded,
    WorkFailed,
)
from receivables.domain.evidence import Record, settled_lines
from receivables.domain.kinds import Direction, EmailState, InvoiceStatus, RecordKind
from receivables.domain.money import format_money
from receivables.domain.reading import InvoiceRef
from receivables.domain.state import DisputeData
from receivables.domain.wording import compose, text_to_html
from receivables.domain.workflows.mail import CHASING

log = logging.getLogger(__name__)

_RECORDS_FROM = timedelta(days=200)
_PLAN_LINK = re.compile(r"\{plan:([0-9a-f-]{36})\}")


def perform(services: Services, claim: Claim, calls: list[ModelCall]) -> Outcome:
    match claim.work:
        case ReadMail(message_id):
            return _read_mail(services, message_id, calls)
        case WriteEmail(email_id):
            return _write_email(services, email_id, calls)
        case SendEmail(email_id):
            return _send_email(services, claim, email_id)
        case Investigate() as work:
            return _investigate(services, work, calls)
        case ReplaceInvoice() as work:
            return _replace_invoice(services, claim, work)
        case AddOrderNumber() as work:
            return _add_order_number(services, work)
        case PlaceMoney() as work:
            return _place_money(services, claim, work)
        case ConfirmPaid(_, invoice_id):
            [external_id] = _external_ids(services, [invoice_id])
            return Outcome([_seen(services, services.billing.mark_paid(external_id))])


# Reading


def _read_mail(services: Services, message_id: UUID, calls: list[ModelCall]) -> Outcome:
    with services.sessions() as session:
        agency = get_agency(session)
        message = session.get_one(models.Message, message_id)
        customer = session.get_one(models.Customer, message.customer_id)
        rows = session.scalars(
            select(models.Invoice)
            .where(
                models.Invoice.customer_id == customer.id,
                models.Invoice.status == InvoiceStatus.OPEN,
            )
            .order_by(models.Invoice.late_since, models.Invoice.number)
        ).all()
        ours = session.scalars(
            select(models.Message)
            .where(
                models.Message.customer_id == customer.id,
                models.Message.direction == Direction.OUT,
                models.Message.at <= message.at,
            )
            .order_by(models.Message.at.desc())
        ).first()
    context = ReplyContext(
        agency_name=agency.name,
        customer_name=customer.name,
        invoices=tuple(map(facts_of, rows)),
        reply=message.body,
        said_on=local_day(agency, message.at),
        our_last_email=ours.body[:1_500] if ours else "",
    )
    refs = [InvoiceRef(row.id, row.number) for row in rows]
    checked = understand(services.model, context, refs, calls.append)

    def keep(session: Session) -> None:
        row = session.get_one(models.Message, message_id)
        row.summary = checked.summary
        row.reading = {
            "points": [
                {"kind": point.kind.value, "quote": point.quote} for point in checked.points
            ],
            "problems": list(checked.problems),
        }

    what = MailRead(message_id, message.subject, checked.summary, checked.points, checked.problems)
    return Outcome([what], keep)


def facts_of(row: models.Invoice) -> InvoiceFacts:
    return InvoiceFacts(
        number=row.number,
        description=row.description,
        owed=format_money(row.owed, row.currency),
        due_on=row.due_on,
        lines=tuple(describe_line(line, row.currency) for line in invoice_state(row).lines),
    )


def describe_line(line: Line, currency: str) -> str:
    amount = format_money(line.cents, currency)
    if line.hours is None:
        return f"{line.text}: {amount}"
    rate = f" at {format_money(line.rate_cents, currency)}" if line.rate_cents else ""
    return f"{line.text}: {line.hours.normalize():f} hours{rate}, {amount}"


# Writing


def _write_email(services: Services, email_id: UUID, calls: list[ModelCall]) -> Outcome:
    with services.sessions() as session:
        agency = get_agency(session)
        email = session.get_one(models.Email, email_id)
        customer = session.get_one(models.Customer, email.customer_id)
        if email.state is not EmailState.WRITING:
            return Outcome()
    texts = tuple(block.text for block in BLOCKS.validate_python(email.blocks) if block.text)
    if email.text:
        body, written_by = email.text, "you"
    else:
        invoice_ids = {i for block in BLOCKS.validate_python(email.blocks) for i in block.about}
        context = WritingContext(
            purpose=email.purpose,
            agency_name=agency.name,
            customer_name=customer.name,
            tone=agency.tone,
            invoice_count=max(1, len(invoice_ids)),
            step=email.step,
            customer_said=email.said,
            covers=tuple(_PLAN_LINK.sub("(a link)", text) for text in texts),
        )
        words, written_by = choose_words(services.model, services.templates, context, calls.append)
        body = compose(
            customer_name=customer.name, agency_name=agency.name, words=words, blocks=texts
        )

    def keep(session: Session) -> None:
        row = session.get_one(models.Email, email_id)
        if row.state is not EmailState.WRITING or row.blocks != email.blocks:
            raise Overtaken
        row.body = _PLAN_LINK.sub(partial(_plan_link, services, session, row.customer_id), body)
        row.written_by = written_by

    return Outcome([EmailWritten(email_id)], keep)


def _plan_link(
    services: Services, session: Session, customer_id: UUID, found: re.Match[str]
) -> str:
    """The plan's own page. Its address can't be guessed, and it stays the same for this case."""
    case_id = UUID(found[1])
    link = session.scalars(
        select(models.PlanLink).where(models.PlanLink.case_id == case_id)
    ).first()
    if link is None:
        link = models.PlanLink(
            token=secrets.token_urlsafe(24),
            customer_id=customer_id,
            case_id=case_id,
            created_at=services.real_now(),
        )
        session.add(link)
        session.flush()
    return f"{services.app_url.rstrip('/')}/plan/{link.token}"


# Sending


def _send_email(services: Services, claim: Claim, email_id: UUID) -> Outcome:
    with services.sessions() as session:
        agency = get_agency(session)
        email = session.get_one(models.Email, email_id)
        customer = session.get_one(models.Customer, email.customer_id)
        answers = session.get(models.Message, email.answers) if email.answers else None
        if email.state is not EmailState.READY:
            return Outcome()  # cancelled, or being written again
        now = services.real_now() + clock_ahead(agency)
        opens = rules_of(agency).hours.next_opening(now)
    if opens > now and not email.approved:
        raise NotNow(opens)
    if email.purpose in CHASING and (news := _news(services, email)):
        return Outcome(news)
    if customer.email is None:
        raise ServiceRefused("There’s no email address for them in Stripe")
    to = services.delivery.address_for(customer.email)
    if to is None:
        raise ServiceRefused(f"{customer.email} isn’t on the list of approved addresses")
    body = email.text or email.body
    sent = services.mailbox.send(
        OutgoingEmail(
            to=to,
            subject=email.subject,
            text=body,
            html=text_to_html(body),
            answers=answers.external_id if answers else None,
        ),
        key=str(email.id),
        tried_before=claim.attempt > 1,
    )
    at = services.real_now() + clock_ahead(agency)

    def keep(session: Session) -> None:
        session.add(
            models.Message(
                id=uuid4(),
                customer_id=email.customer_id,
                direction=Direction.OUT,
                external_id=sent.external_id,
                thread_id=sent.thread_id,
                address=customer.email,
                subject=email.subject,
                body=body,
                at=at,
                email_id=email.id,
            )
        )
        session.get_one(models.Email, email_id).body = body

    return Outcome([EmailSent(email_id)], keep)


def _news(services: Services, email: models.Email) -> list[Happening]:
    """The last look before chasing somebody: have they paid, or written, in the meantime?"""
    intake.fetch_mail(services)
    with services.sessions() as session:
        if intake.has_unhandled_mail(session, email.customer_id):
            return [EmailOvertaken(email.id, "They’ve just written")]
        ids = {i for block in BLOCKS.validate_python(email.blocks) for i in block.about}
        rows = session.scalars(select(models.Invoice).where(models.Invoice.id.in_(ids))).all()
    fresh = intake.side_by_side(services.billing.invoice, [row.external_id for row in rows])
    known = {row.external_id: (row.status, row.owed) for row in rows}
    changed = [
        billed
        for billed in fresh
        if known[billed.external_id]
        != (
            billed.status,
            billed.amount_due - billed.amount_paid if billed.status is InvoiceStatus.OPEN else 0,
        )
    ]
    if not changed:
        return []
    return [
        *(_seen(services, billed) for billed in changed),
        EmailOvertaken(email.id, "Something changed in Stripe"),
    ]


# Investigating


def _investigate(services: Services, work: Investigate, calls: list[ModelCall]) -> Outcome:
    intake.fetch_time(services)  # if the time log is away, the investigation waits for it
    with services.sessions() as session:
        case = session.get_one(models.Case, work.case_id)
        data = case_state(case).data
        if not isinstance(data, DisputeData):
            return Outcome()
        agency = get_agency(session)
        customer = session.get_one(models.Customer, case.customer_id)
        invoice = session.get_one(models.Invoice, work.invoice_id)
        letter = session.get_one(models.Message, data.message_id)
        dispute = Dispute(
            agency_name=agency.name,
            customer_name=customer.name,
            invoice_number=invoice.number,
            lines=settled_lines(invoice_state(invoice).lines),
            said=data.said,
            letter=letter.body,
            records=records_for(session, invoice),
        )

    checked = look_into(services.model, dispute, calls.append)
    return Outcome([Investigated(work.case_id, work.round, checked.findings, checked.problem)])


def records_for(session: Session, invoice: models.Invoice) -> tuple[Record, ...]:
    """Everything on file that could settle a question about this invoice. Tied to one customer,
    so nothing about anybody else can ever be looked up."""
    rows = session.scalars(
        select(models.Record)
        .where(
            models.Record.customer_id == invoice.customer_id,
            models.Record.day >= invoice.issued_on - _RECORDS_FROM,
        )
        .order_by(models.Record.day, models.Record.ref)
    )
    earlier = session.scalars(
        select(models.Invoice)
        .where(
            models.Invoice.customer_id == invoice.customer_id,
            models.Invoice.id != invoice.id,
            models.Invoice.status.in_((InvoiceStatus.PAID, InvoiceStatus.OPEN)),
            models.Invoice.issued_on < invoice.issued_on,
        )
        .order_by(models.Invoice.issued_on)
    )
    return (
        *(
            Record(
                ref=row.ref,
                kind=row.kind,
                day=row.day,
                title=row.title,
                text=row.text,
                task=row.task,
                hours=row.hours,
                from_customer=row.from_customer,
                person=row.person,
                private_note=row.private_note,
            )
            for row in rows
        ),
        *(
            Record(
                ref=row.number,
                kind=RecordKind.INVOICE,
                day=row.issued_on,
                title=row.number,
                text=row.description,
                lines=invoice_state(row).lines,
            )
            for row in earlier
        ),
    )


# Changing things in Stripe


def _replace_invoice(services: Services, claim: Claim, work: ReplaceInvoice) -> Outcome:
    [external_id] = _external_ids(services, [work.invoice_id])
    now = services.billing.invoice(external_id)
    if now.status is InvoiceStatus.PAID:
        failed = WorkFailed(work, "It has just been paid.")
        return Outcome([_seen(services, now), failed])
    made = services.billing.replace(external_id, work.bills, key=str(claim.id))
    late_since = tuple(new.late_since for new in work.bills)
    bills = tuple(_seen(services, billed).bill for billed in made)
    return Outcome([InvoiceReplaced(work.case_id, work.invoice_id, bills, late_since)])


def _add_order_number(services: Services, work: AddOrderNumber) -> Outcome:
    with services.sessions() as session:
        case = session.get_one(models.Case, work.case_id)
        open_ones = session.scalars(
            select(models.Invoice.external_id).where(
                models.Invoice.id.in_(case.invoice_ids),
                models.Invoice.status == InvoiceStatus.OPEN,
            )
        ).all()
    changed = [
        services.billing.add_order_number(external_id, work.order_number)
        for external_id in open_ones
    ]
    bills = tuple(_seen(services, billed).bill for billed in changed)
    return Outcome([OrderNumberAdded(work.case_id, bills)])


def _place_money(services: Services, claim: Claim, work: PlaceMoney) -> Outcome:
    paid: list[InvoiceSeen] = []
    for number, external_id in enumerate(_external_ids(services, work.invoice_ids)):
        try:
            billed = services.billing.place(external_id, key=f"{claim.id}:{number}")
        except ServiceRefused as problem:
            return Outcome([*paid, WorkFailed(work, f"{problem}.")])
        paid.append(_seen(services, billed))
    return Outcome([MoneyPlaced(work.transfer_id, tuple(seen.bill for seen in paid))])


def _external_ids(services: Services, ids: Sequence[UUID]) -> list[str]:
    with services.sessions() as session:
        return [session.get_one(models.Invoice, one).external_id for one in ids]


def _seen(services: Services, billed: BilledInvoice) -> InvoiceSeen:
    with services.sessions() as session:
        return InvoiceSeen(intake.bill_of(billed, get_agency(session)))
