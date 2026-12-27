"""Requests the owner types in plain language, turned into one of a few typed changes."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from receivables.domain.calendar import days_meant_by, format_day
from receivables.domain.kinds import Tone
from receivables.domain.money import format_money

UNTIL_TOLD = date(9999, 12, 31)


class InstructionKind(StrEnum):
    HOLD_CUSTOMER = "hold_customer"
    RESUME_CUSTOMER = "resume_customer"
    HOLD_INVOICE = "hold_invoice"
    SET_APPROVAL_LIMIT = "set_approval_limit"
    SET_TONE = "set_tone"
    SET_GOAL = "set_goal"
    NOT_SUPPORTED = "not_supported"


class InstructionReading(BaseModel):
    kind: InstructionKind
    customer_name: str = Field(default="", description="Copied exactly from the list, or empty")
    invoice_number: str = Field(default="", description="Copied exactly from the list, or empty")
    day_words: str = Field(
        default="", description="The day exactly as the owner wrote it, or empty"
    )
    day: str = Field(default="", description="That day as YYYY-MM-DD, or empty")
    dollars: int = Field(
        default=0, description="Only for set_approval_limit and set_goal: whole dollars"
    )
    tone: Tone | None = Field(default=None, description="Only for set_tone")


@dataclass(frozen=True)
class Named:
    id: UUID
    name: str


@dataclass(frozen=True)
class CheckedInstruction:
    """What will change if the owner says yes, or why nothing can."""

    kind: InstructionKind
    summary: str
    target_id: UUID | None = None
    until: date | None = None
    cents: int | None = None
    tone: Tone | None = None

    @property
    def understood(self) -> bool:
        return self.kind is not InstructionKind.NOT_SUPPORTED


def _refuse(why: str) -> CheckedInstruction:
    return CheckedInstruction(InstructionKind.NOT_SUPPORTED, why)


def _find(name: str, options: Sequence[Named]) -> Named | None:
    wanted = name.strip().lower()
    exact = [option for option in options if option.name.lower() == wanted]
    partial = [option for option in options if wanted and wanted in option.name.lower()]
    matches = exact or partial
    return matches[0] if len(matches) == 1 else None


def check_instruction(
    reading: InstructionReading,
    *,
    customers: Sequence[Named],
    invoices: Sequence[Named],
    today: date,
) -> CheckedInstruction:
    kind = reading.kind
    if kind is InstructionKind.NOT_SUPPORTED:
        return _refuse(
            "I can’t do that yet. I can pause or resume a customer, pause an invoice, "
            "work towards an amount you need, change your approval limit or change the tone."
        )
    if kind is InstructionKind.SET_APPROVAL_LIMIT:
        if not 0 < reading.dollars <= 1_000_000:
            return _refuse(
                "I couldn’t tell what the new limit should be. Try a whole dollar amount."
            )
        cents = reading.dollars * 100
        return CheckedInstruction(
            kind, f"Ask you before any email covering more than {format_money(cents)}", cents=cents
        )
    if kind is InstructionKind.SET_TONE:
        if reading.tone is None:
            return _refuse("I couldn’t tell which tone you want: warm, neutral or direct.")
        return CheckedInstruction(kind, f"Write emails in a {reading.tone} tone", tone=reading.tone)
    if kind is InstructionKind.SET_GOAL:
        return _check_goal(reading, today)

    if kind is InstructionKind.HOLD_INVOICE:
        target = _find(reading.invoice_number, invoices)
        missing = "I couldn’t match that to one open invoice. Try its full number."
    else:
        target = _find(reading.customer_name, customers)
        missing = (
            "I couldn’t match that to one customer. Try the full name. "
            "To pause everything at once, go to Settings."
        )
    if target is None:
        return _refuse(missing)
    if kind is InstructionKind.RESUME_CUSTOMER:
        return CheckedInstruction(kind, f"Start chasing {target.name} again", target.id)

    until = UNTIL_TOLD
    if reading.day_words.strip():
        possible = days_meant_by(reading.day_words, today)
        try:
            until = date.fromisoformat(reading.day)
        except ValueError:
            until = min(possible, default=today)
        if until not in possible or until <= today:
            return _refuse(f"I couldn’t work out the day from “{reading.day_words}”. Try a date.")
    when = "until you say otherwise" if until == UNTIL_TOLD else f"until {format_day(until)}"
    return CheckedInstruction(kind, f"Don’t chase {target.name} {when}", target.id, until)


def _check_goal(reading: InstructionReading, today: date) -> CheckedInstruction:
    possible = days_meant_by(reading.day_words, today)
    try:
        needed_on = date.fromisoformat(reading.day)
    except ValueError:
        needed_on = max(possible, default=today)
    if not 0 < reading.dollars <= 10_000_000 or needed_on not in possible or needed_on <= today:
        return _refuse(
            "I couldn’t work out how much you need, or by when. Please fill in the form."
        )
    cents = reading.dollars * 100
    summary = f"Have {format_money(cents)} in the bank by {format_day(needed_on)}"
    return CheckedInstruction(InstructionKind.SET_GOAL, summary, until=needed_on, cents=cents)
