"""Work that failed for good. The owner hears about it, and nothing is lost."""

from dataclasses import replace

from receivables.domain.desk import Desk
from receivables.domain.effects import (
    AddOrderNumber,
    ConfirmPaid,
    Investigate,
    PlaceMoney,
    ReadMail,
    ReplaceInvoice,
    SendEmail,
    WriteEmail,
)
from receivables.domain.events import Investigated, WorkFailed
from receivables.domain.workflows import billing, disputes, handover, mail, money, stuck


def failed(desk: Desk, what: WorkFailed) -> None:
    match what.work:
        case ReadMail(message_id):
            unread = tuple(i for i in desk.customer.unread if i != message_id)
            desk.customer = replace(desk.customer, unread=unread)
            why = f"I couldn’t read their email. {what.why}"
            handover.pass_on(desk, why, message_id=message_id, quietly=True)
        case WriteEmail(email_id) | SendEmail(email_id):
            mail.failed(desk, email_id, what.why)
        case Investigate(case_id, _, round_number):
            disputes.investigated(desk, Investigated(case_id, round_number, problem=what.why))
        case ReplaceInvoice() as work:
            billing.not_replaced(desk, work, what.why)
        case AddOrderNumber() as work:
            stuck.not_added(desk, work, what.why)
        case PlaceMoney() as work:
            money.not_placed(desk, work, what.why)
        case ConfirmPaid() as work:
            handover.not_confirmed(desk, work, what.why)
