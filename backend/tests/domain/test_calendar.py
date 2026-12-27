from datetime import date

import pytest

from receivables.domain.calendar import add_working_days, days_meant_by, next_working_day

FRIDAY = date(2026, 12, 25)
MONDAY = date(2027, 1, 11)


@pytest.mark.parametrize(
    ("words", "said_on", "expected"),
    [
        ("tomorrow", FRIDAY, {date(2026, 12, 26)}),
        ("by Friday", MONDAY, {date(2027, 1, 15)}),
        ("on Monday", MONDAY, {date(2027, 1, 18)}),
        ("this Monday", MONDAY, {date(2027, 1, 11), date(2027, 1, 18)}),
        # People disagree about "next Friday", so both readings are allowed.
        ("next Friday", MONDAY, {date(2027, 1, 15), date(2027, 1, 22)}),
        ("by the end of the week", MONDAY, {date(2027, 1, 15)}),
        ("end of day", MONDAY, {MONDAY}),
        ("in 3 days", MONDAY, {date(2027, 1, 14)}),
        ("within two weeks", MONDAY, {date(2027, 1, 25)}),
        ("in 5 business days", MONDAY, {date(2027, 1, 18)}),
        ("January 20th", MONDAY, {date(2027, 1, 20)}),
        ("20 Jan", MONDAY, {date(2027, 1, 20)}),
        ("the 20th", MONDAY, {date(2027, 1, 20)}),
        ("the 5th", MONDAY, {date(2027, 2, 5)}),
        ("1/20", MONDAY, {date(2027, 1, 20)}),
        ("2027-01-20", MONDAY, {date(2027, 1, 20)}),
        ("December 30", FRIDAY, {date(2026, 12, 30)}),
        ("January 2", FRIDAY, {date(2027, 1, 2)}),  # rolls into the new year
    ],
)
def test_reads_the_days_people_name(words: str, said_on: date, expected: set[date]) -> None:
    assert days_meant_by(words, said_on) == expected


def test_end_of_month_is_not_mistaken_for_monday() -> None:
    # 31 January 2027 is a Sunday, so the last working day is allowed too.
    expected = {date(2027, 1, 31), date(2027, 1, 29)}
    assert days_meant_by("by the end of the month", MONDAY) == expected
    assert days_meant_by("month end", MONDAY) == expected


def test_end_of_next_month() -> None:
    assert days_meant_by("end of next month", MONDAY) == {date(2027, 2, 28), date(2027, 2, 26)}


@pytest.mark.parametrize(
    "words", ["soon", "in a few days", "when we can", "", "February 30", "my friend"]
)
def test_vague_or_impossible_words_give_no_day(words: str) -> None:
    assert days_meant_by(words, MONDAY) == frozenset()


def test_working_days_skip_the_weekend() -> None:
    assert next_working_day(FRIDAY) == date(2026, 12, 28)
    assert add_working_days(FRIDAY, 3) == date(2026, 12, 30)
