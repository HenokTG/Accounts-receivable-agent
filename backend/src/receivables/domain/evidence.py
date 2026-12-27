"""Checking an investigation.

The model reads the records and says what it found. Code then adds the hours again, looks up every
record the model named, and works out the credit itself. If the two disagree, there is no
suggestion: the owner gets the records and decides.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, Field

from receivables.domain.bill import Line
from receivables.domain.kinds import RecordKind, Verdict
from receivables.domain.money import format_money

_HOURLY_RATE = re.compile(r"\$ ?(\d[\d,]*(?:\.\d\d)?) ?(?:an|per|/|a) ?hour", re.IGNORECASE)
_BY_THE_HOUR = re.compile(r"by the hour at \$ ?(\d[\d,]*(?:\.\d\d)?)", re.IGNORECASE)
_MOST_HOURS = re.compile(r"more than (\d+(?:\.\d+)?) hours", re.IGNORECASE)
_AMOUNT = re.compile(r"\$ ?(\d[\d,]*(?:\.\d\d)?)")
_MOST_DAYS_LISTED = 5


class ReadFinding(BaseModel):
    """What the model says about one line. The descriptions are part of the prompt."""

    line_id: str = Field(description="The line_id on the invoice. One finding for each line")
    verdict: Verdict
    evidence_ids: list[str] = Field(
        description="The ids of the time entries, clauses, emails or past invoices that show it"
    )
    explanation: str = Field(description="One plain sentence for the owner")


class Investigation(BaseModel):
    findings: list[ReadFinding] = Field(
        description="One finding for each line the customer questions"
    )


@dataclass(frozen=True)
class Record:
    """A copy of something that can settle a dispute. Each one belongs to one customer."""

    ref: str  # short, so the model can name it: T3, C2, M1, P1
    kind: RecordKind
    day: date
    title: str
    text: str = ""
    task: str = ""
    hours: Decimal | None = None
    lines: tuple[Line, ...] = ()  # of an earlier invoice
    from_customer: bool = False
    person: str = ""
    private_note: str = ""  # the team's own words: for the owner's eyes only


@dataclass(frozen=True)
class Finding:
    line_id: str
    line_text: str
    verdict: Verdict
    record_refs: tuple[str, ...] = ()
    reason: str = ""  # written by code from the records, so a customer may read it
    credit_cents: int = 0
    contract: bool = False  # rests on what was agreed, so the owner checks it first
    noticed: bool = False  # the customer didn't ask about this line, but the sums are off


@dataclass(frozen=True)
class CheckedInvestigation:
    findings: tuple[Finding, ...] = ()
    problem: str = ""  # why there is no suggestion

    @property
    def credit_cents(self) -> int:
        return sum(finding.credit_cents for finding in self.findings)

    @property
    def unclear(self) -> tuple[Finding, ...]:
        return tuple(f for f in self.findings if f.verdict is Verdict.CANNOT_TELL)

    @property
    def rests_on_contract(self) -> bool:
        return any(finding.contract for finding in self.findings)


_YOU_ASKED, _THEY_ASKED = "You asked for it on", "They asked for it on"


def reason_for_owner(finding: Finding) -> str:
    """The customer gets the same words, but there it's about "you" and names the line."""
    reason = finding.reason.replace(_YOU_ASKED, _THEY_ASKED).removeprefix(f"{finding.line_text}: ")
    return reason[:1].upper() + reason[1:]


class _Disagreement(Exception):
    """The records don't support what the model said."""


def check_investigation(
    found: Investigation, lines: Sequence[Line], records: Sequence[Record]
) -> CheckedInvestigation:
    try:
        findings = _checked(found, {line.id: line for line in lines}, records)
    except _Disagreement as problem:
        return CheckedInvestigation(problem=f"{problem}.")
    if any(line.cents < 0 for line in lines) and any(finding.credit_cents for finding in findings):
        return CheckedInvestigation(problem="A credit was given on this invoice before.")
    asked = {finding.line_id for finding in findings}
    for line in lines:
        if line.id not in asked and (extra := _overbilled(line, records)):
            findings.append(replace(extra, noticed=True))
    return CheckedInvestigation(tuple(findings))


def _checked(
    found: Investigation, lines: Mapping[str, Line], records: Sequence[Record]
) -> list[Finding]:
    """One finding for each line. The model may list a line twice, for its hours and for its rate,
    but the sums cover both already, so the credit must not count twice."""
    if not found.findings:
        raise _Disagreement("I couldn’t tell which line they mean")
    refs = {record.ref for record in records}
    claims: dict[str, dict[Verdict, frozenset[str]]] = {}
    for item in found.findings:
        if item.line_id not in lines:
            raise _Disagreement("The suggestion was about a line that isn’t on the invoice")
        cited = frozenset(item.evidence_ids) - lines.keys()  # a line is the question, not proof
        if not refs >= cited:
            raise _Disagreement("The suggestion named a record that doesn’t exist")
        about = claims.setdefault(item.line_id, {})
        about[item.verdict] = about.get(item.verdict, frozenset()) | cited
    findings: list[Finding] = []
    for line_id, about in claims.items():
        line = lines[line_id]
        same, *others = (_check(line, verdict, cited, records) for verdict, cited in about.items())
        if any(
            (one.reason, one.credit_cents) != (same.reason, same.credit_cents) for one in others
        ):
            raise _Disagreement(f"The suggestion says two different things about “{line.text}”")
        findings.append(same)
    return findings


def settled_lines(lines: Sequence[Line]) -> tuple[Line, ...]:
    """The lines as they stand after earlier credits, so nothing is credited twice. The same work
    on two lines counts as one, because the hours in the time log are there only once."""
    settled = _together([line for line in lines if line.cents >= 0])
    for credit in (line for line in lines if line.cents < 0):
        for n, line in enumerate(settled):
            if credit.task and _plain(credit.task) == _plain(line.task or line.text):
                cents = line.cents + credit.cents
                rate = _rate(line)
                hours = Decimal(cents) / rate if line.hours is not None and rate else line.hours
                settled[n] = replace(line, cents=cents, hours=hours, rate_cents=rate or None)
                break
        else:
            settled.append(credit)  # a general credit stays a line of its own
    return tuple(settled)


def _together(lines: Sequence[Line]) -> list[Line]:
    found: list[Line] = []
    for line in lines:
        for n, other in enumerate(found):
            if _same_work(line, other):
                hours = (other.hours or Decimal(0)) + (line.hours or Decimal(0))
                found[n] = replace(other, hours=hours, cents=other.cents + line.cents)
                break
        else:
            found.append(line)
    return found


def _same_work(line: Line, other: Line) -> bool:
    return (
        line.hours is not None
        and other.hours is not None
        and _plain(line.task or line.text) == _plain(other.task or other.text)
        and _rate(line) == _rate(other)
        and (line.worked_from, line.worked_to) == (other.worked_from, other.worked_to)
    )


def time_for(line: Line, records: Sequence[Record]) -> tuple[Record, ...]:
    """The logged work behind a line: the same task, inside the period the line covers."""
    task = _plain(line.task or line.text)
    return tuple(
        record
        for record in records
        if record.kind is RecordKind.TIME
        and _plain(record.task) == task
        and (line.worked_from is None or record.day >= line.worked_from)
        and (line.worked_to is None or record.day <= line.worked_to)
    )


def _check(
    line: Line, verdict: Verdict, cited: frozenset[str], records: Sequence[Record]
) -> Finding:
    match verdict:
        case Verdict.HOURS_TOO_HIGH | Verdict.RATE_TOO_HIGH:
            return _check_too_high(line, verdict, records)
        case Verdict.CHARGED_TWICE:
            return _check_twice(line, records)
        case Verdict.NOT_AGREED:
            return _check_not_agreed(line, cited, records)
        case Verdict.BILLED_CORRECTLY:
            return _check_correct(line, cited, records)
        case Verdict.CANNOT_TELL:
            return Finding(line.id, line.text, verdict, tuple(sorted(cited)))


def _check_too_high(line: Line, verdict: Verdict, records: Sequence[Record]) -> Finding:
    if line.hours is None:
        return _check_price(line, records)
    if not time_for(line, records):
        raise _Disagreement(f"No time was logged for “{line.text}”, so I can’t tell")
    own = _overbilled(line, records)
    if own is None:
        raise _Disagreement(f"The suggestion says “{line.text}” is too high, but the sums are fine")
    wrong_rate = _signed_rate_below(line, records) is not None
    if verdict is Verdict.RATE_TOO_HIGH and not wrong_rate:
        raise _Disagreement(f"I found no lower signed rate for “{line.text}”")
    if verdict is Verdict.HOURS_TOO_HIGH and _hours(time_for(line, records)) >= (line.hours or 0):
        raise _Disagreement(f"The time log supports the hours for “{line.text}”")
    return own


def _check_price(line: Line, records: Sequence[Record]) -> Finding:
    signed = _signed_price(line, records)
    if signed is None or signed[1] >= line.cents:
        raise _Disagreement(f"I found no lower signed price for “{line.text}”")
    clause, cents = signed
    reason = (
        f"{line.text}: billed at {format_money(line.cents)}, "
        f"but the signed price is {format_money(cents)}."
    )
    credit = line.cents - cents
    return Finding(
        line.id, line.text, Verdict.RATE_TOO_HIGH, (clause.ref,), reason, credit, contract=True
    )


def _overbilled(
    line: Line, records: Sequence[Record], limit: tuple[Record, Decimal] | None = None
) -> Finding | None:
    """What code alone can see: more hours billed than logged, or a rate above the signed one.
    With a limit that nobody lifted, also the hours beyond it."""
    if line.hours is None:
        return None
    entries = time_for(line, records)
    if not entries:
        return None
    logged, rate = _hours(entries), _rate(line)
    allowed = min(logged, line.hours)
    refs = [entry.ref for entry in entries]
    reasons: list[str] = []
    verdict = Verdict.HOURS_TOO_HIGH
    if limit and limit[1] < allowed:
        clause, allowed = limit
        refs.append(clause.ref)
        verdict = Verdict.NOT_AGREED
        reasons.append(
            f"{line.text}: {_text(line.hours)} hours billed. "
            f"More than {_text(allowed)} needed approval, and there is none on file."
        )
    elif logged < line.hours:
        reasons.append(
            f"{line.text}: {_text(line.hours)} hours billed, {_text(logged)} in our time log "
            f"({_days(entries)})."
        )
    if signed := _signed_rate_below(line, records):
        clause, signed_cents = signed
        refs.append(clause.ref)
        if not reasons:
            verdict = Verdict.RATE_TOO_HIGH
        reasons.append(
            f"{line.text}: billed at {format_money(rate)} an hour, "
            f"but the signed rate is {format_money(signed_cents)}."
        )
        rate = signed_cents
    if not reasons:
        return None
    return Finding(
        line.id,
        line.text,
        verdict,
        tuple(refs),
        " ".join(reasons),
        credit_cents=line.cents - _cents(allowed * rate),
        contract=verdict is Verdict.NOT_AGREED,
    )


def _check_twice(line: Line, records: Sequence[Record]) -> Finding:
    """Confirmed only if all the logged work was already on an earlier invoice."""
    earlier = [
        (record, old)
        for record in records
        if record.kind is RecordKind.INVOICE
        for old in record.lines
        if _plain(old.text) == _plain(line.text)
    ]
    if not earlier:
        if own := _overbilled(line, records):  # twice on this invoice, so too many hours
            return own
        raise _Disagreement(f"“{line.text}” isn’t on an earlier invoice")
    names = " and ".join(dict.fromkeys(record.title for record, _ in earlier))
    refs = tuple(dict.fromkeys(record.ref for record, _ in earlier))
    reason = f"{line.text}: already on {names}."
    if line.hours is None:
        return Finding(
            line.id, line.text, Verdict.CHARGED_TWICE, refs, reason, line.cents, contract=True
        )
    everything = time_for(replace(line, worked_from=None, worked_to=None), records)
    left = _hours(everything) - sum((old.hours or Decimal(0)) for _, old in earlier)
    if left >= line.hours:
        raise _Disagreement(f"The time log has enough hours for both invoices with “{line.text}”")
    extra = line.hours - max(left, Decimal(0))
    credit = min(line.cents, _cents(extra * _rate(line)))
    refs += tuple(entry.ref for entry in everything)
    return Finding(line.id, line.text, Verdict.CHARGED_TWICE, refs, reason, credit)


def _check_not_agreed(line: Line, cited: frozenset[str], records: Sequence[Record]) -> Finding:
    clauses = [record for record in records if record.kind is RecordKind.CLAUSE]
    if not clauses:
        raise _Disagreement("There’s no signed scope on file to compare with")
    for record in records:
        if record.kind is RecordKind.EMAIL and record.from_customer and _touches(record.text, line):
            raise _Disagreement(f"They wrote about “{line.text}” before, so please read that first")
    limit = _limit_for(line, clauses)
    if limit and line.hours and line.hours > limit[1]:
        if found := _overbilled(line, records, limit):
            return found
        raise _Disagreement(f"No time was logged for “{line.text}”, so I can’t tell")
    if any(_mentions(clause.text, line) for clause in clauses):
        raise _Disagreement(f"“{line.text}” is part of the signed scope")
    if _signed_rate_below(line, records):  # "there is no weekend rate" isn't "no weekend work"
        raise _Disagreement(
            f"“{line.text}” isn’t in the signed scope, but it also costs more than the signed "
            "rate, so I can’t tell which of the two they mean"
        )
    reason = f"{line.text}: it isn’t in the signed scope, and there is no approval on file."
    refs = tuple(record.ref for record in records if record.ref in cited)
    return Finding(line.id, line.text, Verdict.NOT_AGREED, refs, reason, line.cents, contract=True)


def _check_correct(line: Line, cited: frozenset[str], records: Sequence[Record]) -> Finding:
    entries = time_for(line, records)
    approvals = [
        record
        for record in records
        if record.ref in cited and record.kind is RecordKind.EMAIL and record.from_customer
    ]
    clauses = [record for record in records if record.kind is RecordKind.CLAUSE]
    listed = not clauses or any(_mentions(clause.text, line) for clause in clauses)
    cited_clause = any(clause.ref in cited for clause in clauses)
    if not listed and not cited_clause and not approvals:
        raise _Disagreement(f"“{line.text}” isn’t in the signed scope, and I found no approval")
    reason = f"{line.text}: "
    if line.hours is not None:
        logged = _hours(entries)
        if logged < line.hours:
            raise _Disagreement(
                f"The suggestion says “{line.text}” is right, but I count {_text(logged)} logged "
                f"hours and {_text(line.hours)} billed"
            )
        if _signed_rate_below(line, records):
            raise _Disagreement(f"The rate for “{line.text}” is above the signed one")
        limit = _limit_for(line, records)
        if limit and line.hours > limit[1] and not approvals:
            raise _Disagreement(f"“{line.text}” is over a limit in the signed scope")
        reason += f"{_text(line.hours)} hours, all in our time log ({_days(entries)})."
    elif price := _signed_price(line, records):
        if price[1] < line.cents:
            raise _Disagreement(f"“{line.text}” costs more than the signed price")
        reason += f"a fixed price of {format_money(price[1])} in the signed scope."
        cited |= {price[0].ref}
    elif approvals:
        reason += f"{format_money(line.cents)}."
    else:
        raise _Disagreement(f"I found no signed price for “{line.text}”")
    for email in approvals:
        reason += f" {_YOU_ASKED} {_day(email.day)}: “{_first_sentence(email.text)}”"
    return Finding(
        line.id,
        line.text,
        Verdict.BILLED_CORRECTLY,
        tuple(entry.ref for entry in entries)
        + tuple(email.ref for email in approvals)
        + tuple(sorted(clause.ref for clause in clauses if clause.ref in cited)),
        reason,
        contract=bool(approvals) or not listed or line.hours is None,
    )


def _signed_rate_below(line: Line, records: Sequence[Record]) -> tuple[Record, int] | None:
    """The signed hourly rate for this work and its clause, if it's lower than the billed one."""
    rates = [
        (record, rate)
        for record in records
        if record.kind is RecordKind.CLAUSE and (rate := _rate_in(record.text)) is not None
    ]
    about = [pair for pair in rates if _mentions(pair[0].text, line)]
    chosen = about or rates
    if len({rate for _, rate in chosen}) != 1:
        return None
    clause, rate = chosen[0]
    return (clause, rate) if line.hours is not None and rate < _rate(line) else None


def _signed_price(line: Line, records: Sequence[Record]) -> tuple[Record, int] | None:
    """The fixed price of this work and its clause, if the scope names exactly one."""
    prices = [
        (record, _cents(Decimal(amount.replace(",", "")) * 100))
        for record in records
        if record.kind is RecordKind.CLAUSE and _mentions(record.text, line)
        if _rate_in(record.text) is None
        for amount in _AMOUNT.findall(record.text)
    ]
    return prices[0] if len(prices) == 1 else None


def _rate_in(text: str) -> int | None:
    found = _HOURLY_RATE.search(text) or _BY_THE_HOUR.search(text)
    return _cents(Decimal(found[1].replace(",", "")) * 100) if found else None


def _limit_for(line: Line, records: Sequence[Record]) -> tuple[Record, Decimal] | None:
    """A clause such as "more than 24 hours of photo editing needs written approval"."""
    for record in records:
        if record.kind is RecordKind.CLAUSE and _mentions(record.text, line):
            found = _MOST_HOURS.search(record.text)
            if found:
                return record, Decimal(found[1])
    return None


def _mentions(text: str, line: Line) -> bool:
    words = set(_plain(text).split())
    return set(_plain(line.task or line.text).split()) <= words


def _touches(text: str, line: Line) -> bool:
    """Looser than a mention: "please edit the extra photos" is about photo editing."""
    starts = {word[:4] for word in _plain(text).split()}
    return {word[:4] for word in _plain(line.task or line.text).split()} <= starts


def _plain(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def _rate(line: Line) -> int:
    if line.rate_cents is not None or not line.hours:
        return line.rate_cents or 0
    return _cents(line.cents / line.hours)


def _cents(amount: Decimal) -> int:
    return int(amount.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _hours(entries: Sequence[Record]) -> Decimal:
    return sum((entry.hours or Decimal(0) for entry in entries), Decimal(0))


def _text(hours: Decimal) -> str:
    return f"{hours.normalize():f}"


def _day(day: date) -> str:
    return f"{day.day} {day:%B}"


def _days(entries: Sequence[Record]) -> str:
    """Dates and hours, never the team's own notes."""
    ordered = sorted(entries, key=lambda entry: (entry.day, entry.ref))
    if len(ordered) > _MOST_DAYS_LISTED:
        return f"between {_day(ordered[0].day)} and {_day(ordered[-1].day)}"
    return ", ".join(f"{_day(entry.day)}: {_text(entry.hours or Decimal(0))}" for entry in ordered)


def _first_sentence(text: str) -> str:
    sentence = re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]
    return sentence if len(sentence) <= 160 else f"{sentence[:157]}…"
