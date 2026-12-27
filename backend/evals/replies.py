"""How well are customers' replies understood?

    python -m evals.replies              # uses GEMINI_API_KEY from .env, about 5 minutes
    python -m evals.replies --built-in   # the plain-rules reader, no key needed

replies.json was used while working on the prompt. unseen.json was not, so its score is the
fairer one. Keep it that way: when a reply from it leads to a change, move it to replies.json.

Each reply goes through the same code as a real one: the model, the checks, and a second opinion
if the checks fail. Three outcomes are possible:

    right    the agent did what a careful person would do
    asked    it passed the reply to the owner when it could have handled it (safe, but a cost)
    wrong    it acted on a misreading (the one that matters)
"""

import json
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any
from uuid import uuid4

from evals.shared import HERE, choose_model, cost_of, options, patiently, save, table
from receivables.application.asking import understand
from receivables.application.ports import (
    InvoiceFacts,
    LanguageModel,
    ModelCall,
    ModelUnavailable,
    ReplyContext,
)
from receivables.domain.kinds import PointKind
from receivables.domain.reading import CheckedReading, InvoiceRef, Point

MONDAY = date(2027, 1, 11)
INVOICES = (
    InvoiceFacts("ATLAS-0001", "Driver sign-up page", "$1,900", date(2027, 1, 2)),
    InvoiceFacts("ATLAS-0002", "Photography day", "$1,200", date(2027, 1, 8)),
)
REFS = tuple(InvoiceRef(uuid4(), invoice.number) for invoice in INVOICES)
NUMBERS = {ref.id: ref.number for ref in REFS}
FOR_THE_OWNER = {PointKind.OTHER, PointKind.PERSON, PointKind.COMPLAINT}
COLUMNS = ("right", "asked", "wrong", "no answer")


def describe(checked: CheckedReading) -> str:
    if checked.problems:
        return f"owner ({checked.problems[0]})"
    parts = [
        [p.kind, "+".join(NUMBERS[i][-1] for i in p.invoice_ids), p.day, p.order_number, p.contact]
        for p in checked.points
    ]
    return "; ".join(" ".join(str(x) for x in part if x) for part in parts) or "nothing"


def fits(point: Point, wanted: dict[str, Any]) -> bool:
    numbers = [NUMBERS[i] for i in point.invoice_ids]
    return (
        point.kind in wanted["kind"].split("|")
        and wanted.get("invoices", numbers) == numbers
        and ("day" not in wanted or str(point.day or "null") in wanted["day"].split("|"))
        and wanted.get("number", point.order_number) == point.order_number
        and wanted.get("contact", point.contact) == point.contact
    )


def score(expect: Any, checked: CheckedReading) -> str:
    kinds = {point.kind for point in checked.points}
    if expect == "owner":
        return "right" if checked.problems or kinds & FOR_THE_OWNER else "wrong"
    left = list(checked.points)
    for wanted in expect:
        found = next((point for point in left if fits(point, wanted)), None)
        if found is None:
            break
        left.remove(found)
    else:
        if not left and not checked.problems:
            return "right"
    return "asked" if checked.problems or kinds & {PointKind.OTHER, PointKind.PERSON} else "wrong"


def read(model: LanguageModel, case: dict[str, Any], calls: list[ModelCall]) -> tuple[str, str]:
    context = ReplyContext(
        "Fernhill Studio", "Atlas Freight", INVOICES, case["reply"], MONDAY, case.get("ours", "")
    )
    try:
        checked = patiently(lambda: understand(model, context, REFS, calls.append))
    except ModelUnavailable as error:
        return "no answer", str(error)
    return score(case["expect"], checked), describe(checked)


def main() -> None:
    chosen = options("Score how replies are read").parse_args()
    model, calls = choose_model(built_in=chosen.built_in), list[ModelCall]()
    report: list[str] = []
    for file in ("replies", "unseen"):
        cases = json.loads((HERE / f"{file}.json").read_text(encoding="utf-8"))
        cases = [case for case in cases if chosen.only in case["type"]]
        totals: dict[str, Counter[str]] = defaultdict(Counter)
        misses: list[str] = []
        with ThreadPoolExecutor(4) as pool:
            results = pool.map(lambda case: read(model, case, calls), cases)
            for case, (outcome, got) in zip(cases, results, strict=True):
                totals[case["type"]][outcome] += 1
                line = f"{outcome}: {case['reply'][:90]!r} → {got}"
                print(line, flush=True)
                if outcome != "right":
                    misses.append(f"- {line}")
        title = "Used while writing the prompt" if file == "replies" else "Never seen before"
        report += [f"## {title}: {len(cases)} replies", table("Reply", COLUMNS, totals.items())]
        report += ["Not right:\n\n" + "\n".join(misses)] if misses else []
    report.append(cost_of(calls))
    if not chosen.only:
        save("replies-built-in" if chosen.built_in else "replies", "\n\n".join(report))
    else:
        print("\n\n".join(report))


if __name__ == "__main__":
    main()
