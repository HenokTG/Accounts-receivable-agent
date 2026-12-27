"""The hourly run: ask every service what is new, then do everything that is due."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import func, select

from receivables.application import digest, goals, intake, learning
from receivables.application.doing import perform
from receivables.application.ports import ServiceRefused, ServiceUnavailable
from receivables.application.services import Services, get_agency
from receivables.application.worker import settle, settle_all
from receivables.db.models import Run

log = logging.getLogger(__name__)


@dataclass
class RunReport:
    counts: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def run_agent(services: Services, trigger: str) -> RunReport:
    """Everything here can be repeated or overlap with another run without harm."""
    report = RunReport()
    with services.sessions.begin() as session:
        paused = get_agency(session).paused
        run = Run(trigger=trigger, started_at=services.real_now())
        session.add(run)
        session.flush()
        run_id = run.id
    if paused:
        report.problems.append("The agent is paused")
    else:
        _attempt(report, "invoices", lambda: intake.fetch_invoices(services))
        _attempt(report, "payments", lambda: intake.fetch_transfers(services))
        _attempt(report, "emails", lambda: intake.fetch_mail(services))
        _attempt(report, "hours", lambda: intake.fetch_time(services))
        report.counts.update(settle_all(services, perform))
        _attempt(report, "checked", lambda: learning.learn(services))
        goals.watch_goal(services)
        _attempt(report, "digest", lambda: digest.send_digest(services))
    with services.sessions.begin() as session:
        run = session.get(Run, run_id) or Run(id=run_id, trigger=trigger)
        run.finished_at = services.real_now()
        run.counts, run.problems = dict(report.counts), " ".join(report.problems)
    return report


def _attempt(report: RunReport, name: str, what: Callable[[], int]) -> None:
    """One service being away doesn't stop the others."""
    try:
        report.counts[name] = int(what())
    except (ServiceUnavailable, ServiceRefused) as problem:
        log.warning("%s: %s", name, problem)
        report.problems.append(f"{problem}.")


def look_quickly(services: Services) -> None:
    """While the owner has the app open: new emails, and whatever is due."""
    report = RunReport()
    _attempt(report, "emails", lambda: intake.fetch_mail(services))
    settle_all(services, perform)


def carry_on(services: Services, *customer_ids: UUID) -> None:
    """Do what follows from something that has just happened to these customers."""
    for customer_id in customer_ids:
        settle(services, customer_id, perform)


def last_run(services: Services) -> Run | None:
    with services.sessions() as session:
        newest = select(func.max(Run.started_at)).scalar_subquery()
        return session.scalars(select(Run).where(Run.started_at == newest)).first()
