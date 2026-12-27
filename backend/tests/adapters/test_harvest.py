"""Harvest's real request and response shapes, without the network."""

import json
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from itertools import count
from typing import Any

import httpx
import pytest

from receivables.adapters.harvest import HarvestTimeLog
from receivables.application.ports import LoggedTime, ServiceRefused, ServiceUnavailable

MONDAY, TUESDAY = date(2026, 12, 7), date(2026, 12, 8)
ENTRY = {
    "id": 7,
    "spent_date": "2026-12-07",
    "hours": 3.5,
    "notes": None,
    "client": {"id": 1, "name": "Atlas Freight", "currency": "USD"},
    "project": {"id": 2, "name": "Work for Atlas Freight"},
    "task": {"id": 3, "name": "Landing page"},
    "user": {"id": 4, "name": "Priya Shah"},
}


def time_log(answer: Callable[[httpx.Request], httpx.Response]) -> HarvestTimeLog:
    return HarvestTimeLog("token", "42", transport=httpx.MockTransport(answer), longest_wait=0.01)


def test_entries_come_from_every_page() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/time_entries"
        assert request.headers["Authorization"] == "Bearer token"
        assert request.headers["Harvest-Account-Id"] == "42"
        query = request.url.params
        assert (query["from"], query["to"]) == ("2026-12-07", "2026-12-08")
        page = int(query["page"])
        rows = [ENTRY | {"id": page, "notes": f"Page {page}"}]
        return httpx.Response(
            200, json={"time_entries": rows, "next_page": 2 if page == 1 else None}
        )

    first, second = time_log(answer).entries(MONDAY, TUESDAY)
    assert first == LoggedTime(
        "1", "Atlas Freight", "Landing page", "Priya Shah", MONDAY, Decimal("3.5"), "Page 1"
    )
    assert second.note == "Page 2"


@pytest.mark.parametrize(
    ("status", "error", "requests"),
    [(429, ServiceUnavailable, 3), (503, ServiceUnavailable, 3), (401, ServiceRefused, 1)],
)
def test_only_temporary_problems_are_retried(
    status: int, error: type[Exception], requests: int
) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, headers={"Retry-After": "15"}, text="secret details")

    with pytest.raises(error) as caught:
        time_log(answer).entries(MONDAY, TUESDAY)
    assert len(seen) == requests
    assert "secret details" not in str(caught.value)


def test_an_answer_in_another_shape_is_not_guessed_at() -> None:
    odd = httpx.Response(200, json={"time_entries": [{"id": 7}]})
    with pytest.raises(ServiceUnavailable, match="couldn’t read"):
        time_log(lambda _: odd).entries(MONDAY, TUESDAY)


class Account:
    """Just enough of Harvest to fill it twice."""

    def __init__(self) -> None:
        self._ids = count(100)
        self.made: list[tuple[str, dict[str, Any]]] = []
        self.rows: dict[str, list[dict[str, Any]]] = {
            "clients": [{"id": 1, "name": "Example client"}],
            "projects": [],
            "tasks": [{"id": 3, "name": "Landing page"}],
            "task_assignments": [],
            "time_entries": [],
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        kind = request.url.path.rsplit("/", 1)[1]
        if request.method == "GET":
            return httpx.Response(200, json={kind: self.rows[kind], "next_page": None})
        sent = json.loads(request.content)
        self.made.append((kind, sent))
        row = {"id": next(self._ids), **sent}
        if kind == "task_assignments":
            row["task"] = {"id": sent["task_id"]}
        if kind == "time_entries":
            names = {
                one["id"]: one["name"]
                for rows in self.rows.values()
                for one in rows
                if "name" in one
            }
            project = next(p for p in self.rows["projects"] if p["id"] == sent["project_id"])
            row |= {
                "client": {"id": 1, "name": names[project["client_id"]]},
                "task": {"id": 3, "name": names[sent["task_id"]]},
                "user": {"id": 4, "name": "Priya Shah"},
            }
        self.rows[kind].append(row)
        return httpx.Response(201, json=row)


def test_the_demos_hours_are_added_once() -> None:
    account = Account()
    hours = [
        LoggedTime("", "Atlas Freight", "Landing page", "", MONDAY, Decimal(4), "First draft"),
        LoggedTime("", "Atlas Freight", "Landing page", "", TUESDAY, Decimal("2.5"), ""),
        LoggedTime("", "Dune Hotels", "Photography", "", TUESDAY, Decimal(8), ""),
    ]
    log = time_log(account)
    log.restart_demo(hours)
    assert [kind for kind, _ in account.made] == [
        *("clients", "projects", "task_assignments", "time_entries", "time_entries"),
        *("clients", "projects", "tasks", "task_assignments", "time_entries"),
    ]
    account.made.clear()
    log.restart_demo(hours)
    assert account.made == []
    found = log.entries(MONDAY, TUESDAY)
    assert {(one.client, one.task, one.hours) for one in found} == {
        ("Atlas Freight", "Landing page", Decimal(4)),
        ("Atlas Freight", "Landing page", Decimal("2.5")),
        ("Dune Hotels", "Photography", Decimal(8)),
    }
