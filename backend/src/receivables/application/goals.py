"""The cash goal: how likely it is, what the agent will do about it, and which decisions help."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from receivables.application.books import Books, load
from receivables.application.services import (
    NotFound,
    Services,
    clock_ahead,
    get_agency,
    local_day,
    rules_of,
)
from receivables.application.worker import take_waiting
from receivables.db.models import Agency, Goal, Note
from receivables.db.models import Invoice as InvoiceRow
from receivables.domain.calendar import format_day
from receivables.domain.desk import NotPossible
from receivables.domain.events import GoalApproved
from receivables.domain.forecast import (
    Estimate,
    Seen,
    Situation,
    chance_of,
    collect_by,
    estimate,
    estimate_after_yes,
    last_useful_day,
)
from receivables.domain.kinds import Actor, InvoiceStatus
from receivables.domain.money import format_money
from receivables.domain.next_step import BECAUSE, for_goal
from receivables.domain.state import Case, Customer

UNLIKELY = 0.25  # below this, the owner hears that it looks out of reach


# Setting and approving


def set_goal(services: Services, cents: int, needed_on: date) -> UUID:
    """Suggests a plan for the new goal. The one before it ends."""
    with services.sessions.begin() as session:
        agency = get_agency(session)
        now = services.real_now() + clock_ahead(agency)
        today = local_day(agency, now)
        by = collect_by(needed_on)
        if by < today:
            raise NotPossible(
                f"Stripe takes about two working days to pay out, so {format_day(needed_on)} "
                "is too soon for new payments to help."
            )
        for old in session.scalars(select(Goal).where(Goal.ended_at.is_(None))):
            old.ended_at = now
        goal = Goal(id=uuid4(), cents=cents, needed_on=needed_on, collect_by=by, created_at=now)
        session.add(goal)
        return goal.id


def approve_goal(services: Services, goal_id: UUID) -> list[UUID]:
    """The plan starts: nobody waits for the next step of the routine. Returns the customers."""
    with services.sessions.begin() as session:
        goal = session.get(Goal, goal_id, with_for_update=True)
        if goal is None or goal.ended_at:
            raise NotFound
        if goal.approved_at:
            return []
        agency = get_agency(session)
        now = services.real_now() + clock_ahead(agency)
        goal.approved_at = now
        amount, by = format_money(goal.cents), format_day(goal.collect_by)
        session.add(
            Note(
                at=now,
                actor=Actor.OWNER,
                title=f"You approved the plan to collect {amount} by {by}",
            )
        )
        waiting = _customers_with_open_invoices(session)
        for customer_id in waiting:
            books = Books.open(session, customer_id, rules_of(agency), now)
            take_waiting(services, session, books)
            books.happen(GoalApproved(goal.collect_by), services.real_now())
            books.save()
        return waiting


def end_goal(services: Services, goal_id: UUID) -> None:
    with services.sessions.begin() as session:
        goal = session.get(Goal, goal_id)
        if goal is None:
            raise NotFound
        goal.ended_at = goal.ended_at or services.real_now() + clock_ahead(get_agency(session))


def _customers_with_open_invoices(session: Session) -> list[UUID]:
    query = select(InvoiceRow.customer_id).where(InvoiceRow.status == InvoiceStatus.OPEN)
    return sorted(set(session.scalars(query)))


# Where it stands


@dataclass(frozen=True)
class Outlook:
    """Everything a screen needs to know about a goal, worked out fresh each time."""

    goal: Goal
    today: date
    paid_cents: int
    chance: float
    customers: Mapping[UUID, Customer]
    estimates: Mapping[UUID, Estimate]  # by invoice

    @property
    def still_needed(self) -> int:
        return max(0, self.goal.cents - self.paid_cents)

    @property
    def is_reached(self) -> bool:
        return self.still_needed == 0

    @property
    def most_possible(self) -> int:
        """If everything that can still arrive in time does."""
        return self.paid_cents + sum(e.cents for e in self.estimates.values() if e.percent)

    def after_yes(self, customer: Customer, case: Case) -> tuple[Estimate, Estimate, float] | None:
        """What approving this case's question would do to its invoice and to the goal."""
        found: tuple[Estimate, Estimate, float] | None = None
        for invoice_id in case.invoice_ids:
            before = self.estimates.get(invoice_id)
            if before is None:
                continue
            invoice = next(i for i in customer.invoices if i.id == invoice_id)
            after = estimate_after_yes(
                customer, invoice, case, today=self.today, by=self.goal.collect_by
            )
            changed = {**self.estimates, invoice_id: after}
            chance = chance_of(self.still_needed, changed.values())
            if found is None or chance > found[2]:
                found = before, after, chance
        return found


def outlook(session: Session, agency: Agency, today: date) -> Outlook | None:
    goal = session.scalars(select(Goal).where(Goal.ended_at.is_(None))).first()
    if goal is None:
        return None
    customers = load(session, _customers_with_open_invoices(session))
    started = local_day(agency, goal.created_at)
    paid = session.scalar(
        select(func.coalesce(func.sum(InvoiceRow.cents), 0)).where(
            InvoiceRow.status == InvoiceStatus.PAID,
            InvoiceRow.paid_on >= started,
            InvoiceRow.paid_on <= last_useful_day(goal.needed_on),
        )
    )
    estimates = {
        invoice.id: estimate(
            customer, invoice, today=today, by=goal.collect_by, learned=learned_by(agency)
        )
        for customer in customers.values()
        for invoice in customer.open_invoices
    }
    paid_cents = int(paid or 0)
    needed = goal.cents - paid_cents
    in_time = estimates.values() if today <= goal.collect_by else ()
    return Outlook(goal, today, paid_cents, chance_of(needed, in_time), customers, estimates)


def learned_by(agency: Agency) -> dict[Situation, Seen]:
    return {Situation(name): Seen(**seen) for name, seen in agency.learned.items()}


# The plan, in words


@dataclass(frozen=True)
class PlanLine:
    customer_id: UUID
    customer_name: str
    invoice_ids: tuple[UUID, ...]
    cents: int  # what could arrive in time
    percent: int
    because: str
    next_step: str


def plan_lines(found: Outlook) -> list[PlanLine]:
    """One line for each customer who could help, the largest amount first."""
    lines: list[PlanLine] = []
    for customer in found.customers.values():
        useful = [i for i in customer.open_invoices if found.estimates[i.id].percent]
        if useful:
            estimates = [found.estimates[invoice.id] for invoice in useful]
            least = min(estimates, key=lambda one: one.percent)
            lines.append(
                PlanLine(
                    customer.id,
                    customer.name,
                    tuple(invoice.id for invoice in useful),
                    sum(one.cents for one in estimates),
                    least.percent,
                    BECAUSE[least.situation],
                    for_goal(customer, useful, found.today),
                )
            )
    return sorted(lines, key=lambda line: -line.cents)


# Watching it


def watch_goal(services: Services) -> str | None:
    """Ends a goal whose day has come, and warns early. Returns what the owner should hear."""
    with services.sessions.begin() as session:
        agency = get_agency(session)
        now = services.real_now() + clock_ahead(agency)
        today = local_day(agency, now)
        found = outlook(session, agency, today)
        if found is None:
            return None
        goal, amount = found.goal, format_money(found.goal.cents)
        session.refresh(goal, with_for_update=True)  # two runs at once must not both report it
        if goal.ended_at:
            return None
        paid = format_money(found.paid_cents)
        if found.is_reached and goal.reached_at is None:
            goal.reached_at = now
            title = f"You have the {amount} you needed"
            detail = f"{paid} came in for {format_day(goal.needed_on)}."
            session.add(Note(at=now, actor=Actor.AGENT, title=title, detail=detail))
        if today > goal.needed_on:
            goal.ended_at = now
            if not found.is_reached:
                title = f"Your goal was missed: {paid} of {amount} came in time"
                session.add(Note(at=now, actor=Actor.AGENT, title=title))
            return None
        warning = warning_about(found)
        if warning and goal.warned_on is None:
            goal.warned_on = today
            title = "Your goal looks hard to reach"
            session.add(Note(at=now, actor=Actor.AGENT, title=title, detail=warning))
        return warning


def shortfall(found: Outlook) -> str | None:
    """When even the best case isn't enough."""
    if found.is_reached or found.most_possible >= found.goal.cents:
        return None
    missing = format_money(found.goal.cents - found.most_possible)
    return f"Even if every open payment arrives in time, you’d be {missing} short."


def warning_about(found: Outlook) -> str | None:
    if short := shortfall(found):
        return short
    if not found.is_reached and found.chance < UNLIKELY:
        return (
            f"The chance is only {round(found.chance * 100)}%, so it’s worth having another plan."
        )
    return None
