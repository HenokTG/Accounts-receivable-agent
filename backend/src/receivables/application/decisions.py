"""What the owner decides, and what a customer agrees to on their plan's own page.

Both are handled at once, in the same way as any other event, so the answer on the screen is
never a guess.
"""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from receivables.application.books import Books
from receivables.application.services import (
    NotFound,
    Services,
    clock_ahead,
    get_agency,
    rules_of,
)
from receivables.application.worker import take_waiting
from receivables.db.models import Agency, Decision, Note, PlanLink
from receivables.db.models import Case as CaseRow
from receivables.domain.events import Decided, OfferAccepted
from receivables.domain.kinds import Actor, Area, Choice, QuestionKind
from receivables.domain.rules import SUGGESTS
from receivables.domain.state import Case, Customer, EmailData

AREA_NAMES = {
    Area.REMINDERS: "reminders",
    Area.ANSWERS: "answers to simple questions",
    Area.EXPLANATIONS: "explanations of a bill",
    Area.INSTALMENTS: "payment plans",
}


class CaseMoved(Exception):
    """The case has changed since the owner looked at it, so their answer may not fit any more."""


@dataclass(frozen=True)
class Answer:
    version: int  # of the case the owner saw
    choice: Choice
    text: str = ""
    cents: int | None = None
    day: date | None = None
    invoice_ids: tuple[UUID, ...] = ()
    seconds: float = 0  # how long they looked at it


def decide(services: Services, case_id: UUID, answer: Answer) -> UUID:
    """Returns the customer, whose work can go on now."""
    with services.sessions.begin() as session:
        customer_id = session.scalar(select(CaseRow.customer_id).where(CaseRow.id == case_id))
        if customer_id is None:
            raise NotFound
        agency, books = _open(services, session, customer_id)
        case = next((c for c in books.state.open_cases if c.id == case_id), None)
        if case is None or case.question is None or case.version != answer.version:
            raise CaseMoved
        kind, area = case.question.kind, _area_of(books.state, case)
        books.happen(
            Decided(
                case_id, answer.choice, answer.text, answer.cents, answer.day, answer.invoice_ids
            ),
            services.real_now(),
        )
        books.save()
        unchanged = answer.choice is Choice.APPROVE
        session.add(
            Decision(
                customer_id=customer_id,
                case_id=case_id,
                case_version=answer.version,
                kind=kind,
                choice=answer.choice,
                area=area,
                unchanged=unchanged,
                cents=answer.cents,
                said=answer.text,
                seconds=answer.seconds,
                at=books.now,
            )
        )
        if area and not unchanged:
            _ask_again_from_now_on(session, agency, area, books)
    return customer_id


def accept_plan(services: Services, token: str, offer_number: int) -> UUID:
    with services.sessions.begin() as session:
        link = session.get(PlanLink, token)
        if link is None:
            raise NotFound
        _, books = _open(services, session, link.customer_id)
        books.happen(OfferAccepted(link.case_id, offer_number), services.real_now())
        books.save()
        return link.customer_id


def _open(services: Services, session: Session, customer_id: UUID) -> tuple[Agency, Books]:
    """The customer's books, after everything that happened before this moment."""
    agency = get_agency(session)
    now = services.real_now() + clock_ahead(agency)
    books = Books.open(session, customer_id, rules_of(agency), now)
    take_waiting(services, session, books)
    return agency, books


def _area_of(customer: Customer, case: Case) -> Area | None:
    """The kind of trust this answer says something about."""
    if isinstance(case.data, EmailData):
        email_id = case.data.email_id
        return next((e.area for e in customer.unsent if e.id == email_id), None)
    if case.question and case.question.kind is QuestionKind.EXPLAIN:
        return Area.EXPLANATIONS
    return None


def _ask_again_from_now_on(session: Session, agency: Agency, area: Area, books: Books) -> None:
    """One corrected decision, and the owner sees every one of that kind again."""
    if agency.trust.get(area, SUGGESTS) == SUGGESTS:
        return
    agency.trust = {**agency.trust, area.value: SUGGESTS}
    session.add(
        Note(
            at=books.now,
            actor=Actor.AGENT,
            title=f"I’ll ask you about {AREA_NAMES[area]} again",
            detail="You corrected one, so I’ve gone back to suggesting them.",
            customer_id=books.state.id,
        )
    )
