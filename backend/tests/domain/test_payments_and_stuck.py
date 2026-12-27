"""Transfers without a reference, and invoices that wait for an order number or a person."""

from datetime import timedelta

import pytest

from receivables.domain.desk import NotPossible
from receivables.domain.kinds import CaseKind, CaseState, Choice, PointKind, Purpose, QuestionKind
from receivables.domain.reading import Point
from tests.domain.world import World, finds


def test_a_reference_settles_it() -> None:
    world = World()
    world.bill(120_000)
    second = world.bill(120_000)
    world.transfers(120_000, f"payment {second.number.lower().replace('-', ' ')}")
    world.work()
    assert not world.invoice(second.number).is_open
    assert world.invoice("DUNE-0001").is_open


def test_an_amount_that_fits_one_invoice_settles_it_without_a_reference() -> None:
    world = World()
    world.bill(480_000)
    world.bill(100_000)
    world.transfers(480_000)
    world.work()
    assert not world.invoice("DUNE-0001").is_open
    assert any("is the only open invoice for this amount" in note.detail for note in world.notes)


def test_one_transfer_for_a_group_of_invoices() -> None:
    world = World()
    for cents in (120_000, 250_000, 70_000):
        world.bill(cents)
    world.transfers(190_000)
    world.work()
    assert [i.number for i in world.customer.open_invoices] == ["DUNE-0002"]


def test_two_possible_homes_means_asking_not_guessing() -> None:
    world = World()
    first, second = world.bill(120_000), world.bill(120_000)
    world.transfers(120_000)
    world.work()
    assert world.last.email.purpose is Purpose.WHICH_INVOICE
    assert "$1,200" in world.last.text
    world.wait(days=1)
    assert len(world.sent) == 1  # nobody is reminded while their money is here
    world.says(PointKind.PAYMENT_FOR, second)
    world.work()
    assert world.invoice(first.number).is_open
    assert not world.invoice(second.number).is_open


def test_silence_about_a_payment_goes_to_the_owner_after_five_working_days() -> None:
    world = World()
    world.bill(120_000)
    world.bill(120_000)
    world.transfers(120_000)
    world.wait(days=8)
    case = world.case(CaseKind.PAYMENT)
    assert world.question() is QuestionKind.PLACE_MONEY
    with pytest.raises(NotPossible, match="at least one"):
        world.decides(case, Choice.PLACE)
    everything = tuple(invoice.id for invoice in world.customer.open_invoices)
    with pytest.raises(NotPossible, match="part of an invoice"):
        world.decides(case, Choice.PLACE, invoice_ids=everything)
    world.decides(case, Choice.PLACE, invoice_ids=everything[:1])
    world.work()
    assert len(world.customer.open_invoices) == 1


def test_a_payment_that_fits_minus_the_credit_waits_for_the_owner() -> None:
    world = World()
    world.find = lambda _: finds(40_000)
    world.says(PointKind.DISPUTE, world.bill(320_000))
    world.work()
    world.transfers(280_000)
    world.work()
    assert world.case(CaseKind.PAYMENT).state is CaseState.AGENT
    world.decides(world.case(CaseKind.DISPUTE), Choice.APPROVE)
    world.work()
    assert not world.customer.open_invoices  # the corrected invoice is paid at once
    assert not world.customer.open_cases


def test_an_order_number_goes_on_the_same_invoice() -> None:
    world = World()
    invoice = world.bill(480_000)
    world.wait(hours=1)
    world.says(PointKind.ORDER_NUMBER, invoice)
    world.work()
    assert "which order number should we put on it?" in world.last.text
    world.says(PointKind.ORDER_NUMBER, invoice, order_number="PO-4471")
    world.work()
    assert world.invoice("DUNE-0001").order_number == "PO-4471"
    assert "now carries your order number, PO-4471" in world.last.text
    assert "which day should we expect the payment?" in world.last.text
    world.says(PointKind.PROMISE, invoice, day=world.today + timedelta(days=3))
    world.work()
    assert not world.customer.open_cases


def test_a_new_contact_needs_the_owner_before_anyone_writes_to_it() -> None:
    world = World()
    world.bill()
    world.wait(hours=1)
    world.says(PointKind.WRONG_PERSON, contact="finance@dune.example")
    world.work()
    assert world.question() is QuestionKind.CONTACT
    assert {sent.to for sent in world.sent} == {"pay@dune.example"}
    world.decides(world.case(CaseKind.STUCK), Choice.APPROVE)
    world.work()
    assert world.last.to == "finance@dune.example"
    assert world.customer.known_emails == ("pay@dune.example",)


def test_paid_another_way_stops_reminders_until_the_owner_has_looked() -> None:
    world = World()
    world.bill()
    world.says(PointKind.ALREADY_PAID)
    world.wait(days=10)
    assert [sent.email.purpose for sent in world.sent] == [Purpose.REPLY]
    world.decides(world.case(CaseKind.HANDOVER), Choice.APPROVE)
    world.work()
    assert not world.customer.open_invoices


def test_one_email_with_two_problems_opens_two_cases_and_gets_one_answer() -> None:
    world = World()
    world.find = lambda _: finds(40_000)
    first, second = world.bill(320_000), world.bill(480_000)
    world.writes(
        Point(PointKind.DISPUTE, (first.id,), "The hours look high"),
        Point(PointKind.ORDER_NUMBER, (second.id,), "We need PO 88", order_number="88"),
    )
    world.work()
    assert {case.kind for case in world.customer.open_cases} == {CaseKind.DISPUTE, CaseKind.STUCK}
    assert len(world.sent) == 1
    assert "are checking this against our records" in world.last.text
    assert "now carries your order number, 88" in world.last.text
