"""The everyday routine: a reminder, a second one, then we ask why.

One email covers all of a customer's late invoices. Large or new ones get a question a week
before they're due, when there is still time to fix what would hold them up.
"""

from collections.abc import Iterator, Sequence
from datetime import date, datetime, timedelta

from receivables.domain import wording
from receivables.domain.calendar import format_day
from receivables.domain.desk import Desk
from receivables.domain.kinds import Area, Purpose
from receivables.domain.state import Block, Invoice
from receivables.domain.workflows import mail

ASK_WHY_STEP = 2
_WEEK = timedelta(days=7)
BREATHER = timedelta(days=2)  # between any email about an invoice and the first reminder for it


def may_write(desk: Desk) -> bool:
    """Nobody is chased while they wait for an answer, or while the owner wants them left alone."""
    customer = desk.customer
    busy = customer.unread or customer.reply or customer.unsent
    return not busy and not _later(customer.hold_until, desk.today) and _in_hours(desk)


def remind(desk: Desk, *, sooner: bool = False, approved: bool = False) -> None:
    """`sooner` is for when the owner needs money by a day, `approved` when they said to send it."""
    if not approved and not may_write(desk):
        return
    late = [i for i in desk.customer.open_invoices if i.days_late(desk.today) and _is_free(desk, i)]
    due = [i for i in late if approved or _is_due(desk, i, sooner=sooner)]
    if not due:
        return
    step = max(invoice.reminders for invoice in due)
    asks_why = step == ASK_WHY_STEP
    blocks = [Block(wording.details(invoice), (invoice.id,)) for invoice in late]
    if len(late) > 1:
        blocks.append(Block(wording.total(late)))
    if asks_why:
        blocks.append(Block(wording.ask_why(late)))
    mail.write(
        desk,
        Purpose.ASK_WHY if asks_why else Purpose.REMINDER,
        Area.REMINDERS,
        blocks,
        invoices=late,
        why=_why(desk, late),
        takes_step=[invoice.id for invoice in due],
        step=step,
        approved=approved,
    )


def refresh(desk: Desk) -> None:
    """A draft that misses a late invoice is written again, so one email always covers them all."""
    for email in desk.customer.unsent:
        if email.purpose not in (Purpose.REMINDER, Purpose.ASK_WHY) or email.approved:
            continue
        missing = [
            invoice
            for invoice in desk.customer.open_invoices
            if invoice.days_late(desk.today)
            and invoice.id not in email.invoice_ids
            and _is_free(desk, invoice)
        ]
        if missing:
            mail.cancel(desk, email, f"{_names(missing)} should be in it too")


def check_early(desk: Desk, *, until: date | None = None) -> None:
    if not may_write(desk):
        return
    soon = [i for i in desk.customer.open_invoices if _is_free(desk, i)]
    soon = [i for i in soon if _early_day(desk, i, until) == desk.today]
    if soon:
        mail.write(
            desk,
            Purpose.EARLY_CHECK,
            Area.REMINDERS,
            [
                *(Block(wording.details(invoice), (invoice.id,)) for invoice in soon),
                Block(wording.ask_early()),
            ],
            invoices=soon,
            why=f"{_names(soon)} will be due soon, and this one is worth checking early.",
        )


def next_moments(desk: Desk) -> Iterator[datetime]:
    """When each invoice that nothing holds back needs a look."""
    customer = desk.customer
    for invoice in customer.open_invoices:
        if not _is_free(desk, invoice, whatever_hold=True):
            continue
        day = step_day(desk, invoice)
        if early := _early_day(desk, invoice, None):
            day = min(day, early)
        day = max([day, *filter(None, (customer.hold_until, invoice.hold_until))])
        yield desk.rules.hours.next_opening(desk.morning(day))


def _is_free(desk: Desk, invoice: Invoice, *, whatever_hold: bool = False) -> bool:
    return (
        (whatever_hold or not _later(invoice.hold_until, desk.today))
        and desk.promise_for(invoice.id) is None
        and not any(case.covers(invoice.id) for case in desk.customer.open_cases)
    )


def _is_due(desk: Desk, invoice: Invoice, *, sooner: bool) -> bool:
    if sooner and (invoice.written_on is None or invoice.written_on + BREATHER <= desk.today):
        return True
    return step_day(desk, invoice) <= desk.today


def step_day(desk: Desk, invoice: Invoice) -> date:
    """No step is skipped, and there's always some time since the last email about the invoice."""
    days, step = desk.rules.reminder_days, invoice.reminders
    planned = invoice.late_since + timedelta(days=days[min(step, len(days) - 1)])
    if invoice.written_on is None:
        return planned
    gap = BREATHER
    if step:
        gap = timedelta(days=days[step] - days[step - 1]) if step < len(days) else _WEEK
    return max(planned, invoice.written_on + gap)


def _early_day(desk: Desk, invoice: Invoice, until: date | None) -> date | None:
    """A week before it's due, for invoices where a surprise would hurt most."""
    if invoice.checked_early or invoice.due_on <= desk.today or invoice.written_on:
        return None
    if until and invoice.due_on <= until:
        return desk.today
    customer = desk.customer
    large = invoice.owed >= desk.rules.early_check_above_cents
    if large or customer.is_new or customer.got_stuck:
        return max(invoice.due_on - _WEEK, desk.today)
    return None


def _in_hours(desk: Desk) -> bool:
    """Emails are written on the day they can go out, so nothing in them is old news."""
    return desk.rules.today(desk.rules.hours.next_opening(desk.now)) == desk.today


def _later(day: date | None, today: date) -> bool:
    return day is not None and day > today


def _names(invoices: Sequence[Invoice]) -> str:
    return invoices[0].number if len(invoices) == 1 else f"{len(invoices)} invoices"


def _why(desk: Desk, late: Sequence[Invoice]) -> str:
    longest = max(invoice.days_late(desk.today) for invoice in late)
    days = "1 day" if longest == 1 else f"{longest} days"
    if len(late) > 1:
        return f"{len(late)} invoices are late, the oldest by {days}."
    written = late[0].written_on
    last = f"We last wrote about it on {format_day(written)}." if written else ""
    return f"{late[0].number} is {days} late. {last or 'They haven’t been reminded yet.'}"
