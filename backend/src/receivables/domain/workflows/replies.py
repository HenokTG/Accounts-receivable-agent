"""What a customer wrote, point by point."""

from dataclasses import replace
from uuid import UUID

from receivables.domain import wording
from receivables.domain.desk import Desk
from receivables.domain.effects import ReadMail
from receivables.domain.events import MailArrived, MailRead
from receivables.domain.kinds import Actor, CaseKind, CaseState, Outcome, PointKind
from receivables.domain.reading import Point
from receivables.domain.state import Invoice
from receivables.domain.workflows import (
    answer,
    disputes,
    handover,
    mail,
    money,
    plans,
    promises,
    stuck,
)
from receivables.domain.workflows.answer import say

# Handled in this order, so a dispute is known before anyone talks about paying in parts.
_ORDER = (
    PointKind.DISPUTE,
    PointKind.COMPLAINT,
    PointKind.SPLIT,
    PointKind.ACCEPTS,
    PointKind.PROMISE,
    PointKind.ORDER_NUMBER,
    PointKind.WRONG_PERSON,
    PointKind.IN_APPROVAL,
    PointKind.PAYMENT_FOR,
    PointKind.ALREADY_PAID,
    PointKind.INSTALMENTS,
    PointKind.WAIT,
    PointKind.RESEND,
    PointKind.QUESTION,
    PointKind.PERSON,
    PointKind.OTHER,
)
_ABOUT_NO_INVOICE = (PointKind.WAIT, PointKind.PERSON, PointKind.OTHER)
# While we were reading, the invoice may have been paid. That answers most things, but not these.
_MATTERS_AFTERWARDS = (
    PointKind.DISPUTE,
    PointKind.COMPLAINT,
    PointKind.QUESTION,
    PointKind.WRONG_PERSON,
)


def arrived(desk: Desk, what: MailArrived) -> None:
    name = desk.customer.name
    if what.automatic:
        desk.note(
            f"{name} sent an automatic reply",
            "There was nothing to do.",
            actor=Actor.CUSTOMER,
            message_id=what.message_id,
        )
        return
    mail.cancel_chasing(desk, "The customer wrote first")
    if what.problem:
        handover.pass_on(desk, what.problem, message_id=what.message_id, quietly=True)
        return
    desk.customer = replace(desk.customer, unread=(*desk.customer.unread, what.message_id))
    desk.do(ReadMail(what.message_id))


def read(desk: Desk, what: MailRead) -> None:
    customer = desk.customer
    desk.customer = replace(
        customer, unread=tuple(i for i in customer.unread if i != what.message_id)
    )
    named = {i for point in what.points for i in point.invoice_ids}
    desk.note(
        f"{customer.name} wrote",
        what.summary,
        actor=Actor.CUSTOMER,
        invoices=desk.invoices(named),
        message_id=what.message_id,
    )
    problems = list(what.problems)
    if what.points and not problems and not customer.open_invoices:
        problems.append("This customer has no open invoices.")
    if problems:
        answer.begin(desk, what.message_id, what.subject, what.summary)
        handover.pass_on(desk, " ".join(problems), said=what.summary, message_id=what.message_id)
        return
    if not what.points:
        return  # a thank-you needs no answer
    for case in customer.open_cases:
        if case.kind is CaseKind.UNANSWERED:
            desk.close_case(case, Outcome.AGREED)
    answer.begin(desk, what.message_id, what.subject, what.summary)
    for point in sorted(what.points, key=lambda p: _ORDER.index(p.kind)):
        invoices = desk.still_open(point.invoice_ids)
        if invoices or point.kind in _ABOUT_NO_INVOICE:
            _handle(desk, point, invoices, what.message_id)
        elif point.kind in _MATTERS_AFTERWARDS:
            why = "They wrote about an invoice that has been closed in the meantime."
            handover.pass_on(desk, why, said=point.quote, message_id=what.message_id)


def _handle(desk: Desk, point: Point, invoices: tuple[Invoice, ...], message_id: UUID) -> None:
    match point.kind:
        case PointKind.DISPUTE:
            for invoice in invoices:
                disputes.raised(desk, invoice, point.quote, message_id)
        case PointKind.COMPLAINT:
            for invoice in invoices:
                disputes.about_quality(desk, invoice, point.quote, message_id)
        case PointKind.SPLIT:
            for invoice in invoices:
                disputes.split(desk, invoice, point.quote, message_id)
        case PointKind.ACCEPTS:
            _accepted(desk, invoices, point.quote)
        case PointKind.ORDER_NUMBER:
            for invoice in invoices:
                stuck.needs_order_number(desk, invoice, point, message_id)
        case PointKind.WRONG_PERSON:
            stuck.wrong_person(desk, invoices, point, message_id)
        case PointKind.IN_APPROVAL:
            for invoice in invoices:
                stuck.in_approval(desk, invoice, point, message_id)
        case PointKind.PAYMENT_FOR:
            money.explained(desk, invoices, point.quote, message_id)
        case PointKind.ALREADY_PAID:
            for invoice in invoices:
                handover.check_bank(desk, invoice, point.quote, message_id)
            say(desk, wording.checking_bank(invoices), invoices)
        case PointKind.INSTALMENTS:
            for invoice in invoices:
                _wants_parts(desk, invoice, point.quote, message_id)
        case PointKind.PROMISE:
            _promised(desk, invoices, point)
        case PointKind.WAIT if point.day:
            desk.customer = replace(
                desk.customer, hold_until=point.day, hold_reason=f"They wrote: “{point.quote}”"
            )
            say(desk, wording.quiet_until(point.day))
        case PointKind.RESEND | PointKind.QUESTION:
            for invoice in invoices:
                say(desk, wording.details(invoice), (invoice,))
        case _:
            wants_a_person = point.kind is PointKind.PERSON
            why = (
                "They want to talk to a person." if wants_a_person else "Only you can answer this."
            )
            handover.pass_on(desk, why, said=point.quote, message_id=message_id)


def _promised(desk: Desk, invoices: tuple[Invoice, ...], point: Point) -> None:
    if point.day:
        promises.made(desk, invoices, point.day, point.quote)
        say(desk, wording.promise_noted(invoices, point.day), invoices)
    else:
        say(desk, wording.ask_day(invoices), invoices)
        mail.wait_for_answer(desk, invoices, "which_day")


def _accepted(desk: Desk, invoices: tuple[Invoice, ...], quote: str) -> None:
    """They agree with what we wrote last. A plan still has to be confirmed on its own page."""
    for invoice in invoices:
        if case := desk.case_about(CaseKind.DISPUTE, invoice.id):
            disputes.accepted(desk, case, invoice, quote)
            continue
        case = desk.case_about(CaseKind.PLAN, invoice.id)
        if case and case.state is CaseState.CUSTOMER:
            say(desk, wording.confirm_offer(case.id), (invoice,), case=case)


def _wants_parts(desk: Desk, invoice: Invoice, quote: str, message_id: UUID) -> None:
    if case := desk.case_about(CaseKind.DISPUTE, invoice.id):
        disputes.asks_for_plan(desk, case, invoice, quote, message_id)
    else:
        plans.asked(desk, invoice, quote, message_id)
