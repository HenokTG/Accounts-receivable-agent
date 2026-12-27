"""Stripe: where invoices live, and the only thing that can say one is paid."""

import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import stripe

from receivables.adapters.common import TRANSFER_ALERT, afternoon
from receivables.application.ports import (
    BankTransfer,
    BilledCustomer,
    BilledInvoice,
    BillingAlert,
    DemoCustomer,
    DemoInvoice,
    ServiceRefused,
    ServiceUnavailable,
)
from receivables.domain.bill import Line, NewBill
from receivables.domain.kinds import InvoiceStatus

MOST_PREFIXES = 50
_DEMO = {"demo": "1"}
_ORDER_NUMBER = "PO number"
_TEMPORARY = (stripe.APIConnectionError, stripe.RateLimitError, stripe.APIError)
_LOOKS = 6  # a payment takes a moment to show on its invoice
# Every invoice can be paid by card, or by transfer to an account number of the customer's own.
_WAYS_TO_PAY: Any = {
    "payment_method_types": ["card", "customer_balance"],
    "payment_method_options": {
        "customer_balance": {
            "funding_type": "bank_transfer",
            "bank_transfer": {"type": "us_bank_transfer"},
        }
    },
}


def _call[T](what: Callable[[], T]) -> T:
    """Translate Stripe's errors. Its library has already retried the ones worth retrying."""
    try:
        return what()
    except _TEMPORARY as error:
        raise ServiceUnavailable(f"Stripe is not answering ({type(error).__name__})") from error
    except stripe.StripeError as error:
        raise ServiceRefused(f"Stripe refused ({error.code or type(error).__name__})") from error


class StripeBilling:
    name = "stripe"

    def __init__(
        self,
        secret_key: str,
        webhook_secret: str | None,
        *,
        seconds_between_looks: float = 1,
        http: stripe.HTTPClient | None = None,
    ) -> None:
        client = stripe.StripeClient(secret_key, max_network_retries=2, http_client=http)
        self._client = client
        self._api = client.v1
        self._webhook_secret = webhook_secret
        self._is_test_key = "_test_" in secret_key
        self._pause = seconds_between_looks

    # Reading

    def open_invoices(self) -> Sequence[BilledInvoice]:
        return self._list({"status": "open"})

    def paid_invoices(self, customer_id: str) -> Sequence[BilledInvoice]:
        return self._list({"status": "paid", "customer": customer_id})

    def _list(self, chosen: dict[str, str]) -> list[BilledInvoice]:
        def fetch() -> list[BilledInvoice]:
            params: Any = {**chosen, "limit": 100, "expand": ["data.customer"]}
            page = self._api.invoices.list(params)
            # Without a due date an invoice is charged automatically, so there is nothing to chase.
            return [_read(invoice) for invoice in page.auto_paging_iter() if invoice.due_date]

        return _call(fetch)

    def invoice(self, external_id: str) -> BilledInvoice:
        return _read(_call(lambda: self._fetch(external_id)))

    def _fetch(self, external_id: str) -> stripe.Invoice:
        return self._api.invoices.retrieve(external_id, {"expand": ["customer", "payments"]})

    def transfers_since(self, since: datetime) -> Sequence[BankTransfer]:
        def fetch() -> list[BankTransfer]:
            page = self._api.events.list(
                {
                    "type": TRANSFER_ALERT,
                    "created": {"gte": int(since.timestamp())},
                    "limit": 100,
                }
            )
            found = [_transfer(event.data.object) for event in page.auto_paging_iter()]
            return [transfer for transfer in reversed(found) if transfer]

        return _call(fetch)

    def read_alert(self, payload: bytes, signature: str) -> BillingAlert:
        """Reject anything Stripe didn't sign. Raises ServiceRefused."""
        if self._webhook_secret is None:
            raise ServiceRefused("STRIPE_WEBHOOK_SECRET is not set")
        try:
            event = self._client.construct_event(payload, signature, self._webhook_secret)
        except (ValueError, stripe.SignatureVerificationError) as error:
            raise ServiceRefused("The signature is not valid") from error
        about: Any = event.data.object
        if event.type == TRANSFER_ALERT:
            return BillingAlert(event.id, event.type, transfer=_transfer(about))
        chased = isinstance(about, stripe.Invoice) and about.due_date and about.status != "draft"
        return BillingAlert(event.id, event.type, invoice_id=about.id if chased else None)

    # Changing what a customer owes

    def replace(
        self, external_id: str, bills: Sequence[NewBill], *, key: str
    ) -> Sequence[BilledInvoice]:
        return _call(lambda: self._replace(external_id, bills, key))

    def _replace(self, external_id: str, bills: Sequence[NewBill], key: str) -> list[BilledInvoice]:
        """Cancelling the old invoice is the point of no return, so that is what a retry checks.

        Before it, everything we made is only a draft and can be thrown away. After it, the new
        invoices have to go out.
        """
        old = self._fetch(external_id)
        ours = self._made_for(old, key)
        if old.status != "void":
            self._throw_away(ours)
            if old.status != "open":
                raise ServiceRefused(f"{old.number} is {old.status}")
            kept = {line.id for line in old.lines.data}
            if len(bills) == 1 and kept <= {line.id for line in bills[0].lines}:
                return [_read(self._fetch(self._revise(old, bills[0], kept, key)))]
            ours = self._draft_all(old, bills, key)
            try:
                self._api.invoices.void_invoice(old.id)
            except stripe.InvalidRequestError:  # a payment has just started
                self._throw_away(ours)
                raise
        if not ours:
            raise ServiceRefused(f"{old.number} was cancelled by someone else")
        for one in ours:
            if one.status == "draft":
                self._api.invoices.finalize_invoice(one.id, {"auto_advance": False})
        return [_read(self._fetch(one.id)) for one in ours]

    def _made_for(self, old: stripe.Invoice, key: str) -> list[stripe.Invoice]:
        """What an earlier attempt left behind, in the order the customer will see it."""
        customer = cast(stripe.Customer, old.customer)
        page = self._api.invoices.list({"customer": customer.id, "limit": 100})
        found = [one for one in page.auto_paging_iter() if _is_from(one, old.id, key)]
        return sorted(found, key=lambda one: int(_label(one, "part") or 0))

    def _throw_away(self, drafts: Iterable[stripe.Invoice]) -> None:
        for draft in drafts:
            if draft.status == "draft":
                self._api.invoices.delete(draft.id)

    def _revise(self, old: stripe.Invoice, bill: NewBill, kept: set[str], key: str) -> str:
        """One for one. Stripe cancels the old one and issues the new one in a single call."""
        draft = self._api.invoices.create(
            {"from_invoice": {"invoice": old.id, "action": "revision"}}
        )
        self._api.invoices.update(
            draft.id,
            {
                "due_date": _timestamp(bill.due_on),
                "metadata": {"made_for": key},
                "description": bill.description,
            },
        )
        for line in bill.lines:
            if line.id not in kept:
                self._add_line(cast(stripe.Customer, old.customer).id, draft.id, line)
        self._check_total(draft.id, bill.cents)
        self._api.invoices.finalize_invoice(draft.id, {"auto_advance": False})
        return draft.id

    def _draft_all(
        self, old: stripe.Invoice, bills: Sequence[NewBill], key: str
    ) -> list[stripe.Invoice]:
        customer = cast(stripe.Customer, old.customer)
        drafts: list[stripe.Invoice] = []
        label = _DEMO if _label(old, "demo") else {}
        for part, bill in enumerate(bills, start=1):
            draft = self._draft(
                customer.id,
                bill.lines,
                due_on=bill.due_on,
                description=bill.description,
                metadata={"made_for": key, "part": str(part), **label},
                custom_fields=[
                    {"name": field.name, "value": field.value} for field in old.custom_fields or []
                ],
            )
            self._check_total(draft.id, bill.cents)
            drafts.append(draft)
        return drafts

    def _draft(
        self, customer_id: str, lines: Sequence[Line], *, due_on: date, **more: Any
    ) -> stripe.Invoice:
        params: Any = {
            "customer": customer_id,
            "collection_method": "send_invoice",
            "currency": "usd",
            "due_date": _timestamp(due_on),
            "auto_advance": False,  # Stripe must not send reminders of its own
            "pending_invoice_items_behavior": "exclude",
            "payment_settings": _WAYS_TO_PAY,
            **{name: value for name, value in more.items() if value},
        }
        draft = self._api.invoices.create(params)
        for line in reversed(lines):  # Stripe shows the last one first
            self._add_line(customer_id, draft.id, line)
        return draft

    def _add_line(self, customer_id: str, invoice_id: str, line: Line) -> None:
        params: Any = {
            "customer": customer_id,
            "invoice": invoice_id,
            "amount": line.cents,
            "currency": "usd",
            "description": line.text,
            "metadata": _line_labels(line),
        }
        if line.worked_from and line.worked_to:
            params["period"] = {
                "start": _timestamp(line.worked_from),
                "end": _timestamp(line.worked_to),
            }
        self._api.invoice_items.create(params)

    def _check_total(self, draft_id: str, cents: int) -> None:
        """The last look before anything is final: Stripe's own sum has to be the one we meant."""
        draft = self._api.invoices.retrieve(draft_id)
        if draft.total != cents:
            self._throw_away([draft])
            raise ServiceRefused("The new total doesn’t add up")

    def add_order_number(self, external_id: str, number: str) -> BilledInvoice:
        def change() -> BilledInvoice:
            before = self._fetch(external_id)
            others = [f for f in before.custom_fields or [] if f.name != _ORDER_NUMBER]
            fields: Any = [{"name": f.name, "value": f.value} for f in others]
            fields.append({"name": _ORDER_NUMBER, "value": number})
            self._api.invoices.update(external_id, {"custom_fields": fields})
            return _read(self._fetch(external_id))

        return _call(change)

    # Money

    def place(self, external_id: str, *, key: str) -> BilledInvoice:
        def pay(invoice: stripe.Invoice) -> None:
            intent = _intent_of(invoice)
            params: Any = {"amount": invoice.amount_remaining, "currency": invoice.currency}
            try:
                self._api.payment_intents.apply_customer_balance(
                    intent, params, {"idempotency_key": key}
                )
            except stripe.APIError as error:
                # The same key would only repeat this server error, so look first, then use another.
                if (error.http_status or 0) < 500 or self._fetch(external_id).status == "paid":
                    raise
                self._api.payment_intents.apply_customer_balance(
                    intent, params, {"idempotency_key": f"{key}-again"}
                )

        return _call(lambda: self._pay(external_id, pay))

    def mark_paid(self, external_id: str) -> BilledInvoice:
        def pay(invoice: stripe.Invoice) -> None:
            self._api.invoices.pay(invoice.id, {"paid_out_of_band": True})

        return _call(lambda: self._pay(external_id, pay))

    def _pay(self, external_id: str, pay: Callable[[stripe.Invoice], None]) -> BilledInvoice:
        """Looks first, so doing it again changes nothing."""
        invoice = self._fetch(external_id)
        if invoice.status == "open":
            pay(invoice)
            for _ in range(_LOOKS):
                invoice = self._fetch(external_id)
                if invoice.status == "paid":
                    break
                time.sleep(self._pause)
        if invoice.status != "paid":
            if invoice.status == "open":
                raise ServiceUnavailable("Stripe is still working on this payment")
            raise ServiceRefused(f"{invoice.number} is {invoice.status}")
        return _read(invoice)

    # The demo

    def restart_demo(self, customers: Sequence[DemoCustomer]) -> None:
        self._only_in_a_sandbox()
        _call(lambda: self._restart_demo(customers))

    def _restart_demo(self, customers: Sequence[DemoCustomer]) -> None:
        """Each start gets customers of its own, so nothing is left over from the last one.

        Only touches what carries the demo's own label.
        """
        for invoice in self._api.invoices.list({"status": "open", "limit": 100}).auto_paging_iter():
            if _label(invoice, "demo") or _label(invoice, "made_for"):
                self._api.invoices.void_invoice(invoice.id)
        used = sum(
            _label(customer, "demo") == "1" and customer.name == customers[0].name
            for customer in self._api.customers.list({"limit": 100}).auto_paging_iter()
        )

        def bill(customer: DemoCustomer) -> None:
            customer_id = self._add_customer(customer, first_try=used + 1)
            for new in customer.invoices:
                self._add_invoice(customer_id, new)

        with ThreadPoolExecutor(max_workers=len(customers)) as pool:
            list(pool.map(bill, customers))

    def _add_customer(self, new: DemoCustomer, *, first_try: int) -> str:
        """Stripe never gives out a prefix twice, even once its customer is gone: try the next."""
        for number in range(first_try, first_try + MOST_PREFIXES):
            prefix = new.prefix if number == 1 else f"{new.prefix}{number}"
            try:
                return self._api.customers.create(
                    {
                        "name": new.name,
                        "email": new.email,
                        "invoice_prefix": prefix,
                        "metadata": _DEMO,
                        # Stripe must not guess which invoice a transfer is for.
                        "cash_balance": {"settings": {"reconciliation_mode": "manual"}},
                    }
                ).id
            except stripe.InvalidRequestError as error:
                if error.param != "invoice_prefix":
                    raise
        raise ServiceRefused(f"Stripe has no free invoice prefix like {new.prefix}")

    def _add_invoice(self, customer_id: str, new: DemoInvoice) -> None:
        draft = self._draft(
            customer_id,
            new.lines,
            due_on=max(new.due_on, datetime.now(UTC).date() + timedelta(days=1)),
            description=new.description,
            metadata=_DEMO,
            effective_at=_timestamp(new.issued_on),
        )
        self._api.invoices.finalize_invoice(draft.id, {"auto_advance": False})
        if new.paid_on:
            self._api.invoices.pay(draft.id, {"paid_out_of_band": True})

    def pay_by_card(self, external_id: str) -> BillingAlert:
        """What a customer does on Stripe's own page, with a test card."""
        self._only_in_a_sandbox()

        def pay(invoice: stripe.Invoice) -> None:
            self._api.payment_intents.confirm(
                _intent_of(invoice),
                {"payment_method": "pm_card_visa", "return_url": "https://example.com"},
            )

        _call(lambda: self._pay(external_id, pay))
        return BillingAlert(f"demo:{external_id}:{time.time_ns()}", "invoice.paid", external_id)

    def send_transfer(self, customer_id: str, cents: int, reference: str) -> BillingAlert:
        self._only_in_a_sandbox()

        def send() -> BillingAlert:
            before = {t.id for t in self._cash(customer_id)}
            params: Any = {"amount": cents, "currency": "usd"}
            if reference:
                params["reference"] = reference
            self._api.test_helpers.customers.fund_cash_balance(customer_id, params)
            for _ in range(_LOOKS):
                for row in self._cash(customer_id):
                    if row.id not in before and (transfer := _transfer(row)):
                        return BillingAlert(row.id, TRANSFER_ALERT, transfer=transfer)
                time.sleep(self._pause)
            raise ServiceUnavailable("Stripe is still working on this transfer")

        return _call(send)

    def _cash(self, customer_id: str) -> list[stripe.CustomerCashBalanceTransaction]:
        rows = self._api.customers.cash_balance_transactions.list(customer_id, {"limit": 10})
        return list(rows.data)

    def _only_in_a_sandbox(self) -> None:
        if not self._is_test_key:
            raise ServiceRefused("Demo tools only work with a Stripe test key")


def _timestamp(day: date) -> int:
    return int(afternoon(day).timestamp())


def _day(timestamp: int) -> date:
    return datetime.fromtimestamp(timestamp, UTC).date()


def _label(thing: Any, name: str) -> str:
    return getattr(getattr(thing, "metadata", None), name, None) or ""


def _is_from(invoice: stripe.Invoice, old_id: str, key: str) -> bool:
    """A revision has no label until its second call, but its draft names the old invoice."""
    label = _label(invoice, "made_for")
    source = getattr(invoice, "from_invoice", None)
    is_revision = invoice.status == "draft" and bool(source and source.invoice == old_id)
    return label == key or (is_revision and not label)


def _intent_of(invoice: stripe.Invoice) -> str:
    payments = invoice.payments.data if invoice.payments else []
    waiting = [one for one in payments if one.status == "open"] or payments
    if not waiting or not waiting[0].payment.payment_intent:
        raise ServiceRefused(f"{invoice.number} can’t be paid this way")
    return str(waiting[0].payment.payment_intent)


def _transfer(row: Any) -> BankTransfer | None:
    if row.type != "funded":
        return None
    bank = getattr(row.funded, "bank_transfer", None)
    return BankTransfer(
        external_id=row.id,
        customer_id=str(row.customer),
        cents=row.net_amount,
        currency=row.currency,
        reference=getattr(bank, "reference", None) or "",
    )


def _line_labels(line: Line) -> dict[str, str]:
    labels = {"task": line.task}
    if line.hours is not None:
        labels["hours"] = f"{line.hours.normalize():f}"
    if line.rate_cents is not None:
        labels["rate_cents"] = str(line.rate_cents)
    return {name: value for name, value in labels.items() if value}


def _read_line(item: stripe.InvoiceLineItem) -> Line:
    """Hours come from our own labels, or else from quantity × unit price, as agencies bill them."""
    hours, rate = _label(item, "hours"), _label(item, "rate_cents")
    unit_price = getattr(item.pricing, "unit_amount_decimal", None) if item.pricing else None
    if not hours and unit_price is not None and item.quantity and item.quantity > 1:
        hours, rate = str(item.quantity), str(int(Decimal(unit_price)))
    start, end = _day(item.period.start), _day(item.period.end)
    covers_days = start < end  # without a real period, both are the moment it was added
    return Line(
        id=item.id,
        text=item.description or "",
        cents=item.amount,
        hours=Decimal(hours) if hours else None,
        rate_cents=int(rate) if rate else None,
        task=_label(item, "task"),
        worked_from=start if covers_days else None,
        worked_to=end if covers_days else None,
    )


def _read(invoice: stripe.Invoice) -> BilledInvoice:
    customer = cast(stripe.Customer, invoice.customer)
    lines = tuple(_read_line(item) for item in reversed(invoice.lines.data))
    issued = invoice.effective_at or invoice.status_transitions.finalized_at or invoice.created
    paid = invoice.status_transitions.paid_at
    order_number = next(
        (field.value for field in invoice.custom_fields or [] if field.name == _ORDER_NUMBER), ""
    )
    return BilledInvoice(
        external_id=invoice.id,
        customer=BilledCustomer(
            external_id=customer.id,
            # A deleted customer comes back with nothing but an ID.
            name=getattr(customer, "name", None) or invoice.customer_name or "Unnamed customer",
            email=getattr(customer, "email", None) or invoice.customer_email,
        ),
        number=invoice.number or invoice.id,
        description=invoice.description or (lines[0].text if lines else ""),
        amount_due=invoice.total,
        amount_paid=invoice.amount_paid,
        currency=invoice.currency,
        issued_at=datetime.fromtimestamp(issued, UTC),
        due_at=datetime.fromtimestamp(invoice.due_date or issued, UTC),
        status=InvoiceStatus(invoice.status or "open"),
        lines=lines,
        paid_at=datetime.fromtimestamp(paid, UTC) if paid else None,
        pay_url=invoice.hosted_invoice_url,
        pdf_url=invoice.invoice_pdf,
        order_number=order_number,
        made_for=_label(invoice, "made_for"),
    )
