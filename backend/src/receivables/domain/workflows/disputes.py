"""Disputes over hours, rates or scope: look at the records, then explain or correct the bill."""

from dataclasses import replace
from datetime import date
from uuid import UUID

from receivables.domain import wording
from receivables.domain.bill import Line, NewBill
from receivables.domain.calendar import add_working_days
from receivables.domain.desk import ANSWERS, Desk, NotPossible
from receivables.domain.effects import Investigate
from receivables.domain.events import Decided, Investigated
from receivables.domain.evidence import CheckedInvestigation, reason_for_owner
from receivables.domain.kinds import (
    Area,
    CaseKind,
    CaseState,
    Choice,
    Outcome,
    Purpose,
    QuestionKind,
)
from receivables.domain.money import format_money
from receivables.domain.state import (
    Block,
    Case,
    DisputeData,
    Invoice,
    PlanData,
    Question,
    UnansweredData,
)
from receivables.domain.workflows import handover, mail, plans, promises
from receivables.domain.workflows.answer import say, tell, wait_for

ROUNDS = 2  # after this the owner takes over
DAYS_TO_PAY = 2  # working days for a corrected invoice, because Stripe refuses a past due date
# If they write more while one of these waits, the agent looks again before the owner decides.
_SUGGESTIONS = (QuestionKind.CREDIT, QuestionKind.EXPLAIN)


def raised(desk: Desk, invoice: Invoice, quote: str, message_id: UUID) -> None:
    case = desk.case_about(CaseKind.DISPUTE, invoice.id)
    if case is None and _in_running_plan(desk, invoice):
        why = "They question a payment of the plan they agreed to."
        _straight_to_owner(desk, invoice, quote, message_id, why)
        return
    if case is None:
        case = _open(desk, invoice, quote, message_id)
        note = f"Paused reminders for {invoice.number} and started checking it"
        _investigate(desk, case, invoice, note)
        return
    data = _data(case)
    said = (*data.said, quote)
    data = replace(data, said=said, message_id=message_id, answer_by=_promised_day(desk, case))
    if case.state is CaseState.CUSTOMER or _is_suggestion(case.question):
        _look_again(desk, case, data, invoice)
        return
    # The agent isn't done with it yet, or the owner is on it already.
    case = desk.change_case(case, data=data, question=case.question, wake_at=case.wake_at)
    if case.state is CaseState.AGENT:
        wait_for(desk, case)
    else:
        handover.promise_a_day(desk, case, (invoice,))


def _promised_day(desk: Desk, case: Case) -> date:
    """A day we have promised stands, until we've answered and they write again."""
    day = _data(case).answer_by
    return desk.answer_day() if case.state is CaseState.CUSTOMER or day < desk.today else day


def _look_again(desk: Desk, case: Case, data: DisputeData, invoice: Invoice) -> None:
    """They wrote more. It's a new round only if they've had an answer to what came before."""
    on_its_way = any(case.id in email.case_ids for email in desk.customer.unsent)
    if data.answered and not on_its_way:
        if data.round >= ROUNDS:
            case = desk.change_case(case, state=CaseState.AGENT, data=data)
            why = f"They still disagree after {ROUNDS} answers, so this one needs you."
            handover.take_over(desk, case, why, answer_by=data.answer_by)
            say(desk, wording.with_a_person(data.answer_by), (invoice,), case=case)
            return
        data = replace(data, round=data.round + 1)
    case = desk.change_case(case, state=CaseState.AGENT, data=replace(data, answered=False))
    _investigate(desk, case, invoice, f"Started checking {invoice.number} again")


def _is_suggestion(question: Question | None) -> bool:
    return question is not None and question.kind in _SUGGESTIONS


def about_quality(desk: Desk, invoice: Invoice, quote: str, message_id: UUID) -> None:
    """No record can settle whether work is good, so this goes straight to the owner."""
    why = "They’re unhappy with the work itself, and no record can settle that."
    _straight_to_owner(desk, invoice, quote, message_id, why)


def _straight_to_owner(
    desk: Desk, invoice: Invoice, quote: str, message_id: UUID, why: str
) -> None:
    case = desk.case_about(CaseKind.DISPUTE, invoice.id)
    case = case or _open(desk, invoice, quote, message_id)
    question = case.question
    told = question is not None and question.why == why and question.answer_by is not None
    data = _data(case)
    said = data.said if quote in data.said else (*data.said, quote)
    day = _promised_day(desk, case)
    data = replace(data, said=said, message_id=message_id, answer_by=day)
    desk.ask_owner(case, QuestionKind.RECORDS, why, data=data, answer_by=day)
    if not told:
        say(desk, wording.with_a_person(day), (invoice,), case=case)


def _in_running_plan(desk: Desk, invoice: Invoice) -> bool:
    case = desk.case_about(CaseKind.PLAN, invoice.id)
    return case is not None and isinstance(case.data, PlanData) and bool(case.data.accepted_on)


def _open(desk: Desk, invoice: Invoice, quote: str, message_id: UUID) -> Case:
    wants_plan = False
    for other in desk.customer.open_cases:
        if invoice.id not in other.invoice_ids:
            continue
        if isinstance(other.data, PlanData) and other.data.accepted_on is None:
            wants_plan = True
            desk.close_case(other, Outcome.DROPPED)
        elif isinstance(other.data, UnansweredData):
            desk.close_case(other, Outcome.DROPPED)
    promises.replaced(desk, invoice)
    data = DisputeData(message_id, (quote,), desk.answer_day(), wants_plan=wants_plan)
    return desk.open_case(
        CaseKind.DISPUTE, invoice.id, CaseState.AGENT, data, invoice_ids=(invoice.id,)
    )


def _investigate(desk: Desk, case: Case, invoice: Invoice, note: str) -> None:
    desk.do(Investigate(case.id, invoice.id, _data(case).round))
    desk.note(
        note,
        f"They wrote: “{_data(case).said[-1]}”",
        case=case,
        invoices=(invoice,),
    )
    wait_for(desk, case)


def investigated(desk: Desk, what: Investigated) -> None:
    case = desk.case(what.case_id)
    if case is None or case.state is not CaseState.AGENT:
        return
    data = _data(case)
    if data.round != what.round:
        return
    invoice = desk.invoice(case.subject_id)
    checked = CheckedInvestigation(what.findings, what.problem)
    credit = min(checked.credit_cents, invoice.owed)
    data = replace(data, findings=what.findings, credit_cents=credit, covered=len(data.said))
    if checked.problem:
        _ask(
            desk,
            case,
            data,
            QuestionKind.RECORDS,
            f"{checked.problem} So here are the records, without a suggestion.",
        )
    elif credit:
        _ask(desk, case, data, *_suggestion(invoice, credit))
    elif checked.unclear and data.asked:
        _ask(
            desk,
            case,
            data,
            QuestionKind.RECORDS,
            "The records don’t settle it, and I’ve already asked the customer once.",
        )
    elif checked.unclear:
        lines = [finding.line_text for finding in checked.unclear]
        case = desk.change_case(
            case, state=CaseState.CUSTOMER, data=replace(data, asked=True, findings=())
        )
        desk.note("The records don’t settle it, so I’m asking them one question", case=case)
        tell(
            desk,
            case,
            Purpose.REPLY,
            wording.ask_for_detail(invoice, lines),
            (invoice,),
            message_id=data.message_id,
            why="The records don’t settle this on their own.",
        )
    elif checked.rests_on_contract:
        _ask(
            desk,
            case,
            data,
            QuestionKind.EXPLAIN,
            f"The records support {invoice.number}, but the answer rests on what was agreed. "
            "Check it before I explain it to them.",
        )
    else:
        _explain(desk, case, data, invoice)


def _suggestion(invoice: Invoice, credit_cents: int) -> tuple[QuestionKind, str]:
    """A corrected invoice can't take off everything, or replace one that is partly paid."""
    credit = format_money(credit_cents, invoice.currency)
    if invoice.paid_cents:
        return QuestionKind.RECORDS, (
            f"The records suggest {credit} too much, but part of {invoice.number} is already paid, "
            "so I can’t replace it. If you agree, please settle it with them yourself."
        )
    if credit_cents >= invoice.owed:
        return QuestionKind.RECORDS, (
            f"The records don’t support any of the {credit}. If you agree, void {invoice.number} "
            "in Stripe, and I’ll stop asking for it."
        )
    supported = format_money(invoice.owed - credit_cents, invoice.currency)
    billed = format_money(invoice.owed, invoice.currency)
    return QuestionKind.CREDIT, f"The records support {supported} of the {billed}."


def _ask(desk: Desk, case: Case, data: DisputeData, kind: QuestionKind, why: str) -> None:
    looked_again = 0 < _data(case).covered < data.covered
    note = "Checked it again, because they wrote more" if looked_again else ""
    case = desk.ask_owner(case, kind, why, data=data, answer_by=data.answer_by, note=note)
    invoice = desk.invoice(case.subject_id)
    reply = desk.customer.reply
    if reply and case.id in reply.waiting_for:  # they hear when they'll get an answer
        say(desk, wording.checking(invoice, data.answer_by), (invoice,), case=case)
        if _lines_they_accept(data, invoice):
            say(desk, wording.may_split(), (invoice,), case=case)


def _explain(
    desk: Desk, case: Case, data: DisputeData, invoice: Invoice, *, approved: bool = False
) -> None:
    case = desk.change_case(case, state=CaseState.CUSTOMER, data=replace(data, answered=True))
    desk.note(
        f"The records support {invoice.number}, so I’m explaining it",
        " ".join(f"{f.line_text}: {reason_for_owner(f)}" for f in data.findings),
        case=case,
    )
    tell(
        desk,
        case,
        Purpose.EXPLANATION,
        wording.explained(invoice, data.findings),
        (invoice,),
        message_id=data.message_id,
        area=Area.EXPLANATIONS,
        why="The records support this bill.",
        approved=approved,
    )


def decided(desk: Desk, case: Case, data: DisputeData, what: Decided) -> None:
    kind = case.question.kind if case.question else QuestionKind.SETTLE
    invoice = desk.invoice(case.subject_id)
    data = replace(data, covered=len(data.said))  # the card showed all of it
    match kind, what.choice:
        case QuestionKind.CREDIT, Choice.APPROVE:
            _correct(desk, case, data, invoice, data.credit_cents)
        case QuestionKind.EXPLAIN, Choice.APPROVE:
            _explain(desk, case, data, invoice, approved=True)
        case _, Choice.CHANGE:
            _correct(desk, case, data, invoice, what.cents or 0)
        case _, Choice.REPLY:
            handover.own_reply(desk, case, what.text, data.message_id)
            if kind is not QuestionKind.SETTLE:
                desk.change_case(case, state=CaseState.CUSTOMER, data=replace(data, answered=True))
        case QuestionKind.CREDIT, Choice.REFUSE:
            handover.take_over(
                desk, case, "You kept the invoice as it is, so the answer should come from you."
            )
        case _, Choice.TAKE_OVER:
            handover.take_over(desk, case, "You’re settling this with them yourself.")
        case QuestionKind.NEXT_STEP, _:
            handover.common(desk, case, what, data.message_id)
        case _:
            settle(desk, case, Outcome.BY_OWNER)


def _correct(
    desk: Desk, case: Case, data: DisputeData, invoice: Invoice, credit_cents: int
) -> None:
    """Only an owner's decision gets here. The credit is a line of its own on the new invoice."""
    if not 0 < credit_cents < invoice.owed:
        most = format_money(invoice.owed - 1, invoice.currency)
        raise NotPossible(f"The credit has to be between $0.01 and {most}.")
    bill = NewBill(
        description=invoice.description,
        lines=(*invoice.lines, *_credit_lines(data, invoice, credit_cents)),
        due_on=max(invoice.due_on, add_working_days(desk.today, DAYS_TO_PAY)),
        late_since=invoice.late_since,
    )
    data = replace(data, credit_cents=credit_cents)
    case = desk.change_case(case, state=CaseState.AGENT, data=data)
    desk.replace_invoice(case, invoice, (bill,), credit_cents)


def _credit_lines(data: DisputeData, invoice: Invoice, credit_cents: int) -> tuple[Line, ...]:
    """One line for each finding if the owner kept the amount, otherwise one for all of it."""
    found = [finding for finding in data.findings if finding.credit_cents]
    tasks = {line.id: line.task or line.text for line in invoice.lines}
    if sum(finding.credit_cents for finding in found) == credit_cents:
        return tuple(
            Line(
                f"C{n}",
                f"Credit: {finding.line_text}",
                -finding.credit_cents,
                task=tasks.get(finding.line_id, finding.line_text),
            )
            for n, finding in enumerate(found, start=1)
        )
    if len(found) == 1:
        task = tasks.get(found[0].line_id, "")
        return (Line("C1", f"Credit: {found[0].line_text}", -credit_cents, task=task),)
    return (Line("C1", "Credit after checking our records", -credit_cents),)


def corrected(desk: Desk, case: Case, data: DisputeData, old: Invoice, new: Invoice) -> None:
    case = desk.change_case(
        case,
        state=CaseState.CUSTOMER,
        data=replace(data, answered=True),
        subject_id=new.id,
        invoice_ids=(new.id,),
    )
    credit = format_money(data.credit_cents, new.currency)
    desk.note(f"Replaced {old.number} with {new.number}, {credit} less", case=case)
    mail.write(
        desk,
        Purpose.CORRECTION,
        Area.EXPLANATIONS,
        [
            Block(wording.corrected(new, old.number, data.findings, data.credit_cents), (new.id,)),
            Block(wording.details(new), (new.id,)),
        ],
        invoices=(new,),
        why="You approved the credit.",
        answers=data.message_id,
        cases=(case.id,),
        approved=True,
    )
    if data.has_more:  # they wrote again while Stripe was at work
        _look_again(desk, case, _data(case), new)


# Paying the accepted part now


def split(desk: Desk, invoice: Invoice, quote: str, message_id: UUID) -> None:
    case = desk.case_about(CaseKind.DISPUTE, invoice.id)
    accepted = _lines_they_accept(_data(case), invoice) if case else ()
    if case is None or not accepted or invoice.paid_cents:
        handover.pass_on(
            desk,
            "They want to pay the part they agree with, but I can’t tell which lines that is.",
            said=quote,
            message_id=message_id,
        )
        return
    data = _data(case)
    apart = {line.id for line in accepted}
    questioned = tuple(line for line in invoice.lines if line.id not in apart)
    soon = max(invoice.due_on, add_working_days(desk.today, DAYS_TO_PAY))
    bills = tuple(
        NewBill(invoice.description, lines, soon, invoice.late_since)
        for lines in (accepted, questioned)
    )
    case = desk.change_case(
        case,
        state=CaseState.AGENT,
        data=replace(data, before_split=case.question, message_id=message_id),
    )
    desk.replace_invoice(case, invoice, bills)
    wait_for(desk, case)


def was_split(
    desk: Desk, case: Case, data: DisputeData, old: Invoice, new: tuple[Invoice, Invoice]
) -> None:
    accepted, rest = new
    question = data.before_split
    if question:  # the same question, about the lines that are left
        kind, why = question.kind, question.why.replace(old.number, rest.number)
        if kind is QuestionKind.CREDIT:
            kind, why = _suggestion(rest, data.credit_cents)
        question = replace(question, kind=kind, why=why, choices=tuple(ANSWERS[kind]))
    case = desk.change_case(
        case,
        state=CaseState.OWNER if question else CaseState.CUSTOMER,
        question=question,
        data=replace(data, before_split=None),
        subject_id=rest.id,
        invoice_ids=(rest.id,),
    )
    desk.note(f"Moved the lines they accept to {accepted.number}", case=case)
    tell(
        desk,
        case,
        Purpose.REPLY,
        f"{wording.split_done(accepted, rest)}\n{wording.details(accepted)}",
        (accepted,),
        message_id=data.message_id,
        why="They want to pay the part they agree with.",
    )
    if data.has_more and (question is None or _is_suggestion(question)):
        _look_again(desk, case, _data(case), rest)


def _lines_they_accept(data: DisputeData, invoice: Invoice) -> tuple[Line, ...]:
    asked = {finding.line_id for finding in data.findings if not finding.noticed}
    work = {line.task or line.text for line in invoice.lines if line.id in asked}
    accepted = tuple(line for line in invoice.lines if (line.task or line.text) not in work)
    if not asked or len(accepted) == len(invoice.lines) or sum(i.cents for i in accepted) <= 0:
        return ()
    return accepted


# How it ends


def quiet(desk: Desk, case: Case, data: DisputeData) -> None:
    """Five working days without a word. That settles an answer, but not a question."""
    if data.answered:
        desk.note("They didn’t object, so the case is closed", case=case)
        settle(desk, case, Outcome.QUIET)
    else:
        _ask(
            desk,
            case,
            data,
            QuestionKind.RECORDS,
            "They didn’t answer my question, and the records alone don’t settle it.",
        )


def settle(desk: Desk, case: Case, outcome: Outcome) -> None:
    data = _data(case)
    desk.close_case(case, outcome)
    invoice = desk.invoice(case.subject_id)
    if data.wants_plan and invoice.is_open and not desk.promise_for(invoice.id):
        plans.offer_first(desk, invoice, data.said[-1], data.message_id)


def paid_in_full(desk: Desk, case: Case, data: DisputeData, invoice: Invoice) -> None:
    """They paid while we still thought about a credit."""
    if data.credit_cents and not data.answered:
        credit = format_money(data.credit_cents, invoice.currency)
        why = (
            f"They paid {invoice.number} in full, but the records suggest {credit} too much. "
            "Please refund it in Stripe if you agree."
        )
        desk.ask_owner(case, QuestionKind.REFUND, why)
    else:
        desk.close_case(case, Outcome.PAID)


def took_too_long(desk: Desk, case: Case, data: DisputeData) -> None:
    """The model or the time log has been away for days, so the owner gets the bare records."""
    why = "I couldn’t finish checking in time, so here are the records without a suggestion."
    _ask(desk, case, data, QuestionKind.RECORDS, why)


def not_corrected(desk: Desk, case: Case, data: DisputeData, invoice: Invoice, why: str) -> None:
    kind = QuestionKind.RECORDS
    if data.credit_cents:
        kind, _ = _suggestion(invoice, data.credit_cents)
    data = replace(data, before_split=None)
    _ask(desk, case, data, kind, f"Stripe couldn’t change {invoice.number}. {why}")


# What else they say about it


def accepted(desk: Desk, case: Case, invoice: Invoice, quote: str) -> None:
    """They agree after all. If the owner is still looking at a credit, that stays open."""
    data = _data(case)
    if case.state is CaseState.CUSTOMER:
        say(desk, wording.details(invoice), (invoice,))
        settle(desk, case, Outcome.AGREED)
        return
    day = _promised_day(desk, case)
    said = (*data.said, quote)
    desk.change_case(
        case,
        data=replace(data, said=said, covered=len(said), answer_by=day),
        question=case.question,
        wake_at=case.wake_at,
    )
    say(desk, wording.checking(invoice, day), (invoice,), case=case)


def asks_for_plan(desk: Desk, case: Case, invoice: Invoice, quote: str, message_id: UUID) -> None:
    """Instalments are agreed after the dispute, so nobody splits an amount that may change."""
    data = _data(case)
    if data.answered and case.state is CaseState.CUSTOMER:
        desk.close_case(case, Outcome.AGREED)
        plans.asked(desk, invoice, quote, message_id)
        return
    desk.change_case(
        case,
        data=replace(data, wants_plan=True),
        question=case.question,
        wake_at=case.wake_at,
    )
    say(desk, wording.plan_after_dispute(invoice), (invoice,), case=case)


def _data(case: Case) -> DisputeData:
    assert isinstance(case.data, DisputeData)  # noqa: S101 - a dispute always carries this
    return case.data
