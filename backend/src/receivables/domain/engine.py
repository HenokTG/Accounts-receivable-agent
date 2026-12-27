"""One event goes in, the next state and the work to do come out.

It's a pure function: no clock, no database, no network and no AI. So a plan of ninety days can
be tested in milliseconds, and the same event always leads to the same result.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

from receivables.domain.calendar import next_working_day
from receivables.domain.desk import Desk, Note
from receivables.domain.effects import Effect
from receivables.domain.events import (
    Decided,
    EmailOvertaken,
    EmailSent,
    EmailWritten,
    Event,
    GoalApproved,
    Happening,
    HoldChanged,
    Investigated,
    InvoiceReplaced,
    InvoiceSeen,
    MailArrived,
    MailBounced,
    MailRead,
    MoneyArrived,
    MoneyPlaced,
    OfferAccepted,
    OrderNumberAdded,
    RulesChanged,
    TimePassed,
    WorkFailed,
)
from receivables.domain.kinds import CaseState
from receivables.domain.rules import Rules
from receivables.domain.state import Case, Customer, DisputeData, PaymentData, PlanData
from receivables.domain.workflows import (
    answer,
    billing,
    disputes,
    failures,
    handover,
    mail,
    money,
    owner,
    plans,
    promises,
    reminders,
    replies,
    stuck,
)


@dataclass(frozen=True)
class Step:
    customer: Customer
    effects: tuple[Effect, ...]
    wake_at: datetime | None  # when to look again if nothing else happens
    notes: tuple[Note, ...]


def advance(customer: Customer, event: Event, rules: Rules, now: datetime) -> Step:
    desk = Desk(customer, event.id, rules, now)
    _react(desk, event.what)
    _do_what_is_due(desk)
    return Step(desk.customer, tuple(desk.effects), _next_look(desk), tuple(desk.notes))


def _react(desk: Desk, what: Happening) -> None:
    match what:
        case InvoiceSeen(bill):
            billing.seen(desk, bill)
        case InvoiceReplaced():
            billing.replaced(desk, what)
        case OrderNumberAdded():
            for bill in what.bills:
                billing.seen(desk, bill)
            stuck.number_added(desk, what)
        case MoneyArrived():
            money.arrived(desk, what)
        case MoneyPlaced():
            money.placed(desk, what)
            for bill in what.bills:
                billing.seen(desk, bill)
        case MailArrived():
            replies.arrived(desk, what)
        case MailRead():
            replies.read(desk, what)
        case MailBounced():
            mail.unreachable(desk, what.why)
        case Investigated():
            disputes.investigated(desk, what)
        case EmailWritten(email_id):
            mail.written(desk, email_id)
        case EmailSent(email_id):
            mail.sent(desk, email_id)
        case EmailOvertaken(email_id, why):
            mail.overtaken(desk, email_id, why)
        case WorkFailed():
            failures.failed(desk, what)
        case Decided():
            owner.decided(desk, what)
        case OfferAccepted():
            plans.accepted(desk, what)
        case HoldChanged():
            owner.hold_changed(desk, what)
        case RulesChanged():
            mail.rules_changed(desk)
        case GoalApproved():
            owner.goal_approved(desk, what)
        case TimePassed():
            pass


def _do_what_is_due(desk: Desk) -> None:
    for known in desk.customer.open_cases:
        case = desk.case(known.id)
        if case and case.wake_at and case.wake_at <= desk.now:
            _wake(desk, case)
    money.look(desk)
    promises.check(desk)
    answer.finish(desk)
    reminders.refresh(desk)
    reminders.remind(desk)
    reminders.check_early(desk)


def _wake(desk: Desk, case: Case) -> None:
    """Nothing has happened on this case for as long as it may wait."""
    match case.state, case.data:
        case CaseState.CUSTOMER, _ if _not_heard_yet(desk, case):
            desk.look_again(case)
        case CaseState.CUSTOMER, DisputeData() as data:
            disputes.quiet(desk, case, data)
        case CaseState.CUSTOMER, PlanData():
            plans.quiet(desk, case)
        case ((CaseState.CUSTOMER | CaseState.AGENT), PaymentData()):
            money.quiet(desk, case)
        case CaseState.CUSTOMER, _:
            handover.no_answer(desk, case)
        case CaseState.RUNNING, PlanData() as data:
            plans.check(desk, case, data)
        case CaseState.AGENT, DisputeData() as data if _is_overdue(desk, case, data):
            disputes.took_too_long(desk, case, data)
        case CaseState.OWNER, _ if _was_promised_by_now(desk, case):
            handover.ask_for_time(desk, case)
        case _:
            desk.look_again(case)


def _not_heard_yet(desk: Desk, case: Case) -> bool:
    """Our question hasn't gone out, or an answer is here and hasn't been read."""
    customer = desk.customer
    return bool(customer.unread) or any(case.id in email.case_ids for email in customer.unsent)


def _is_overdue(desk: Desk, case: Case, data: DisputeData) -> bool:
    changing = any(i.replacing for i in desk.customer.invoices if i.id in case.invoice_ids)
    return data.answer_by <= desk.today and not changing


def _was_promised_by_now(desk: Desk, case: Case) -> bool:
    question = case.question
    return bool(question and question.answer_by and question.answer_by <= desk.today)


def _next_look(desk: Desk) -> datetime | None:
    """The earliest moment something is due. If it's blocked right now, look again tomorrow."""
    tomorrow = desk.morning(next_working_day(desk.today))
    return min(
        (moment if moment > desk.now else tomorrow for moment in _moments(desk)), default=None
    )


def _moments(desk: Desk) -> Iterator[datetime]:
    for case in desk.customer.open_cases:
        if case.wake_at:
            yield case.wake_at
    if desk.customer.reply:
        yield desk.customer.reply.send_by
    yield from promises.next_checks(desk)
    yield from reminders.next_moments(desk)
