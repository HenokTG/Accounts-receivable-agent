"""Stripe's side of the contract: reading, replacing an invoice, and what can go wrong."""

import hashlib
import hmac
import json
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from receivables.adapters.stripe_billing import StripeBilling
from receivables.application.ports import (
    DemoCustomer,
    DemoInvoice,
    ServiceRefused,
    ServiceUnavailable,
)
from receivables.domain.bill import Line, NewBill
from receivables.domain.kinds import InvoiceStatus
from tests.adapters.pretend_stripe import NOW, PretendStripe, make_line

SECRET = "whsec_only_for_tests"
KEY = "work-1"
SOON = date(2027, 1, 20)
LATER = date(2027, 2, 19)


@pytest.fixture
def account() -> PretendStripe:
    return PretendStripe()


@pytest.fixture
def stripe(account: PretendStripe) -> StripeBilling:
    return StripeBilling("sk_test_x", SECRET, seconds_between_looks=0, http=account)


def bill(account: PretendStripe, **more: Any) -> str:
    """$3,200 for Atlas: a landing page and a logo, as they look on the invoice."""
    page = make_line("il_page", "Landing page", 200_000)
    page["metadata"] = {"task": "Landing page", "hours": "10", "rate_cents": "20000"}
    lines = [make_line("il_logo", "Logo", 120_000), page]  # Stripe shows the last one first
    customer = more.pop("customer", None) or account.add_customer()
    return account.add_invoice(customer, lines, **more)


# Alerts


def alert(kind: str, thing: dict[str, Any]) -> bytes:
    event = {"id": "evt_1", "object": "event", "type": kind, "data": {"object": thing}}
    return json.dumps(event).encode()


def sign(payload: bytes, secret: str = SECRET, at: float | None = None) -> str:
    moment = str(int(at or time.time()))
    code = hmac.new(secret.encode(), f"{moment}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={moment},v1={code}"


@pytest.mark.parametrize(
    ("thing", "invoice_id"),
    [
        ({"id": "in_1", "object": "invoice", "due_date": NOW, "status": "paid"}, "in_1"),
        ({"id": "in_1", "object": "invoice", "due_date": NOW, "status": "draft"}, None),
        ({"id": "in_1", "object": "invoice", "due_date": None, "status": "paid"}, None),
        ({"id": "cus_1", "object": "customer"}, None),
    ],
)
def test_a_signed_alert_names_the_invoice_it_is_about(
    stripe: StripeBilling, thing: dict[str, Any], invoice_id: str | None
) -> None:
    payload = alert("invoice.paid", thing)
    result = stripe.read_alert(payload, sign(payload))
    assert (result.id, result.kind, result.invoice_id) == ("evt_1", "invoice.paid", invoice_id)


@pytest.mark.parametrize("problem", ["forged", "changed", "old", "missing"])
def test_an_alert_stripe_did_not_sign_is_refused(stripe: StripeBilling, problem: str) -> None:
    payload = alert("invoice.paid", {"id": "in_1", "object": "invoice"})
    signature = {
        "forged": sign(payload, "whsec_someone_else"),
        "changed": sign(payload + b" "),
        "old": sign(payload, at=time.time() - 3600),
        "missing": "",
    }[problem]
    with pytest.raises(ServiceRefused):
        stripe.read_alert(payload, signature)


def test_without_a_signing_secret_no_alert_is_believed() -> None:
    payload = alert("invoice.paid", {"id": "in_1", "object": "invoice"})
    with pytest.raises(ServiceRefused):
        StripeBilling("sk_test_x", None).read_alert(payload, sign(payload))


# Reading


def test_an_invoice_with_its_lines(account: PretendStripe, stripe: StripeBilling) -> None:
    fields = [{"name": "PO number", "value": "PO-7"}]
    found = stripe.invoice(bill(account, custom_fields=fields, effective_at=NOW - 30 * 86_400))
    assert (found.number, found.status) == ("ATLAS-0002", InvoiceStatus.OPEN)
    assert (found.amount_due, found.amount_paid, found.order_number) == (320_000, 0, "PO-7")
    assert found.customer.email == "pay@atlas.example"
    assert found.issued_at == datetime.fromtimestamp(NOW - 30 * 86_400, UTC)
    page, logo = found.lines  # in the order the customer sees them
    assert (page.text, page.hours, page.rate_cents) == ("Landing page", Decimal(10), 20_000)
    assert (logo.text, logo.cents, logo.hours) == ("Logo", 120_000, None)


def test_hours_can_come_from_the_quantity(account: PretendStripe, stripe: StripeBilling) -> None:
    """An invoice made by hand in Stripe: 6 × $150, for work done in December."""
    work = make_line("il_1", "Design", 90_000, quantity=6)
    work["pricing"] = {"unit_amount_decimal": "15000"}
    work["period"] = {"start": 1_796_000_000, "end": 1_797_000_000}
    [line] = stripe.invoice(account.add_invoice(account.add_customer(), [work])).lines
    assert (line.hours, line.rate_cents) == (Decimal(6), 15_000)
    assert (line.worked_from, line.worked_to) == (date(2026, 11, 30), date(2026, 12, 11))


def test_a_deleted_customer_still_has_a_name(account: PretendStripe, stripe: StripeBilling) -> None:
    invoice_id = bill(account)
    [customer_id] = account.customers
    account.customers[customer_id] = {"id": customer_id, "object": "customer", "deleted": True}
    customer = stripe.invoice(invoice_id).customer
    assert (customer.name, customer.email) == ("Atlas Freight", "old@atlas.example")


def test_invoices_without_a_due_date_are_left_alone(
    account: PretendStripe, stripe: StripeBilling
) -> None:
    bill(account, due_date=None)  # charged automatically, so there is nothing to chase
    invoice_id = bill(account)
    assert [one.external_id for one in stripe.open_invoices()] == [invoice_id]


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (500, ServiceUnavailable),
        (429, ServiceUnavailable),
        (401, ServiceRefused),
        (404, ServiceRefused),
    ],
)
def test_errors_say_whether_trying_again_could_help(
    account: PretendStripe, stripe: StripeBilling, status: int, error: type[Exception]
) -> None:
    account.answers = [(status, {"error": {"message": "secret details", "type": "api_error"}})]
    with pytest.raises(error) as caught:
        stripe.mark_paid(bill(account))
    assert "secret details" not in str(caught.value)


# Replacing an invoice

CREDIT = Line("", "Credit: 2 hours of the landing page", -40_000)


def corrected(stripe: StripeBilling, invoice_id: str) -> tuple[NewBill, ...]:
    """The same lines and a credit. Stripe can do this in one step."""
    return (NewBill("Website", (*stripe.invoice(invoice_id).lines, CREDIT), SOON, SOON),)


def in_two_parts(stripe: StripeBilling, invoice_id: str) -> tuple[NewBill, ...]:
    return (
        NewBill("Payment 1 of 2", (Line("", "Payment 1 of 2", 200_000),), SOON, SOON),
        NewBill("Payment 2 of 2", (Line("", "Payment 2 of 2", 120_000),), LATER, LATER),
    )


def test_a_correction_keeps_the_lines_and_adds_the_credit(
    account: PretendStripe, stripe: StripeBilling
) -> None:
    fields = [{"name": "PO number", "value": "PO-7"}]
    old = bill(account, custom_fields=fields)
    [new] = stripe.replace(old, corrected(stripe, old), key=KEY)
    assert [line.text for line in new.lines] == ["Landing page", "Logo", CREDIT.text]
    assert (new.amount_due, new.order_number, new.made_for) == (280_000, "PO-7", KEY)
    assert new.due_at.date() == SOON
    assert account.invoices[old]["status"] == "void"


def test_an_invoice_in_two_parts(account: PretendStripe, stripe: StripeBilling) -> None:
    fields = [{"name": "PO number", "value": "PO-7"}]
    old = bill(account, custom_fields=fields, metadata={"demo": "1"})
    first, second = stripe.replace(old, in_two_parts(stripe, old), key=KEY)
    assert [part.amount_due for part in (first, second)] == [200_000, 120_000]
    assert [part.due_at.date() for part in (first, second)] == [SOON, LATER]
    assert {part.order_number for part in (first, second)} == {"PO-7"}
    assert account.owed == 320_000
    # The label lets the demo clean up after itself.
    assert all(one["metadata"]["demo"] == "1" for one in account.with_status("open"))


@pytest.mark.parametrize("after_the_work", [False, True])
@pytest.mark.parametrize("bills", [corrected, in_two_parts])
def test_the_power_can_go_at_any_request(bills: Any, after_the_work: bool) -> None:
    """Whenever it happens, trying again gives one new set of invoices and no leftovers."""

    def attempt(lose_connection_at: int | None) -> int:
        account = PretendStripe()
        stripe = StripeBilling("sk_test_x", SECRET, seconds_between_looks=0, http=account)
        old = bill(account)
        wanted = bills(stripe, old)
        total = sum(one.cents for one in wanted)
        owed: list[int] = []
        account.after_each = lambda: owed.append(account.owed)
        account.requests.clear()
        account.lose_connection_at = lose_connection_at
        account.after_the_work = after_the_work
        try:
            stripe.replace(old, wanted, key=KEY)
        except ServiceUnavailable:
            assert lose_connection_at is not None
        needed = len(account.requests)
        account.lose_connection_at = None

        for _ in range(2):  # and once more, as if the answer had been lost
            new = stripe.replace(old, wanted, key=KEY)
            assert sum(one.amount_due for one in new) == total
            assert {one["id"] for one in account.with_status("open")} == {
                one.external_id for one in new
            }
        assert account.invoices[old]["status"] == "void"
        assert account.with_status("draft") == []
        assert max(owed) <= 320_000  # the customer never sees the old and the new together
        return needed

    for moment in range(1, attempt(None) + 1):
        attempt(moment)


def test_a_payment_that_has_just_started_stops_the_change(
    account: PretendStripe, stripe: StripeBilling
) -> None:
    old = bill(account)
    account.already_charging = True
    for bills in (corrected(stripe, old), in_two_parts(stripe, old)):
        with pytest.raises(ServiceRefused):
            stripe.replace(old, bills, key=KEY)
    assert account.invoices[old]["status"] == "open"
    account.already_charging = False
    # A draft that was left behind is thrown away by the next attempt.
    stripe.replace(old, in_two_parts(stripe, old), key=KEY)
    assert account.with_status("draft") == []


def test_a_paid_or_cancelled_invoice_is_not_replaced(
    account: PretendStripe, stripe: StripeBilling
) -> None:
    for status in ("paid", "void"):
        old = bill(account, status=status)
        with pytest.raises(ServiceRefused):
            stripe.replace(old, in_two_parts(stripe, old), key=KEY)
    assert account.with_status("draft") == account.with_status("open") == []


def test_a_total_that_does_not_add_up_goes_no_further(
    account: PretendStripe, stripe: StripeBilling
) -> None:
    old = bill(account)
    bills = corrected(stripe, old)
    account.invoices[old]["lines"].append(make_line("il_new", "Added meanwhile", 5_000))
    bills = (NewBill("Website", (*bills[0].lines, Line("il_new", "Free", 0)), SOON, SOON),)
    with pytest.raises(ServiceRefused, match="add up"):
        stripe.replace(old, bills, key=KEY)
    assert account.invoices[old]["status"] == "open"
    assert account.with_status("draft") == []


def test_an_order_number_leaves_the_other_fields_alone(
    account: PretendStripe, stripe: StripeBilling
) -> None:
    fields = [{"name": "Project", "value": "Web"}, {"name": "PO number", "value": "old"}]
    invoice_id = bill(account, custom_fields=fields)
    for _ in range(2):
        assert stripe.add_order_number(invoice_id, "PO-9").order_number == "PO-9"
    shown = {
        field["name"]: field["value"] for field in account.invoices[invoice_id]["custom_fields"]
    }
    assert shown == {"Project": "Web", "PO number": "PO-9"}


# Money


@pytest.mark.parametrize("way", ["place", "mark_paid", "pay_by_card"])
def test_paying_twice_changes_nothing(
    account: PretendStripe, stripe: StripeBilling, way: str
) -> None:
    invoice_id = bill(account)
    more = {"key": KEY} if way == "place" else {}
    for _ in range(2):
        getattr(stripe, way)(invoice_id, **more)
    invoice = stripe.invoice(invoice_id)
    assert (invoice.status, invoice.amount_paid) == (InvoiceStatus.PAID, 320_000)
    assert sum(request.startswith("POST") for request in account.requests) == 1


def test_stripe_repeats_a_server_error_for_the_same_key_so_a_new_one_is_used(
    account: PretendStripe, stripe: StripeBilling
) -> None:
    account.answers = [(500, {"error": {"message": "sorry", "type": "api_error"}})]
    assert stripe.place(bill(account), key=KEY).status is InvoiceStatus.PAID


def test_a_payment_that_takes_longer_is_looked_at_again_later(
    account: PretendStripe, stripe: StripeBilling
) -> None:
    account.answers = [(200, {"id": "pi_1", "object": "payment_intent"})]
    with pytest.raises(ServiceUnavailable, match="still working"):
        stripe.place(bill(account), key=KEY)


def test_a_bank_transfer_is_seen_with_its_reference(
    account: PretendStripe, stripe: StripeBilling
) -> None:
    customer = account.add_customer()
    first = stripe.send_transfer(customer, 480_000, "").transfer
    second = stripe.send_transfer(customer, 100, "ATLAS-0001").transfer
    assert first is not None
    assert second is not None
    assert (first.cents, first.reference) == (480_000, "")
    assert (second.customer_id, second.reference) == (customer, "ATLAS-0001")
    account.cash.insert(0, {**account.cash[0], "type": "applied_to_payment"})
    since = datetime(2027, 1, 1, tzinfo=UTC)
    assert list(stripe.transfers_since(since)) == [first, second]  # the oldest first


# The demo

WORK = Line("", "Sign-up page", 190_000, Decimal(12), 15_833, "Sign-up page", SOON, SOON)
DEMO = [
    DemoCustomer(
        "Atlas Freight",
        "pay@atlas.example",
        "ATLAS",
        (
            DemoInvoice("Paid before", (WORK,), date(2026, 10, 1), date(2026, 11, 1), SOON),
            DemoInvoice("Sign-up page", (WORK,), date(2026, 12, 1), date(2027, 1, 1)),
        ),
    )
]


def test_the_demo_can_start_again_and_touches_nothing_else(
    account: PretendStripe, stripe: StripeBilling
) -> None:
    account.used_prefixes = {"ATLAS"}
    real = bill(account)
    for _ in range(2):
        stripe.restart_demo(DEMO)
        still_open = [one["id"] for one in account.with_status("open")]
        assert real in still_open
        assert len(still_open) == 2
    assert account.used_prefixes == {"ATLAS", "ATLAS2", "ATLAS3"}
    assert len(account.with_status("void")) == 1
    [line] = stripe.open_invoices()[-1].lines
    assert (line.hours, line.rate_cents, line.task) == (Decimal(12), 15_833, "Sign-up page")


def test_demo_tools_refuse_a_live_key(account: PretendStripe) -> None:
    live = StripeBilling("sk_" + "live_x", SECRET, http=account)
    for use in (
        lambda: live.restart_demo(DEMO),
        lambda: live.pay_by_card("in_1"),
        lambda: live.send_transfer("cus_1", 100, ""),
    ):
        with pytest.raises(ServiceRefused, match="test key"):
            use()
    assert account.requests == []
