"""AgentMail: the agent's own inbox. It sends from there and reads replies there."""

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field, field_validator

from receivables.adapters.http import JsonApi
from receivables.application.ports import (
    IncomingEmail,
    IncomingNotice,
    OutgoingEmail,
    SentEmail,
)

_SUSPICIOUS = {"spam", "blocked", "unauthenticated"}
_BLOCKED = (
    "AgentMail has blocked this address, because an email bounced or they unsubscribed. "
    "Please reach them another way"
)


class _Sent(BaseModel):
    message_id: str
    thread_id: str


class _Item(_Sent):
    labels: list[str]
    sender: str = Field(default="", alias="from")
    to: list[str] = Field(default_factory=list)
    cc: list[str] = Field(default_factory=list)

    @field_validator("to", "cc", mode="before")
    @classmethod
    def _always_a_list(cls, value: object) -> object:
        return [value] if isinstance(value, str) else value or []


class _Page(BaseModel):
    messages: list[_Item]
    next_page_token: str | None = None


class _Full(_Item):
    timestamp: datetime
    subject: str = ""
    text: str | None = None
    extracted_text: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)


def _explain(answer: httpx.Response) -> str | None:
    return _BLOCKED if '"message_rejected"' in answer.text else None


class AgentMailbox:
    name = "agentmail"

    def __init__(
        self,
        api_key: str,
        inbox: str,
        *,
        transport: httpx.BaseTransport | None = None,
        longest_wait: float = 4,
    ) -> None:
        self.address = inbox
        self._box = f"/{quote(inbox, safe='')}"
        self._api = JsonApi(
            "AgentMail",
            "https://api.agentmail.to/v0/inboxes",
            {"Authorization": f"Bearer {api_key}", "User-Agent": "http-client/1.0"},
            transport=transport,
            longest_wait=longest_wait,
            explain=_explain,
        )

    def send(self, email: OutgoingEmail, *, key: str, tried_before: bool = False) -> SentEmail:
        """AgentMail remembers a key for a day. The label lets us find the email after that."""
        if tried_before and (sent := self._find(key)):
            return sent
        body: dict[str, Any] = {
            "to": [email.to],
            "text": email.text,
            "html": email.html,
            "labels": [key],
        }
        if email.answers:
            path = f"{self._box}/messages/{quote(email.answers, safe='')}/reply"
        else:
            path = f"{self._box}/messages/send"
            body["subject"] = email.subject
        answer = self._api.ask("POST", path, json=body, headers={"Idempotency-Key": key})
        found = self._api.read(_Sent, answer)
        return SentEmail(found.message_id, found.thread_id)

    def _find(self, key: str) -> SentEmail | None:
        first = next(self._list({"labels": key, "limit": 1}), None)
        return SentEmail(first.message_id, first.thread_id) if first else None

    def received_since(self, since: datetime) -> Sequence[IncomingNotice]:
        # The default list hides mail the spam filter doubts, and that can include real customers.
        # It is fetched, then marked untrusted so the owner reads it instead of the model.
        found = self._list(
            {
                "after": since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),  # no "+00:00"
                "ascending": "true",
                "limit": 100,
                "include_spam": "true",
                "include_blocked": "true",
                "include_unauthenticated": "true",
            }
        )
        return [
            IncomingNotice(
                item.message_id, item.thread_id, item.sender, tuple(item.to), tuple(item.cc)
            )
            for item in found
            if "received" in item.labels
        ]

    def _list(self, params: dict[str, str | int]) -> Iterator[_Item]:
        while True:
            answer = self._api.ask("GET", f"{self._box}/messages", params=params)
            page = self._api.read(_Page, answer)
            yield from page.messages
            if not page.next_page_token:
                return
            params = {**params, "page_token": page.next_page_token}

    def read(self, external_id: str) -> IncomingEmail:
        path = f"{self._box}/messages/{quote(external_id, safe='')}"
        full = self._api.read(_Full, self._api.ask("GET", path))
        headers = {name.lower(): value.lower() for name, value in full.headers.items()}
        return IncomingEmail(
            external_id=full.message_id,
            subject=full.subject,
            text=(full.extracted_text or full.text or "").strip(),
            received_at=full.timestamp,
            trusted=not _SUSPICIOUS & set(full.labels),
            automatic=headers.get("auto-submitted", "no") != "no" or "x-autoreply" in headers,
        )

    def set_sender_name(self, name: str) -> None:
        self._api.ask("PATCH", self._box, json={"display_name": name})
