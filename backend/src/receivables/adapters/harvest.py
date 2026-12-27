"""Harvest: where the team logs its hours. The agent only reads them.

Each entry names a client, a task, a day and the hours. The client's name in Harvest has to be the
customer's name in Stripe.
"""

from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

import httpx
from pydantic import BaseModel

from receivables.adapters.http import JsonApi
from receivables.application.ports import LoggedTime

_PER_PAGE = 2000


class _Named(BaseModel):
    id: int
    name: str


class _Entry(BaseModel):
    id: int
    spent_date: date
    hours: Decimal
    notes: str | None = None
    client: _Named
    task: _Named
    user: _Named


class _Entries(BaseModel):
    time_entries: list[_Entry]
    next_page: int | None = None


class _Made(BaseModel):
    id: int


class HarvestTimeLog:
    name = "harvest"

    def __init__(
        self,
        access_token: str,
        account_id: str,
        *,
        transport: httpx.BaseTransport | None = None,
        longest_wait: float = 15,
    ) -> None:
        self._api = JsonApi(
            "Harvest",
            "https://api.harvestapp.com/v2",
            {
                "Authorization": f"Bearer {access_token}",
                "Harvest-Account-Id": account_id,
                "User-Agent": "Receivables agent (https://example.com)",
            },
            transport=transport,
            longest_wait=longest_wait,  # it allows 100 requests in 15 seconds
        )

    def entries(self, since: date, until: date) -> Sequence[LoggedTime]:
        return [
            LoggedTime(
                external_id=str(entry.id),
                client=entry.client.name,
                task=entry.task.name,
                person=entry.user.name,
                day=entry.spent_date,
                hours=entry.hours,
                note=entry.notes or "",
            )
            for entry in self._all(since, until)
        ]

    def _all(self, since: date, until: date) -> Iterator[_Entry]:
        page: int | None = 1
        while page:
            params: dict[str, str | int] = {
                "from": since.isoformat(),
                "to": until.isoformat(),
                "page": page,
                "per_page": _PER_PAGE,
            }
            found = self._api.read(_Entries, self._api.ask("GET", "/time_entries", params=params))
            yield from found.time_entries
            page = found.next_page

    # Only for the demo

    def restart_demo(self, entries: Sequence[LoggedTime]) -> None:
        """Adds what is missing and never deletes anything."""
        if not entries:
            return
        days = [entry.day for entry in entries]
        there = {(e.client, e.task, e.day, e.hours) for e in self.entries(min(days), max(days))}
        missing = [e for e in entries if (e.client, e.task, e.day, e.hours) not in there]
        projects: dict[str, int] = {}
        tasks: dict[tuple[str, str], int] = {}
        for entry in missing:
            if entry.client not in projects:
                projects[entry.client] = self._project_for(entry.client)
            project = projects[entry.client]
            if (entry.client, entry.task) not in tasks:
                tasks[entry.client, entry.task] = self._task_in(project, entry.task)
            self._make(
                "/time_entries",
                {
                    "project_id": project,
                    "task_id": tasks[entry.client, entry.task],
                    "spent_date": entry.day.isoformat(),
                    "hours": float(entry.hours),
                    "notes": entry.note,
                },
            )

    def _project_for(self, client: str) -> int:
        client_id = self._find("/clients", "clients", client) or self._make(
            "/clients", {"name": client}
        )
        return self._find(
            "/projects", "projects", f"Work for {client}", client_id=client_id
        ) or self._make(
            "/projects",
            {
                "client_id": client_id,
                "name": f"Work for {client}",
                "is_billable": True,
                "bill_by": "none",
                "budget_by": "none",
            },
        )

    def _task_in(self, project_id: int, name: str) -> int:
        task_id = self._find("/tasks", "tasks", name) or self._make("/tasks", {"name": name})
        path = f"/projects/{project_id}/task_assignments"
        answer: dict[str, Any] = self._api.ask("GET", path).json()
        if all(one["task"]["id"] != task_id for one in answer["task_assignments"]):
            self._make(path, {"task_id": task_id})
        return task_id

    def _find(self, path: str, field: str, name: str, **params: int) -> int | None:
        answer: dict[str, Any] = self._api.ask("GET", path, params=params).json()
        return next((int(one["id"]) for one in answer[field] if one["name"] == name), None)

    def _make(self, path: str, what: Mapping[str, Any]) -> int:
        return self._api.read(_Made, self._api.ask("POST", path, json=what)).id
