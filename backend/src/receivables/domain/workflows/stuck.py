"""Invoices that wait for something small: an order number, the right person, an approval."""

from dataclasses import replace
from uuid import UUID

from receivables.domain import wording
from receivables.domain.desk import Desk
from receivables.domain.effects import AddOrderNumber
from receivables.domain.events import Decided, OrderNumberAdded
from receivables.domain.kinds import (
    Area,
    CaseKind,
    CaseState,
    Choice,
    Outcome,
    Purpose,
    QuestionKind,
)
from receivables.domain.reading import Point
from receivables.domain.state import Block, Case, Invoice, StuckData
from receivables.domain.workflows import handover, mail
from receivables.domain.workflows.answer import say, tell, wait_for


def needs_order_number(desk: Desk, invoice: Invoice, point: Point, message_id: UUID) -> None:
    """Stripe can add it to the open invoice, so its number, amount and due date stay the same."""
    number = point.order_number
    data = StuckData(message_id, point.quote, "order_number", order_number=number)
    if not number:
        case = _open(desk, invoice.id, CaseState.CUSTOMER, data, (invoice.id,))
        say(desk, wording.ask_order_number([invoice]), (invoice,), case=case)
        return
    case = _open(desk, invoice.id, CaseState.AGENT, data, (invoice.id,))
    desk.do(AddOrderNumber(case.id, number))
    wait_for(desk, case)


def number_added(desk: Desk, what: OrderNumberAdded) -> None:
    case = desk.case(what.case_id)
    if case is None or not isinstance(case.data, StuckData):
        return
    data, invoices = case.data, desk.invoices(case.invoice_ids)
    numbers = " and ".join(invoice.number for invoice in invoices)
    desk.note(
        f"Added order number {data.order_number} to {numbers}",
        "The invoice number, the amount and the due date stay the same.",
        case=case,
    )
    rows = [f"{wording.number_added(i)}\n{wording.details(i)}" for i in invoices]
    waits = [invoice for invoice in invoices if not desk.promise_for(invoice.id)]
    if waits:
        rows.append(wording.ask_day(waits))
    case = desk.change_case(case, state=CaseState.CUSTOMER)
    tell(
        desk,
        case,
        Purpose.REPLY,
        "\n".join(rows),
        invoices,
        message_id=data.message_id,
        why="They needed an order number on the invoice before they could pay it.",
    )
    if not waits:
        desk.close_case(case, Outcome.AGREED)


def wrong_person(desk: Desk, invoices: tuple[Invoice, ...], point: Point, message_id: UUID) -> None:
    """A new address always needs the owner's OK. It's the oldest trick in invoice fraud."""
    data = StuckData(message_id, point.quote, "contact", contact=point.contact)
    ids = tuple(invoice.id for invoice in invoices)
    if not point.contact:
        case = _open(desk, desk.customer.id, CaseState.CUSTOMER, data, ids)
        say(desk, wording.ask_who_pays(), case=case)
        return
    case = _open(desk, desk.customer.id, CaseState.OWNER, data, ids)
    why = f"They say {point.contact} looks after invoices, not {desk.customer.email}."
    case = desk.ask_owner(case, QuestionKind.CONTACT, why)
    say(desk, wording.contact_noted(), case=case)


def in_approval(desk: Desk, invoice: Invoice, point: Point, message_id: UUID) -> None:
    if desk.promise_for(invoice.id):
        return  # they've already told us the day
    data = StuckData(message_id, point.quote, "approval")
    case = _open(desk, invoice.id, CaseState.CUSTOMER, data, (invoice.id,))
    say(desk, wording.ask_when_approved([invoice]), (invoice,), case=case)


def _open(
    desk: Desk, subject_id: UUID, state: CaseState, data: StuckData, ids: tuple[UUID, ...]
) -> Case:
    desk.customer = replace(desk.customer, got_stuck=True)
    case = desk.case_on(CaseKind.STUCK, subject_id)
    if case:
        return desk.change_case(case, state=state, data=data, invoice_ids=ids)
    return desk.open_case(CaseKind.STUCK, subject_id, state, data, invoice_ids=ids)


def decided(desk: Desk, case: Case, data: StuckData, what: Decided) -> None:
    kind = case.question.kind if case.question else QuestionKind.SETTLE
    if kind is QuestionKind.CONTACT and what.choice is Choice.APPROVE:
        _write_to_new_contact(desk, case, data)
    else:
        handover.common(desk, case, what, data.message_id)


def _write_to_new_contact(desk: Desk, case: Case, data: StuckData) -> None:
    desk.change_address(data.contact)
    invoices = desk.invoices(case.invoice_ids)
    case = desk.change_case(case, state=CaseState.CUSTOMER)
    mail.write(
        desk,
        Purpose.NEW_CONTACT,
        Area.REMINDERS,
        [
            *(Block(wording.details(invoice), (invoice.id,)) for invoice in invoices),
            Block(wording.ask_day(invoices)),
        ],
        invoices=invoices,
        why=f"You approved {data.contact} as their new contact.",
        cases=(case.id,),
        approved=True,
    )


def not_added(desk: Desk, work: AddOrderNumber, why: str) -> None:
    case = desk.case(work.case_id)
    if case and case.state is CaseState.AGENT:
        numbers = " and ".join(i.number for i in desk.invoices(case.invoice_ids))
        handover.take_over(
            desk,
            case,
            f"Please add order number {work.order_number} to {numbers} in Stripe. "
            f"I couldn’t do it: {why}",
        )
