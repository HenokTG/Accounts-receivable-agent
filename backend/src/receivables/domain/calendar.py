"""Working days, and what a customer means by "Friday" or "the end of the month"."""

import calendar
import re
from datetime import date, timedelta

# Whole words only, so "month" is never read as Monday.
_WEEKDAY_WORDS = (
    r"mon(?:day)?s?",
    r"tue(?:s|sday)?s?",
    r"wed(?:s|nesday)?s?",
    r"thu(?:r|rs|rsday)?s?",
    r"fri(?:day)?s?",
    r"sat(?:urday)?s?",
    r"sun(?:day)?s?",
)
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_COUNTS = {"a": 1, "an": 1, "one": 1, "couple": 2, "two": 2, "three": 3, "four": 4, "five": 5}
_COUNTS |= {"six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fourteen": 14}
_FRIDAY = 4


def is_working_day(day: date) -> bool:
    return day.weekday() <= _FRIDAY


def next_working_day(day: date) -> date:
    """The first working day after the given day."""
    day += timedelta(days=1)
    while not is_working_day(day):
        day += timedelta(days=1)
    return day


def previous_working_day(day: date) -> date:
    """The last working day before the given day."""
    day -= timedelta(days=1)
    while not is_working_day(day):
        day -= timedelta(days=1)
    return day


def working_days_between(earlier: date, later: date) -> int:
    """How many working days have passed since the earlier day."""
    count = 0
    while earlier < later:
        earlier += timedelta(days=1)
        count += is_working_day(earlier)
    return count


def add_working_days(day: date, count: int) -> date:
    for _ in range(count):
        day = next_working_day(day)
    return day


def format_day(day: date) -> str:
    return f"{day:%A} {day.day} {day:%B}"


def _make(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _next_date(month: int, day: int, year: str | None, said_on: date) -> date | None:
    if year:
        number = int(year)
        return _make(number + 2000 if number < 100 else number, month, day)
    this_year = _make(said_on.year, month, day)
    if this_year and this_year >= said_on:
        return this_year
    return _make(said_on.year + 1, month, day)


def _month_end(day: date, months_ahead: int = 0) -> date:
    index = day.month - 1 + months_ahead
    year, month = day.year + index // 12, index % 12 + 1
    return date(year, month, calendar.monthrange(year, month)[1])


def _exact_dates(text: str, said_on: date) -> set[date | None]:
    month = "|".join(MONTHS)
    found: set[date | None] = set()
    for y, m, d in re.findall(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", text):
        found.add(_make(int(y), int(m), int(d)))
    for d, name, y in re.findall(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? ({month})[a-z]*(?: (\d{{4}}))?\b", text
    ):
        found.add(_next_date(MONTHS.index(name) + 1, int(d), y, said_on))
    for name, d, y in re.findall(
        rf"\b({month})[a-z]* (\d{{1,2}})(?:st|nd|rd|th)?\b(?: (\d{{4}}))?", text
    ):
        found.add(_next_date(MONTHS.index(name) + 1, int(d), y, said_on))
    for m, d, y in re.findall(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", text):  # US order
        if 1 <= int(m) <= 12:
            found.add(_next_date(int(m), int(d), y, said_on))
    if not found:
        for d in re.findall(r"\bthe (\d{1,2})(?:st|nd|rd|th)\b", text):
            here = _make(said_on.year, said_on.month, int(d))
            if here is None or here < said_on:
                following = _month_end(said_on) + timedelta(days=1)
                here = _make(following.year, following.month, int(d))
            found.add(here)
    return found


def _counted(text: str, said_on: date) -> date | None:
    match = re.search(
        r"\b(?:in|within|next|another|after) (?:the next )?(?:a )?(\w+)(?: of)?"
        r" (business |working )?(day|week)s?\b",
        text,
    )
    if not match:
        single = re.search(r"\b(?:in|within) (?:a|one) (week|day)\b", text)
        return (
            said_on + timedelta(days=7 if single and single[1] == "week" else 1) if single else None
        )
    word, working, unit = match.groups()
    count = int(word) if word.isdigit() else _COUNTS.get(word)
    if count is None:
        return None
    if unit == "week":
        return said_on + timedelta(weeks=count)
    return add_working_days(said_on, count) if working else said_on + timedelta(days=count)


def days_meant_by(words: str, said_on: date) -> frozenset[date]:
    """Every day these words could reasonably mean, worked out without the model.

    An empty result means the words are too vague to check, such as "soon" or "in a few days".
    """
    text = re.sub(r"\s+", " ", re.sub(r"[^\w\s/-]", " ", words.lower())).strip()
    if not text:
        return frozenset()
    if exact := _exact_dates(text, said_on):
        return frozenset(day for day in exact if day)

    monday = said_on - timedelta(days=said_on.weekday())
    this_friday = monday + timedelta(days=_FRIDAY)
    if this_friday < said_on:
        this_friday += timedelta(days=7)

    if "day after tomorrow" in text:
        return frozenset({said_on + timedelta(days=2)})
    if "tomorrow" in text:
        return frozenset({said_on + timedelta(days=1)})

    named = [index for index, word in enumerate(_WEEKDAY_WORDS) if re.search(rf"\b{word}\b", text)]
    if named:
        found: set[date] = set()
        for index in named:
            coming = said_on + timedelta(days=(index - said_on.weekday()) % 7 or 7)
            found.add(coming)
            if re.search(
                rf"\b(?:next|week on|following) {_WEEKDAY_WORDS[index]}\b|next week", text
            ):
                found.add(coming + timedelta(days=7))
            if index == said_on.weekday() and "this" in text:
                found.add(said_on)
        return frozenset(found)

    if re.search(
        r"\btoday|\btonight|\bthis (?:morning|afternoon|evening)"
        r"|end of (?:the )?(?:day|business)|\beod\b|\bcob\b",
        text,
    ):
        return frozenset({said_on})
    if re.search(r"end of next month", text):
        return _with_last_working_day(_month_end(said_on, 1))
    if re.search(r"end of (?:the |this )?month|month end|\beom\b", text):
        return _with_last_working_day(_month_end(said_on))
    if "next week" in text:
        week = monday + timedelta(days=7)
        return frozenset(week + timedelta(days=n) for n in range(5))
    if re.search(r"end of (?:the |this )?week|\beow\b", text):
        return frozenset({this_friday})
    if "this week" in text:
        return frozenset(
            said_on + timedelta(days=n) for n in range((this_friday - said_on).days + 1)
        )
    if "weekend" in text:
        saturday = monday + timedelta(days=5)
        return frozenset(d for d in (saturday, saturday + timedelta(days=1)) if d >= said_on)
    counted = _counted(text, said_on)
    return frozenset({counted}) if counted else frozenset()


def _with_last_working_day(end: date) -> frozenset[date]:
    """ "The end of the month" can mean its last day or its last working day."""
    working = end
    while not is_working_day(working):
        working -= timedelta(days=1)
    return frozenset({end, working})
