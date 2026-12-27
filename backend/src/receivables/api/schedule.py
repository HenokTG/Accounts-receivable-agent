"""Runs the agent from inside the app, so a local copy needs no outside scheduler.

A full run happens every so often. While the owner has the app open, there's also a quick look
once a minute, so an email that has just arrived is answered while they watch. With nobody there,
nothing runs in between, and a free database can go to sleep.
"""

import logging
from collections.abc import Callable
from datetime import timedelta
from threading import Event, Thread
from time import monotonic

from sqlalchemy import func, select

from receivables.api.deps import Presence
from receivables.application.runs import look_quickly, run_agent
from receivables.application.services import Services
from receivables.db.models import Run

log = logging.getLogger(__name__)

QUICK_LOOK_SECONDS = 60
_STILL_HERE_SECONDS = 90
_STEP_SECONDS = 5


class Schedule:
    def __init__(self, services: Services, every: timedelta, presence: Presence) -> None:
        self._services = services
        self._every = every
        self._presence = presence
        self._stop = Event()
        self._thread = Thread(target=self._keep_running, name="schedule", daemon=True)

    def start(self) -> None:
        if self._every:
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def _keep_running(self) -> None:
        """The database is only asked for the last run once. After that, this thread knows."""
        next_run = monotonic() + self._first_wait()
        next_look = monotonic() + QUICK_LOOK_SECONDS
        while not self._stop.wait(_STEP_SECONDS):
            if monotonic() >= next_run:
                self._safely(lambda: run_agent(self._services, "schedule"))
                next_run = monotonic() + self._every.total_seconds()
                next_look = monotonic() + QUICK_LOOK_SECONDS
            elif monotonic() >= next_look and self._presence.is_here(_STILL_HERE_SECONDS):
                self._safely(lambda: look_quickly(self._services))
                next_look = monotonic() + QUICK_LOOK_SECONDS

    def _safely(self, what: Callable[[], object]) -> None:
        try:
            what()
        except Exception:  # one bad run must not end the schedule
            log.exception("the scheduled run failed")

    def _first_wait(self) -> float:
        """Counts from the last run, so restarting the app doesn't cause extra ones."""
        try:
            with self._services.sessions() as session:
                last = session.scalar(select(func.max(Run.started_at)))
        except Exception:  # the database may still be starting
            log.exception("could not read the last run")
            return 30
        if last is None:
            return self._every.total_seconds()
        return max(5.0, (last + self._every - self._services.real_now()).total_seconds())
