"""When the agent may ask for more freedom. Quick clicks don't count, and one correction resets."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

APPROVALS_NEEDED = 10
OVER_AT_LEAST = timedelta(days=14)
TOO_FAST_SECONDS = 4.0


@dataclass(frozen=True)
class PastDecision:
    at: datetime
    unchanged: bool
    seconds: float  # how long the owner looked at the card


@dataclass(frozen=True)
class Streak:
    approvals: int
    since: datetime | None
    ready: bool


def streak(decisions: Iterable[PastDecision]) -> Streak:
    """Approvals in a row without a change, counted back from the latest decision."""
    counted: list[datetime] = []
    for decision in sorted(decisions, key=lambda past: past.at, reverse=True):
        if not decision.unchanged:
            break
        if decision.seconds >= TOO_FAST_SECONDS:
            counted.append(decision.at)
    if not counted:
        return Streak(0, None, ready=False)
    long_enough = counted[0] - counted[-1] >= OVER_AT_LEAST
    ready = len(counted) >= APPROVALS_NEEDED and long_enough
    return Streak(len(counted), counted[-1], ready)
