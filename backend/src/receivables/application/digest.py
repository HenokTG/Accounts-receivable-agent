"""One short email a day to the owner, and only when there is something to say."""

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from receivables.application.books import case_state
from receivables.application.goals import outlook, shortfall
from receivables.application.ports import OutgoingEmail
from receivables.application.services import (
    Services,
    clock_ahead,
    get_agency,
    local_day,
    rules_of,
)
from receivables.db.models import Agency, Case, Customer, Email, Invoice, Message
from receivables.domain.calendar import (
    format_day,
    is_working_day,
    next_working_day,
    previous_working_day,
)
from receivables.domain.kinds import CaseState, EmailState, InvoiceStatus, Purpose
from receivables.domain.money import format_money
from receivables.domain.wording import text_to_html

_WEEK = 7
_WHAT_WE_SENT = {
    Purpose.REMINDER: "reminder",
    Purpose.ASK_WHY: "question about a late invoice",
    Purpose.MISSED_PROMISE: "question about a missed promise",
    Purpose.EARLY_CHECK: "early check",
    Purpose.MISSED_PAYMENT: "note about a missed payment",
    Purpose.EXPLANATION: "explanation of a bill",
    Purpose.PLAN: "payment plan",
}


@dataclass(frozen=True)
class Digest:
    subject: str
    text: str


def send_digest(services: Services) -> bool:
    """Once each working day, at the first run after opening time."""
    with services.sessions() as session:
        agency = get_agency(session)
        now = services.real_now() + clock_ahead(agency)
        today = local_day(agency, now)
        opened = rules_of(agency).hours.morning(today) <= now
        sent_today = agency.digest_at and local_day(agency, agency.digest_at) == today
        if sent_today or not is_working_day(today) or not opened:
            return False
        digest = write_digest(session, agency, now)
    to = services.delivery.owner
    if digest and to:
        services.mailbox.send(
            OutgoingEmail(to, digest.subject, digest.text, text_to_html(digest.text)),
            key=f"digest-{today}-{int(agency.started_at.timestamp()) if agency.started_at else 0}",
        )
    with services.sessions.begin() as session:
        get_agency(session).digest_at = now
    return bool(digest and to)


def write_digest(session: Session, agency: Agency, now: datetime) -> Digest | None:
    today = local_day(agency, now)
    last = agency.digest_at or rules_of(agency).hours.morning(previous_working_day(today))
    since = local_day(agency, last)
    parts: list[str] = []
    decisions = list(_decisions(session, agency, today, since))
    if decisions:
        parts.append("Waiting for your decision:\n" + "\n".join(f"• {one}" for one in decisions))
    if done := _done_alone(session, last):
        parts.append(f"Since {format_day(since)}, I sent {done}.")
    found = outlook(session, agency, today)
    if found and found.goal.approved_at:
        amount, by = format_money(found.goal.cents), format_day(found.goal.collect_by)
        arrived = f"{format_money(found.paid_cents)} of your {amount} has arrived."
        chance = f"The chance to have all of it by {by} is {round(found.chance * 100)}%."
        parts.append(" ".join(filter(None, [arrived, chance, shortfall(found)])))
    if not parts:
        return None
    count = len(decisions)
    waiting = "1 decision waits for you" if count == 1 else f"{count} decisions wait for you"
    subject = waiting if count else "Your invoices today"
    return Digest(subject, "\n\n".join(["Good morning,", *parts, "Your receivables agent"]))


def _decisions(session: Session, agency: Agency, today: date, since: date) -> Iterator[str]:
    rows = session.execute(
        select(Case, Customer)
        .join(Customer, Case.customer_id == Customer.id)
        .where(Case.state == CaseState.OWNER)
        .order_by(Case.changed_at)
    )
    for row, customer in rows:
        question = case_state(row).question
        if question is None:
            continue
        asked = local_day(agency, question.asked_at)
        if not is_worth_a_mention(asked, question.answer_by, today, since):
            continue
        held = session.scalars(
            select(Invoice).where(
                Invoice.customer_id == customer.id,
                Invoice.status == InvoiceStatus.OPEN,
                *([Invoice.id.in_(row.invoice_ids)] if row.invoice_ids else []),
            )
        )
        amount = format_money(sum(invoice.owed for invoice in held))
        by = question.answer_by
        promised = f" They expect an answer by {format_day(by)}." if by else ""
        yield f"{customer.name}, {amount}: {question.why}{promised}"


def is_worth_a_mention(asked: date, answer_by: date | None, today: date, since: date) -> bool:
    """When it's new, the next working day, just before a promised date, and then every week."""
    if asked >= since or next_working_day(asked) == today:
        return True
    if answer_by and since < previous_working_day(answer_by) <= today:
        return True
    return (today - asked).days // _WEEK > (since - asked).days // _WEEK


def _done_alone(session: Session, since: datetime) -> str:
    """What went out without the owner seeing it first."""
    purposes = session.scalars(
        select(Email.purpose)
        .join(Message, Message.email_id == Email.id)
        .where(Email.state == EmailState.SENT, Email.approved.is_(False), Message.at > since)
    )
    counted = Counter(_WHAT_WE_SENT.get(purpose, "answer") for purpose in purposes)
    return _listed([f"{count} {_many(what, count)}" for what, count in counted.most_common()])


def _many(what: str, count: int) -> str:
    """“3 questions about a late invoice”, not “3 question about a late invoices”."""
    first, _, rest = what.partition(" ")
    if count == 1 or what in ("early check", "payment plan"):
        return what if count == 1 else f"{what}s"
    return f"{first}s {rest}".strip()


def _listed(parts: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(parts[:-1]), *parts[-1:]]))
