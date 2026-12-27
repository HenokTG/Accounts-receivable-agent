"""Paying in parts. Code works out every offer, so nobody can haggle the agent past a limit."""

from dataclasses import replace
from datetime import date, datetime
from uuid import UUID

from receivables.domain import wording
from receivables.domain.bill import Line, NewBill
from receivables.domain.calendar import (
    add_working_days,
    format_day,
    is_working_day,
    next_working_day,
    working_days_between,
)
from receivables.domain.desk import Desk, NotPossible
from receivables.domain.effects import ReplaceInvoice
from receivables.domain.events import Decided, OfferAccepted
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
from receivables.domain.money import format_money
from receivables.domain.offers import Offer, allowed_offers, suggested_offer
from receivables.domain.state import (
    Block,
    Case,
    Invoice,
    PlanData,
    StuckData,
    UnansweredData,
)
from receivables.domain.workflows import handover, mail, promises, reminders
from receivables.domain.workflows.answer import say

COUNTER_ROUNDS = 2
FIRST_PAYMENT_WITHIN = 3  # working days
NOTE_AFTER = 3  # working days late: a friendly note
OWNER_AFTER = 10  # working days late: the owner decides


# Agreeing on a plan


def asked(desk: Desk, invoice: Invoice, quote: str, message_id: UUID) -> None:
    case = desk.case_about(CaseKind.PLAN, invoice.id)
    if case is None:
        offer_first(desk, invoice, quote, message_id)
        return
    data = replace(_data(case), said=quote, message_id=message_id)
    if data.accepted_on:
        why = f"They want to change the plan they agreed to. They wrote: “{quote}”"
        _ask(desk, case, data, QuestionKind.BROKEN_PLAN, why)
    elif case.state is CaseState.CUSTOMER:
        _counter(desk, case, data, invoice)
    else:  # the owner is looking at it already
        case = desk.change_case(case, data=data, question=case.question, wake_at=case.wake_at)
        handover.promise_a_day(desk, case, (invoice,))


def offer_first(desk: Desk, invoice: Invoice, quote: str, message_id: UUID) -> None:
    promises.replaced(desk, invoice)
    for other in desk.customer.open_cases:
        waits = isinstance(other.data, StuckData | UnansweredData)
        if waits and other.state is CaseState.CUSTOMER and invoice.id in other.invoice_ids:
            desk.close_case(other, Outcome.DROPPED)
    data = PlanData(message_id, quote)
    case = desk.open_case(
        CaseKind.PLAN, invoice.id, CaseState.AGENT, data, invoice_ids=(invoice.id,)
    )
    options = _options(desk, invoice)
    amount = format_money(invoice.owed, invoice.currency)
    if options and not invoice.paid_cents:
        _make(desk, case, replace(data, offers=options[:1]), invoice)
        return
    suggestion = suggested_offer(invoice.owed, desk.rules.plans, _first_day(desk))
    if invoice.paid_cents or suggestion is None:
        why = f"They’d like to pay {invoice.number} in parts, but Stripe can’t split this one."
        _ask(desk, case, data, QuestionKind.HAGGLING, why)
        return
    limit = format_money(desk.rules.plans.largest_invoice_cents)
    why = (
        f"They’d like to pay {invoice.number} in parts. At {amount} it’s above your {limit} limit "
        "for plans, so the offer is only a suggestion."
    )
    _ask(desk, case, replace(data, offers=(suggestion,)), QuestionKind.BIG_PLAN, why)


def _counter(desk: Desk, case: Case, data: PlanData, invoice: Invoice) -> None:
    """The next offer inside the limits, twice at most. After that it's the owner's call."""
    earlier = data.offers
    if data.offer and is_expired(data.offer, desk.today):
        earlier = earlier[:-1]  # the same plan again, with new dates
    options = _options(desk, invoice)
    if len(earlier) <= COUNTER_ROUNDS and len(earlier) < len(options):
        _make(desk, case, replace(data, offers=(*earlier, options[len(earlier)])), invoice)
        return
    why = f"They want more than your limits allow. They wrote: “{data.said}”"
    _ask(desk, case, data, QuestionKind.HAGGLING, why)


def _make(
    desk: Desk, case: Case, data: PlanData, invoice: Invoice, *, approved: bool = False
) -> None:
    offer = data.offer
    if offer is None:
        raise NotPossible("There is no plan to offer for this invoice.")
    case = desk.change_case(case, state=CaseState.CUSTOMER, data=data)
    desk.note(f"Offered {len(offer.payments)} payments for {invoice.number}", case=case)
    text = wording.offer(invoice, offer, case.id)
    if desk.customer.reply and not approved:
        say(desk, text, (invoice,), area=Area.INSTALMENTS, case=case)
        return
    mail.write(
        desk,
        Purpose.PLAN,
        Area.INSTALMENTS,
        [Block(text, (invoice.id,))],
        invoices=(invoice,),
        why=f"They asked to pay in parts: “{data.said}”",
        answers=data.message_id,
        cases=(case.id,),
        approved=approved,
    )


def _ask(desk: Desk, case: Case, data: PlanData, kind: QuestionKind, why: str) -> None:
    """The owner decides, and the customer hears when to expect an answer."""
    invoices = desk.invoices(case.invoice_ids)
    told = desk.customer.reply is not None
    day = desk.answer_day() if told else None
    case = desk.ask_owner(case, kind, why, data=data, answer_by=day)
    if day:
        say(desk, wording.with_a_person(day), invoices, case=case)


def is_expired(offer: Offer, today: date) -> bool:
    return offer.payments[0].due_on < today


def accepted(desk: Desk, what: OfferAccepted) -> None:
    """Only the button on the plan's own page gets here. No model decides that they agreed."""
    case = desk.case(what.case_id)
    if case is None or not isinstance(case.data, PlanData):
        raise NotPossible("This plan is closed. Please reply to our email.")
    data, invoice = case.data, desk.invoice(case.subject_id)
    if data.accepted_on:
        return  # pressed twice
    offer = data.offer
    current = case.state is CaseState.CUSTOMER and what.offer_number == len(data.offers)
    if offer is None or not current or offer.total_cents != invoice.owed:
        raise NotPossible("This offer has changed. Please use the link in our latest email.")
    if is_expired(offer, desk.today):
        raise NotPossible(
            "The first date in this plan has passed. Reply to our email for new dates."
        )
    count = len(offer.payments)
    bills = tuple(
        NewBill(
            invoice.description,
            (Line(f"P{n}", f"Payment {n} of {count} for {invoice.number}", payment.cents),),
            payment.due_on,
            late_since=payment.due_on,
        )
        for n, payment in enumerate(offer.payments, start=1)
    )
    case = desk.change_case(case, state=CaseState.AGENT, data=replace(data, accepted_on=desk.today))
    desk.replace_invoice(case, invoice, bills)
    desk.note(
        f"{desk.customer.name} agreed to pay {invoice.number} in {count} payments",
        "They confirmed it on the plan’s own page.",
        actor=Actor.CUSTOMER,
        case=case,
    )


# While it runs


def replaced(
    desk: Desk, case: Case, data: PlanData, old: Invoice, new: tuple[Invoice, ...]
) -> None:
    if old.id not in data.changing:
        parts = tuple(part.id for part in new)
        case = _run(desk, case, data, parts)
        _write(desk, case, data, wording.plan_agreed(old.number, len(new)), new)
        return
    ids = tuple(new[0].id if i == old.id else i for i in case.invoice_ids)
    left = tuple(i for i in data.changing if i != old.id)
    _one_changed(desk, case, replace(data, changing=left), ids)


def _one_changed(desk: Desk, case: Case, data: PlanData, ids: tuple[UUID, ...]) -> None:
    if data.changing:
        desk.change_case(case, state=CaseState.AGENT, data=data, invoice_ids=ids)
        return
    parts = desk.invoices(ids)
    if data.ending:
        case = desk.change_case(case, state=CaseState.AGENT, data=data, invoice_ids=ids)
        _write(desk, case, data, wording.plan_over(), parts)
        desk.close_case(case, Outcome.BY_OWNER)
    else:
        case = _run(desk, case, data, ids)
        _write(desk, case, data, wording.plan_moved(), parts)


def _run(desk: Desk, case: Case, data: PlanData, ids: tuple[UUID, ...]) -> Case:
    return desk.change_case(
        case,
        state=CaseState.RUNNING,
        data=data,
        invoice_ids=ids,
        wake_at=_next_check(desk, data, desk.invoices(ids)),
    )


def _write(desk: Desk, case: Case, data: PlanData, first: str, parts: tuple[Invoice, ...]) -> None:
    mail.write(
        desk,
        Purpose.PLAN,
        Area.INSTALMENTS,
        [Block(first), *(Block(wording.details(part), (part.id,)) for part in parts)],
        invoices=parts,
        why="The plan is agreed, so this only confirms it.",
        answers=data.message_id,
        cases=(case.id,),
        approved=True,
    )


def check(desk: Desk, case: Case, data: PlanData) -> None:
    """A friendly note after three working days, and the owner's decision after ten."""
    parts = desk.invoices(case.invoice_ids)
    if not parts:
        desk.close_case(case, Outcome.PAID)
        return
    late = [p for p in parts if p.due_on < desk.today and not desk.promise_for(p.id)]
    very_late = [p for p in late if _working_days_late(desk, p) >= OWNER_AFTER]
    if very_late:
        part = very_late[0]
        why = (
            f"{format_money(part.owed, part.currency)} was due on {format_day(part.due_on)} and "
            "hasn’t arrived. The plan says the rest falls due if a payment is missed."
        )
        desk.ask_owner(case, QuestionKind.BROKEN_PLAN, why)
        return
    note = [p for p in late if p.id not in data.noted and _working_days_late(desk, p) >= NOTE_AFTER]
    if note and reminders.may_write(desk):
        data = replace(data, noted=(*data.noted, *(part.id for part in note)))
        mail.write(
            desk,
            Purpose.MISSED_PAYMENT,
            Area.REMINDERS,
            [Block(wording.details(part), (part.id,)) for part in note],
            invoices=note,
            why="A payment of their plan is three working days late.",
            cases=(case.id,),
        )
    desk.put(replace(case, data=data, wake_at=_next_check(desk, data, parts)))


def _next_check(desk: Desk, data: PlanData, parts: tuple[Invoice, ...]) -> datetime:
    days = [
        add_working_days(part.due_on, OWNER_AFTER if part.id in data.noted else NOTE_AFTER)
        for part in parts
    ]
    coming = [day for day in days if day > desk.today]
    return desk.morning(min(coming, default=next_working_day(desk.today)))


def _working_days_late(desk: Desk, part: Invoice) -> int:
    return working_days_between(part.due_on, desk.today)


def paid(desk: Desk, case: Case, data: PlanData, invoice: Invoice) -> None:
    if desk.invoices(case.invoice_ids):
        changing = tuple(i for i in data.changing if i != invoice.id)
        if changing != data.changing:
            _one_changed(desk, case, replace(data, changing=changing), case.invoice_ids)
        elif case.state is CaseState.OWNER:  # the payment the owner was asked about is here
            _run(desk, case, data, case.invoice_ids)
        return
    if data.accepted_on:
        desk.note("The plan is complete", "Every payment has arrived.", case=case)
    desk.close_case(case, Outcome.PAID)


def quiet(desk: Desk, case: Case) -> None:
    """They asked for a plan, got an offer and never agreed to it."""
    invoice = desk.invoice(case.subject_id)
    desk.close_case(case, Outcome.DROPPED)
    handover.next_step(
        desk,
        (invoice,),
        f"They asked to pay {invoice.number} in parts, but haven’t agreed to our offer.",
    )


# What the owner decides


def decided(desk: Desk, case: Case, data: PlanData, what: Decided) -> None:
    kind = case.question.kind if case.question else QuestionKind.SETTLE
    match kind, what.choice:
        case QuestionKind.BIG_PLAN, Choice.APPROVE:
            _approved(desk, case, data)
        case QuestionKind.BIG_PLAN | QuestionKind.HAGGLING, Choice.REFUSE:
            _no_plan(desk, case, data)
        case QuestionKind.BROKEN_PLAN, Choice.NEW_DATES:
            _new_dates(desk, case, data, what.day)
        case QuestionKind.BROKEN_PLAN, Choice.END_PLAN:
            _end(desk, case, data)
        case QuestionKind.HAGGLING, Choice.REPLY:
            handover.own_reply(desk, case, what.text, data.message_id)
            desk.change_case(case, state=CaseState.CUSTOMER)
        case _:
            handover.common(desk, case, what, data.message_id)


def _approved(desk: Desk, case: Case, data: PlanData) -> None:
    invoice = desk.invoice(case.subject_id)
    if data.offer and data.offer.payments[0].due_on <= desk.today:
        later = suggested_offer(invoice.owed, desk.rules.plans, _first_day(desk))
        data = replace(data, offers=(later,) if later else ())
    _make(desk, case, data, invoice, approved=True)


def _no_plan(desk: Desk, case: Case, data: PlanData) -> None:
    invoice = desk.invoice(case.subject_id)
    desk.close_case(case, Outcome.BY_OWNER)
    mail.write(
        desk,
        Purpose.REPLY,
        Area.ANSWERS,
        [Block(wording.no_plan(invoice), (invoice.id,))],
        invoices=(invoice,),
        why="You decided against a payment plan.",
        answers=data.message_id,
        approved=True,
    )
    mail.wait_for_answer(desk, (invoice,), "which_day")


def _new_dates(desk: Desk, case: Case, data: PlanData, day: date | None) -> None:
    """The next payment moves to the owner's day, and the ones after it move along."""
    if day is None or day <= desk.today:
        raise NotPossible("Choose a day after today for the next payment.")
    parts = sorted(desk.invoices(case.invoice_ids), key=lambda part: part.due_on)
    moved = day - parts[0].due_on
    days = {part.id: _working_day(part.due_on + moved) for part in parts}
    _change_parts(desk, case, replace(data, ending=False), parts, days)


def _end(desk: Desk, case: Case, data: PlanData) -> None:
    """Everything that isn't due yet falls due now, as every offer says."""
    parts = desk.invoices(case.invoice_ids)
    soon = add_working_days(desk.today, 1)  # Stripe refuses a due date in the past
    coming = [part for part in parts if part.due_on > soon]
    data = replace(data, ending=True)
    if not coming:
        _one_changed(desk, case, data, case.invoice_ids)
        return
    _change_parts(desk, case, data, coming, {part.id: soon for part in coming})


def _change_parts(
    desk: Desk, case: Case, data: PlanData, parts: list[Invoice], days: dict[UUID, date]
) -> None:
    data = replace(data, changing=tuple(part.id for part in parts), noted=())
    case = desk.change_case(case, state=CaseState.AGENT, data=data)
    for part in parts:
        bill = NewBill(part.description, part.lines, days[part.id], late_since=days[part.id])
        desk.replace_invoice(case, part, (bill,))


def not_replaced(desk: Desk, case: Case, data: PlanData, work: ReplaceInvoice, why: str) -> None:
    invoice = desk.invoice(work.invoice_id)
    if work.invoice_id in data.changing:
        left = tuple(i for i in data.changing if i != work.invoice_id)
        problem = f"Stripe couldn’t change the date of {invoice.number}. {why}"
        desk.ask_owner(case, QuestionKind.BROKEN_PLAN, problem, data=replace(data, changing=left))
    else:
        problem = f"They agreed to the plan, but Stripe couldn’t split {invoice.number}. {why}"
        desk.ask_owner(case, QuestionKind.HAGGLING, problem, data=replace(data, accepted_on=None))


def _options(desk: Desk, invoice: Invoice) -> tuple[Offer, ...]:
    return allowed_offers(invoice.owed, desk.rules.plans, _first_day(desk))


def _first_day(desk: Desk) -> date:
    return add_working_days(desk.today, FIRST_PAYMENT_WITHIN)


def _working_day(day: date) -> date:
    return day if is_working_day(day) else next_working_day(day)


def _data(case: Case) -> PlanData:
    assert isinstance(case.data, PlanData)  # noqa: S101 - a plan always carries this
    return case.data
