"""A few of Stripe's endpoints with the rules that matter, each one checked in a real sandbox.

It can lose the connection at any request, before or after the request has done its work.
"""

import json
import re
from collections.abc import Callable
from itertools import count
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import stripe

NOW = 1_799_600_000  # 10 January 2027
type Form = dict[str, Any]
type Answer = tuple[int, Any]


class Refused(Exception):
    def __init__(self, message: str, **more: str) -> None:
        super().__init__(message)
        self.answer = {"type": "invalid_request_error", "message": message, **more}


def _form(text: str) -> Form:
    """Turn "metadata[made_for]=k&custom_fields[0][name]=PO" back into nested values."""
    root: Form = {}
    for name, value in parse_qsl(text, keep_blank_values=True):
        *path, last = re.findall(r"[^\[\]]+", name)
        place = root
        for step in path:
            place = place.setdefault(step, {})
        place[last] = value
    return root


def _values(form: Form, name: str) -> list[Any]:
    return list(form.get(name, {}).values())


class PretendStripe(stripe.HTTPClient):
    name = "test"

    def __init__(self) -> None:
        super().__init__()
        self._ids = count(1)
        self.requests: list[str] = []
        self.customers: dict[str, Form] = {}
        self.invoices: dict[str, Form] = {}
        self.cash: list[Form] = []  # newest first, like Stripe
        self.used_prefixes: set[str] = set()
        self.already_charging = False  # a customer has just pressed "Pay"
        self.answers: list[Answer] = []  # given instead of the real one
        self.lose_connection_at: int | None = None
        self.after_the_work = False
        self.after_each: Callable[[], None] = lambda: None

    # The connection

    def request(
        self, method: str, url: str, headers: Any, post_data: Any = None, **_: Any
    ) -> tuple[str, int, dict[str, str]]:
        parts = urlsplit(url)
        path = parts.path.removeprefix("/v1/")
        self.requests.append(f"{method.upper()} {path}")
        lost = self.lose_connection_at == len(self.requests)
        if lost and not self.after_the_work:
            raise stripe.APIConnectionError("The power went", should_retry=False)
        try:
            status, body = (
                self.answers.pop(0)
                if self.answers and method.upper() == "POST"
                else (200, self._answer(method.upper(), path, _form(post_data or parts.query)))
            )
        except Refused as error:
            status, body = 400, {"error": error.answer}
        self.after_each()
        if lost:
            raise stripe.APIConnectionError("The power went", should_retry=False)
        return json.dumps(body), status, {"stripe-should-retry": "false"}

    def close(self) -> None: ...

    # What it can do

    def _answer(self, method: str, path: str, sent: Form) -> Any:
        match [method, *path.split("/")]:
            case ["GET", "invoices"]:
                return _list([i for i in map(self._shown, self.invoices) if _matches(i, sent)])
            case ["GET", "invoices", invoice_id]:
                return self._shown(invoice_id)
            case ["POST", "invoices"]:
                return self._shown(self._create_invoice(sent))
            case ["DELETE", "invoices", invoice_id]:
                if self.invoices[invoice_id]["status"] != "draft":
                    raise Refused("You can only delete draft invoices.")
                del self.invoices[invoice_id]
                return {"id": invoice_id, "object": "invoice", "deleted": True}
            case ["POST", "invoices", invoice_id]:
                self._update(self.invoices[invoice_id], sent)
                return self._shown(invoice_id)
            case ["POST", "invoices", invoice_id, action]:
                getattr(self, f"_{action}")(self.invoices[invoice_id])
                return self._shown(invoice_id)
            case ["POST", "invoiceitems"]:
                return self._add_line(sent)
            case ["POST", "payment_intents", intent, "confirm" | "apply_customer_balance"]:
                self._pay(self.invoices[intent.removeprefix("pi_")])
                return {"id": intent, "object": "payment_intent"}
            case ["GET", "customers"]:
                return _list(list(self.customers.values()))
            case ["POST", "customers"]:
                return self._create_customer(sent)
            case ["GET", "customers", _, "cash_balance_transactions"]:
                return _list(self.cash)
            case ["POST", "test_helpers", "customers", customer_id, "fund_cash_balance"]:
                return self._fund(customer_id, sent)
            case ["GET", "events"]:
                return _list([_event(row) for row in self.cash])
        raise AssertionError(f"{method} {path} isn’t part of the pretend Stripe")

    def add_customer(self, name: str = "Atlas Freight", **more: Any) -> str:
        customer_id = f"cus_{next(self._ids)}"
        self.customers[customer_id] = {
            "id": customer_id,
            "object": "customer",
            "name": name,
            "email": "pay@atlas.example",
            "metadata": {},
            **more,
        }
        return customer_id

    def _create_customer(self, sent: Form) -> Form:
        prefix = sent["invoice_prefix"]
        if prefix in self.used_prefixes:
            raise Refused("You cannot reuse this prefix.", param="invoice_prefix")
        self.used_prefixes.add(prefix)
        return self.customers[self.add_customer(**sent)]

    def _create_invoice(self, sent: Form) -> str:
        if source := sent.get("from_invoice"):
            if len(sent) > 1:
                raise Refused("You may not combine from_invoice with other parameters.")
            old = self.invoices[source["invoice"]]
            lines = [{**line, "id": f"il_{next(self._ids)}"} for line in old["lines"]]
            return self.add_invoice(
                old["customer"], lines, status="draft", from_invoice=source, copy=old
            )
        fields = {name: sent[name] for name in ("description", "metadata") if name in sent}
        return self.add_invoice(
            sent["customer"],
            [],
            status="draft",
            due_date=int(sent["due_date"]),
            effective_at=int(sent["effective_at"]) if "effective_at" in sent else None,
            custom_fields=_values(sent, "custom_fields"),
            **fields,
        )

    def add_invoice(
        self,
        customer_id: str,
        lines: list[Form],
        *,
        status: str = "open",
        copy: Form | None = None,
        **more: Any,
    ) -> str:
        invoice_id = f"in_{next(self._ids)}"
        copied = {name: (copy or {}).get(name) for name in ("custom_fields", "description")}
        self.invoices[invoice_id] = {
            "id": invoice_id,
            "object": "invoice",
            "customer": customer_id,
            "status": status,
            "currency": "usd",
            "created": NOW,
            "due_date": NOW - 86_400,
            "number": None if status == "draft" else f"ATLAS-{invoice_id[3:]:0>4}",
            "metadata": {},
            "paid": 0,
            "status_transitions": {"finalized_at": NOW, "paid_at": None},
            **copied,
            "lines": lines,
            **more,
        }
        return invoice_id

    def _update(self, invoice: Form, sent: Form) -> None:
        if invoice["status"] != "draft" and {"due_date", "description"} & set(sent):
            raise Refused("This invoice can’t be edited any more.")
        if "due_date" in sent:
            invoice["due_date"] = int(sent["due_date"])
        if "custom_fields" in sent:
            invoice["custom_fields"] = _values(sent, "custom_fields")
        invoice["metadata"] |= sent.get("metadata", {})
        invoice["description"] = sent.get("description", invoice["description"])

    def _add_line(self, sent: Form) -> Form:
        invoice = self.invoices[sent["invoice"]]
        if invoice["status"] != "draft":
            raise Refused("Lines can only be added to a draft.")
        line = make_line(f"il_{next(self._ids)}", sent["description"], int(sent["amount"]))
        line["metadata"] = sent.get("metadata", {})
        if period := sent.get("period"):
            line["period"] = {name: int(moment) for name, moment in period.items()}
        invoice["lines"].insert(0, line)  # the newest line comes first
        return {"id": f"ii_{next(self._ids)}", "object": "invoiceitem"}

    def _finalize(self, invoice: Form) -> None:
        if invoice["status"] != "draft":
            raise Refused("This invoice is already finalized.")
        if source := invoice.get("from_invoice"):
            self._void(self.invoices[source["invoice"]])
        invoice |= {"status": "open", "number": f"ATLAS-{invoice['id'][3:]:0>4}"}

    def _void(self, invoice: Form) -> None:
        if invoice["status"] != "open" or self.already_charging:
            raise Refused("You can’t void this invoice, because a payment is under way.")
        invoice["status"] = "void"

    def _pay(self, invoice: Form) -> None:
        if invoice["status"] != "open":
            raise Refused("Only open invoices can be paid.")
        invoice["status"] = "paid"
        invoice["paid"] = _total(invoice)
        invoice["status_transitions"]["paid_at"] = NOW + 86_400

    def _fund(self, customer_id: str, sent: Form) -> Form:
        bank = {"bank_transfer": {"reference": sent.get("reference")}}
        row = {
            "id": f"ccsbtxn_{next(self._ids)}",
            "object": "customer_cash_balance_transaction",
            "type": "funded",
            "customer": customer_id,
            "net_amount": int(sent["amount"]),
            "currency": sent["currency"],
            "funded": bank,
        }
        self.cash.insert(0, row)
        return row

    # What it shows

    def _shown(self, invoice_id: str) -> Form:
        if invoice_id not in self.invoices:
            raise Refused("No such invoice", code="resource_missing")
        invoice = self.invoices[invoice_id]
        total = _total(invoice)
        is_open = invoice["status"] == "open"
        payment = {
            "object": "invoice_payment",
            "status": "open" if is_open else "paid",
            "payment": {"type": "payment_intent", "payment_intent": f"pi_{invoice_id}"},
        }
        return {
            "effective_at": None,
            "customer_name": "Atlas Freight",
            "customer_email": "old@atlas.example",
            "hosted_invoice_url": f"https://invoice.stripe.com/i/{invoice_id}",
            "invoice_pdf": f"https://pay.stripe.com/invoice/{invoice_id}/pdf",
            **{name: value for name, value in invoice.items() if name != "paid"},
            "customer": self.customers[invoice["customer"]],
            "total": total,
            "amount_due": total,
            "amount_paid": invoice["paid"],
            "amount_remaining": total - invoice["paid"],
            "lines": _list(invoice["lines"]),
            "payments": _list([] if invoice["status"] == "draft" else [payment]),
        }

    @property
    def owed(self) -> int:
        """What customers would add up if they looked at their open invoices now."""
        return sum(_total(i) for i in self.invoices.values() if i["status"] == "open")

    def with_status(self, status: str) -> list[Form]:
        return [i for i in self.invoices.values() if i["status"] == status]


def make_line(line_id: str, text: str, cents: int, **more: Any) -> Form:
    return {
        "id": line_id,
        "object": "line_item",
        "description": text,
        "amount": cents,
        "quantity": 1,
        "period": {"start": NOW, "end": NOW},
        "pricing": None,
        "metadata": {},
        **more,
    }


def _total(invoice: Form) -> int:
    return sum(line["amount"] for line in invoice["lines"])


def _matches(invoice: Form, wanted: Form) -> bool:
    return (
        wanted.get("status", invoice["status"]) == invoice["status"]
        and wanted.get("customer", invoice["customer"]["id"]) == invoice["customer"]["id"]
    )


def _list(rows: list[Any]) -> Form:
    return {"object": "list", "has_more": False, "url": "/v1/things", "data": rows}


def _event(row: Form) -> Form:
    kind = "customer_cash_balance_transaction.created"
    return {"id": f"evt_{row['id']}", "object": "event", "type": kind, "data": {"object": row}}
