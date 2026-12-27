"""What the owner lets the agent do, and when. Set in one place and checked by code, never by AI."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from receivables.domain.calendar import is_working_day
from receivables.domain.kinds import Area
from receivables.domain.money import format_money

SUGGESTS, WITHIN_LIMITS, ALONE = 1, 2, 3
# Instalments and explanations never go further than "within limits". Credits aren't in this list
# at all: they always need the owner.
HIGHEST_LEVEL: Mapping[Area, int] = {
    Area.REMINDERS: ALONE,
    Area.ANSWERS: ALONE,
    Area.EXPLANATIONS: WITHIN_LIMITS,
    Area.INSTALMENTS: WITHIN_LIMITS,
}
REMINDER_DAYS = (1, 8, 15)  # days late: first reminder, second reminder, then we ask why


@dataclass(frozen=True)
class SendingHours:
    timezone: str = "America/New_York"
    opens: int = 9
    closes: int = 17
    working_days_only: bool = True

    def next_opening(self, now: datetime) -> datetime:
        """Now if emails may go out, otherwise the next moment they may."""
        local = now.astimezone(ZoneInfo(self.timezone))
        while True:
            open_day = is_working_day(local.date()) or not self.working_days_only
            if open_day and local.hour < self.opens:
                return local.replace(hour=self.opens, minute=0, second=0, microsecond=0)
            if open_day and local.hour < self.closes:
                return local
            local = self.morning(local.date() + timedelta(days=1), hour=0)

    def morning(self, day: date, *, hour: int | None = None) -> datetime:
        opens = self.opens if hour is None else hour
        return datetime.combine(day, time(opens), tzinfo=ZoneInfo(self.timezone))


@dataclass(frozen=True)
class PlanLimits:
    """The payment plans the agent may agree to."""

    most_payments: int = 3
    least_first_percent: int = 40
    most_days: int = 90
    largest_invoice_cents: int = 750_000


def _everything_asks() -> dict[Area, int]:
    return dict.fromkeys(Area, SUGGESTS)


@dataclass(frozen=True)
class Rules:
    trust: Mapping[Area, int] = field(default_factory=_everything_asks)
    ask_above_cents: int = 1_000_000
    plans: PlanLimits = PlanLimits()
    reminder_days: tuple[int, int, int] = REMINDER_DAYS
    early_check_above_cents: int = 500_000
    hours: SendingHours = SendingHours()

    def today(self, now: datetime) -> date:
        return now.astimezone(ZoneInfo(self.hours.timezone)).date()

    def why_ask(self, area: Area, covers_cents: int) -> str | None:
        """Why the owner has to see this email first, or None if the agent may just send it."""
        level = min(self.trust.get(area, SUGGESTS), HIGHEST_LEVEL[area])
        if level == SUGGESTS:
            return "You approve every one of these for now."
        if level == WITHIN_LIMITS and covers_cents > self.ask_above_cents:
            covers, limit = format_money(covers_cents), format_money(self.ask_above_cents)
            return f"It covers {covers}, which is above your {limit} limit."
        return None
