"""The three alarms that matter most, because each means that somebody may have been forgotten."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from receivables.application.services import Services, clock_ahead, get_agency
from receivables.db.models import Case, Effect, Run
from receivables.domain.kinds import CaseState

TOO_MANY_ATTEMPTS = 5
_FORGOTTEN = timedelta(days=1)
_CATCHING_UP = timedelta(minutes=5)


@dataclass(frozen=True)
class Shift:
    """How often this copy of the app runs the agent, and since when it has been awake."""

    every: timedelta
    began: datetime


def alarms(services: Services, session: Session, shift: Shift) -> list[str]:
    agency = get_agency(session)
    if agency.paused:
        return []
    real_now = services.real_now()
    found: list[str] = []
    failing = session.scalar(
        select(func.count()).where(Effect.done_at.is_(None), Effect.attempts >= TOO_MANY_ATTEMPTS)
    )
    if failing:
        what = "One piece of work has" if failing == 1 else f"{failing} pieces of work have"
        found.append(f"{what} failed {TOO_MANY_ATTEMPTS} times. I keep trying.")
    if real_now - shift.began < _CATCHING_UP:
        return found  # free hosts put the app to sleep, and it does what's overdue first
    overdue = real_now + clock_ahead(agency) - _FORGOTTEN
    forgotten = session.scalar(
        select(func.count()).where(Case.state != CaseState.CLOSED, Case.wake_at < overdue)
    )
    if forgotten:
        what = "One case" if forgotten == 1 else f"{forgotten} cases"
        found.append(f"{what} should have been looked at since yesterday.")
    last_run = session.scalar(select(func.max(Run.started_at)))
    if shift.every and last_run and last_run + 2 * shift.every < real_now:
        found.append("The hourly run hasn’t started when it should have.")
    return found
