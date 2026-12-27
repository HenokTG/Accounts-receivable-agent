"""Emails to one customer: written, shown to the owner if need be, and sent at a decent hour."""

from collections.abc import Iterable, Sequence
from dataclasses import replace
from uuid import UUID

from receivables.domain.calendar import next_working_day
from receivables.domain.desk import PATIENCE, Desk, NotPossible
from receivables.domain.effects import SendEmail, WriteEmail
from receivables.domain.events import Decided
from receivables.domain.kinds import (
    Area,
    CaseKind,
    CaseState,
    Choice,
    EmailState,
    Outcome,
    Purpose,
    QuestionKind,
)
from receivables.domain.state import (
    Block,
    Case,
    Email,
    EmailData,
    HandoverData,
    Invoice,
    UnansweredData,
)
from receivables.domain.wording import subject_for

# Nobody is chased once they've written or paid, so these are dropped when something changes.
CHASING = (
    Purpose.REMINDER,
    Purpose.ASK_WHY,
    Purpose.MISSED_PROMISE,
    Purpose.EARLY_CHECK,
    Purpose.MISSED_PAYMENT,
)
_ROUTINE = 3  # steps, and after each further reminder somebody has to look at it


def write(
    desk: Desk,
    purpose: Purpose,
    area: Area,
    blocks: Sequence[Block],
    *,
    why: str,
    invoices: Sequence[Invoice] = (),
    subject: str | None = None,
    answers: UUID | None = None,
    said: str = "",
    cases: Iterable[UUID] = (),
    takes_step: Iterable[UUID] = (),
    step: int = 0,
    approved: bool = False,
    text: str = "",
) -> Email:
    email = Email(
        id=desk.new_id(),
        purpose=purpose,
        area=area,
        subject=subject or subject_for(purpose, invoices, step),
        blocks=tuple(blocks),
        why=why,
        answers=answers,
        said=said,
        case_ids=tuple(cases),
        takes_step=tuple(takes_step),
        step=step,
        approved=approved,
        text=text,
    )
    desk.put(email)
    desk.do(WriteEmail(email.id))
    return email


def written(desk: Desk, email_id: UUID) -> None:
    """The text is ready. Whether the owner sees it first depends on the trust they've given."""
    email = desk.unsent(email_id)
    if email is None or email.state is not EmailState.WRITING:
        return
    if why_ask := _why_ask(desk, email):
        _ask_first(desk, email, why_ask)
    else:
        send(desk, email)


def rules_changed(desk: Desk) -> None:
    """With less freedom, emails that are waiting to go out need the owner's OK after all."""
    for email in desk.customer.unsent:
        if email.state is EmailState.READY and (why_ask := _why_ask(desk, email)):
            _ask_first(desk, email, why_ask)


def _why_ask(desk: Desk, email: Email) -> str | None:
    covers = sum(invoice.owed for invoice in desk.invoices(email.invoice_ids))
    return None if email.approved else desk.rules.why_ask(email.area, covers)


def _ask_first(desk: Desk, email: Email, why_ask: str) -> None:
    desk.put(replace(email, state=EmailState.ASKING, send_after=None))
    case = desk.open_case(
        CaseKind.EMAIL,
        email.id,
        CaseState.OWNER,
        EmailData(email.id),
        invoice_ids=email.invoice_ids,
    )
    desk.ask_owner(
        case, QuestionKind.SEND_EMAIL, f"{email.why} {why_ask}", note=f"Drafted: {email.subject}"
    )


def send(desk: Desk, email: Email) -> None:
    """Now if it's an answer the owner approved, otherwise within the sending hours."""
    slot = None
    if not email.approved:
        hours = desk.rules.hours
        slot = hours.next_opening(desk.now)
        while email.answers is None and slot.date() in _days_taken(desk, email):
            slot = hours.next_opening(hours.morning(next_working_day(slot.date())))
    desk.put(replace(email, state=EmailState.READY, send_after=slot))
    desk.do(SendEmail(email.id), not_before=slot)


def _days_taken(desk: Desk, email: Email) -> set[object]:
    """Apart from answers, a customer gets at most one email a day."""
    planned = {
        desk.rules.today(other.send_after)
        for other in desk.customer.unsent
        if other.id != email.id and other.answers is None and other.send_after
    }
    return planned | {desk.customer.wrote_on}


def sent(desk: Desk, email_id: UUID) -> None:
    email = desk.unsent(email_id)
    if email is None:
        return
    desk.put(replace(email, state=EmailState.SENT))
    if email.answers is None:
        desk.customer = replace(desk.customer, wrote_on=desk.today)
    _take_steps(desk, email)
    desk.note(f"Sent: {email.subject}", email.why, email_id=email.id, invoices=_about(desk, email))
    for case in filter(None, map(desk.case, email.case_ids)):
        if case.state is CaseState.CUSTOMER:  # their time to answer starts now
            desk.look_again(case, desk.in_working_days(PATIENCE))
    if email.purpose is Purpose.MISSED_PROMISE:
        wait_for_answer(desk, _about(desk, email), "new_date")
    elif email.purpose in (Purpose.REMINDER, Purpose.ASK_WHY):
        asked = [i for i in _about(desk, email) if i.reminders >= _ROUTINE]
        wait_for_answer(desk, asked, "why")


def wait_for_answer(desk: Desk, invoices: Sequence[Invoice], asked: str) -> None:
    free = [i for i in invoices if not any(c.covers(i.id) for c in desk.customer.open_cases)]
    if free:
        ids = [invoice.id for invoice in free]
        desk.open_case(
            CaseKind.UNANSWERED,
            ids[0],
            CaseState.CUSTOMER,
            UnansweredData(asked),
            invoice_ids=ids,
        )


def _take_steps(desk: Desk, email: Email) -> None:
    """Only an email that really went out moves the routine on."""
    for invoice in _about(desk, email):
        desk.put(
            replace(
                invoice,
                written_on=desk.today,
                checked_early=invoice.checked_early or email.purpose is Purpose.EARLY_CHECK,
                reminders=invoice.reminders + (invoice.id in email.takes_step),
            )
        )


def _about(desk: Desk, email: Email) -> tuple[Invoice, ...]:
    return desk.invoices(email.invoice_ids)


def cancel(desk: Desk, email: Email, because: str) -> None:
    desk.put(replace(email, state=EmailState.CANCELLED))
    _close_question(desk, email)
    if email.state is EmailState.WRITING:
        return  # nobody has seen it yet
    desk.note(
        f"Cancelled an email: {email.subject}",
        f"{because}, so it was never sent.",
        invoices=_about(desk, email),
        email_id=email.id,
    )


def cancel_chasing(desk: Desk, because: str, invoice_id: UUID | None = None) -> None:
    for email in desk.customer.unsent:
        if email.purpose in CHASING and (invoice_id is None or invoice_id in email.invoice_ids):
            cancel(desk, email, because)


def forget_invoice(desk: Desk, invoice: Invoice, because: str) -> None:
    """The invoice is closed. Emails that chase it are dropped, answers lose that paragraph."""
    if reply := desk.customer.reply:
        still = [n for n, block in enumerate(reply.blocks) if _matters(desk, block)]
        blocks = tuple(reply.blocks[n] for n in still)
        areas = tuple(reply.areas[n] for n in still)
        desk.customer = replace(desk.customer, reply=replace(reply, blocks=blocks, areas=areas))
    for email in desk.customer.unsent:
        if invoice.id not in email.invoice_ids:
            continue
        kept = tuple(block for block in email.blocks if _matters(desk, block))
        if email.purpose in CHASING or not (kept or email.text):
            cancel(desk, email, because)
        elif kept != email.blocks and not email.text:
            _close_question(desk, email)
            desk.put(replace(email, blocks=kept, state=EmailState.WRITING, send_after=None))
            desk.do(WriteEmail(email.id))


def _matters(desk: Desk, block: Block) -> bool:
    return not block.about or bool(desk.invoices(block.about))


def _close_question(desk: Desk, email: Email) -> None:
    case: Case | None = desk.case_on(CaseKind.EMAIL, email.id)
    if case:
        desk.close_case(case, Outcome.DROPPED)


def overtaken(desk: Desk, email_id: UUID, why: str) -> None:
    if email := desk.unsent(email_id):
        cancel(desk, email, why)


def failed(desk: Desk, email_id: UUID, why: str) -> None:
    email = desk.unsent(email_id)
    if email is None:
        return
    desk.put(replace(email, state=EmailState.FAILED))
    _close_question(desk, email)
    unreachable(desk, f"“{email.subject}” couldn’t be delivered. {why}")


def unreachable(desk: Desk, why: str) -> None:
    desk.hand_over(QuestionKind.UNREACHABLE, why, HandoverData())


def decided(desk: Desk, case: Case, data: EmailData, what: Decided) -> None:
    """Send it, send the owner's own version, or don't send it."""
    email = desk.unsent(data.email_id)
    desk.close_case(case, Outcome.BY_OWNER)
    if email is None:
        return
    match what.choice:
        case Choice.APPROVE:
            send(desk, replace(email, approved=True))
        case Choice.CHANGE:
            if not what.text.strip():
                raise NotPossible("The email is empty.")
            send(desk, replace(email, approved=True, text=what.text.strip()))
        case _:
            desk.put(replace(email, state=EmailState.CANCELLED))
            if email.purpose in CHASING:
                _take_steps(desk, email)  # otherwise the same draft would be back at once
