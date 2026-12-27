"""Decides and acts, one customer at a time and several customers side by side.

Deciding: the waiting events go through the engine in order, and everything that comes out of it
is saved in one transaction. Acting: one piece of work is claimed, done without a lock, and
reported back as a new event. If the process dies in between, the claim runs out and the work is
done again with the same key.
"""

import logging
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from pydantic import TypeAdapter
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from receivables.application.books import Books, post
from receivables.application.ports import ModelCall, ServiceRefused, ServiceUnavailable
from receivables.application.services import Services, clock_ahead, get_agency, rules_of
from receivables.db import models
from receivables.db.codec import WORK, load_happening
from receivables.domain.desk import NotPossible
from receivables.domain.effects import ReadMail, ReplaceInvoice, Work
from receivables.domain.events import Event, Happening, MailArrived, TimePassed, WorkFailed

log = logging.getLogger(__name__)

SIDE_BY_SIDE = 4
_LEASE = timedelta(minutes=3)
_PAUSES = (1, 5, 15, 60, 120, 240, 480)  # minutes between attempts, longer each time
_READING_ATTEMPTS = 5  # a customer shouldn't wait half a day because a model is away
_CALLS = TypeAdapter(list[ModelCall])


@dataclass(frozen=True)
class Claim:
    """One piece of work that nobody else is doing now."""

    id: UUID
    customer_id: UUID
    work: Work
    attempt: int


class Overtaken(Exception):
    """What we worked on has changed in the meantime, and new work for it is already waiting."""


class NotNow(Exception):
    """The right moment has passed, for example because the app was asleep all day."""

    def __init__(self, until: datetime) -> None:
        super().__init__(f"not before {until}")
        self.until = until


@dataclass
class Outcome:
    """What came out of a piece of work, and what to write down in the same transaction."""

    happenings: list[Happening] = field(default_factory=list)
    keep: Callable[[Session], None] | None = None  # may raise Overtaken


type Perform = Callable[[Services, Claim, list[ModelCall]], Outcome]


# Deciding


def decide(services: Services, customer_id: UUID) -> int:
    """Take in what has happened, and do what is due. Returns how many events were handled."""
    with services.sessions.begin() as session:
        agency = get_agency(session)
        if agency.paused:
            return 0
        now = services.real_now() + clock_ahead(agency)
        books = Books.open(session, customer_id, rules_of(agency), now)
        handled = take_waiting(services, session, books)
        if not handled and _is_due(session, customer_id, now):
            books.advance(Event(uuid4(), TimePassed()))
            handled = 1
        books.save()
        return handled


def take_waiting(services: Services, session: Session, books: Books) -> int:
    waiting = session.scalars(
        select(models.Event)
        .where(models.Event.customer_id == books.state.id, models.Event.done_at.is_(None))
        .order_by(models.Event.seq)
    ).all()
    for row in waiting:
        try:
            books.advance(Event(row.id, load_happening(row.what)))
        except NotPossible as reason:
            row.problem = str(reason)
        except Exception:
            log.exception("event %s could not be handled", row.id)
            row.problem = "Something went wrong while handling this."
            _tell_owner(books, row)
        row.done_at = services.real_now()
    return len(waiting)


def _tell_owner(books: Books, row: models.Event) -> None:
    """A mistake in our own code must not lose a customer's email."""
    if row.what["type"] in ("MailArrived", "MailRead"):
        why = "Something went wrong while I handled this email, so please read it yourself."
        message_id = UUID(row.what["message_id"])
        books.advance(Event(uuid4(), MailArrived(message_id, problem=why)))


def _is_due(session: Session, customer_id: UUID, now: datetime) -> bool:
    wake_at = session.get_one(models.Customer, customer_id).wake_at
    return wake_at is not None and wake_at <= now


# Acting


def act(services: Services, customer_id: UUID, perform: Perform) -> bool:
    """Do one piece of work. False if there is nothing to do for this customer right now."""
    claim = _claim(services, customer_id)
    if claim is None:
        return False
    calls: list[ModelCall] = []
    try:
        outcome = perform(services, claim, calls)
    except NotNow as wait:
        _put_back(services, claim, wait.until)
    except ServiceUnavailable as problem:
        _try_later(services, claim, str(problem), calls)
    except ServiceRefused as problem:
        _report(services, claim, Outcome([WorkFailed(claim.work, f"{problem}.")]), calls)
    except Exception:
        log.exception("%s failed", type(claim.work).__name__)
        _try_later(services, claim, "Something went wrong", calls)
    else:
        _report(services, claim, outcome, calls)
    return True


def _claim(services: Services, customer_id: UUID) -> Claim | None:
    real_now = services.real_now()
    customers = models.Customer
    with services.sessions.begin() as session:
        agency = get_agency(session)
        free = or_(customers.busy_until.is_(None), customers.busy_until < real_now)
        got_it = session.execute(
            update(customers)
            .where(customers.id == customer_id, free)
            .values(busy_until=real_now + _LEASE)
            .returning(customers.id)
        ).scalar()
        if got_it is None or agency.paused:
            session.rollback()
            return None
        now = real_now + clock_ahead(agency)
        row = _next_work(session, customer_id, now, real_now)
        if row is None:
            session.rollback()
            return None
        row.attempts += 1
        row.first_tried_at = row.first_tried_at or real_now
        return Claim(row.id, customer_id, WORK.load(row.work), row.attempts)


def _next_work(
    session: Session, customer_id: UUID, now: datetime, real_now: datetime
) -> models.Effect | None:
    waiting = session.scalars(
        select(models.Effect)
        .where(models.Effect.customer_id == customer_id, models.Effect.done_at.is_(None))
        .order_by(models.Effect.seq)
    )
    held_up: set[str] = set()
    for row in waiting:
        if row.not_before and row.not_before > now:
            continue
        if row.try_after and row.try_after > real_now:
            held_up.add(row.kind)  # so a second email isn't read before the first one
        elif row.kind not in held_up:
            return row
    return None


def _report(services: Services, claim: Claim, outcome: Outcome, calls: Sequence[ModelCall]) -> None:
    """The result, the notes and what follows from it are saved together, or not at all."""
    with services.sessions.begin() as session:
        agency = get_agency(session)
        now = services.real_now() + clock_ahead(agency)
        books = Books.open(session, claim.customer_id, rules_of(agency), now)
        row = session.get_one(models.Effect, claim.id)
        row.done_at, row.try_after = services.real_now(), None
        _add_calls(row, calls)
        for number, what in enumerate(_still_true(session, outcome)):
            if isinstance(what, WorkFailed):
                row.problem = what.why
            key = f"{claim.id}:{number}"
            post(session, claim.customer_id, what, key=key, real_now=services.real_now())
        take_waiting(services, session, books)
        books.save()
        _write_down_replacement(session, claim, now)
        session.get_one(models.Customer, claim.customer_id).busy_until = None


def _still_true(session: Session, outcome: Outcome) -> list[Happening]:
    try:
        if outcome.keep:
            outcome.keep(session)
    except Overtaken:
        return []
    return outcome.happenings


def _write_down_replacement(session: Session, claim: Claim, now: datetime) -> None:
    """The database refuses this unless the new invoices plus the credit equal the old one."""
    work = claim.work
    if not isinstance(work, ReplaceInvoice):
        return
    old = session.get_one(models.Invoice, work.invoice_id)
    new = session.scalars(select(models.Invoice).where(models.Invoice.replaces == old.id)).all()
    if new:
        session.add(
            models.Replacement(
                id=claim.id,
                old_invoice_id=old.id,
                case_id=work.case_id,
                old_cents=old.cents,
                new_cents=sum(invoice.cents for invoice in new),
                credit_cents=work.credit_cents,
                at=now,
            )
        )


def _put_back(services: Services, claim: Claim, until: datetime) -> None:
    """Nothing was tried, so this doesn't count as an attempt."""
    with services.sessions.begin() as session:
        row = session.get_one(models.Effect, claim.id)
        row.not_before, row.attempts = until, row.attempts - 1
        session.get_one(models.Customer, claim.customer_id).busy_until = None


def _try_later(services: Services, claim: Claim, why: str, calls: Sequence[ModelCall]) -> None:
    most = _READING_ATTEMPTS if isinstance(claim.work, ReadMail) else len(_PAUSES) + 1
    if claim.attempt >= most:
        failed = WorkFailed(claim.work, f"{why}, and I’ve tried {claim.attempt} times.")
        _report(services, claim, Outcome([failed]), calls)
        return
    log.warning("%s: %s. Trying again later", type(claim.work).__name__, why)
    pause = timedelta(minutes=_PAUSES[claim.attempt - 1])
    with services.sessions.begin() as session:
        row = session.get_one(models.Effect, claim.id)
        row.try_after, row.problem = services.real_now() + pause, why
        _add_calls(row, calls)
        session.get_one(models.Customer, claim.customer_id).busy_until = None


def _add_calls(row: models.Effect, calls: Sequence[ModelCall]) -> None:
    if calls:
        added: list[dict[str, Any]] = _CALLS.dump_python(list(calls), mode="json")
        row.trace = [*(row.trace or []), *added]


# Everything that can be done now


def settle(services: Services, customer_id: UUID, perform: Perform) -> Counter[str]:
    """Decide and act for one customer until there is nothing left to do right now."""
    done: Counter[str] = Counter()
    for _ in range(100):
        events = decide(services, customer_id)
        worked = act(services, customer_id, perform)
        done.update(events=events, work=worked)
        if not events and not worked:
            return done
    log.error("customer %s keeps the agent busy", customer_id)
    return done


def settle_all(services: Services, perform: Perform) -> Counter[str]:
    done: Counter[str] = Counter()
    for _ in range(10):
        ids = waiting_customers(services)
        if not ids:
            break
        with ThreadPoolExecutor(max_workers=SIDE_BY_SIDE) as pool:
            for counts in pool.map(lambda one: settle(services, one, perform), ids):
                done.update(counts)
    return done


def waiting_customers(services: Services) -> Iterable[UUID]:
    """Customers with a waiting event, a moment that has come, or work that can be done now."""
    real_now = services.real_now()
    with services.sessions() as session:
        agency = get_agency(session)
        if agency.paused:
            return []
        now = real_now + clock_ahead(agency)
        events, effects, customers = models.Event, models.Effect, models.Customer
        new = select(events.customer_id).where(events.done_at.is_(None))
        work = select(effects.customer_id).where(
            effects.done_at.is_(None),
            or_(effects.not_before.is_(None), effects.not_before <= now),
            or_(effects.try_after.is_(None), effects.try_after <= real_now),
        )
        free = or_(customers.busy_until.is_(None), customers.busy_until < real_now)
        return session.scalars(
            select(customers.id).where(
                or_(
                    customers.id.in_(new),
                    customers.wake_at <= now,
                    and_(customers.id.in_(work), free),
                )
            )
        ).all()
