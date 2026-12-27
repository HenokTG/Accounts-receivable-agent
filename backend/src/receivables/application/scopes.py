"""Signed scopes: the text of a file, cut into clauses that a dispute can be checked against."""

import io
import re
from collections.abc import Iterator
from datetime import date
from hashlib import sha256
from uuid import UUID

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from receivables.application.intake import add_record
from receivables.application.services import NotFound, Services, clock_ahead, get_agency, local_day
from receivables.db.models import Customer, Note
from receivables.domain.calendar import days_meant_by, format_day
from receivables.domain.desk import NotPossible
from receivables.domain.kinds import Actor, RecordKind

LARGEST_FILE = 2_000_000
_MOST_PAGES = 40
_MOST_CLAUSES = 100
_LONGEST_CLAUSE = 1_000
_FEWEST_WORDS = 4  # shorter lines are headings and page numbers
_NEW_CLAUSE = re.compile(r"^\s*(?:\(?\d{1,2}(?:\.\d{1,2})*[.)]|[-•*])\s+")
_SIGNED = re.compile(r"\b(?:signed|dated|agreed)\b(?: on| by .{1,60}? on)?:? (.{6,30})", re.I)


def add_scope(services: Services, customer_id: UUID, name: str, content: bytes) -> int:
    """Returns the number of clauses. The same file twice changes nothing."""
    text = _text_of(name, content)
    clauses = list(_clauses(text))[:_MOST_CLAUSES]
    if not clauses:
        raise NotPossible("I couldn’t find any text in this file. Is it a scan?")
    with services.sessions.begin() as session:
        customer = session.get(Customer, customer_id)
        if customer is None:
            raise NotFound
        agency = get_agency(session)
        now = services.real_now() + clock_ahead(agency)
        today = local_day(agency, now)
        signed = _signed_on(text, today) or today
        file_id = sha256(content).hexdigest()[:16]
        for number, clause in enumerate(clauses, start=1):
            add_record(
                session,
                customer_id,
                RecordKind.CLAUSE,
                f"{file_id}:{number}",
                day=signed,
                title=name,
                text=clause,
            )
        session.add(
            Note(
                at=now,
                actor=Actor.OWNER,
                title=f"You added a signed scope for {customer.name}",
                detail=f"{name}, {len(clauses)} clauses, signed on {format_day(signed)}.",
                customer_id=customer_id,
            )
        )
    return len(clauses)


def _text_of(name: str, content: bytes) -> str:
    if len(content) > LARGEST_FILE:
        raise NotPossible("This file is too large. Two megabytes is the most I can read.")
    if name.lower().endswith(".pdf"):
        try:
            pages = PdfReader(io.BytesIO(content)).pages[:_MOST_PAGES]
            return "\n".join(page.extract_text() for page in pages)
        except (PyPdfError, ValueError, KeyError) as error:
            raise NotPossible("I couldn’t read this PDF.") from error
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise NotPossible("I can read PDF and plain text files.") from error


def _clauses(text: str) -> Iterator[str]:
    """Numbered or bulleted points if the file has them, and otherwise its paragraphs."""
    lines = [*text.replace("\x00", "").splitlines(), ""]
    has_points = sum(bool(_NEW_CLAUSE.match(line)) for line in lines) > 1
    current: list[str] = []
    for line in lines:
        is_point = bool(_NEW_CLAUSE.match(line))
        if (is_point or not line.strip()) and current:
            clause = " ".join(" ".join(current).split())[:_LONGEST_CLAUSE]
            if len(clause.split()) >= _FEWEST_WORDS and not _SIGNED.match(clause):
                yield clause
            current = []
        if line.strip() and (is_point or current or not has_points):
            current.append(_NEW_CLAUSE.sub("", line).strip())


def _signed_on(text: str, today: date) -> date | None:
    found = _SIGNED.search(text)
    days = [day for day in days_meant_by(found[1], today) if day <= today] if found else []
    return max(days, default=None)
