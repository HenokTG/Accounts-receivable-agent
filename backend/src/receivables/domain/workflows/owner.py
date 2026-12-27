"""The owner's answers, and the freedom they give or take away."""

from dataclasses import replace

from receivables.domain.calendar import format_day
from receivables.domain.desk import ANSWERS, Desk, NotPossible
from receivables.domain.events import Decided, GoalApproved, HoldChanged
from receivables.domain.instructions import UNTIL_TOLD
from receivables.domain.kinds import Actor
from receivables.domain.money import format_money
from receivables.domain.state import (
    DisputeData,
    EmailData,
    HandoverData,
    PaymentData,
    PlanData,
    StuckData,
)
from receivables.domain.workflows import (
    disputes,
    handover,
    mail,
    money,
    plans,
    reminders,
    stuck,
)


def decided(desk: Desk, what: Decided) -> None:
    case = desk.case(what.case_id)
    if case is None or case.question is None:
        raise NotPossible("This has already been decided.")
    if what.choice not in case.question.choices:
        raise NotPossible("That isn’t one of the answers to this question.")
    label = ANSWERS[case.question.kind][what.choice]
    desk.note(f"You chose: {label}", _details(what), actor=Actor.OWNER, case=case)
    match case.data:
        case EmailData() as data:
            mail.decided(desk, case, data, what)
        case DisputeData() as data:
            disputes.decided(desk, case, data, what)
        case PlanData() as data:
            plans.decided(desk, case, data, what)
        case StuckData() as data:
            stuck.decided(desk, case, data, what)
        case PaymentData() as data:
            money.decided(desk, case, data, what)
        case HandoverData() as data:
            handover.decided(desk, case, data, what)
        case _:
            handover.common(desk, case, what, message_id=None)


def _details(what: Decided) -> str:
    said = [
        format_money(what.cents) if what.cents else "",
        format_day(what.day) if what.day else "",
        f"“{what.text.strip()}”" if what.text.strip() else "",
    ]
    return " ".join(filter(None, said))


def hold_changed(desk: Desk, what: HoldChanged) -> None:
    invoice = desk.invoice(what.invoice_id) if what.invoice_id else None
    if invoice:
        desk.put(replace(invoice, hold_until=what.until, hold_reason=what.reason))
        name = invoice.number
    else:
        desk.customer = replace(desk.customer, hold_until=what.until, hold_reason=what.reason)
        name = desk.customer.name
    about = (invoice,) if invoice else ()
    if what.until is None:
        desk.note(f"Reminders for {name} are on again", actor=Actor.OWNER, invoices=about)
        return
    until = "you say otherwise" if what.until == UNTIL_TOLD else format_day(what.until)
    desk.note(
        f"No reminders for {name} until {until}", what.reason, actor=Actor.OWNER, invoices=about
    )
    mail.cancel_chasing(desk, "You asked for a pause", invoice.id if invoice else None)


def goal_approved(desk: Desk, what: GoalApproved) -> None:
    """Nobody waits for the next step of the routine, but two days between emails stay."""
    reminders.remind(desk, sooner=True)
    reminders.check_early(desk, until=what.collect_by)
