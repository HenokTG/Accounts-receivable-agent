"""Everything a use case needs, passed in explicitly so tests can swap any part."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Engine
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from receivables.application.ports import Billing, LanguageModel, Mailbox, TimeLog
from receivables.db.models import Agency
from receivables.domain.kinds import Area
from receivables.domain.rules import PlanLimits, Rules, SendingHours


class NotFound(Exception):
    """There is no such thing, or not any more."""


@dataclass(frozen=True)
class Delivery:
    """Where email may really go. By default, nowhere."""

    redirect_to: str | None = None
    allowed: frozenset[str] = frozenset()
    anyone: bool = False
    owner: str | None = None

    def address_for(self, wanted: str) -> str | None:
        """The address to use, or None if this one isn't on the approved list."""
        if self.redirect_to:
            return self.redirect_to
        return wanted if self.anyone or wanted.lower() in self.allowed else None


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Services:
    engine: Engine
    sessions: sessionmaker[Session]
    billing: Billing
    mailbox: Mailbox
    time_log: TimeLog
    model: LanguageModel
    templates: LanguageModel
    delivery: Delivery = field(default_factory=Delivery)
    app_url: str = "http://localhost:8000"
    real_now: Callable[[], datetime] = _utc_now

    def now(self) -> datetime:
        """The agent's time. In a demo its clock can run ahead of the real one."""
        with self.sessions() as session:
            return self.real_now() + clock_ahead(get_agency(session))


def get_agency(session: Session) -> Agency:
    agency = session.get(Agency, 1)
    if agency is None:
        session.execute(insert(Agency).values(id=1).on_conflict_do_nothing())
        agency = session.get_one(Agency, 1)
    return agency


def clock_ahead(agency: Agency) -> timedelta:
    return timedelta(seconds=agency.clock_ahead_seconds)


def local_day(agency: Agency, moment: datetime) -> date:
    return moment.astimezone(ZoneInfo(agency.timezone)).date()


def rules_of(agency: Agency) -> Rules:
    first, second, ask_why = agency.reminder_days
    return Rules(
        trust={Area(area): int(level) for area, level in agency.trust.items()},
        ask_above_cents=agency.ask_above_cents,
        plans=PlanLimits(
            agency.plan_payments,
            agency.plan_first_percent,
            agency.plan_days,
            agency.plan_above_cents,
        ),
        reminder_days=(first, second, ask_why),
        early_check_above_cents=agency.early_check_above_cents,
        hours=SendingHours(
            agency.timezone, agency.sending_opens, agency.sending_closes, agency.working_days_only
        ),
    )
