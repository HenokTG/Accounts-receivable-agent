import re
from datetime import date
from uuid import UUID

import pytest

from receivables.domain import wording
from receivables.domain.kinds import Purpose
from receivables.domain.offers import Offer, Payment
from receivables.domain.state import Invoice
from receivables.domain.wording import Words, compose, problem_with, template_words, text_to_html

INVOICE = Invoice(
    id=UUID(int=1),
    external_id="in_1",
    number="ATLAS-0001",
    description="Driver sign-up page",
    cents=190_000,
    paid_cents=0,
    currency="usd",
    issued_on=date(2026, 12, 5),
    due_on=date(2027, 1, 5),
    late_since=date(2027, 1, 5),
    pay_url="https://pay.example/1",
)


@pytest.mark.parametrize(
    "opening",
    [
        "You owe us 500 dollars.",
        "You owe us five hundred.",
        "Pay at https://evil.example today.",
        "Write to me at boss@evil.example.",
        "We can offer a discount if you pay now.",
        "We could agree a payment plan.",
        "That is more than our maximum allows.",
        "Our lawyer will be in touch.",
        "Hi {customer_name}, hope you're well.",
        "You don't need to pay this one.",
        "This invoice has been settled.",
        "",
        "Very long. " * 60,
    ],
)
def test_words_that_break_a_rule_are_refused(opening: str) -> None:
    assert problem_with(Words(opening=opening, closing="Thanks for your help.")) is not None


def test_the_facts_stand_between_the_opening_and_the_closing() -> None:
    down, up = "The details are below.", "The details are above."
    assert problem_with(Words(opening=down, closing=up)) is None
    assert problem_with(Words(opening=up, closing=up)) is not None
    assert problem_with(Words(opening=down, closing=down)) is not None


@pytest.mark.parametrize("step", [0, 1, 3])
@pytest.mark.parametrize("purpose", list(Purpose))
@pytest.mark.parametrize("count", [1, 3])
def test_every_template_follows_the_same_rules(purpose: Purpose, step: int, count: int) -> None:
    words = template_words(purpose, count, step)
    assert problem_with(words) is None
    assert not re.search(r"\b(?:I|me|my)\b", f"{words.opening} {words.closing}")  # a team signs it


def test_code_writes_every_fact_and_says_who_wrote_it() -> None:
    body = compose(
        customer_name="Atlas Freight",
        agency_name="Fernhill Studio",
        words=Words(opening="A quick reminder.", closing="Thank you."),
        blocks=[wording.details(INVOICE)],
    )
    assert body == (
        "Hi Atlas Freight team,\n\n"
        "A quick reminder.\n\n"
        "Invoice ATLAS-0001: $1,900, due 5 January 2027\n"
        "Driver sign-up page\n"
        "View and pay: https://pay.example/1\n\n"
        "Thank you.\n\n"
        "Accounts team\nFernhill Studio\n\n"
        "This email was written by our AI assistant. If you’d rather talk to a person, just say so."
    )


def test_a_promise_is_confirmed_with_the_date_code_worked_out() -> None:
    assert wording.promise_noted([INVOICE], date(2027, 1, 15)) == (
        "Invoice ATLAS-0001: we’ve noted that you’ll pay on Friday 15 January."
    )


def test_every_offer_says_what_happens_if_a_payment_is_missed() -> None:
    offer = Offer((Payment(date(2027, 1, 15), 95_000), Payment(date(2027, 2, 15), 95_000)))
    text = wording.offer(INVOICE, offer, UUID(int=7))
    assert "• $950 by Friday 15 January" in text
    assert "If a payment is missed, the rest falls due at once." in text
    assert "{plan:00000000-0000-0000-0000-000000000007}" in text  # the worker fills in the link


def test_the_html_version_escapes_text_and_names_its_links() -> None:
    html = text_to_html("A <b>bold</b> claim\n\nView and pay: https://pay.example/1?a=1&b=2")
    assert "<b>" not in html
    assert '<a href="https://pay.example/1?a=1&amp;b=2">View and pay</a>' in html
