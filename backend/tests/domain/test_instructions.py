from datetime import date
from uuid import uuid4

import pytest

from receivables.domain.instructions import (
    UNTIL_TOLD,
    CheckedInstruction,
    InstructionReading,
    Named,
    check_instruction,
)

TODAY = date(2027, 1, 11)
ATLAS = Named(uuid4(), "Atlas Freight")
HARBOR = Named(uuid4(), "Harbor & Pine Coffee")
INVOICE = Named(uuid4(), "ATLAS-0001")


def check(**reading: object) -> CheckedInstruction:
    return check_instruction(
        InstructionReading.model_validate(reading),
        customers=[ATLAS, HARBOR],
        invoices=[INVOICE],
        today=TODAY,
    )


def test_hold_a_customer_until_a_day() -> None:
    result = check(
        kind="hold_customer",
        customer_name="Atlas Freight",
        day_words="until Friday",
        day="2027-01-15",
    )
    assert (result.target_id, result.until) == (ATLAS.id, date(2027, 1, 15))
    assert result.summary == "Don’t chase Atlas Freight until Friday 15 January"


def test_hold_with_no_day_lasts_until_told_otherwise() -> None:
    result = check(kind="hold_invoice", invoice_number="ATLAS-0001")
    assert (result.target_id, result.until) == (INVOICE.id, UNTIL_TOLD)


@pytest.mark.parametrize(
    "reading",
    [
        {"kind": "not_supported"},
        {"kind": "hold_customer", "customer_name": "Someone Else"},
        {"kind": "hold_customer", "customer_name": "a"},  # matches both, so it is a guess
        {"kind": "set_approval_limit", "dollars": 0},
        {"kind": "set_tone"},
        {
            "kind": "hold_customer",
            "customer_name": "Atlas Freight",
            "day_words": "until Friday",
            "day": "2027-01-20",
        },
    ],
)
def test_anything_unclear_changes_nothing(reading: dict[str, object]) -> None:
    assert not check(**reading).understood


def test_a_new_limit() -> None:
    result = check(kind="set_approval_limit", dollars=500)
    assert (result.cents, result.understood) == (50_000, True)
