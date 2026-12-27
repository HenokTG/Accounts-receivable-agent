"""What happens next, and who has to do it, in one short line."""

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from uuid import UUID

from receivables.domain.calendar import format_day
from receivables.domain.desk import Desk
from receivables.domain.forecast import Situation
from receivables.domain.instructions import UNTIL_TOLD
from receivables.domain.kinds import CaseKind, CaseState, InvoiceStatus, PromiseStatus
from receivables.domain.rules import Rules
from receivables.domain.state import Customer, Invoice
from receivables.domain.workflows.reminders import BREATHER, step_day

# Why an invoice has the chance it has. The number itself comes from `forecast`.
BECAUSE: Mapping[Situation, str] = {
    Situation.MONEY_HERE: "the money has arrived",
    Situation.PROMISED: "they named a day",
    Situation.PART_DUE: "it’s the next payment of their plan",
    Situation.UNBLOCKED: "what held it up is fixed",
    Situation.CORRECTED: "they have a corrected invoice",
    Situation.OFFERED: "they have our offer to pay in parts",
    Situation.EXPLAINED: "they have our explanation",
    Situation.STUCK: "something on their side holds it up",
    Situation.CREDIT_WAITS: "they’re waiting for a corrected bill",
    Situation.CHECKING: "their question about the bill is being checked",
    Situation.WITH_OWNER: "it waits for you",
    Situation.BROKEN_PROMISE: "they missed a day they named",
    Situation.LATER: "it’s expected after the goal’s day",
    Situation.NOT_DUE: "it isn’t due yet",
    Situation.LATE_DAYS: "it’s up to a week late",
    Situation.LATE_WEEKS: "it’s up to a month late",
    Situation.LATE_MONTHS: "it’s more than a month late",
    Situation.LATE_LONG: "it’s more than two months late",
}
_STEPS = ("First reminder", "Second reminder", "I ask why")


def under_way(customer: Customer, invoices: Iterable[Invoice]) -> str | None:
    """What is going on about these invoices already, if anything is."""
    ids = {invoice.id for invoice in invoices}
    cases = [case for case in customer.open_cases if any(case.covers(i) for i in ids)]
    states = {case.state for case in cases}
    if CaseState.OWNER in states:
        return "Waits for your decision"
    if CaseState.AGENT in states or customer.unread:
        return "Being checked right now"
    promised = [
        promise.day
        for promise in customer.promises
        if promise.invoice_id in ids and promise.status is PromiseStatus.OPEN
    ]
    if promised:
        return f"Promised for {format_day(min(promised))}"
    if CaseState.RUNNING in states:
        return "Pays in parts"
    if cases:
        offered = any(case.kind is CaseKind.PLAN for case in cases)
        return "Has our offer to pay in parts" if offered else "Waits for their answer"
    if customer.unsent or customer.reply:
        return "An email is about to go out"
    return None


def for_goal(customer: Customer, invoices: Iterable[Invoice], today: date) -> str:
    """The next step if the owner needs money soon, so the usual pauses don't count."""
    invoices = tuple(invoices)
    if going_on := under_way(customer, invoices):
        return going_on
    written = [invoice.written_on for invoice in invoices if invoice.written_on]
    if written and max(written) + BREATHER > today:
        return "Waits for their answer"
    late = any(invoice.days_late(today) for invoice in invoices)
    return "Remind them today" if late else "Ask whether anything is in the way"


def for_invoice(customer: Customer, invoice: Invoice, rules: Rules, now: datetime) -> str:
    """The next step of the everyday routine."""
    if not invoice.is_open:
        return "Paid" if invoice.status is InvoiceStatus.PAID else "Closed in Stripe"
    if going_on := under_way(customer, (invoice,)):
        return going_on
    desk = Desk(customer, UUID(int=0), rules, now)
    until = max(customer.hold_until or date.min, invoice.hold_until or date.min)
    if until == UNTIL_TOLD:
        return "Paused until you say otherwise"
    if until > desk.today:
        return f"Paused until {format_day(until)}"
    step = _STEPS[min(invoice.reminders, len(_STEPS) - 1)]
    day = max(step_day(desk, invoice), desk.today)
    opens = rules.today(rules.hours.next_opening(desk.morning(day)))
    when = "today" if opens == desk.today else f"on {format_day(opens)}"
    return f"{step} {when}"
