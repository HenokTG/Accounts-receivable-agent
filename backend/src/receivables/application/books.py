"""One customer's state: loaded, moved on by the engine, and saved, all in one transaction.

The customer's row stays locked meanwhile, so two workers can never think about the same customer
at the same time.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import fields, replace
from datetime import datetime
from typing import Any, Self
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from receivables.application.services import NotFound
from receivables.db import models
from receivables.db.codec import (
    BLOCKS,
    CASE_DATA,
    LINES,
    QUESTION,
    REPLY,
    WORK,
    dump_happening,
)
from receivables.domain import state
from receivables.domain.effects import Effect
from receivables.domain.engine import advance
from receivables.domain.events import Event, Happening
from receivables.domain.kinds import CaseState, EmailState
from receivables.domain.rules import Rules

_UNSENT = (EmailState.WRITING, EmailState.ASKING, EmailState.READY)


def load(
    session: Session, ids: Iterable[UUID], *, lock: bool = False
) -> dict[UUID, state.Customer]:
    """What the engine knows about these customers, read with a handful of queries."""
    wanted = list(ids)
    query = select(models.Customer).where(models.Customer.id.in_(wanted))
    customers = session.scalars(query.with_for_update() if lock else query).all()

    def rows[R: models.Base](kind: type[R], *conditions: Any) -> dict[UUID, list[R]]:
        found: defaultdict[UUID, list[R]] = defaultdict(list)
        owner = kind.__table__.c.customer_id
        chosen = select(kind).where(owner.in_(wanted), *conditions)
        for row in session.scalars(chosen.execution_options(populate_existing=True)):
            found[getattr(row, "customer_id")].append(row)  # noqa: B009
        return found

    invoices = rows(models.Invoice)
    promises = rows(models.Promise)
    transfers = rows(models.Transfer, models.Transfer.placed.is_(False))
    cases = rows(models.Case, models.Case.state != CaseState.CLOSED)
    emails = rows(models.Email, models.Email.state.in_(_UNSENT))
    return {
        row.id: state.Customer(
            id=row.id,
            name=row.name,
            email=row.email,
            known_emails=tuple(row.known_emails),
            invoices=tuple(map(invoice_state, invoices[row.id])),
            promises=tuple(_plain(state.Promise, promise) for promise in promises[row.id]),
            transfers=tuple(_plain(state.Transfer, transfer) for transfer in transfers[row.id]),
            cases=tuple(map(case_state, cases[row.id])),
            emails=tuple(map(_email_state, emails[row.id])),
            reply=REPLY.validate_python(row.reply) if row.reply else None,
            unread=tuple(row.unread),
            wrote_on=row.wrote_on,
            hold_until=row.hold_until,
            hold_reason=row.hold_reason,
            got_stuck=row.got_stuck,
        )
        for row in customers
    }


def _plain[T](kind: type[T], row: models.Base, **changed: Any) -> T:
    """The columns have the names of the fields, and lists become tuples."""
    values = {}
    for field in fields(kind):  # type: ignore[arg-type]
        value = changed[field.name] if field.name in changed else getattr(row, field.name)
        values[field.name] = tuple(value) if isinstance(value, list) else value
    return kind(**values)


def invoice_state(row: models.Invoice) -> state.Invoice:
    return _plain(state.Invoice, row, lines=LINES.validate_python(row.lines))


def case_state(row: models.Case) -> state.Case:
    question = QUESTION.validate_python(row.question) if row.question else None
    return _plain(state.Case, row, data=CASE_DATA.load(row.data), question=question)


def _email_state(row: models.Email) -> state.Email:
    return _plain(state.Email, row, blocks=BLOCKS.validate_python(row.blocks))


class Books:
    def __init__(self, session: Session, customer: state.Customer, rules: Rules, now: datetime):
        self.state = customer
        self.rules = rules
        self.now = now
        self._session = session
        self._loaded = customer
        self._wake_at: datetime | None = None
        self._moved = False

    @classmethod
    def open(cls, session: Session, customer_id: UUID, rules: Rules, now: datetime) -> Self:
        customer = load(session, [customer_id], lock=True).get(customer_id)
        if customer is None:
            raise NotFound
        return cls(session, customer, rules, now)

    def advance(self, event: Event) -> None:
        """Raises before anything has changed if this event isn't possible."""
        step = advance(self.state, event, self.rules, self.now)
        self.state, self._wake_at, self._moved = step.customer, step.wake_at, True
        for effect in step.effects:
            self._session.add(self._effect(effect, event.id))
        for note in step.notes:
            self._session.add(
                models.Note(
                    at=self.now,
                    actor=note.actor,
                    title=note.title,
                    detail=note.detail,
                    customer_id=self.state.id,
                    case_id=note.case_id,
                    invoice_ids=list(note.invoice_ids),
                    message_id=note.message_id,
                    email_id=note.email_id,
                )
            )

    def happen(self, what: Happening, real_now: datetime) -> None:
        """Something the owner or a customer just did. Kept as an event like any other."""
        row = models.Event(
            id=uuid4(),
            key=f"done:{uuid4()}",
            customer_id=self.state.id,
            what=dump_happening(what),
            saved_at=real_now,
            done_at=real_now,
        )
        self.advance(Event(row.id, what))
        self._session.add(row)

    def _effect(self, effect: Effect, event_id: UUID) -> models.Effect:
        return models.Effect(
            id=effect.id,
            customer_id=self.state.id,
            event_id=event_id,
            kind=type(effect.work).__name__,
            work=WORK.dump(effect.work),
            asked_at=self.now,
            not_before=effect.not_before,
        )

    def save(self) -> None:
        """Only what changed is written. Parents come first, so every reference exists."""
        if not self._moved:
            return
        row = self._session.get_one(models.Customer, self.state.id)
        row.wake_at = self._wake_at
        for name in ("email", "wrote_on", "hold_until", "hold_reason", "got_stuck"):
            setattr(row, name, getattr(self.state, name))
        row.known_emails, row.unread = list(self.state.known_emails), list(self.state.unread)
        row.reply = REPLY.dump_python(self.state.reply, mode="json") if self.state.reply else None

        before, after = self._loaded, self.state
        self._save(models.Invoice, before.invoices, after.invoices, _invoice_values)
        self._save(models.Promise, before.promises, after.promises)
        self._save(models.Transfer, before.transfers, after.transfers)
        self._save(models.Case, before.cases, after.cases, _case_values, changed_at=self.now)
        self._save(models.Email, before.emails, after.emails, _email_values)
        self._loaded = self.state
        self._forget_finished()

    def _save(
        self,
        kind: type[models.Base],
        before: Iterable[Any],
        after: Iterable[Any],
        special: Any = lambda _: {},
        **always: Any,
    ) -> None:
        old = {item.id: item for item in before}
        for item in after:
            if old.get(item.id) == item:
                continue
            row = self._session.get(kind, item.id)
            if row is None:
                row = kind(id=item.id, customer_id=self.state.id)
                if isinstance(row, models.Email):
                    row.created_at = self.now
                self._session.add(row)
            values: Mapping[str, Any] = {
                **{field.name: getattr(item, field.name) for field in fields(item)},
                **special(item),
                **always,
            }
            for name, value in values.items():
                if name != "id":
                    setattr(row, name, list(value) if isinstance(value, tuple) else value)
        self._session.flush()

    def _forget_finished(self) -> None:
        """Closed cases and sent emails are history. They stay in the tables, not in the state."""
        self.state = self._loaded = replace(
            self.state,
            cases=self.state.open_cases,
            emails=self.state.unsent,
            transfers=tuple(t for t in self.state.transfers if not t.placed),
        )


def _invoice_values(invoice: state.Invoice) -> dict[str, Any]:
    return {"lines": LINES.dump_python(invoice.lines, mode="json")}


def _case_values(case: state.Case) -> dict[str, Any]:
    question = QUESTION.dump_python(case.question, mode="json") if case.question else None
    return {"data": CASE_DATA.dump(case.data), "question": question}


def _email_values(email: state.Email) -> dict[str, Any]:
    return {"blocks": BLOCKS.dump_python(email.blocks, mode="json")}


def post(
    session: Session, customer_id: UUID, what: Happening, *, key: str, real_now: datetime
) -> bool:
    """Save an event. False if this one was saved before, so nothing is ever acted on twice."""
    statement = (
        insert(models.Event)
        .values(
            id=uuid4(),
            key=key,
            customer_id=customer_id,
            what=dump_happening(what),
            saved_at=real_now,
        )
        .on_conflict_do_nothing(index_elements=["key"])
        .returning(models.Event.seq)
    )
    return session.execute(statement).scalar() is not None
