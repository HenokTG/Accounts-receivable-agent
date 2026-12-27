"""Bank transfers that arrive without a usable reference. A guess is never good enough."""

from collections.abc import Sequence
from dataclasses import replace
from uuid import UUID

from receivables.domain import wording
from receivables.domain.calendar import add_working_days
from receivables.domain.desk import PATIENCE, Desk, NotPossible
from receivables.domain.effects import PlaceMoney
from receivables.domain.events import Decided, MoneyArrived, MoneyPlaced
from receivables.domain.kinds import (
    Actor,
    Area,
    CaseKind,
    CaseState,
    Choice,
    Outcome,
    Purpose,
    QuestionKind,
)
from receivables.domain.matching import Match, WaitsFor, find_home
from receivables.domain.money import format_money
from receivables.domain.state import Block, Case, Invoice, PaymentData, Transfer
from receivables.domain.workflows import handover, mail
from receivables.domain.workflows.answer import say


def arrived(desk: Desk, what: MoneyArrived) -> None:
    if any(known.external_id == what.external_id for known in desk.customer.transfers):
        return
    transfer = Transfer(
        what.transfer_id, what.external_id, what.cents, what.currency, what.reference, desk.today
    )
    desk.put(transfer)
    mail.cancel_chasing(desk, "Money has arrived")
    reference = f"The reference says “{what.reference}”." if what.reference else "No reference."
    amount = format_money(what.cents, what.currency)
    desk.note(f"{desk.customer.name} sent {amount} by bank", reference, actor=Actor.STRIPE)


def look(desk: Desk) -> None:
    """Try again whenever something has changed: an answer or a credit can settle it.

    Placing one payment can leave only one possible home for another, so this repeats.
    """
    while any(_found_home(desk, transfer) for transfer in desk.customer.transfers):
        pass


def _found_home(desk: Desk, transfer: Transfer) -> bool:
    case = desk.case_on(CaseKind.PAYMENT, transfer.id)
    if not transfer.is_free or (case and case.state is CaseState.OWNER):
        return False
    match find_home(desk.customer, transfer):
        case Match(invoice_ids, why):
            _place(desk, transfer, invoice_ids, why)
            return True
        case WaitsFor(dispute_id):
            _wait(desk, transfer, dispute_id)
        case None if case is None or _data(case).waits_for:
            _ask(desk, transfer)
        case None:
            pass  # they've been asked already
    return False


def _is_taken(desk: Desk, invoices: Sequence[Invoice]) -> bool:
    """Another payment or a change in Stripe is already under way for one of them."""
    chosen = {i for other in desk.customer.transfers if not other.placed for i in other.chosen}
    return any(invoice.replacing or invoice.id in chosen for invoice in invoices)


def _place(desk: Desk, transfer: Transfer, ids: Sequence[UUID], why: str) -> None:
    desk.put(replace(transfer, chosen=tuple(ids)))
    desk.do(PlaceMoney(transfer.id, tuple(ids)))
    case = desk.case_on(CaseKind.PAYMENT, transfer.id)
    if case:
        case = desk.change_case(case, state=CaseState.AGENT)
    invoices = desk.invoices(ids)
    amount = format_money(transfer.cents, transfer.currency)
    desk.note(f"Matched {amount} to {_names(invoices)}", why, case=case, invoices=invoices)


def _wait(desk: Desk, transfer: Transfer, dispute_id: UUID) -> None:
    case = desk.case_on(CaseKind.PAYMENT, transfer.id)
    data = PaymentData(transfer.id, waits_for=dispute_id)
    if case and _data(case) == data:
        return
    case = _case(desk, transfer, CaseState.AGENT, data)
    desk.look_again(case, desk.morning(add_working_days(desk.today, PATIENCE)))
    desk.note(
        "This payment fits a disputed invoice, minus the credit",
        "It waits until you’ve decided about the credit.",
        case=case,
    )


def _ask(desk: Desk, transfer: Transfer) -> None:
    invoices = [i for i in desk.customer.open_invoices if i.currency == transfer.currency]
    case = _case(desk, transfer, CaseState.CUSTOMER, PaymentData(transfer.id))
    if not invoices:
        desk.ask_owner(case, QuestionKind.PLACE_MONEY, "They have no open invoice it could be for.")
        return
    mail.write(
        desk,
        Purpose.WHICH_INVOICE,
        Area.ANSWERS,
        [Block(wording.which_invoice(transfer, invoices))],
        invoices=invoices,
        why="A payment arrived, and it could be for more than one thing.",
        cases=(case.id,),
    )


def _case(desk: Desk, transfer: Transfer, state: CaseState, data: PaymentData) -> Case:
    case = desk.case_on(CaseKind.PAYMENT, transfer.id)
    if case:
        return desk.change_case(case, state=state, data=data)
    return desk.open_case(CaseKind.PAYMENT, transfer.id, state, data)


def explained(desk: Desk, invoices: tuple[Invoice, ...], quote: str, message_id: UUID) -> None:
    """The customer says what their payment was for."""
    owed = sum(invoice.owed for invoice in invoices)
    waiting = [t for t in desk.customer.transfers if t.is_free]
    transfer = next((t for t in waiting if t.cents == owed), waiting[0] if waiting else None)
    if transfer is None:
        for invoice in invoices:
            handover.check_bank(desk, invoice, quote, message_id)
        say(desk, wording.checking_bank(invoices), invoices)
        return
    amount = format_money(transfer.cents, transfer.currency)
    if transfer.cents == owed and not _is_taken(desk, invoices):
        _place(desk, transfer, [invoice.id for invoice in invoices], f"They wrote: “{quote}”")
        say(desk, wording.payment_used(amount, invoices), invoices)
        return
    case = _case(desk, transfer, CaseState.OWNER, PaymentData(transfer.id))
    why = (
        f"They say it’s for {_names(invoices)}, which comes to {format_money(owed)}, "
        f"but {amount} arrived."
    )
    desk.ask_owner(case, QuestionKind.PLACE_MONEY, why)
    desk.drop_reply()


def placed(desk: Desk, what: MoneyPlaced) -> None:
    transfer = _transfer(desk, what.transfer_id)
    desk.put(replace(transfer, placed=True))
    if case := desk.case_on(CaseKind.PAYMENT, transfer.id):
        desk.close_case(case, Outcome.AGREED)


def not_placed(desk: Desk, work: PlaceMoney, why: str) -> None:
    transfer = _transfer(desk, work.transfer_id)
    desk.put(replace(transfer, chosen=()))
    case = _case(desk, transfer, CaseState.OWNER, PaymentData(transfer.id))
    desk.ask_owner(case, QuestionKind.PLACE_MONEY, f"Stripe didn’t accept my match. {why}")


def quiet(desk: Desk, case: Case) -> None:
    """Five working days without an answer, or without a decision on the credit."""
    if _transfer(desk, _data(case).transfer_id).is_free:
        waits = _data(case).waits_for
        why = "It fits a disputed invoice, minus the credit you haven’t decided about."
        desk.ask_owner(
            case,
            QuestionKind.PLACE_MONEY,
            why if waits else "They haven’t told us what it’s for.",
            data=PaymentData(_data(case).transfer_id),
        )
    else:
        desk.look_again(case)


def decided(desk: Desk, case: Case, data: PaymentData, what: Decided) -> None:
    transfer = _transfer(desk, data.transfer_id)
    if what.choice is Choice.PLACE:
        invoices = desk.invoices(what.invoice_ids)
        if not invoices or len(invoices) != len(set(what.invoice_ids)):
            raise NotPossible("Choose at least one open invoice.")
        if _is_taken(desk, invoices):
            raise NotPossible("One of these is being paid or changed right now.")
        owed = sum(invoice.owed for invoice in invoices)
        if owed > transfer.cents:
            amount = format_money(transfer.cents, transfer.currency)
            raise NotPossible(
                f"These come to {format_money(owed)}, but only {amount} arrived. "
                "Stripe can’t use a transfer for part of an invoice."
            )
        _place(desk, transfer, [invoice.id for invoice in invoices], "You chose this yourself.")
        return
    if what.choice is Choice.DONE:
        desk.put(replace(transfer, placed=True))
    handover.common(desk, case, what, message_id=None)


def _transfer(desk: Desk, transfer_id: UUID) -> Transfer:
    return next(t for t in desk.customer.transfers if t.id == transfer_id)


def _names(invoices: Sequence[Invoice]) -> str:
    return " and ".join(invoice.number for invoice in invoices)


def _data(case: Case) -> PaymentData:
    assert isinstance(case.data, PaymentData)  # noqa: S101 - a payment case always carries this
    return case.data
