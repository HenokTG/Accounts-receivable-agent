"""What the model says a reply means, and the checks its answer must pass before anyone acts."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from pydantic import BaseModel, Field

from receivables.domain.calendar import days_meant_by
from receivables.domain.kinds import PointKind

MAX_PROMISE_DAYS = 45
MAX_WAIT_DAYS = 21
# With several open invoices, acting on the wrong one would be worse than asking.
_MUST_NAME_ONE = (PointKind.DISPUTE, PointKind.COMPLAINT, PointKind.SPLIT)
# Every email says "If you'd rather talk to a person, just say so." That sentence may be quoted.
WANTS_A_PERSON = re.compile(
    r"\b(?:speak|talk|chat)(?:ing)? (?:to|with) "
    r"(?:an? (?:(?:real|actual|live) )?(?:person|human)\b(?!, just say so)"
    r"|some(?:one|body)\b(?! (?:in|on|from|at) (?:our|my)\b))"
    r"|\b(?:can|could|may) (?:i|we) (?:speak|talk) (?:to|with)\b(?! (?:my|our)\b)"
    r"|\b(?:real|actual|live) (?:person|human)\b"
    r"|\bhuman (?:being|representative|colleague)\b"
    r"|\b(?:call|phone|ring) me\b|\bgive (?:me|us) a (?:call|ring)\b",
    re.IGNORECASE,
)


class ReadPoint(BaseModel):
    """One thing the customer says. The descriptions are part of the prompt."""

    kind: PointKind
    invoice_numbers: list[str] = Field(
        default_factory=list,
        description="The invoices this is about. Empty if the customer means all of them",
    )
    quote: str = Field(description="The exact sentence from the email that says this")
    day_words: str = Field(
        default="", description="The day exactly as the customer wrote it, or empty"
    )
    day: str = Field(default="", description="That day as YYYY-MM-DD, or empty")
    contact_email: str = Field(
        default="", description="Only for wrong_person: the address the customer gave, or empty"
    )
    order_number: str = Field(
        default="", description="Only for order_number: the number the customer gave, or empty"
    )


class ReplyReading(BaseModel):
    summary: str = Field(description="One plain sentence telling the owner what the customer said")
    sure: bool = Field(description="False if a careful person would want to double-check")
    points: list[ReadPoint]


@dataclass(frozen=True)
class InvoiceRef:
    id: UUID
    number: str


@dataclass(frozen=True)
class Point:
    """One thing a customer said, in a form that code can act on."""

    kind: PointKind
    invoice_ids: tuple[UUID, ...]
    quote: str
    day: date | None = None
    contact: str = ""
    order_number: str = ""


@dataclass(frozen=True)
class CheckedReading:
    summary: str
    points: tuple[Point, ...]
    problems: tuple[str, ...] = ()


def _plain(text: str) -> str:
    text = text.translate(
        str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-"})
    )
    return re.sub(r"\s+", " ", text).strip(" \"'").lower()


def _check_day(point: ReadPoint, said_on: date) -> tuple[date | None, str | None]:
    """The day the customer named, if the model and plain code agree on it."""
    if not point.day_words.strip():
        return None, None
    possible = days_meant_by(point.day_words, said_on)
    if not possible:
        return None, None  # too vague to act on, so the agent asks for a day instead of guessing
    try:
        day: date | None = date.fromisoformat(point.day)
    except ValueError:
        day = max(possible) if len(possible) == 1 else None
    if day is None or day not in possible:
        return None, f"The date read from “{point.day_words}” doesn’t match the calendar"
    return day, None


def check_reading(
    reading: ReplyReading, *, reply: str, invoices: Sequence[InvoiceRef], said_on: date
) -> CheckedReading:
    """Turn the model's answer into points that are safe to act on.

    Any problem means the whole reply goes to the owner. Nothing is half-applied.
    """
    known = {ref.number.upper(): ref.id for ref in invoices}
    text = _plain(reply)
    checked: list[Point] = []
    problems: list[str] = []
    if not reading.sure:
        problems.append("I wasn’t sure what this reply means")

    for point in reading.points:
        if len(_plain(point.quote)) < 3 or _plain(point.quote) not in text:
            problems.append("Part of my reading didn’t quote the customer’s own words")
            continue
        numbers = [number.strip().upper() for number in point.invoice_numbers if number.strip()]
        if any(number not in known for number in numbers):
            problems.append("The reply was linked to an invoice this customer doesn’t have open")
            continue
        if not numbers and len(known) > 1 and point.kind in _MUST_NAME_ONE:
            problems.append("I couldn’t tell which invoice they mean")
            continue
        ids = tuple(dict.fromkeys(known[number] for number in numbers)) or tuple(known.values())

        day: date | None = None
        if point.kind in (PointKind.PROMISE, PointKind.WAIT):
            day, problem = _check_day(point, said_on)
            limit = MAX_PROMISE_DAYS if point.kind is PointKind.PROMISE else MAX_WAIT_DAYS
            if problem is None and day and (day < said_on or (day - said_on).days > limit):
                problem = f"The day given is in the past or more than {limit} days away"
            if problem is None and day is None and point.kind is PointKind.WAIT:
                problem = "The customer asked for time but didn’t say how long"
            if problem:
                problems.append(problem)
                continue
        contact = point.contact_email.strip().lower() if _is_wrong_person(point) else ""
        if contact and ("@" not in contact or contact not in reply.lower()):
            problems.append("The new contact’s address isn’t in the reply")
            continue
        number = point.order_number.strip() if point.kind is PointKind.ORDER_NUMBER else ""
        if number and not _is_order_number(number, reply):
            problems.append("The order number isn’t in the reply")
            continue
        checked.append(Point(point.kind, ids, point.quote.strip(), day, contact, number))

    wish = _wish_for_a_person(reply)
    if wish and not any(point.kind is PointKind.PERSON for point in checked):
        checked.append(Point(PointKind.PERSON, tuple(known.values()), wish))
    points, clash = _without_contradictions(checked)
    if clash:
        problems.append(clash)
    why = tuple(f"{problem}." for problem in dict.fromkeys(problems))
    return CheckedReading(reading.summary.strip(), points, why)


def _wish_for_a_person(reply: str) -> str:
    """We promise a person to anyone who asks, so this doesn't depend on the model alone."""
    own_words = re.sub(r"(?m)^\s*>.*$", "", reply)
    sentences = re.split(r"(?<=[.!?])\s+|\n+", own_words)
    return next((s.strip() for s in sentences if WANTS_A_PERSON.search(s)), "")


def _is_wrong_person(point: ReadPoint) -> bool:
    return point.kind is PointKind.WRONG_PERSON


def _is_order_number(number: str, reply: str) -> bool:
    return (
        len(number) <= 40
        and any(character.isdigit() for character in number)
        and number.lower() in reply.lower()
    )


def _without_contradictions(points: Sequence[Point]) -> tuple[tuple[Point, ...], str | None]:
    def about(kind: PointKind) -> set[UUID]:
        return {i for point in points if point.kind is kind for i in point.invoice_ids}

    # "Half on Friday, the rest next month" is a wish to pay in parts, not a promise to pay it all.
    in_parts = about(PointKind.INSTALMENTS)
    kept = tuple(
        point
        for point in points
        if not (point.kind is PointKind.PROMISE and in_parts & set(point.invoice_ids))
    )
    promised = {i for p in kept if p.kind is PointKind.PROMISE for i in p.invoice_ids}
    if promised & (about(PointKind.DISPUTE) | about(PointKind.COMPLAINT)):
        return kept, "The same invoice came back as both promised and disputed"
    return kept, None
