"""The model's answer is only a suggestion. These checks stand between it and any action."""

from datetime import date
from uuid import uuid4

import pytest

from receivables.domain.kinds import PointKind
from receivables.domain.reading import (
    CheckedReading,
    InvoiceRef,
    ReadPoint,
    ReplyReading,
    check_reading,
)

MONDAY = date(2027, 1, 11)
FIRST = InvoiceRef(uuid4(), "ATLAS-0001")
SECOND = InvoiceRef(uuid4(), "ATLAS-0002")
REPLY = (
    "Hi, we’ll pay ATLAS-0001 on Friday. ATLAS-0002 is wrong, we never got the photos. "
    "Ask Dana at dana@atlas.example."
)


def check(*points: ReadPoint, sure: bool = True, reply: str = REPLY) -> CheckedReading:
    reading = ReplyReading(summary="They wrote", sure=sure, points=list(points))
    return check_reading(reading, reply=reply, invoices=[FIRST, SECOND], said_on=MONDAY)


def promise(**changes: object) -> ReadPoint:
    values: dict[str, object] = {
        "kind": PointKind.PROMISE,
        "invoice_numbers": ["ATLAS-0001"],
        "quote": "we'll pay ATLAS-0001 on Friday",
        "day_words": "on Friday",
        "day": "2027-01-15",
    }
    return ReadPoint.model_validate(values | changes)


def dispute(number: str = "ATLAS-0002") -> ReadPoint:
    return ReadPoint(
        kind=PointKind.DISPUTE,
        invoice_numbers=[number],
        quote="ATLAS-0002 is wrong, we never got the photos",
    )


def test_a_promise_and_a_dispute_in_one_reply() -> None:
    result = check(promise(), dispute())
    assert result.problems == ()
    first, second = result.points
    assert (first.kind, first.invoice_ids, first.day) == (
        PointKind.PROMISE,
        (FIRST.id,),
        date(2027, 1, 15),
    )
    assert (second.kind, second.invoice_ids) == (PointKind.DISPUTE, (SECOND.id,))


def test_every_point_must_quote_the_customer() -> None:
    result = check(promise(quote="We will pay everything today"))
    assert result.points == ()
    assert "didn’t quote" in result.problems[0]


def test_a_wrong_date_is_caught() -> None:
    result = check(promise(day="2027-01-16"))
    assert "doesn’t match the calendar" in result.problems[0]


def test_a_missing_date_is_worked_out_when_there_is_only_one_reading() -> None:
    assert check(promise(day="")).points[0].day == date(2027, 1, 15)


def test_a_vague_promise_has_no_day_rather_than_a_guess() -> None:
    reply = "We will pay soon, sorry for the delay."
    result = check(
        promise(quote="We will pay soon", day_words="soon", day="2027-01-13"), reply=reply
    )
    assert result.problems == ()
    assert result.points[0].day is None


def test_a_promise_far_in_the_future_goes_to_the_owner() -> None:
    reply = "We can pay on June 30."
    point = promise(quote="We can pay on June 30", day_words="June 30", day="2027-06-30")
    assert "more than 45 days away" in check(point, reply=reply).problems[0]


def test_an_unknown_invoice_goes_to_the_owner() -> None:
    assert "doesn’t have open" in check(promise(invoice_numbers=["HARBOR-0001"])).problems[0]


def test_no_invoice_named_means_all_of_them() -> None:
    assert check(promise(invoice_numbers=[])).points[0].invoice_ids == (FIRST.id, SECOND.id)


def test_promising_and_disputing_the_same_invoice_is_a_contradiction() -> None:
    assert "both promised and disputed" in check(promise(), dispute("ATLAS-0001")).problems[0]


def test_an_unsure_reading_goes_to_the_owner() -> None:
    assert check(promise(), sure=False).problems == ("I wasn’t sure what this reply means.",)


@pytest.mark.parametrize(
    ("address", "accepted"), [("dana@atlas.example", True), ("someone@else.example", False)]
)
def test_a_new_contact_must_be_in_the_reply(address: str, accepted: bool) -> None:
    point = ReadPoint(
        kind=PointKind.WRONG_PERSON,
        quote="Ask Dana at dana@atlas.example",
        contact_email=address,
    )
    assert bool(check(point).points) is accepted


def test_asking_for_time_without_saying_how_long_goes_to_the_owner() -> None:
    reply = "Please give us some time."
    point = ReadPoint(kind=PointKind.WAIT, quote="Please give us some time")
    assert "didn’t say how long" in check(point, reply=reply).problems[0]


def test_a_reply_that_needs_nothing_is_fine() -> None:
    result = check(reply="Thanks!")
    assert (result.points, result.problems) == ((), ())


def test_an_order_number_must_be_in_the_reply_and_look_like_one() -> None:
    reply = "We can't pay ATLAS-0001 without our PO number. It's PO-4471."

    def number(value: str) -> CheckedReading:
        point = ReadPoint(
            kind=PointKind.ORDER_NUMBER,
            invoice_numbers=["ATLAS-0001"],
            quote="We can't pay ATLAS-0001 without our PO number",
            order_number=value,
        )
        return check(point, reply=reply)

    assert number("PO-4471").points[0].order_number == "PO-4471"
    assert number("").points[0].order_number == ""  # they need one, but didn't say which
    assert "isn’t in the reply" in number("PO-9999").problems[0]


def test_a_dispute_that_names_no_invoice_goes_to_the_owner() -> None:
    point = ReadPoint(kind=PointKind.DISPUTE, quote="we never got the photos")
    assert "couldn’t tell which invoice" in check(point).problems[0]


def test_half_now_and_half_later_is_a_plan_not_a_promise() -> None:
    reply = "We can pay half of ATLAS-0001 on Friday and the rest next month."
    quote = "We can pay half of ATLAS-0001 on Friday"
    parts = ReadPoint(kind=PointKind.INSTALMENTS, invoice_numbers=["ATLAS-0001"], quote=quote)
    result = check(promise(quote=quote), parts, reply=reply)
    assert [point.kind for point in result.points] == [PointKind.INSTALMENTS]


@pytest.mark.parametrize(
    "wish",
    [
        "I’d like to speak with a human at Fernhill Studio.",
        "Can I talk to somebody, please?",
        "I want a real person on this.",
        "Please have a human representative contact me today.",
        "Just call me.",
    ],
)
def test_whoever_asks_for_a_person_gets_one_even_if_the_model_misses_it(wish: str) -> None:
    result = check(promise(), reply=f"{REPLY}\n{wish}")
    assert [point.kind for point in result.points] == [PointKind.PROMISE, PointKind.PERSON]
    assert result.points[1].quote == wish


@pytest.mark.parametrize(
    "words",
    [
        "I’ll talk to someone in our finance team first.",
        "Our accounts person is away, so it takes a day longer.",
        "> This email was written by our AI assistant. If you’d rather talk to a person, "
        "just say so.",
        "If you’d rather talk to a person, just say so.",
    ],
)
def test_mentioning_people_isnt_asking_for_one(words: str) -> None:
    result = check(promise(), reply=f"{REPLY}\n{words}")
    assert [point.kind for point in result.points] == [PointKind.PROMISE]


def test_a_request_for_a_person_is_counted_once() -> None:
    wish = "Can I talk to somebody?"
    said = ReadPoint(kind=PointKind.PERSON, quote=wish)
    assert [point.kind for point in check(said, reply=wish).points] == [PointKind.PERSON]
