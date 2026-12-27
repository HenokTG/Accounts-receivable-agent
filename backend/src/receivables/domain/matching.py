"""Which invoices a bank transfer is for. The first rule that fits wins, and a guess never does."""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import combinations
from uuid import UUID

from receivables.domain.kinds import CaseState
from receivables.domain.state import Customer, DisputeData, Invoice, PlanData, Transfer

MOST_IN_A_GROUP = 5
MOST_TO_COMBINE = 16  # beyond this, some group would nearly always fit by chance


@dataclass(frozen=True)
class Match:
    invoice_ids: tuple[UUID, ...]
    why: str


@dataclass(frozen=True)
class WaitsFor:
    """The amount fits a disputed invoice once the credit under discussion is taken off."""

    case_id: UUID


def find_home(customer: Customer, transfer: Transfer) -> Match | WaitsFor | None:
    """None means that only the customer can say."""
    taken = {i for other in customer.transfers if not other.placed for i in other.chosen}
    invoices = [
        invoice
        for invoice in customer.open_invoices
        if invoice.currency == transfer.currency
        and invoice.id not in taken
        and not invoice.replacing
    ]

    named = [i for i in invoices if _names_in(transfer.reference, i, customer)]
    exact = [i for i in named if i.owed == transfer.cents]
    if exact:
        return Match((exact[0].id,), f"The reference names {exact[0].number}.")
    if len(named) > 1 and sum(i.owed for i in named) == transfer.cents:
        return Match(tuple(i.id for i in named), "The reference names each of them.")

    disputes = [
        case
        for case in customer.open_cases
        if isinstance(case.data, DisputeData) and not case.data.answered
    ]
    free = [i for i in invoices if not any(case.covers(i.id) for case in disputes)]
    plans = _parts_of_plans(customer)
    same = [group for group in _groups(free, plans, sizes=(1,)) if _sum(group) == transfer.cents]
    if len(same) == 1:
        return Match(
            (same[0][0].id,), f"{same[0][0].number} is the only open invoice for this amount."
        )
    if not same and len(free) <= MOST_TO_COMBINE:
        sizes = range(2, MOST_IN_A_GROUP + 1)
        fits = [group for group in _groups(free, plans, sizes) if _sum(group) == transfer.cents]
        if len(fits) == 1:
            return Match(
                tuple(i.id for i in fits[0]), "They are the only open invoices that add up to it."
            )

    for case in disputes:
        if case.state is not CaseState.OWNER or not isinstance(case.data, DisputeData):
            continue
        about = next((i for i in invoices if case.covers(i.id)), None)
        credit = case.data.credit_cents
        if about and credit and about.owed - credit == transfer.cents:
            return WaitsFor(case.id)
    return None


def _sum(group: Sequence[Invoice]) -> int:
    return sum(invoice.owed for invoice in group)


def _groups(
    invoices: Sequence[Invoice], plans: Sequence[frozenset[UUID]], sizes: Sequence[int]
) -> Iterator[tuple[Invoice, ...]]:
    """Every group of these sizes. Of equal parts of one plan, the earliest always go first."""
    for size in sizes:
        for group in combinations(invoices, size):
            chosen = {invoice.id for invoice in group}
            if not any(_skips_an_earlier_part(i, invoices, chosen, plans) for i in group):
                yield group


def _skips_an_earlier_part(
    invoice: Invoice,
    invoices: Sequence[Invoice],
    chosen: set[UUID],
    plans: Sequence[frozenset[UUID]],
) -> bool:
    plan = next((parts for parts in plans if invoice.id in parts), frozenset())
    return any(
        other.id in plan
        and other.id not in chosen
        and other.owed == invoice.owed
        and (other.due_on, other.number) < (invoice.due_on, invoice.number)
        for other in invoices
    )


def _parts_of_plans(customer: Customer) -> list[frozenset[UUID]]:
    return [
        frozenset(case.invoice_ids)
        for case in customer.open_cases
        if isinstance(case.data, PlanData) and case.data.accepted_on
    ]


def _names_in(reference: str, invoice: Invoice, customer: Customer) -> bool:
    """Does the reference name this invoice, or an old one that it replaced?"""
    text = _plain(reference)
    by_id = {i.id: i for i in customer.invoices}
    current: Invoice | None = invoice
    while current:
        if re.search(rf"{re.escape(_plain(current.number))}(?!\d)", text):
            return True
        current = by_id.get(current.replaces) if current.replaces else None
    return False


def _plain(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper())
