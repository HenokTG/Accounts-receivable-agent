"""AgentMail's real request and response shapes, without the network."""

import json
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from receivables.adapters.agentmail import AgentMailbox
from receivables.application.ports import (
    IncomingNotice,
    OutgoingEmail,
    ServiceRefused,
    ServiceUnavailable,
)

INBOX = "agent@agentmail.to"
NEW_YORK = ZoneInfo("America/New_York")
EMAIL = OutgoingEmail("payables@atlas.example", "Reminder", "Hi", "<p>Hi</p>")
SENT = httpx.Response(200, json={"message_id": "<out-1@mail>", "thread_id": "t-1"})


def mailbox(answer: Callable[[httpx.Request], httpx.Response]) -> AgentMailbox:
    return AgentMailbox("am_key", INBOX, transport=httpx.MockTransport(answer), longest_wait=0.01)


def test_a_new_email() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return SENT

    sent = mailbox(answer).send(EMAIL, key="5f0c")
    assert (sent.external_id, sent.thread_id) == ("<out-1@mail>", "t-1")
    [request] = seen
    assert request.url.raw_path == b"/v0/inboxes/agent%40agentmail.to/messages/send"
    assert request.headers["Idempotency-Key"] == "5f0c"
    assert request.headers["Authorization"] == "Bearer am_key"
    assert json.loads(request.content) == {
        "to": ["payables@atlas.example"],
        "subject": "Reminder",
        "text": "Hi",
        "html": "<p>Hi</p>",
        "labels": ["5f0c"],
    }


def test_an_answer_stays_in_the_customers_conversation() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path.endswith(b"/messages/%3Cin-1%40mail%3E/reply")
        assert "subject" not in json.loads(request.content)
        return SENT

    reply = OutgoingEmail(
        "payables@atlas.example", "Re: Reminder", "Hi", "<p>Hi</p>", "<in-1@mail>"
    )
    mailbox(answer).send(reply, key="5f0c")


def test_after_a_crash_it_looks_for_the_email_before_sending_again() -> None:
    """AgentMail forgets a key after a day, and a retry may come later than that."""
    seen: list[str] = []
    there = [{"message_id": "<out-1@mail>", "thread_id": "t-1", "labels": ["sent", "5f0c"]}]

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        if request.method == "GET":
            assert request.url.params["labels"] == "5f0c"
            return httpx.Response(200, json={"messages": there})
        return SENT

    assert mailbox(answer).send(EMAIL, key="5f0c", tried_before=True).thread_id == "t-1"
    assert seen == ["GET"]
    there.clear()
    mailbox(answer).send(EMAIL, key="5f0c", tried_before=True)
    assert seen == ["GET", "GET", "POST"]


def test_a_timeout_is_retried_with_the_same_key_and_content() -> None:
    seen: list[tuple[str, bytes]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.headers["Idempotency-Key"], request.content))
        if len(seen) == 1:
            raise httpx.ReadTimeout("too slow", request=request)
        return httpx.Response(503) if len(seen) == 2 else SENT

    mailbox(answer).send(EMAIL, key="5f0c")
    assert len(seen) == 3
    assert len(set(seen)) == 1


@pytest.mark.parametrize(
    ("status", "error", "requests"),
    [(503, ServiceUnavailable, 3), (429, ServiceUnavailable, 3), (403, ServiceRefused, 1)],
)
def test_only_temporary_problems_are_retried(
    status: int, error: type[Exception], requests: int
) -> None:
    count = 0

    def answer(request: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        return httpx.Response(status, json={"message": "secret details"})

    with pytest.raises(error) as caught:
        mailbox(answer).send(EMAIL, key="5f0c")
    assert count == requests
    assert "secret details" not in str(caught.value)


def test_a_blocked_address_is_explained_to_the_owner() -> None:
    """The answer AgentMail gives once someone has clicked "Unsubscribe" in Gmail."""
    refusal = {
        "name": "MessageRejectedError",
        "code": "message_rejected",
        "message": "Message rejected: Recipient(s) blocked: payables@atlas.example",
    }
    with pytest.raises(ServiceRefused, match="reach them another way"):
        mailbox(lambda _: httpx.Response(403, json=refusal)).send(EMAIL, key="5f0c")


def test_listing_follows_pages_and_includes_doubtful_mail() -> None:
    def item(message_id: str, *labels: str) -> dict[str, object]:
        return {
            "message_id": message_id,
            "thread_id": "t-1",
            "labels": list(labels),
            "from": "Dana <dana@atlas.example>",
            "to": [INBOX],
            "cc": "boss@atlas.example",
        }

    def answer(request: httpx.Request) -> httpx.Response:
        query = request.url.params
        assert query["include_spam"] == query["include_unauthenticated"] == "true"
        assert query["after"] == "2027-01-10T05:00:00Z"
        if "page_token" not in query:
            first = [item("in-1", "received"), item("out-1", "sent")]
            return httpx.Response(200, json={"messages": first, "next_page_token": "p2"})
        return httpx.Response(200, json={"messages": [item("in-2", "received", "spam")]})

    found = mailbox(answer).received_since(datetime(2027, 1, 10, tzinfo=NEW_YORK))
    people = ("Dana <dana@atlas.example>", (INBOX,), ("boss@atlas.example",))
    assert found == [
        IncomingNotice("in-1", "t-1", *people),
        IncomingNotice("in-2", "t-1", *people),
    ]


@pytest.mark.parametrize(
    ("labels", "headers", "trusted", "automatic"),
    [
        (["received"], {}, True, False),
        (["received", "unauthenticated"], {}, False, False),
        (["received", "spam"], {}, False, False),
        (["received"], {"Auto-Submitted": "auto-replied"}, True, True),
        (["received"], {"Auto-Submitted": "no"}, True, False),
    ],
)
def test_reading_one_email(
    labels: list[str], headers: dict[str, str], trusted: bool, automatic: bool
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "message_id": "in-1",
                "thread_id": "t-1",
                "labels": labels,
                "headers": headers,
                "timestamp": "2027-01-11T15:00:00Z",
                "subject": "Re: Reminder",
                "text": "We'll pay Friday.\n\n> On Monday you wrote",
                "extracted_text": "We'll pay Friday.",
            },
        )

    email = mailbox(answer).read("in-1")
    assert (email.text, email.trusted, email.automatic) == ("We'll pay Friday.", trusted, automatic)


def test_customers_see_the_agencys_name() -> None:
    seen: list[httpx.Request] = []
    mailbox(lambda request: seen.append(request) or httpx.Response(200, json={})).set_sender_name(
        "Fernhill Studio"
    )
    assert (seen[0].method, json.loads(seen[0].content)) == (
        "PATCH",
        {"display_name": "Fernhill Studio"},
    )
