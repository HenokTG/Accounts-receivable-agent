"""The first screen: the goal, the decisions that matter most, and what the agent did."""

from datetime import date, datetime, timedelta
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from receivables.api.views.cases import CaseView, waiting_for_owner
from receivables.api.views.settings import AreaView, area_views
from receivables.api.views.shared import NoteView, note_views
from receivables.application.goals import Outlook, outlook, plan_lines, warning_about
from receivables.application.health import Shift, alarms
from receivables.application.services import Services, get_agency, local_day
from receivables.db.models import Agency, Invoice, Note, Run
from receivables.domain.kinds import InvoiceStatus

_MOST_NEWS = 40
_FIRST_LOOK = timedelta(days=7)


class TotalView(BaseModel):
    cents: int
    count: int


class PlanLineView(BaseModel):
    """One customer who could help with the goal, and what the agent does about it."""

    customer_id: UUID
    customer_name: str
    cents: int
    percent: int
    because: str
    next_step: str


class GoalView(BaseModel):
    id: UUID
    cents: int
    needed_on: date
    collect_by: date
    approved: bool
    paid_cents: int
    still_needed_cents: int
    percent: int
    reached: bool
    warning: str | None
    plan: list[PlanLineView]


class LastRun(BaseModel):
    started_at: datetime
    finished_at: datetime | None
    problems: str


class TodayView(BaseModel):
    now: datetime
    paused: bool
    has_invoices: bool
    goal: GoalView | None
    decisions: list[CaseView]
    open: TotalView
    late: TotalView
    waiting_for_you: TotalView
    seen_until: datetime | None
    news: list[NoteView]
    trust_offers: list[AreaView]
    alarms: list[str]
    last_run: LastRun | None


def today_view(services: Services, session: Session, now: datetime, shift: Shift) -> TodayView:
    agency = get_agency(session)
    today = local_day(agency, now)
    found = outlook(session, agency, today)
    waiting = [view for view, _ in waiting_for_owner(session, today, found)]
    open_ones = session.scalars(select(Invoice).where(Invoice.status == InvoiceStatus.OPEN)).all()
    held = {invoice.id: invoice.owed_cents for view in waiting for invoice in view.invoices}
    last = session.scalars(select(Run).order_by(Run.started_at.desc()).limit(1)).first()
    return TodayView(
        now=now,
        paused=agency.paused,
        has_invoices=session.scalar(select(Invoice.id).limit(1)) is not None,
        goal=_goal(found) if found else None,
        decisions=waiting,
        open=_total([invoice.owed for invoice in open_ones]),
        late=_total([invoice.owed for invoice in open_ones if invoice.late_since < today]),
        waiting_for_you=TotalView(cents=sum(held.values()), count=len(waiting)),
        seen_until=agency.last_seen_at,
        news=note_views(session, _news(session, agency, now)),
        trust_offers=[area for area in area_views(session, agency) if area.ready],
        alarms=alarms(services, session, shift),
        last_run=LastRun(
            started_at=last.started_at, finished_at=last.finished_at, problems=last.problems
        )
        if last
        else None,
    )


def _total(amounts: list[int]) -> TotalView:
    return TotalView(cents=sum(amounts), count=len(amounts))


def _news(session: Session, agency: Agency, now: datetime) -> list[Note]:
    since = agency.last_seen_at or now - _FIRST_LOOK
    query = select(Note).where(Note.at > since).order_by(Note.id.desc()).limit(_MOST_NEWS)
    return list(session.scalars(query))


def _goal(found: Outlook) -> GoalView:
    goal = found.goal
    return GoalView(
        id=goal.id,
        cents=goal.cents,
        needed_on=goal.needed_on,
        collect_by=goal.collect_by,
        approved=goal.approved_at is not None,
        paid_cents=found.paid_cents,
        still_needed_cents=found.still_needed,
        percent=round(found.chance * 100),
        reached=found.is_reached,
        warning=warning_about(found),
        plan=[
            PlanLineView(
                customer_id=line.customer_id,
                customer_name=line.customer_name,
                cents=line.cents,
                percent=line.percent,
                because=line.because,
                next_step=line.next_step,
            )
            for line in plan_lines(found)
        ],
    )
