"""The tables. Business rules live in `domain`; here are the guarantees they rely on:

- each outside event is stored once (`events.key`),
- each piece of work has one idempotency key (`effects.id`),
- one open case of each kind per subject, and one open promise per invoice,
- when an invoice is replaced, the new total plus the credit equals the old total.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, ClassVar

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from receivables.domain.forecast import Situation
from receivables.domain.instructions import InstructionKind
from receivables.domain.kinds import (
    Actor,
    Area,
    CaseKind,
    CaseState,
    Choice,
    Direction,
    EmailState,
    InvoiceStatus,
    Outcome,
    PromiseStatus,
    Purpose,
    QuestionKind,
    RecordKind,
    Tone,
)

_KINDS: tuple[type[StrEnum], ...] = (
    Actor,
    Area,
    CaseKind,
    CaseState,
    Choice,
    Direction,
    EmailState,
    InstructionKind,
    InvoiceStatus,
    Outcome,
    PromiseStatus,
    Purpose,
    QuestionKind,
    RecordKind,
    Situation,
    Tone,
)


def _enum(kind: type[StrEnum]) -> Enum:
    """Enums are stored as readable text with a CHECK constraint, so adding a value stays easy."""
    return Enum(
        kind,
        native_enum=False,
        create_constraint=True,
        length=32,
        name=kind.__name__.lower(),
        values_callable=lambda members: [member.value for member in members],
    )


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map: ClassVar[dict[Any, Any]] = {
        datetime: DateTime(timezone=True),
        Decimal: Numeric(8, 2),
        dict[str, Any]: JSONB,
        list[dict[str, Any]]: JSONB,
        list[uuid.UUID]: ARRAY(Uuid),
        list[int]: ARRAY(BigInteger),
        list[str]: ARRAY(Text),
        **{kind: _enum(kind) for kind in _KINDS},
    }


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


def _of_customer() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("customers.id"), index=True)


# What the engine knows about a customer. The columns have the names of the fields in
# `domain.state`, so loading and saving needs no translation.


class Customer(Base):
    """The row that is locked while the engine thinks about this customer."""

    __tablename__ = "customers"

    id: Mapped[uuid.UUID] = _id()
    external_id: Mapped[str] = mapped_column(String(120), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(320))
    known_emails: Mapped[list[str]] = mapped_column(default=list)
    billed_email: Mapped[str | None] = mapped_column(String(320))  # the last one seen in Stripe
    reply: Mapped[dict[str, Any] | None]
    unread: Mapped[list[uuid.UUID]] = mapped_column(default=list)
    wrote_on: Mapped[date | None]
    hold_until: Mapped[date | None]
    hold_reason: Mapped[str] = mapped_column(Text, default="")
    got_stuck: Mapped[bool] = mapped_column(default=False)
    wake_at: Mapped[datetime | None] = mapped_column(index=True)
    # Real time: one piece of work at a time, and a crashed worker lets go by itself.
    busy_until: Mapped[datetime | None]


class Invoice(Base):
    __tablename__ = "invoices"

    id: Mapped[uuid.UUID] = _id()
    customer_id: Mapped[uuid.UUID] = _of_customer()
    external_id: Mapped[str] = mapped_column(String(120), unique=True)
    number: Mapped[str] = mapped_column(String(60))
    description: Mapped[str] = mapped_column(Text)
    cents: Mapped[int] = mapped_column(BigInteger)
    paid_cents: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    issued_on: Mapped[date]
    due_on: Mapped[date]
    late_since: Mapped[date]
    status: Mapped[InvoiceStatus] = mapped_column(index=True)
    lines: Mapped[list[dict[str, Any]]]
    pay_url: Mapped[str | None] = mapped_column(Text)
    pdf_url: Mapped[str | None] = mapped_column(Text)
    order_number: Mapped[str] = mapped_column(String(80))
    paid_on: Mapped[date | None]
    replaces: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("invoices.id"))
    reminders: Mapped[int]
    written_on: Mapped[date | None]
    checked_early: Mapped[bool]
    replacing: Mapped[bool]
    hold_until: Mapped[date | None]
    hold_reason: Mapped[str] = mapped_column(Text)

    @property
    def owed(self) -> int:
        return self.cents - self.paid_cents if self.status is InvoiceStatus.OPEN else 0


class Promise(Base):
    __tablename__ = "promises"
    __table_args__ = (
        Index(
            "uq_promises_open", "invoice_id", unique=True, postgresql_where=text("status = 'open'")
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    customer_id: Mapped[uuid.UUID] = _of_customer()
    invoice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoices.id"), index=True)
    day: Mapped[date]
    quote: Mapped[str] = mapped_column(Text)
    status: Mapped[PromiseStatus]


class Transfer(Base):
    """Money that arrived by bank."""

    __tablename__ = "transfers"

    id: Mapped[uuid.UUID] = _id()
    customer_id: Mapped[uuid.UUID] = _of_customer()
    external_id: Mapped[str] = mapped_column(String(120), unique=True)
    cents: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    reference: Mapped[str] = mapped_column(Text)
    arrived_on: Mapped[date]
    chosen: Mapped[list[uuid.UUID]]
    placed: Mapped[bool]


class Case(Base):
    __tablename__ = "cases"
    __table_args__ = (
        Index(
            "uq_cases_open",
            "kind",
            "subject_id",
            unique=True,
            postgresql_where=text("state <> 'closed'"),
        ),
        CheckConstraint("state = 'closed' OR wake_at IS NOT NULL", name="has_a_next_look"),
    )

    id: Mapped[uuid.UUID] = _id()
    customer_id: Mapped[uuid.UUID] = _of_customer()
    kind: Mapped[CaseKind]
    subject_id: Mapped[uuid.UUID]
    state: Mapped[CaseState] = mapped_column(index=True)
    data: Mapped[dict[str, Any]]
    opened_at: Mapped[datetime]
    invoice_ids: Mapped[list[uuid.UUID]]
    version: Mapped[int]
    workflow: Mapped[int]
    wake_at: Mapped[datetime | None]
    question: Mapped[dict[str, Any] | None]
    outcome: Mapped[Outcome | None]
    changed_at: Mapped[datetime]


class Email(Base):
    """An email to a customer, from the first draft to the moment it's sent."""

    __tablename__ = "emails"

    id: Mapped[uuid.UUID] = _id()
    customer_id: Mapped[uuid.UUID] = _of_customer()
    purpose: Mapped[Purpose]
    area: Mapped[Area]
    subject: Mapped[str] = mapped_column(Text)
    blocks: Mapped[list[dict[str, Any]]]
    why: Mapped[str] = mapped_column(Text)
    state: Mapped[EmailState] = mapped_column(index=True)
    answers: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("messages.id"))
    said: Mapped[str] = mapped_column(Text)
    case_ids: Mapped[list[uuid.UUID]]
    takes_step: Mapped[list[uuid.UUID]]
    step: Mapped[int]
    approved: Mapped[bool]
    send_after: Mapped[datetime | None]
    text: Mapped[str] = mapped_column(Text)
    # Filled in by the worker, not by the engine.
    body: Mapped[str] = mapped_column(Text, default="")
    written_by: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime]


# What happened, and what has to be done


class Event(Base):
    """Saved before anyone acts on it, and handled in order."""

    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_waiting", "customer_id", "seq", postgresql_where=text("done_at IS NULL")),
    )

    seq: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    id: Mapped[uuid.UUID] = mapped_column(unique=True, default=uuid.uuid4)
    key: Mapped[str] = mapped_column(Text, unique=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"))
    what: Mapped[dict[str, Any]]
    saved_at: Mapped[datetime]
    done_at: Mapped[datetime | None]
    problem: Mapped[str | None] = mapped_column(Text)


class Effect(Base):
    """Work for the outside world, saved together with the decision that asked for it."""

    __tablename__ = "effects"
    __table_args__ = (
        Index("ix_effects_waiting", "customer_id", "seq", postgresql_where=text("done_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = _id()
    seq: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True)
    customer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("customers.id"))
    event_id: Mapped[uuid.UUID]
    kind: Mapped[str] = mapped_column(String(40))
    work: Mapped[dict[str, Any]]
    asked_at: Mapped[datetime]
    not_before: Mapped[datetime | None]
    # These use the real clock, not the demo one, because they are about the network.
    attempts: Mapped[int] = mapped_column(default=0)
    first_tried_at: Mapped[datetime | None]
    try_after: Mapped[datetime | None]
    done_at: Mapped[datetime | None]
    problem: Mapped[str | None] = mapped_column(Text)
    trace: Mapped[list[dict[str, Any]] | None]  # each model call: which, how long, how many tokens


class Replacement(Base):
    """One invoice made way for others. The database checks the sum as well."""

    __tablename__ = "replacements"
    __table_args__ = (CheckConstraint("new_cents + credit_cents = old_cents", name="adds_up"),)

    id: Mapped[uuid.UUID] = _id()
    old_invoice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoices.id"), unique=True)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id"))
    old_cents: Mapped[int] = mapped_column(BigInteger)
    new_cents: Mapped[int] = mapped_column(BigInteger)
    credit_cents: Mapped[int] = mapped_column(BigInteger)
    at: Mapped[datetime]


class Message(Base):
    """An email that really went out or came in."""

    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = _id()
    customer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customers.id"), index=True)
    direction: Mapped[Direction]
    external_id: Mapped[str] = mapped_column(String(400), unique=True)
    thread_id: Mapped[str] = mapped_column(String(400), index=True)
    address: Mapped[str] = mapped_column(String(400))  # the other side: who wrote, or who got it
    subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime]
    email_id: Mapped[uuid.UUID | None]
    summary: Mapped[str] = mapped_column(Text, default="")
    reading: Mapped[dict[str, Any] | None]


class Record(Base):
    """A copy of something that can settle a dispute. Each one belongs to one customer."""

    __tablename__ = "records"
    __table_args__ = (
        UniqueConstraint("customer_id", "ref"),
        UniqueConstraint("customer_id", "kind", "source_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    customer_id: Mapped[uuid.UUID] = _of_customer()
    ref: Mapped[str] = mapped_column(String(12))
    kind: Mapped[RecordKind]
    source_id: Mapped[str] = mapped_column(String(400))
    day: Mapped[date]
    title: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text, default="")
    task: Mapped[str] = mapped_column(Text, default="")
    hours: Mapped[Decimal | None]
    person: Mapped[str] = mapped_column(Text, default="")
    from_customer: Mapped[bool] = mapped_column(default=False)
    private_note: Mapped[str] = mapped_column(Text, default="")


# The owner


class Decision(Base):
    """Who decided what, on which version of the case, and how long they looked at it."""

    __tablename__ = "decisions"

    id: Mapped[uuid.UUID] = _id()
    customer_id: Mapped[uuid.UUID] = _of_customer()
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id"), index=True)
    case_version: Mapped[int]
    kind: Mapped[QuestionKind]
    choice: Mapped[Choice]
    area: Mapped[Area | None] = mapped_column(index=True)
    unchanged: Mapped[bool]
    cents: Mapped[int | None] = mapped_column(BigInteger)
    said: Mapped[str] = mapped_column(Text)
    seconds: Mapped[float]
    at: Mapped[datetime]


class Goal(Base):
    """Money the owner needs by a day."""

    __tablename__ = "goals"

    id: Mapped[uuid.UUID] = _id()
    cents: Mapped[int] = mapped_column(BigInteger)
    needed_on: Mapped[date]
    collect_by: Mapped[date]
    created_at: Mapped[datetime]
    approved_at: Mapped[datetime | None]
    warned_on: Mapped[date | None]
    reached_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


class Instruction(Base):
    __tablename__ = "instructions"

    id: Mapped[uuid.UUID] = _id()
    text: Mapped[str] = mapped_column(Text)
    kind: Mapped[InstructionKind]
    summary: Mapped[str] = mapped_column(Text)
    target_id: Mapped[uuid.UUID | None]
    until: Mapped[date | None]
    cents: Mapped[int | None] = mapped_column(BigInteger)
    tone: Mapped[Tone | None]
    created_at: Mapped[datetime]
    applied_at: Mapped[datetime | None]
    dismissed_at: Mapped[datetime | None]


class PlanLink(Base):
    """The customer's own page for a payment plan. Nobody can guess its address."""

    __tablename__ = "plan_links"

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[uuid.UUID] = _of_customer()
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id"), unique=True)
    created_at: Mapped[datetime]


class Note(Base):
    """What happened and why, in words the owner can read."""

    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    at: Mapped[datetime] = mapped_column(index=True)
    actor: Mapped[Actor]
    title: Mapped[str] = mapped_column(Text)
    detail: Mapped[str] = mapped_column(Text, default="")
    customer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("customers.id"), index=True)
    case_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    invoice_ids: Mapped[list[uuid.UUID]] = mapped_column(default=list)
    message_id: Mapped[uuid.UUID | None]
    email_id: Mapped[uuid.UUID | None]


class Sample(Base):
    """A guess about one invoice, checked a week later. This is how the chances learn."""

    __tablename__ = "samples"
    __table_args__ = (UniqueConstraint("invoice_id", "day"),)

    id: Mapped[uuid.UUID] = _id()
    invoice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoices.id"))
    situation: Mapped[Situation]
    day: Mapped[date]
    paid: Mapped[bool | None]


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[uuid.UUID] = _id()
    trigger: Mapped[str] = mapped_column(String(40))
    started_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)
    finished_at: Mapped[datetime | None]
    counts: Mapped[dict[str, Any] | None]
    problems: Mapped[str] = mapped_column(Text, default="")


def _trust() -> dict[str, Any]:
    return {area.value: 1 for area in Area}


class Agency(Base):
    """The one agency this version serves, and how it wants the agent to behave."""

    __tablename__ = "agency"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    name: Mapped[str] = mapped_column(String(120), default="Fernhill Studio")
    timezone: Mapped[str] = mapped_column(String(60), default="America/New_York")
    paused: Mapped[bool] = mapped_column(default=False)
    trust: Mapped[dict[str, Any]] = mapped_column(default=_trust)
    ask_above_cents: Mapped[int] = mapped_column(BigInteger, default=1_000_000)
    reminder_days: Mapped[list[int]] = mapped_column(default=lambda: [1, 8, 15])
    early_check_above_cents: Mapped[int] = mapped_column(BigInteger, default=500_000)
    plan_payments: Mapped[int] = mapped_column(default=3)
    plan_first_percent: Mapped[int] = mapped_column(default=40)
    plan_days: Mapped[int] = mapped_column(default=90)
    plan_above_cents: Mapped[int] = mapped_column(BigInteger, default=750_000)
    tone: Mapped[Tone] = mapped_column(default=Tone.WARM)
    sending_opens: Mapped[int] = mapped_column(default=9)
    sending_closes: Mapped[int] = mapped_column(default=17)
    working_days_only: Mapped[bool] = mapped_column(default=True)
    last_seen_at: Mapped[datetime | None]
    # How far each service has been read, in real time. Nothing from before the start counts.
    started_at: Mapped[datetime | None]
    mail_checked_at: Mapped[datetime | None]
    money_checked_at: Mapped[datetime | None]
    time_checked_at: Mapped[datetime | None]
    digest_at: Mapped[datetime | None]
    learned: Mapped[dict[str, Any]] = mapped_column(default=dict)
    # Demo only: how far the agent's clock is ahead of the real one, and where the story is.
    clock_ahead_seconds: Mapped[int] = mapped_column(BigInteger, default=0)
    demo_monday: Mapped[date | None]
    demo_step: Mapped[int] = mapped_column(default=0)


# Stand-ins for the outside services, used when a key is missing


class StandIn(Base):
    """A pretend invoice, transfer or time entry, or money that paid an invoice."""

    __tablename__ = "stand_ins"

    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)
    seq: Mapped[int] = mapped_column(BigInteger, Identity())
    data: Mapped[dict[str, Any]]


class StandInMail(Base):
    __tablename__ = "stand_in_mail"

    id: Mapped[str] = mapped_column(String(400), primary_key=True)
    key: Mapped[str | None] = mapped_column(String(200), unique=True)
    thread_id: Mapped[str] = mapped_column(String(400), index=True)
    direction: Mapped[Direction]
    address: Mapped[str] = mapped_column(String(400))
    subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime]
    copied: Mapped[bool] = mapped_column(default=False)  # the agent was only in cc
