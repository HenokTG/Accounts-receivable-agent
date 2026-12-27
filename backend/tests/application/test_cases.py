"""Every kind of case from the first email to the last cent, through the database and the
pretend services."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from receivables.application.decisions import Answer, CaseMoved, decide
from receivables.application.intake import add_record
from receivables.application.ports import ServiceRefused, ServiceUnavailable
from receivables.application.scopes import add_scope
from receivables.db.models import PlanLink, Record, Replacement
from receivables.domain.bill import Line
from receivables.domain.desk import NotPossible
from receivables.domain.kinds import (
    CaseKind,
    CaseState,
    Choice,
    InvoiceStatus,
    Outcome,
    QuestionKind,
    RecordKind,
)
from tests.agency import ATLAS, World

NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))
PHOTOS = Line("L1", "Photo editing", 220_000, Decimal(22), 10_000, "Photo editing", *NOVEMBER)
PAGES = Line("L2", "Landing page", 100_000, Decimal(10), 10_000, "Landing page", *NOVEMBER)


def kind_of(world: World) -> str:
    question = world.question.question
    assert question is not None
    return str(question["kind"])


# Disputes


@pytest.fixture
def billed(free: World) -> World:
    """32 hours were billed, 28 were logged."""
    free.bill(late=10, lines=(PHOTOS, PAGES))
    free.log("Photo editing", 8, date(2026, 11, 3))
    free.log("Photo editing", 10, date(2026, 11, 5))
    free.log("Landing page", 10, date(2026, 11, 12))
    free.run()
    return free


def test_a_wrong_bill_is_corrected_once_the_owner_agrees(billed: World) -> None:
    billed.writes("Hi, the photo editing didn't take 22 hours.")
    assert "Thursday 14 January" in billed.last_email  # when they'll hear more
    assert kind_of(billed) == QuestionKind.CREDIT
    assert billed.question.data["credit_cents"] == 40_000

    billed.decides(Choice.APPROVE)
    old, new = billed.billed("ATLAS-0001"), billed.billed("ATLAS-0002")
    assert old.status is InvoiceStatus.VOID
    assert new.amount_due == 280_000
    assert "taken off $400" in billed.last_email
    assert new.pay_url is not None
    assert new.pay_url in billed.last_email

    billed.pays("ATLAS-0002")
    assert billed.open_cases == []
    assert billed.cases[0].outcome is Outcome.PAID


def test_the_books_keep_every_replacement(billed: World) -> None:
    billed.writes("Hi, the photo editing didn't take 22 hours.")
    billed.decides(Choice.CHANGE, cents=50_000)
    with billed.raw() as session:
        [row] = session.scalars(select(Replacement)).all()
    assert (row.old_cents, row.new_cents, row.credit_cents) == (320_000, 270_000, 50_000)


def test_the_database_refuses_sums_that_do_not_add_up(billed: World) -> None:
    billed.writes("Hi, the photo editing didn't take 22 hours.")
    billed.decides(Choice.APPROVE)

    def change_the_credit() -> None:
        with billed.raw.begin() as session:
            session.scalars(select(Replacement)).one().credit_cents += 1

    with pytest.raises(IntegrityError, match="adds_up"):
        change_the_credit()


def test_a_correct_bill_is_explained_with_the_records(billed: World) -> None:
    billed.writes("Hi, the landing page can't have taken 10 hours.")
    # The agent also noticed the photo editing, which nobody asked about, so the owner decides.
    assert kind_of(billed) == QuestionKind.CREDIT
    billed.decides(Choice.REFUSE)
    assert kind_of(billed) == QuestionKind.SETTLE


def test_a_bill_that_adds_up_needs_no_owner(free: World) -> None:
    free.bill(late=10, lines=(PAGES,))
    free.log("Landing page", 10, date(2026, 11, 12))
    free.run()
    free.writes("Hi, the landing page can't have taken 10 hours.")
    assert "12 November: 10" in free.last_email
    assert free.questions == []
    free.next_days(5)
    assert free.cases[0].outcome is Outcome.QUIET


def test_nothing_private_reaches_the_customer(free: World) -> None:
    free.bill(late=10, lines=(PAGES,))
    free.log("Landing page", 10, date(2026, 11, 12))
    free.run()
    free.time_log.entries = lambda *_: []  # type: ignore[method-assign]  # keep our own copy
    with free.raw.begin() as session:
        add_record(
            session,
            free.customer().id,
            RecordKind.TIME,
            "extra",
            day=date(2026, 11, 13),
            title="Landing page",
            task="Landing page",
            hours=Decimal(1),
            person="Priya",
            private_note="They are impossible to please",
        )
    free.writes("Hi, the landing page can't have taken 10 hours.")
    assert all("impossible" not in mail.body for mail in free.sent)


def test_an_answer_to_an_old_version_of_a_case_is_refused(billed: World) -> None:
    billed.writes("Hi, the photo editing didn't take 22 hours.")
    seen = billed.question.version
    billed.writes("And the landing page is wrong too.")
    with pytest.raises(CaseMoved):
        decide(billed.services, billed.question.id, Answer(seen, Choice.APPROVE))
    assert billed.billed("ATLAS-0001").status is InvoiceStatus.OPEN


def test_the_scope_the_owner_uploads_settles_a_rate(free: World) -> None:
    line = Line("L1", "Photo editing", 240_000, Decimal(20), 12_000, "Photo editing", *NOVEMBER)
    free.bill(late=10, lines=(line,))
    free.log("Photo editing", 20, date(2026, 11, 5))
    free.run()
    scope = b"1. Photo editing, billed by the hour at $100 an hour.\nSigned on 20 October 2026"
    assert add_scope(free.services, free.customer().id, "Scope.txt", scope) == 1
    free.writes("Hi, we agreed on a lower hourly rate for the photo editing.")
    assert kind_of(free) == QuestionKind.CREDIT
    assert free.question.data["credit_cents"] == 40_000


@pytest.mark.parametrize(
    ("name", "content", "why"),
    [
        ("scan.pdf", b"%PDF-1.4 nothing here", "couldn’t"),
        ("photo.jpg", b"\xff\xd8\xff\xe0", "PDF and plain text"),
        ("empty.txt", b"Hello", "couldn’t find any text"),
        ("huge.txt", b"x" * 2_000_001, "too large"),
    ],
)
def test_a_scope_that_cannot_be_read_says_why(
    free: World, name: str, content: bytes, why: str
) -> None:
    free.bill(late=1)
    free.run()
    with pytest.raises(NotPossible, match=why):
        add_scope(free.services, free.customer().id, name, content)


def test_a_time_log_that_is_away_only_delays_the_check(billed: World) -> None:
    billed.before["entries"] = [ServiceUnavailable("Harvest is not answering")] * 2
    billed.writes("Hi, the photo editing didn't take 22 hours.")
    assert billed.questions == []
    billed.later(minutes=2)
    billed.run()
    assert kind_of(billed) == QuestionKind.CREDIT


def test_a_replacement_that_stripe_refuses_comes_back_to_the_owner(billed: World) -> None:
    billed.writes("Hi, the photo editing didn't take 22 hours.")
    billed.before["replace"] = [ServiceRefused("This invoice has a payment on its way")]
    billed.decides(Choice.APPROVE)
    assert kind_of(billed) == QuestionKind.CREDIT
    question = billed.question.question
    assert question is not None
    assert "payment on its way" in question["why"]
    assert billed.billed("ATLAS-0001").status is InvoiceStatus.OPEN


# Payment plans


def test_a_plan_from_the_question_to_the_last_payment(free: World) -> None:
    free.bill(600_000, late=8)
    free.run()
    free.writes("This month is tight. Could we split it?")
    assert "$3,000 by Thursday 14 January" in free.last_email
    with free.raw() as session:
        token = session.scalars(select(PlanLink.token)).one()
    assert f"http://localhost:8000/plan/{token}" in free.last_email

    free.agrees()
    assert free.billed("ATLAS-0001").status is InvoiceStatus.VOID
    first, second = free.billed("ATLAS-0002"), free.billed("ATLAS-0003")
    assert (first.amount_due, second.amount_due) == (300_000, 300_000)
    free.agrees()  # pressed twice
    assert len(free.billing._invoices()) == 3

    free.pays("ATLAS-0002")
    assert free.open_cases[0].state is CaseState.RUNNING
    free.pays("ATLAS-0003")
    assert free.cases[0].outcome is Outcome.PAID
    assert "The plan is complete" in free.notes


def test_a_plan_above_the_limit_waits_for_the_owner(free: World) -> None:
    free.bill(900_000, late=8)
    free.set(ask_above_cents=2_000_000)
    free.run()
    free.writes("This month is tight. Could we split it?")
    assert kind_of(free) == QuestionKind.BIG_PLAN
    free.decides(Choice.APPROVE)
    assert "$4,500" in free.last_email
    free.agrees()
    assert free.billed("ATLAS-0002").amount_due == 450_000


def test_an_offer_that_has_changed_cannot_be_accepted(free: World) -> None:
    free.bill(600_000, late=8)
    free.run()
    free.writes("This month is tight. Could we split it?")
    with pytest.raises(NotPossible, match="latest email"):
        free.agrees(offer=2)
    free.pays("ATLAS-0001")
    with pytest.raises(NotPossible, match="closed"):
        free.agrees()


# Stuck invoices, and money without a name


def test_an_order_number_goes_on_the_same_invoice(free: World) -> None:
    free.bill(480_000, late=8)
    free.run()
    free.writes("We need our order number on the invoice before we can pay: PO-7741.")
    invoice = free.billed("ATLAS-0001")
    assert (invoice.order_number, invoice.status) == ("PO-7741", InvoiceStatus.OPEN)
    assert "PO-7741" in free.last_email


def test_a_new_contact_needs_the_owners_yes(free: World) -> None:
    free.bill(late=8)
    free.run()
    free.writes("Please send this to finance@atlas.example, they handle invoices.")
    assert kind_of(free) == QuestionKind.CONTACT
    free.decides(Choice.APPROVE)
    assert free.customer().email == "finance@atlas.example"
    assert free.sent[-1].address == "finance@atlas.example"


def test_a_transfer_without_a_reference_finds_its_invoice(free: World) -> None:
    free.bill(480_000, late=8)
    free.bill(125_000, late=3)
    free.run()
    free.transfers(125_000)
    assert free.billed("ATLAS-0002").status is InvoiceStatus.PAID
    assert free.billed("ATLAS-0001").status is InvoiceStatus.OPEN


def test_a_transfer_that_fits_nothing_is_asked_about_and_then_placed(free: World) -> None:
    free.bill(480_000, late=8)
    free.bill(125_000, late=3)
    free.run()
    free.transfers(600_000)
    free.next_days(1)  # they had a reminder today, and one email a day is enough
    assert "$6,000" in free.last_email
    free.next_days(5)
    assert kind_of(free) == QuestionKind.PLACE_MONEY
    first = free.invoices["ATLAS-0001"].id
    free.decides(Choice.PLACE, invoice_ids=(first,))
    assert free.billed("ATLAS-0001").status is InvoiceStatus.PAID


def test_the_same_transfer_reported_twice_counts_once(free: World) -> None:
    free.bill(125_000, late=3)
    free.run()
    free.transfers(125_000)
    free.run()  # the hourly look sees it again
    assert free.calls.count("place") == 1


def test_paid_another_way_is_checked_by_the_owner(free: World) -> None:
    free.bill(late=8)
    free.run()
    free.writes("We already paid this by cheque last week.")
    assert kind_of(free) == QuestionKind.PAID_ELSEWHERE
    free.decides(Choice.APPROVE)
    assert free.billed("ATLAS-0001").status is InvoiceStatus.PAID
    assert free.open_cases == []


# Nobody is forgotten


def test_an_unknown_sender_is_only_reported(free: World) -> None:
    free.bill(late=1)
    free.run()
    free.mailbox.customer_writes("someone@else.example", "Please pay me instead.")
    free.run()
    assert len(free.sent) == 1
    assert "An email from someone@else.example arrived" in free.notes


def test_an_email_the_agent_was_copied_in_on_is_kept_as_a_record(free: World) -> None:
    free.bill(late=1)
    free.run()
    free.mailbox.customer_writes("dana@atlas.example", "One more round, please.", copied=True)
    free.run()
    assert len(free.sent) == 1
    with free.raw() as session:
        [record] = session.scalars(select(Record).where(Record.kind == RecordKind.EMAIL)).all()
    assert record.from_customer
    assert record.customer_id == free.customer(ATLAS).id


def test_an_owner_who_does_not_answer_costs_no_customer_a_promise(billed: World) -> None:
    billed.writes("Hi, the photo editing didn't take 22 hours.")
    for _ in range(4):
        billed.next_days(1)
        billed.go_to(billed.today, hour=16)
        billed.run()
    assert "need" in billed.last_email or "more time" in billed.last_email
    assert kind_of(billed) == QuestionKind.CREDIT


def test_two_problems_in_one_email_become_two_cases_and_one_answer(free: World) -> None:
    free.bill(480_000, late=8)
    free.run()
    free.writes("We need our order number on it: PO-12. And could we split the amount?")
    assert len(free.sent) == 2
    assert "PO-12" in free.last_email
    assert {case.kind for case in free.cases} == {CaseKind.STUCK, CaseKind.PLAN}
