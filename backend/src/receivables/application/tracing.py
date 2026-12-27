"""Everything that was done for one case: what happened, what was asked of the outside world,
which model looked at what, and what that cost."""

from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel, TypeAdapter
from sqlalchemy import select
from sqlalchemy.orm import Session

from receivables.application.ports import ModelCall
from receivables.db.models import Case, Effect, Email, Event

# US dollars for a million tokens, in and out, on the paid tier (checked on 26 December 2026).
_PRICES: Mapping[str, tuple[float, float]] = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
}
_EVENTS = {
    "InvoiceSeen": "Stripe reported a change",
    "MoneyArrived": "Money arrived",
    "MailArrived": "An email arrived",
    "MailRead": "The email was read and checked",
    "MailBounced": "An email came back",
    "Investigated": "The investigation was checked",
    "EmailWritten": "An email was drafted",
    "EmailSent": "An email went out",
    "EmailOvertaken": "An email was held back",
    "InvoiceReplaced": "Stripe replaced the invoice",
    "OrderNumberAdded": "Stripe added the order number",
    "MoneyPlaced": "Stripe put the money on the invoice",
    "WorkFailed": "A piece of work failed",
    "Decided": "You decided",
    "OfferAccepted": "The customer agreed to the plan",
}
_WORK = {
    "ReadMail": "Read their email",
    "WriteEmail": "Write an email",
    "SendEmail": "Send the email",
    "Investigate": "Look through the records",
    "ReplaceInvoice": "Replace the invoice in Stripe",
    "AddOrderNumber": "Add the order number in Stripe",
    "PlaceMoney": "Put the money on the invoice in Stripe",
    "ConfirmPaid": "Mark the invoice as paid in Stripe",
}
_CALLS = TypeAdapter(list[ModelCall])


class Call(BaseModel):
    model: str
    what: str
    seconds: float
    tokens_in: int
    tokens_out: int
    looked_at: list[str]


class TraceStep(BaseModel):
    at: datetime
    is_work: bool  # something the agent did, rather than something that happened
    title: str
    seconds: float | None
    attempts: int
    problem: str
    calls: list[Call]


class Trace(BaseModel):
    steps: list[TraceStep]
    model_calls: int
    tokens_in: int
    tokens_out: int
    dollars: float


def trace_of(session: Session, case: Case) -> Trace:
    """Events and work carry the ids of what they're about, so nothing extra has to be stored."""
    ids = _related(session, case)
    since = case.opened_at - timedelta(days=1)
    events = [
        row
        for row in session.scalars(
            select(Event).where(Event.customer_id == case.customer_id).order_by(Event.seq)
        )
        if ids & set(_ids_in(row.what))
    ]
    work = [
        row
        for row in session.scalars(
            select(Effect)
            .where(Effect.customer_id == case.customer_id, Effect.asked_at >= since)
            .order_by(Effect.seq)
        )
        if ids & set(_ids_in(row.work))
    ]
    steps = [_event(row) for row in events] + [_work(row) for row in work]
    steps.sort(key=lambda step: step.at)
    calls = [call for step in steps for call in step.calls]
    return Trace(
        steps=steps,
        model_calls=len(calls),
        tokens_in=sum(call.tokens_in for call in calls),
        tokens_out=sum(call.tokens_out for call in calls),
        dollars=sum(map(_price, calls)),
    )


def emails_about(session: Session, case_id: UUID) -> Sequence[Email]:
    """What was written for this case. One email can be about two."""
    return session.scalars(select(Email).where(Email.case_ids.any_() == case_id)).all()


def _related(session: Session, case: Case) -> set[str]:
    """The case itself, the email that opened it, and the emails written for it."""
    about = {str(case.id), *(str(email.id) for email in emails_about(session, case.id))}
    for name in ("message_id", "email_id", "transfer_id"):
        if case.data.get(name):
            about.add(str(case.data[name]))
    return about


def _ids_in(value: Any) -> Iterator[str]:
    """The ids of cases, emails and messages anywhere in a stored event or piece of work."""
    if isinstance(value, dict):
        for name, inner in value.items():
            if name in ("case_id", "email_id", "message_id", "transfer_id") and inner:
                yield str(inner)
            else:
                yield from _ids_in(inner)


def _event(row: Event) -> TraceStep:
    kind = row.what["type"]
    return TraceStep(
        at=row.saved_at,
        is_work=False,
        title=_EVENTS.get(kind, kind),
        seconds=None,
        attempts=1,
        problem=row.problem or "",
        calls=[],
    )


def _work(row: Effect) -> TraceStep:
    took = None
    if row.done_at and row.first_tried_at:
        took = (row.done_at - row.first_tried_at).total_seconds()
    calls = _CALLS.validate_python(row.trace or [])
    return TraceStep(
        at=row.first_tried_at or row.done_at or row.asked_at,
        is_work=True,
        title=_WORK.get(row.kind, row.kind),
        seconds=took,
        attempts=row.attempts,
        problem=row.problem or "",
        calls=[
            Call(
                model=call.model,
                what=call.what,
                seconds=call.seconds,
                tokens_in=call.tokens_in,
                tokens_out=call.tokens_out,
                looked_at=list(call.looked_at),
            )
            for call in calls
        ],
    )


def _price(call: Call) -> float:
    into, out = _PRICES.get(call.model, (0.0, 0.0))
    return (call.tokens_in * into + call.tokens_out * out) / 1_000_000
