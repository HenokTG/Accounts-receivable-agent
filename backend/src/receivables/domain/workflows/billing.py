"""What Stripe says about invoices. Stripe is always right, and this only takes it in."""

from dataclasses import replace
from datetime import date

from receivables.domain.bill import Bill
from receivables.domain.calendar import format_day
from receivables.domain.desk import Desk
from receivables.domain.effects import ReplaceInvoice
from receivables.domain.events import InvoiceReplaced
from receivables.domain.kinds import Actor, InvoiceStatus, Outcome, PromiseStatus
from receivables.domain.money import format_money
from receivables.domain.state import Case, DisputeData, EmailData, Invoice, PlanData
from receivables.domain.workflows import disputes, mail, plans, promises


def seen(desk: Desk, bill: Bill) -> None:
    known = next((i for i in desk.customer.invoices if i.external_id == bill.external_id), None)
    if known is None:
        _first_seen(desk, bill)
        return
    if known.status in (InvoiceStatus.PAID, InvoiceStatus.VOID):
        return  # old news: neither can be undone in Stripe
    if known.replacing and bill.status is InvoiceStatus.VOID:
        return  # we're doing that ourselves
    late_since = known.late_since if bill.due_on == known.due_on else bill.due_on
    invoice = _facts(known, bill, late_since)
    if invoice == known:
        return
    desk.put(invoice)
    if invoice.status is InvoiceStatus.PAID:
        _paid(desk, invoice)
    elif not invoice.is_open:
        _cancelled(desk, invoice)
    elif invoice.paid_cents > known.paid_cents:
        part = format_money(invoice.paid_cents - known.paid_cents, invoice.currency)
        desk.note(
            f"{desk.customer.name} paid {part} of {invoice.number}",
            f"{format_money(invoice.owed, invoice.currency)} is still open.",
            actor=Actor.STRIPE,
            invoices=(invoice,),
        )


def _first_seen(desk: Desk, bill: Bill) -> None:
    if bill.made_for and any(invoice.replacing for invoice in desk.customer.invoices):
        return  # the agent is just making this one, and will say so when it's done
    if bill.status in (InvoiceStatus.VOID, InvoiceStatus.UNCOLLECTIBLE):
        return
    invoice = _new(desk, bill, bill.due_on)
    desk.put(invoice)
    if invoice.is_open:
        desk.note(
            f"New invoice: {invoice.number}",
            f"{format_money(invoice.owed, invoice.currency)}, due {format_day(invoice.due_on)}",
            actor=Actor.STRIPE,
            invoices=(invoice,),
        )


def _new(desk: Desk, bill: Bill, late_since: date) -> Invoice:
    empty = Invoice(
        id=desk.new_id(),
        external_id=bill.external_id,
        number=bill.number,
        description=bill.description,
        cents=bill.cents,
        paid_cents=bill.paid_cents,
        currency=bill.currency,
        issued_on=bill.issued_on,
        due_on=bill.due_on,
        late_since=late_since,
    )
    return _facts(empty, bill, late_since)


def _facts(invoice: Invoice, bill: Bill, late_since: date) -> Invoice:
    return replace(
        invoice,
        number=bill.number,
        description=bill.description,
        cents=bill.cents,
        paid_cents=bill.paid_cents,
        due_on=bill.due_on,
        late_since=late_since,
        status=bill.status,
        lines=bill.lines,
        pay_url=bill.pay_url,
        pdf_url=bill.pdf_url,
        order_number=bill.order_number,
        paid_on=bill.paid_on,
    )


def _paid(desk: Desk, invoice: Invoice) -> None:
    """A payment settles everything that was open about this invoice."""
    promise = desk.promise_for(invoice.id)
    kept = f"They kept their promise for {format_day(promise.day)}." if promise else ""
    if promise:
        desk.put(replace(promise, status=PromiseStatus.KEPT))
    amount = format_money(invoice.cents, invoice.currency)
    desk.note(
        f"{desk.customer.name} paid {invoice.number}, {amount}",
        kept,
        actor=Actor.STRIPE,
        invoices=(invoice,),
    )
    mail.forget_invoice(desk, invoice, f"{invoice.number} was paid")
    for case in _cases(desk, invoice):
        match case.data:
            case DisputeData() as data:
                disputes.paid_in_full(desk, case, data, invoice)
            case PlanData() as data:
                plans.paid(desk, case, data, invoice)
            case _:
                _without(desk, case, invoice, Outcome.PAID)


def _cancelled(desk: Desk, invoice: Invoice) -> None:
    desk.note(f"{invoice.number} was cancelled in Stripe", actor=Actor.STRIPE, invoices=(invoice,))
    promises.replaced(desk, invoice)
    mail.forget_invoice(desk, invoice, f"{invoice.number} was cancelled")
    for case in _cases(desk, invoice):
        _without(desk, case, invoice, Outcome.DROPPED)


def _cases(desk: Desk, invoice: Invoice) -> list[Case]:
    return [
        case
        for case in desk.customer.open_cases
        if invoice.id in case.invoice_ids and not isinstance(case.data, EmailData)
    ]


def _without(desk: Desk, case: Case, invoice: Invoice, outcome: Outcome) -> None:
    left = tuple(i.id for i in desk.invoices(case.invoice_ids) if i.id != invoice.id)
    if left:
        desk.change_case(case, invoice_ids=left, question=case.question, wake_at=case.wake_at)
    else:
        desk.close_case(case, outcome)


# When the agent asked Stripe to replace an invoice


def replaced(desk: Desk, what: InvoiceReplaced) -> None:
    old = desk.invoice(what.invoice_id)
    desk.put(replace(old, status=InvoiceStatus.VOID, replacing=False))
    mail.forget_invoice(desk, old, f"{old.number} was replaced")
    promises.replaced(desk, old)
    new: list[Invoice] = []
    for bill, late_since in zip(what.bills, what.late_since, strict=True):
        invoice = replace(
            _new(desk, bill, late_since),
            replaces=old.id,
            reminders=old.reminders,
            written_on=old.written_on,
            checked_early=True,
        )
        desk.put(invoice)
        new.append(invoice)
    ids = tuple(invoice.id for invoice in new)
    for other in _cases(desk, old):
        if other.id != what.case_id:
            swapped = tuple(
                i for one in other.invoice_ids for i in (ids if one == old.id else (one,))
            )
            desk.change_case(
                other,
                subject_id=ids[0] if other.subject_id == old.id else None,
                invoice_ids=swapped,
                question=other.question,
                wake_at=other.wake_at,
            )
    case = desk.case(what.case_id)
    match case.data if case else None:
        case DisputeData() as data if case:
            if len(new) == 1:
                disputes.corrected(desk, case, data, old, new[0])
            else:
                disputes.was_split(desk, case, data, old, (new[0], new[1]))
        case PlanData() as data if case:
            plans.replaced(desk, case, data, old, tuple(new))


def not_replaced(desk: Desk, work: ReplaceInvoice, why: str) -> None:
    invoice = desk.invoice(work.invoice_id)
    desk.put(replace(invoice, replacing=False))
    case = desk.case(work.case_id)
    if case is None or not invoice.is_open:
        return  # it was paid in the meantime, which settled the rest
    match case.data:
        case DisputeData() as data:
            disputes.not_corrected(desk, case, data, invoice, why)
        case PlanData() as data:
            plans.not_replaced(desk, case, data, work, why)
        case _:
            pass
