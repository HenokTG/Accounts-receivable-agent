"""The model proposes, plain code adds up. A wrong answer from the model must never pass."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from receivables.domain.bill import Line
from receivables.domain.evidence import (
    CheckedInvestigation,
    Investigation,
    ReadFinding,
    Record,
    check_investigation,
    settled_lines,
)
from receivables.domain.kinds import RecordKind, Verdict

EDITING = Line(
    "L1", "Photo editing", 220_000, Decimal(22), 10_000, "Photo editing",
    date(2026, 11, 1), date(2026, 11, 30),
)  # fmt: skip
REVISIONS = Line("L2", "Landing page revisions", 100_000, Decimal(10), 10_000, "Revisions")
FIXED = Line("L3", "Brand guide", 150_000)


def hours(ref: str, day: int, count: float, task: str = "Photo editing", note: str = "") -> Record:
    when = date(2026, 11, day)
    return Record(
        ref, RecordKind.TIME, when, "Time", "", task, Decimal(str(count)), private_note=note
    )


LOG = (
    hours("T1", 3, 6, note="Client keeps changing their mind"),
    hours("T2", 5, 7),
    hours("T3", 10, 5),
    hours("T4", 18, 10, "Revisions"),
)
RATE = Record(
    "C1", RecordKind.CLAUSE, date(2026, 10, 20), "Rates", "Hourly work is billed at $100 an hour."
)
LIMIT = Record(
    "C2", RecordKind.CLAUSE, date(2026, 10, 20), "Revisions",
    "Revisions: more than 6 hours of revisions needs written approval.",
)  # fmt: skip
ASKED = Record(
    "M1", RecordKind.EMAIL, date(2026, 11, 17), "Another round",
    "Could we do another round? The hero still feels heavy.", from_customer=True,
)  # fmt: skip


def check(verdict: Verdict, line: Line, *refs: str, records: tuple[Record, ...] = LOG):  # type: ignore[no-untyped-def]
    found = ReadFinding(line_id=line.id, verdict=verdict, evidence_ids=list(refs), explanation="x")
    return check_investigation(Investigation(findings=[found]), [line], records)


def test_the_credit_comes_from_the_time_log_not_from_the_model() -> None:
    result = check(Verdict.HOURS_TOO_HIGH, EDITING, "T1", "T2", "T3")
    assert result.credit_cents == 40_000
    assert result.findings[0].reason == (
        "Photo editing: 22 hours billed, 18 in our time log (3 November: 6, 5 November: 7, "
        "10 November: 5)."
    )
    assert "changing their mind" not in result.findings[0].reason


@pytest.mark.parametrize(
    ("verdict", "line", "refs", "problem"),
    [
        (Verdict.HOURS_TOO_HIGH, REVISIONS, ("T4",), "the sums are fine"),
        (Verdict.BILLED_CORRECTLY, EDITING, ("T1",), "I count 18 logged hours and 22 billed"),
        (Verdict.HOURS_TOO_HIGH, EDITING, ("T9",), "a record that doesn’t exist"),
        (Verdict.CHARGED_TWICE, REVISIONS, ("T4",), "isn’t on an earlier invoice"),
        (Verdict.NOT_AGREED, EDITING, ("T1",), "no signed scope on file"),
        (Verdict.RATE_TOO_HIGH, EDITING, ("T1",), "no lower signed rate"),
        (Verdict.BILLED_CORRECTLY, FIXED, (), "no signed price"),
    ],
)
def test_a_claim_the_records_do_not_support_gives_no_suggestion(
    verdict: Verdict, line: Line, refs: tuple[str, ...], problem: str
) -> None:
    result = check(verdict, line, *refs)
    assert problem in result.problem
    assert result.credit_cents == 0


def test_a_line_that_is_not_on_the_invoice_is_refused() -> None:
    found = ReadFinding(line_id="L9", verdict=Verdict.CANNOT_TELL, evidence_ids=[], explanation="x")
    result = check_investigation(Investigation(findings=[found]), [EDITING], LOG)
    assert "isn’t on the invoice" in result.problem


def both(line: Line, first: Verdict, second: Verdict, records: tuple[Record, ...]):  # type: ignore[no-untyped-def]
    found = [
        ReadFinding(line_id=line.id, verdict=verdict, evidence_ids=[line.id], explanation="x")
        for verdict in (first, second)
    ]
    return check_investigation(Investigation(findings=found), [line], records)


def test_a_line_that_is_listed_twice_is_credited_once() -> None:
    line = replace(EDITING, cents=242_000, rate_cents=11_000)  # 22 hours at $110
    records = (*LOG, RATE)
    result = both(line, Verdict.HOURS_TOO_HIGH, Verdict.RATE_TOO_HIGH, records)
    assert result.credit_cents == 62_000  # down to 18 hours at $100
    assert len(result.findings) == 1

    again = both(line, Verdict.HOURS_TOO_HIGH, Verdict.HOURS_TOO_HIGH, records)
    assert again == result


def test_two_different_answers_about_one_line_give_no_suggestion() -> None:
    result = both(EDITING, Verdict.HOURS_TOO_HIGH, Verdict.CANNOT_TELL, LOG)
    assert "two different things" in result.problem
    assert result.credit_cents == 0


def test_naming_the_line_itself_is_not_held_against_the_model() -> None:
    assert check(Verdict.HOURS_TOO_HIGH, EDITING, "L1", "T1").credit_cents == 40_000


def test_no_findings_at_all_is_a_problem_too() -> None:
    assert check_investigation(Investigation(findings=[]), [EDITING], LOG).problem


def test_a_rate_above_the_signed_one_is_credited_down_to_it() -> None:
    line = Line("L1", "Photo editing", 270_000, Decimal(18), 15_000, "Photo editing")
    result = check(Verdict.RATE_TOO_HIGH, line, "C1", records=(*LOG, RATE))
    assert result.credit_cents == 90_000
    assert "the signed rate is $100" in result.findings[0].reason


def test_extra_work_over_a_signed_limit_needs_an_approval() -> None:
    without = check(Verdict.BILLED_CORRECTLY, REVISIONS, "T4", records=(*LOG, LIMIT))
    assert "over a limit in the signed scope" in without.problem
    with_one = check(Verdict.BILLED_CORRECTLY, REVISIONS, "T4", "M1", records=(*LOG, LIMIT, ASKED))
    assert not with_one.problem
    assert with_one.rests_on_contract  # so the owner checks it before the customer hears
    assert "You asked for it on 17 November: “Could we do another round?”" in (
        with_one.findings[0].reason
    )


def test_work_beyond_the_scope_is_credited_only_above_the_limit() -> None:
    result = check(Verdict.NOT_AGREED, REVISIONS, "C2", records=(*LOG, LIMIT))
    assert result.credit_cents == 40_000
    assert result.rests_on_contract


def test_the_credit_covers_everything_that_is_wrong_not_only_what_the_model_named() -> None:
    """Billed 12 hours at $120. The limit is 6, and the signed rate is $100."""
    line = replace(REVISIONS, hours=Decimal(12), cents=144_000, rate_cents=12_000)
    over = check(Verdict.NOT_AGREED, line, "C2", records=(*LOG, RATE, LIMIT))
    assert over.credit_cents == 144_000 - 60_000
    assert over.findings[0].verdict is Verdict.NOT_AGREED
    assert "More than 6 needed approval" in over.findings[0].reason
    assert "the signed rate is $100" in over.findings[0].reason

    # Fewer hours were logged than the limit allows, so the time log settles it.
    log = (hours("T4", 18, 4, "Revisions"), RATE, LIMIT)
    logged = check(Verdict.NOT_AGREED, line, "C2", records=log)
    assert logged.credit_cents == 144_000 - 40_000
    assert logged.findings[0].verdict is Verdict.HOURS_TOO_HIGH

    nothing = check(Verdict.NOT_AGREED, line, "C2", records=(RATE, LIMIT))
    assert "No time was logged" in nothing.problem


def test_work_that_the_scope_lists_was_agreed_whatever_the_model_says() -> None:
    result = check(Verdict.NOT_AGREED, replace(REVISIONS, hours=Decimal(5)), records=(*LOG, LIMIT))
    assert "part of the signed scope" in result.problem


def test_a_high_rate_for_unlisted_work_is_never_credited_as_the_whole_line() -> None:
    """ "There is no weekend rate in our contract" is about $50 an hour, not about the shoot."""
    weekend = Line("L2", "Weekend photo work", 75_000, Decimal(5), 15_000)
    records = (hours("T9", 14, 5, "Weekend photo work"), RATE)
    refused = check(Verdict.NOT_AGREED, weekend, records=records)
    assert "I can’t tell which of the two they mean" in refused.problem
    assert refused.credit_cents == 0
    assert check(Verdict.RATE_TOO_HIGH, weekend, records=records).credit_cents == 25_000


def test_an_email_that_may_approve_the_work_leaves_it_to_the_owner() -> None:
    fine = replace(ASKED, text="Please revise it again. Going over is fine.")
    other = replace(ASKED, text="Could you send the photos again?")
    audit = replace(REVISIONS, text="Revise", task="Revise")
    assert "wrote about" in check(Verdict.NOT_AGREED, audit, records=(*LOG, LIMIT, fine)).problem
    assert check(Verdict.NOT_AGREED, audit, records=(*LOG, LIMIT, other)).credit_cents


def test_work_outside_the_scope_is_not_defended_without_an_approval() -> None:
    audit = replace(REVISIONS, text="SEO audit", task="SEO audit")
    records = (hours("T9", 20, 10, "SEO audit"), LIMIT, ASKED)
    assert "no approval" in check(Verdict.BILLED_CORRECTLY, audit, "T9", records=records).problem
    # A clause or an email that the model names may cover it, but then the owner looks first.
    for ref in ("C2", "M1"):
        named = check(Verdict.BILLED_CORRECTLY, audit, "T9", ref, records=records)
        assert not named.problem
        assert named.rests_on_contract


def test_a_fixed_price_is_compared_with_the_signed_one() -> None:
    clause = Record("C3", RecordKind.CLAUSE, date(2026, 10, 20), "Guide", "Brand guide: $1,200")
    billed, signed = replace(FIXED, cents=150_000), replace(FIXED, cents=120_000)

    too_high = check(Verdict.RATE_TOO_HIGH, billed, "C3", records=(clause,))
    assert too_high.credit_cents == 30_000
    assert too_high.rests_on_contract
    assert "billed at $1,500, but the signed price is $1,200" in too_high.findings[0].reason
    assert check(Verdict.BILLED_CORRECTLY, billed, "C3", records=(clause,)).problem

    right = check(Verdict.BILLED_CORRECTLY, signed, records=(clause,))
    assert right.findings[0].reason == "Brand guide: a fixed price of $1,200 in the signed scope."
    assert right.findings[0].record_refs == ("C3",)
    assert check(Verdict.RATE_TOO_HIGH, signed, "C3", records=(clause,)).problem


def test_the_same_work_on_two_lines_needs_twice_the_hours() -> None:
    half = replace(EDITING, hours=Decimal(18), cents=180_000)
    lines = settled_lines([half, REVISIONS, replace(half, id="L9")])
    assert [(line.id, line.hours, line.cents) for line in lines] == [
        ("L1", Decimal(36), 360_000),
        ("L2", Decimal(10), 100_000),
    ]
    for verdict in (Verdict.HOURS_TOO_HIGH, Verdict.CHARGED_TWICE):
        assert check(verdict, lines[0], "T1", "T2", "T3").credit_cents == half.cents

    december = replace(half, id="L9", worked_from=date(2026, 12, 1), worked_to=date(2026, 12, 31))
    assert len(settled_lines([half, december])) == 2  # other days, so other work


def test_a_line_that_was_on_an_earlier_invoice_is_charged_twice() -> None:
    earlier = Record("P1", RecordKind.INVOICE, date(2026, 11, 2), "ATLAS-0001", lines=(FIXED,))
    result = check(Verdict.CHARGED_TWICE, FIXED, "P1", records=(earlier,))
    assert result.credit_cents == FIXED.cents
    assert result.findings[0].reason == "Brand guide: already on ATLAS-0001."


def test_hours_too_many_on_another_line_are_noticed_as_well() -> None:
    found = ReadFinding(
        line_id="L2", verdict=Verdict.BILLED_CORRECTLY, evidence_ids=["T4"], explanation="x"
    )
    result = check_investigation(Investigation(findings=[found]), [EDITING, REVISIONS], LOG)
    assert isinstance(result, CheckedInvestigation)
    assert [(f.line_id, f.noticed) for f in result.findings] == [("L2", False), ("L1", True)]
    assert result.credit_cents == 40_000


def test_when_the_model_cannot_tell_nobody_pretends_otherwise() -> None:
    result = check(Verdict.CANNOT_TELL, FIXED)
    assert result.unclear
    assert result.credit_cents == 0
