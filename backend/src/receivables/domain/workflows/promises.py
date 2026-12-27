"""A day the customer named. It stops the reminders until the first working day after it."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime

from receivables.domain import wording
from receivables.domain.calendar import format_day, next_working_day
from receivables.domain.desk import Desk
from receivables.domain.kinds import (
    Area,
    CaseState,
    Outcome,
    PromiseStatus,
    Purpose,
    QuestionKind,
)
from receivables.domain.state import (
    Block,
    Case,
    DisputeData,
    HandoverData,
    Invoice,
    PlanData,
    Promise,
    StuckData,
)
from receivables.domain.workflows import handover, mail, reminders


def made(desk: Desk, invoices: tuple[Invoice, ...], day: date, quote: str) -> None:
    for invoice in invoices:
        replaced(desk, invoice)
        desk.put(Promise(desk.new_id(), invoice.id, day, quote))
        for case in desk.customer.open_cases:
            if invoice.id in case.invoice_ids:
                _overtaken(desk, case)
    desk.note(
        f"Noted a promise to pay on {format_day(day)}",
        f"They wrote: “{quote}”",
        invoices=invoices,
    )


def _overtaken(desk: Desk, case: Case) -> None:
    """A payment date settles most things. A running plan or an open check goes on."""
    waits = case.state is CaseState.CUSTOMER
    match case.data:
        case StuckData() if waits:
            desk.close_case(case, Outcome.AGREED)
        case DisputeData(answered=True) if waits:
            desk.close_case(case, Outcome.AGREED)
        case PlanData(accepted_on=None) if waits:
            desk.close_case(case, Outcome.DROPPED)
        case HandoverData() if waits or _asks_what_next(case):
            desk.close_case(case, Outcome.AGREED)


def _asks_what_next(case: Case) -> bool:
    return case.question is not None and case.question.kind is QuestionKind.NEXT_STEP


def replaced(desk: Desk, invoice: Invoice) -> None:
    if old := desk.promise_for(invoice.id):
        desk.put(replace(old, status=PromiseStatus.REPLACED))


def check(desk: Desk) -> None:
    """The first broken promise gets one friendly question. The second one goes to the owner."""
    due = [promise for promise in _open(desk) if _checked_at(desk, promise) <= desk.now]
    if not due or not reminders.may_write(desk):
        return
    first: list[Invoice] = []
    again: list[Invoice] = []
    for promise in due:
        invoice = desk.invoice(promise.invoice_id)
        broken_before = any(
            old.invoice_id == invoice.id and old.status is PromiseStatus.MISSED
            for old in desk.customer.promises
        )
        desk.put(replace(promise, status=PromiseStatus.MISSED))
        if not any(case.covers(invoice.id) for case in desk.customer.open_cases):
            (again if broken_before else first).append(invoice)
    if again:
        handover.broke_promise_again(desk, tuple(again))
    if first:
        mail.write(
            desk,
            Purpose.MISSED_PROMISE,
            Area.REMINDERS,
            [Block(wording.details(invoice), (invoice.id,)) for invoice in first],
            invoices=first,
            why=f"They promised to pay on {format_day(due[0].day)}, and it hasn’t arrived.",
        )


def next_checks(desk: Desk) -> Iterator[datetime]:
    for promise in _open(desk):
        yield _checked_at(desk, promise)


def _open(desk: Desk) -> list[Promise]:
    return [
        promise
        for promise in desk.customer.promises
        if promise.status is PromiseStatus.OPEN and desk.invoice(promise.invoice_id).is_open
    ]


def _checked_at(desk: Desk, promise: Promise) -> datetime:
    return desk.morning(next_working_day(promise.day))
