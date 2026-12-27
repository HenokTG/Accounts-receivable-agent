"""The web API: who may call it, and the main paths through it."""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient

from receivables.adapters.stripe_billing import StripeBilling
from receivables.api import schedule
from receivables.api.app import create_app
from receivables.api.auth import MOST_FAILURES
from receivables.api.deps import Presence
from receivables.api.schedule import Schedule
from receivables.application.ports import ServiceRefused, ServiceUnavailable
from receivables.application.services import Services
from receivables.config import Settings
from tests.adapters.test_stripe_billing import SECRET, alert, sign
from tests.agency import ATLAS, World

PASSWORD = "a long test password"
OPEN_TO_EVERYONE = {
    ("GET", "/healthz"),
    ("GET", "/api/session"),
    ("POST", "/api/session"),
    ("DELETE", "/api/session"),
    ("GET", "/api/plans/{token}"),  # the token can't be guessed
    ("POST", "/api/plans/{token}/accept"),
    ("GET", "/api/pay/{external_id}"),  # the pretend payment page
    ("POST", "/api/pay/{external_id}"),
    ("POST", "/api/cron/run"),  # checks its own token
    ("POST", "/api/webhooks/stripe"),  # checks Stripe's signature
}


def make_settings(**changes: Any) -> Settings:
    values: dict[str, Any] = {"owner_password": PASSWORD, "cron_secret": "cron", "web_dir": "none"}
    return Settings(_env_file=None, run_every_minutes=0, **values | changes)  # type: ignore[call-arg]


@pytest.fixture
def client(free: World) -> TestClient:
    return TestClient(create_app(make_settings(), free.services))


@pytest.fixture
def owner(client: TestClient) -> TestClient:
    assert client.post("/api/session", json={"password": PASSWORD}).status_code == 204
    return client


# Who may come in


def test_every_other_route_needs_the_owner(client: TestClient) -> None:
    routes = {
        (method.upper(), path)
        for path, methods in client.get("/api/openapi.json").json()["paths"].items()
        for method in methods
    }
    assert routes >= OPEN_TO_EVERYONE
    private = routes - OPEN_TO_EVERYONE
    assert len(private) >= 23
    for method, path in private:
        address = path.replace("{", "").replace("}", "")
        assert client.request(method, address, json={}).status_code == 401, (method, path)


def test_signing_in_and_out(client: TestClient) -> None:
    assert client.get("/api/session").json()["signed_in"] is False
    answer = client.post("/api/session", json={"password": PASSWORD})
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert client.get("/api/today").status_code == 200
    client.delete("/api/session")
    assert client.get("/api/today").status_code == 401


def test_a_made_up_cookie_is_refused(client: TestClient) -> None:
    client.cookies.set("session", "b3duZXI.made-up")
    assert client.get("/api/today").status_code == 401


def test_guessing_the_password_is_slowed_down(client: TestClient) -> None:
    for _ in range(MOST_FAILURES):
        assert client.post("/api/session", json={"password": "guess"}).status_code == 401
    assert client.post("/api/session", json={"password": PASSWORD}).status_code == 429


def test_the_cookie_is_https_only_when_hosted(world: World) -> None:
    app = create_app(make_settings(app_url="https://agent.example"), world.services)
    answer = TestClient(app).post("/api/session", json={"password": PASSWORD})
    assert "secure" in answer.headers["set-cookie"].lower()


@pytest.mark.parametrize(("token", "status"), [("cron", 200), ("wrong", 401), ("", 401)])
def test_only_the_scheduler_can_start_a_run_from_outside(
    client: TestClient, token: str, status: int
) -> None:
    headers = {"Authorization": f"Bearer {token}"}
    assert client.post("/api/cron/run", headers=headers).status_code == status


def test_without_a_cron_secret_nobody_can(world: World) -> None:
    client = TestClient(create_app(make_settings(cron_secret=None), world.services))
    assert client.post("/api/cron/run", headers={"Authorization": "Bearer "}).status_code == 401


def test_stripe_alerts_are_checked_and_handled_once(free: World) -> None:
    class Stripe(StripeBilling):
        """Signed alerts like Stripe's, about the invoices of the pretend one."""

        def invoice(self, external_id: str) -> Any:
            return free.billing.invoice(external_id)

    number = free.bill(late=1)
    free.run()
    invoice = free.billed(number)
    free.pays(number, alert=False)
    client = TestClient(
        create_app(make_settings(), replace(free.services, billing=Stripe("sk_test_x", SECRET)))
    )
    about = {"object": "invoice", "id": invoice.external_id, "due_date": 1, "status": "paid"}
    payload = alert("invoice.paid", about)

    def deliver(signature: str) -> Any:
        headers = {"Stripe-Signature": signature}
        return client.post("/api/webhooks/stripe", content=payload, headers=headers)

    assert deliver("t=1,v1=forged").status_code == 400
    assert free.invoices[number].status == "open"
    assert deliver(sign(payload)).json() == {"new": True}
    assert free.invoices[number].status == "paid"
    assert deliver(sign(payload)).json() == {"new": False}
    # With a real Stripe there is no pretend payment page.
    assert client.get(f"/api/pay/{invoice.external_id}").status_code == 404


# The owner's week


def play(owner: TestClient, *titles: str) -> None:
    for title in titles:
        assert owner.get("/api/demo").json()["next"]["title"].startswith(title)
        assert owner.post("/api/demo/next").status_code == 204


def set_the_goal(owner: TestClient) -> None:
    assert owner.post("/api/demo/start").status_code == 204
    wish = owner.post("/api/instructions", json={"text": "I need $12,000 next Wednesday"}).json()
    assert wish["applied_at"] is None
    owner.post(f"/api/instructions/{wish['id']}/confirm", json={"apply": True})
    goal = owner.get("/api/today").json()["goal"]
    assert (goal["cents"], goal["approved"]) == (1_200_000, False)
    assert owner.post(f"/api/goals/{goal['id']}/approve").status_code == 204


def test_the_week_through_the_api(owner: TestClient) -> None:
    assert owner.get("/api/today").json()["has_invoices"] is False
    set_the_goal(owner)
    play(owner, "Monday", "Tuesday morning", "Tuesday afternoon", "Wednesday")
    today = owner.get("/api/today").json()
    [card] = today["decisions"]
    question = card["question"]
    assert (card["customer_name"], card["facts"]["credit_cents"]) == (ATLAS, 40_000)
    assert (question["lift"]["goal_before_percent"], question["lift"]["goal_after_percent"]) == (
        27,
        72,
    )
    # Every record behind the suggestion is there to look at.
    refs = {ref for finding in card["facts"]["findings"] for ref in finding["refs"]}
    assert refs <= {record["ref"] for record in card["facts"]["records"]}

    decision = {"version": card["version"], "choice": "approve", "seconds": 12}
    path = f"/api/cases/{card['id']}/decisions"
    assert owner.post(path, json=decision).status_code == 204
    assert owner.get("/api/today").json()["goal"]["percent"] == 72
    late = owner.post(path, json=decision)  # an old tab, or a second click
    assert late.status_code == 409
    assert late.json() == {"detail": "Something has just changed here, so please look again."}

    story = owner.get(f"/api/cases/{card['id']}").json()
    emails = [step["email"]["direction"] for step in story["timeline"] if step["email"]]
    assert set(emails) == {"in", "out"}
    assert story["trace"]["steps"]

    play(owner, "Thursday", "Friday")
    goal = owner.get("/api/today").json()["goal"]
    assert (goal["reached"], goal["paid_cents"]) == (True, 1_310_000)
    owner.post("/api/today/seen")
    assert owner.get("/api/today").json()["news"] == []


def test_a_customer_agrees_to_a_plan_and_pays(owner: TestClient, free: World) -> None:
    set_the_goal(owner)
    play(owner, "Monday", "Tuesday morning")
    owner.delete("/api/session")
    mail = next(mail for mail in free.sent if "/plan/" in mail.body)
    token = mail.body.split("/plan/")[1].split()[0]

    page = owner.get(f"/api/plans/{token}").json()
    assert page["can_agree"] is True
    assert [part["cents"] for part in page["offer"]["payments"]] == [300_000, 300_000]
    wrong = owner.post(f"/api/plans/{token}/accept", json={"offer_number": 9})
    assert wrong.status_code in {409, 422}
    for _ in range(2):  # a second click changes nothing
        answer = owner.post(
            f"/api/plans/{token}/accept", json={"offer_number": page["offer_number"]}
        )
        assert answer.status_code == 204
    page = owner.get(f"/api/plans/{token}").json()
    assert page["can_agree"] is False
    first, second = page["parts"]
    assert first["cents"] == second["cents"] == 300_000

    address = f"/api{first['pay_url'].split('8000')[1]}"
    assert owner.get(address).json()["outstanding_cents"] == 300_000
    assert owner.post(address).status_code == 204
    assert owner.get(address).json()["paid"] is True
    assert owner.get(f"/api/plans/{token}").json()["parts"][0]["paid"] is True
    assert owner.get("/api/plans/made-up").status_code == 404


def test_every_screen_opens_at_every_moment_of_the_week(owner: TestClient) -> None:
    set_the_goal(owner)
    while owner.get("/api/demo").json()["next"]:
        assert owner.get("/api/today").status_code == 200
        for case in owner.get("/api/cases").json():
            assert owner.get(f"/api/cases/{case['id']}").status_code == 200
        for customer in owner.get("/api/customers").json():
            assert owner.get(f"/api/customers/{customer['id']}").status_code == 200
        assert owner.get("/api/demo/conversations").status_code == 200
        owner.post("/api/demo/next")


def test_playing_a_customer(owner: TestClient, free: World) -> None:
    free.bill(late=1)
    owner.post("/api/runs")
    [talk] = [one for one in owner.get("/api/demo/conversations").json() if one["messages"]]
    [message] = talk["messages"]
    reply = {"message_id": message["id"], "text": "We’ll pay on Friday."}
    assert owner.post("/api/demo/reply", json=reply).status_code == 204
    news = [note["title"] for note in owner.get("/api/today").json()["news"]]
    assert "Noted a promise to pay on Friday 15 January" in news
    unknown = {**reply, "message_id": talk["customer_id"]}
    assert owner.post("/api/demo/reply", json=unknown).status_code == 404


# Settings, scopes and the clock


def test_settings(owner: TestClient) -> None:
    before = owner.get("/api/settings").json()["settings"]
    assert owner.put("/api/settings", json=before | {"tone": "direct"}).status_code == 204
    assert owner.get("/api/settings").json()["settings"]["tone"] == "direct"
    wrong = owner.put("/api/settings", json=before | {"reminder_days": [9, 3, 1]})
    assert wrong.status_code == 422


@pytest.mark.parametrize(
    ("name", "content", "status"),
    [
        (
            "scope.txt",
            b"Signed on 2 November 2026\n1. Design is $200 an hour\n2. Two rounds are included",
            200,
        ),
        ("scope.txt", b"\xff\xfe\x00", 422),
        ("scope.pdf", b"not a pdf at all", 422),
        ("scope.txt", b"", 422),
        ("scope.txt", b"word " * 500_000, 422),
    ],
)
def test_a_signed_scope(
    owner: TestClient, free: World, name: str, content: bytes, status: int
) -> None:
    free.bill(late=1)
    free.run()
    path = f"/api/customers/{free.customer().id}/scopes"
    answer = owner.post(path, files={"file": (name, content)})
    assert answer.status_code == status, answer.text
    if status == 200:
        assert answer.json() == {"clauses": 2}


def test_the_clock_moves_forward_only(owner: TestClient) -> None:
    before = owner.get("/api/session").json()["now"]
    assert owner.post("/api/demo/clock", json={"days": -3}).status_code == 422
    assert owner.post("/api/demo/clock", json={"days": 7}).status_code == 204
    after = owner.get("/api/session").json()
    assert after["now"] > before
    assert after["clock_moved"] is True


# When something is wrong


@pytest.mark.parametrize(
    ("problem", "status", "words"),
    [
        (ServiceUnavailable("Stripe is not answering"), 503, "Stripe is not answering. Try again"),
        (ServiceRefused("Stripe refused (no_such)"), 502, "Stripe refused (no_such)."),
    ],
)
def test_problems_outside_are_told_in_plain_words(
    owner: TestClient, free: World, problem: Exception, status: int, words: str
) -> None:
    def fail(_: object) -> None:
        raise problem

    free.billing.restart_demo = fail  # type: ignore[method-assign]
    answer = owner.post("/api/demo/start")
    assert answer.status_code == status
    assert answer.json()["detail"].startswith(words)


def test_what_is_not_possible_is_explained(owner: TestClient) -> None:
    tomorrow = (date(2027, 1, 11) + timedelta(days=1)).isoformat()
    answer = owner.post("/api/goals", json={"cents": 100_000, "needed_on": tomorrow})
    assert answer.status_code == 422
    assert "too soon" in answer.json()["detail"]


def test_the_web_app_is_served_with_safe_headers(world: World, tmp_path: Any) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<title>Agent</title>", encoding="utf-8")
    client = TestClient(create_app(make_settings(web_dir=tmp_path), world.services))
    for path in ("/", "/cases", "/../../etc/passwd"):
        answer = client.get(path)
        assert "<title>Agent</title>" in answer.text
        assert "frame-ancestors 'none'" in answer.headers["content-security-policy"]
    missing = client.get("/api/nothing-here")
    assert missing.status_code == 404
    assert json.loads(missing.text) == {"detail": "That doesn’t exist."}


# The schedule


@pytest.mark.parametrize("somebody_watches", [True, False])
def test_the_agent_works_by_itself(
    world: World, monkeypatch: pytest.MonkeyPatch, somebody_watches: bool
) -> None:
    runs, looks, enough = [], [], Event()

    def note(where: list[int], result: Callable[[], None]) -> Callable[..., None]:
        def happened(*_: object) -> None:
            where.append(1)
            enough.set() if len(runs) >= 2 else None
            result()

        return happened

    def fail() -> None:
        raise RuntimeError("one bad run must not end the schedule")

    monkeypatch.setattr(schedule, "run_agent", note(runs, fail))
    monkeypatch.setattr(schedule, "look_quickly", note(looks, lambda: None))
    monkeypatch.setattr(schedule, "_STEP_SECONDS", 0.01)
    monkeypatch.setattr(schedule, "QUICK_LOOK_SECONDS", 0.02)
    presence = Presence()
    if somebody_watches:
        presence.seen()
    services: Services = world.services
    clock = Schedule(services, timedelta(seconds=0.3), presence)
    clock.start()
    assert enough.wait(5)
    clock.stop()
    assert bool(looks) is somebody_watches
