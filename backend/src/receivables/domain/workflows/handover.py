"""What only the owner can deal with. The agent passes it on with the facts, and waits."""

from collections.abc import Iterable
from dataclasses import replace
from datetime import date
from uuid import UUID

from receivables.domain import wording
from receivables.domain.calendar import format_day
from receivables.domain.desk import Desk, NotPossible
from receivables.domain.effects import ConfirmPaid
from receivables.domain.events import Decided
from receivables.domain.kinds import (
    Area,
    CaseKind,
    CaseState,
    Choice,
    Outcome,
    PromiseStatus,
    Purpose,
    QuestionKind,
)
from receivables.domain.money import format_money
from receivables.domain.state import (
    Block,
    Case,
    DisputeData,
    HandoverData,
    Invoice,
    PlanData,
    Question,
)
from receivables.domain.workflows import mail, reminders
from receivables.domain.workflows.answer import say

MOST_DELAYS = 2  # one more "we need more time" after that would only annoy them


def pass_on(
    desk: Desk,
    why: str,
    *,
    said: str = "",
    message_id: UUID | None = None,
    quietly: bool = False,
) -> None:
    """The owner answers this. The customer hears by when, but only once until it's answered."""
    waiting = desk.case_on(CaseKind.HANDOVER, desk.customer.id)
    day = waiting.question.answer_by if waiting and waiting.question else None
    if not quietly and desk.rules.why_ask(Area.ANSWERS, 0):
        desk.drop_reply()  # the owner has to approve every answer, so they may as well write it
    tell_them = desk.customer.reply is not None and not quietly and day is None
    if tell_them:
        day = desk.answer_day()
    data = HandoverData(said, message_id)
    case = desk.hand_over(QuestionKind.ANSWER, why, data, answer_by=day)
    if tell_them and day:
        say(desk, wording.with_a_person(day), case=case)


def promise_a_day(desk: Desk, case: Case, about: Iterable[Invoice]) -> None:
    """The owner has it already. Whoever writes again and isn't waiting for a day hears one."""
    if case.question is None or case.question.answer_by or desk.customer.reply is None:
        return
    case, day = _answer_later(desk, case, case.question, put_off=0)
    say(desk, wording.with_a_person(day), about, case=case)


def check_bank(desk: Desk, invoice: Invoice, quote: str, message_id: UUID) -> None:
    amount = format_money(invoice.owed, invoice.currency)
    why = (
        f"They say {invoice.number} is already paid: “{quote}” Stripe hasn’t seen the money, "
        f"so please look for {amount} at your bank."
    )
    desk.hand_over(QuestionKind.PAID_ELSEWHERE, why, HandoverData(quote, message_id), invoice)


def next_step(desk: Desk, invoices: tuple[Invoice, ...], why: str) -> None:
    """The agent has done what it can."""
    case = desk.hand_over(QuestionKind.NEXT_STEP, why, HandoverData(), invoices[0])
    ids = tuple(invoice.id for invoice in invoices)
    if case.invoice_ids != ids:
        desk.put(replace(case, invoice_ids=ids))


def take_over(desk: Desk, case: Case, why: str, *, answer_by: date | None = None) -> None:
    """The owner deals with it from here. The case stays open until they say it's settled."""
    note = "This one is yours now"
    desk.ask_owner(case, QuestionKind.SETTLE, why, answer_by=answer_by, note=note)


def own_reply(desk: Desk, case: Case, text: str, message_id: UUID | None) -> None:
    if not text.strip():
        raise NotPossible("Write a reply first.")
    invoices = desk.invoices(case.invoice_ids) or desk.customer.open_invoices
    mail.write(
        desk,
        Purpose.OWNER_REPLY,
        Area.ANSWERS,
        [Block("", tuple(invoice.id for invoice in invoices))],
        invoices=invoices,
        why="You wrote this yourself.",
        answers=message_id,
        cases=(case.id,),
        approved=True,
        text=text.strip(),
    )
    if case.question and case.question.kind is QuestionKind.SETTLE:
        # It stays with the owner, but the customer has had the answer they were promised.
        desk.change_case(case, question=replace(case.question, answer_by=None))


# Nobody answers


def no_answer(desk: Desk, case: Case) -> None:
    """The customer was asked something and stayed silent."""
    invoices = desk.invoices(case.invoice_ids) or desk.customer.open_invoices
    if not invoices:
        desk.close_case(case, Outcome.DROPPED)
        return
    why = f"They haven’t answered our question about {_names(invoices)}."
    if case.kind is CaseKind.UNANSWERED:
        desk.close_case(case, Outcome.DROPPED)
        next_step(desk, invoices, why)
    else:
        desk.ask_owner(case, QuestionKind.NEXT_STEP, why)


def broke_promise_again(desk: Desk, invoices: tuple[Invoice, ...]) -> None:
    number = invoices[0].number
    days = " and ".join(
        format_day(promise.day)
        for promise in desk.customer.promises
        if promise.status is PromiseStatus.MISSED and promise.invoice_id == invoices[0].id
    )
    next_step(desk, invoices, f"They promised to pay {number} on {days}, and the money never came.")


def _answer_later(desk: Desk, case: Case, question: Question, *, put_off: int) -> tuple[Case, date]:
    day = desk.answer_day()
    data = case.data
    if isinstance(data, DisputeData):
        data = replace(data, answer_by=day)
    question = replace(question, answer_by=day, put_off=put_off)
    wake_at = desk.before_closing(day)
    return desk.change_case(case, data=data, question=question, wake_at=wake_at), day


def ask_for_time(desk: Desk, case: Case) -> None:
    """The owner hasn't decided by the day the customer was promised. Never decide for them."""
    question = case.question
    if question is None:
        return
    if question.put_off >= MOST_DELAYS:
        desk.change_case(case, question=replace(question, answer_by=None))
        why = "I’ve asked them for more time twice, so I won’t write again until you decide."
        desk.note("They’re still waiting for your answer", why, case=case)
        return
    case, later = _answer_later(desk, case, question, put_off=question.put_off + 1)
    data = case.data
    invoices = desk.invoices(case.invoice_ids)
    blocks = [Block(wording.more_time(later, invoice), (invoice.id,)) for invoice in invoices]
    letter = data.message_id if isinstance(data, DisputeData | PlanData | HandoverData) else None
    desk.note("You haven’t decided yet, so I’m asking them for more time", case=case)
    mail.write(
        desk,
        Purpose.MORE_TIME,
        Area.ANSWERS,
        blocks or [Block(wording.more_time(later))],
        invoices=invoices,
        why="They were promised an answer by today.",
        answers=letter,
        cases=(case.id,),
    )


# What the owner decides


def decided(desk: Desk, case: Case, data: HandoverData, what: Decided) -> None:
    kind = case.question.kind if case.question else QuestionKind.SETTLE
    match kind, what.choice:
        case QuestionKind.PAID_ELSEWHERE, Choice.APPROVE:
            case = desk.change_case(case, state=CaseState.AGENT)
            for invoice in desk.invoices(case.invoice_ids):
                desk.do(ConfirmPaid(case.id, invoice.id))
        case QuestionKind.PAID_ELSEWHERE, Choice.REFUSE:
            _ask_for_proof(desk, case, data)
        case QuestionKind.UNREACHABLE, Choice.CHANGE:
            _use_address(desk, case, what.text)
        case _:
            common(desk, case, what, data.message_id)


def common(desk: Desk, case: Case, what: Decided, message_id: UUID | None) -> None:
    """The answers that mean the same for every kind of case."""
    kind = case.question.kind if case.question else QuestionKind.SETTLE
    match kind, what.choice:
        case _, Choice.TAKE_OVER:
            take_over(desk, case, "You’re dealing with this yourself.")
        case QuestionKind.SETTLE, Choice.REPLY:
            own_reply(desk, case, what.text, message_id)
        case _, Choice.REPLY:
            own_reply(desk, case, what.text, message_id)
            desk.close_case(case, Outcome.BY_OWNER)
        case QuestionKind.NEXT_STEP, Choice.APPROVE:
            desk.close_case(case, Outcome.BY_OWNER)
            reminders.remind(desk, approved=True)
        case _:
            desk.close_case(case, Outcome.BY_OWNER)


def _ask_for_proof(desk: Desk, case: Case, data: HandoverData) -> None:
    invoices = desk.invoices(case.invoice_ids)
    desk.change_case(case, state=CaseState.CUSTOMER)
    mail.write(
        desk,
        Purpose.REPLY,
        Area.ANSWERS,
        [Block(wording.not_in_bank(invoices), tuple(invoice.id for invoice in invoices))],
        invoices=invoices,
        why="You didn’t find the payment at your bank.",
        answers=data.message_id,
        cases=(case.id,),
        approved=True,
    )


def _use_address(desk: Desk, case: Case, address: str) -> None:
    address = address.strip().lower()
    if "@" not in address or " " in address:
        raise NotPossible("That doesn’t look like an email address.")
    desk.change_address(address)
    desk.close_case(case, Outcome.BY_OWNER)
    reminders.remind(desk, approved=True)


def not_confirmed(desk: Desk, work: ConfirmPaid, why: str) -> None:
    case = desk.case(work.case_id)
    if case and case.state is CaseState.AGENT:
        number = desk.invoice(work.invoice_id).number
        take_over(desk, case, f"Please mark {number} as paid in Stripe. I couldn’t do it: {why}")


def _names(invoices: tuple[Invoice, ...]) -> str:
    return " and ".join(invoice.number for invoice in invoices)
