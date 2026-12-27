"""How the owner steers the agent: settings, and requests typed in plain language."""

import logging
from collections.abc import Sequence
from typing import Annotated, Self
from uuid import UUID
from zoneinfo import available_timezones

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from receivables.application.books import Books
from receivables.application.goals import set_goal
from receivables.application.ports import (
    InstructionContext,
    ModelCall,
    ModelUnavailable,
    ServiceRefused,
    ServiceUnavailable,
)
from receivables.application.services import (
    NotFound,
    Services,
    clock_ahead,
    get_agency,
    local_day,
    rules_of,
)
from receivables.application.worker import take_waiting
from receivables.db.models import Agency, Customer, Email, Instruction, Invoice, Note
from receivables.domain.events import Happening, HoldChanged, RulesChanged
from receivables.domain.instructions import InstructionKind, Named, check_instruction
from receivables.domain.kinds import Actor, Area, EmailState, InvoiceStatus, Tone
from receivables.domain.rules import HIGHEST_LEVEL

log = logging.getLogger(__name__)

Cents = Annotated[int, Field(ge=0, le=100_000_000)]


class AgencySettings(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str = Field(min_length=1, max_length=120)
    timezone: str
    paused: bool
    trust: dict[Area, Annotated[int, Field(ge=1, le=3)]]
    ask_above_cents: Cents
    reminder_days: Annotated[list[int], Field(min_length=3, max_length=3)]
    early_check_above_cents: Cents
    plan_payments: int = Field(ge=2, le=3)
    plan_first_percent: int = Field(ge=20, le=90)
    plan_days: int = Field(ge=30, le=90)
    plan_above_cents: Cents
    tone: Tone
    sending_opens: int = Field(ge=0, le=23)
    sending_closes: int = Field(ge=1, le=24)
    working_days_only: bool

    @model_validator(mode="after")
    def _makes_sense(self) -> Self:
        if self.timezone not in available_timezones():
            raise ValueError("Unknown time zone")
        if self.sending_opens >= self.sending_closes:
            raise ValueError("Sending hours must end after they start")
        first, second, ask_why = self.reminder_days
        if not 1 <= first < second < ask_why <= 180:
            raise ValueError("Each reminder must come later than the one before it")
        for area, level in self.trust.items():
            if level > HIGHEST_LEVEL[area]:
                raise ValueError("That kind of decision can’t be given this much freedom")
        if set(self.trust) != set(Area):
            raise ValueError("Every kind of decision needs a level")
        return self


def update_settings(services: Services, wanted: AgencySettings) -> list[UUID]:
    """Returns the customers whose queued emails need another look."""
    with services.sessions.begin() as session:
        agency = get_agency(session)
        renamed, was_paused = agency.name != wanted.name, agency.paused
        for name, value in wanted.model_dump(mode="json").items():
            setattr(agency, name, value)
        agency.tone = wanted.tone
        session.flush()
        if wanted.paused != was_paused:
            title = "You paused the agent" if wanted.paused else "You started the agent again"
        else:
            title = "You changed the settings"
        now = services.real_now() + clock_ahead(agency)
        session.add(Note(at=now, actor=Actor.OWNER, title=title))
        waiting = select(Email.customer_id).where(Email.state == EmailState.READY)
        touched = sorted(set(session.scalars(waiting)))
        for customer_id in touched:
            _tell(services, session, agency, customer_id, [RulesChanged()])
    if renamed:
        use_agency_name(services)
    return touched


def _tell(
    services: Services,
    session: Session,
    agency: Agency,
    customer_id: UUID,
    what: Sequence[Happening],
) -> None:
    now = services.real_now() + clock_ahead(agency)
    books = Books.open(session, customer_id, rules_of(agency), now)
    take_waiting(services, session, books)
    for one in what:
        books.happen(one, services.real_now())
    books.save()


def use_agency_name(services: Services) -> None:
    """Show the agency's name as the sender. Not worth failing over if the mail service is down."""
    with services.sessions() as session:
        name = get_agency(session).name
    try:
        services.mailbox.set_sender_name(name)
    except (ServiceUnavailable, ServiceRefused) as error:
        log.warning("could not set the sender name: %s", error)


def mark_seen(services: Services) -> None:
    """The first screen shows what happened since this moment."""
    now = services.now()
    with services.sessions.begin() as session:
        get_agency(session).last_seen_at = now


# Requests in plain words


def propose_instruction(services: Services, text: str) -> UUID:
    """Say what the agent understood. Nothing changes until the owner confirms it."""
    now = services.now()
    with services.sessions() as session:
        today = local_day(get_agency(session), now)
        customers = [Named(c.id, c.name) for c in session.scalars(select(Customer))]
        open_ones = select(Invoice).where(Invoice.status == InvoiceStatus.OPEN)
        invoices = [Named(i.id, i.number) for i in session.scalars(open_ones)]
    context = InstructionContext(
        text=text,
        customers=tuple(customer.name for customer in customers),
        invoices=tuple(invoice.name for invoice in invoices),
        today=today,
    )
    calls: list[ModelCall] = []
    try:
        reading = services.model.read_instruction(context, calls.append)
    except ModelUnavailable as problem:
        log.warning("%s. Reading the request with plain rules instead", problem)
        reading = services.templates.read_instruction(context, calls.append)
    checked = check_instruction(reading, customers=customers, invoices=invoices, today=today)
    with services.sessions.begin() as session:
        instruction = Instruction(
            text=text,
            kind=checked.kind,
            summary=checked.summary,
            target_id=checked.target_id,
            until=checked.until,
            cents=checked.cents,
            tone=checked.tone,
            created_at=now,
        )
        session.add(instruction)
        session.flush()
        return instruction.id


def confirm_instruction(services: Services, instruction_id: UUID, *, apply: bool) -> list[UUID]:
    """Returns the customers it changed something for."""
    touched: list[UUID] = []
    with services.sessions.begin() as session:
        instruction = session.get(Instruction, instruction_id, with_for_update=True)
        if instruction is None:
            raise NotFound
        if instruction.applied_at or instruction.dismissed_at:
            return []
        agency = get_agency(session)
        now = services.real_now() + clock_ahead(agency)
        if not apply or instruction.kind is InstructionKind.NOT_SUPPORTED:
            instruction.dismissed_at = now
            return []
        instruction.applied_at = now
        reason = f"You asked: “{instruction.text}”"
        match instruction.kind:
            case InstructionKind.HOLD_CUSTOMER | InstructionKind.RESUME_CUSTOMER:
                customer = session.get_one(Customer, instruction.target_id)
                happened: list[Happening] = [HoldChanged(instruction.until, reason)]
                if instruction.kind is InstructionKind.RESUME_CUSTOMER:
                    held = select(Invoice.id).where(
                        Invoice.customer_id == customer.id, Invoice.hold_until.is_not(None)
                    )
                    happened = [HoldChanged(None)]
                    happened += [HoldChanged(None, invoice_id=i) for i in session.scalars(held)]
                _tell(services, session, agency, customer.id, happened)
                touched.append(customer.id)
            case InstructionKind.HOLD_INVOICE:
                invoice = session.get_one(Invoice, instruction.target_id)
                change = HoldChanged(instruction.until, reason, invoice.id)
                _tell(services, session, agency, invoice.customer_id, [change])
                touched.append(invoice.customer_id)
            case InstructionKind.SET_APPROVAL_LIMIT if instruction.cents is not None:
                agency.ask_above_cents = instruction.cents
            case InstructionKind.SET_TONE if instruction.tone:
                agency.tone = instruction.tone
        if not touched:
            title = f"You asked: {instruction.summary}"
            session.add(Note(at=now, actor=Actor.OWNER, title=title, detail=reason))
        goal = (instruction.cents, instruction.until)
        is_goal = instruction.kind is InstructionKind.SET_GOAL
    if is_goal and goal[0] and goal[1]:
        set_goal(services, goal[0], goal[1])
    return touched
