"""Does the investigation of a dispute come to the right answer, and to the same one every time?

    python -m evals.disputes --times 3      # Gemini, about 15 minutes on the free tier
    python -m evals.disputes --built-in     # the plain rules, no key needed

Each case goes through the same code as a real one: the model looks up records and reports, code
adds everything up again, and another model gets one try if the two disagree. Then one of these:

    right    the right verdict and the right credit, or the owner decides because nothing settles it
    asked    the owner gets the records without a suggestion, although they do settle it
    wrong    a wrong credit was suggested, or a wrong bill was defended
"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from evals.dispute_cases import CASES, DisputeCase
from evals.shared import choose_model, cost_of, options, patiently, save, table
from receivables.application.asking import look_into
from receivables.application.ports import Dispute, LanguageModel, ModelCall, ModelUnavailable
from receivables.domain.evidence import CheckedInvestigation, settled_lines
from receivables.domain.kinds import Verdict

COLUMNS = ("right", "asked", "wrong", "no answer")


def score(case: DisputeCase, checked: CheckedInvestigation) -> str:
    verdicts = {finding.line_id: finding.verdict for finding in checked.findings}
    left_open = bool(checked.problem) or not verdicts or Verdict.CANNOT_TELL in verdicts.values()
    if not case.verdicts:
        return "right" if left_open and not checked.credit_cents else "wrong"
    right = all(verdicts.get(ref) in allowed for ref, allowed in case.verdicts.items())
    if right and checked.credit_cents == case.credit * 100:
        return "right"
    return "asked" if left_open and not checked.credit_cents else "wrong"


def describe(checked: CheckedInvestigation) -> str:
    if checked.problem:
        return f"no suggestion: {checked.problem}"
    found = ", ".join(f"{finding.line_id} {finding.verdict}" for finding in checked.findings)
    return f"{found}, credit ${checked.credit_cents / 100:,.0f}"


def look(model: LanguageModel, case: DisputeCase, calls: list[ModelCall]) -> tuple[str, str]:
    dispute = Dispute(
        agency_name="Fernhill Studio",
        customer_name="Atlas Freight",
        invoice_number="ATLAS-0002",
        lines=settled_lines(case.lines),
        said=(case.letter,),
        letter=case.letter,
        records=case.records,
    )
    try:
        checked = patiently(lambda: look_into(model, dispute, calls.append))
    except ModelUnavailable as error:
        return "no answer", str(error)
    return score(case, checked), describe(checked)


def main() -> None:
    parser = options("Score how disputes are investigated")
    parser.add_argument("--times", type=int, default=1, help="how often to look into each case")
    chosen = parser.parse_args()
    model, calls = choose_model(built_in=chosen.built_in), list[ModelCall]()
    cases = [case for case in CASES if chosen.only in case.name]
    runs = [case for _ in range(chosen.times) for case in cases]
    outcomes: dict[str, list[tuple[str, str]]] = {case.name: [] for case in cases}
    with ThreadPoolExecutor(6) as pool:
        for case, result in zip(runs, pool.map(lambda c: look(model, c, calls), runs), strict=True):
            outcomes[case.name].append(result)
            print(f"{result[0]}: {case.name} → {result[1]}", flush=True)

    rows = [(name, Counter(outcome for outcome, _ in found)) for name, found in outcomes.items()]
    steady = sum(count["right"] == chosen.times for _, count in rows)
    misses = [
        f"- {name}: {outcome} ({got})"
        for name, found in outcomes.items()
        for outcome, got in found
        if outcome != "right"
    ]
    report = [
        f"## {len(cases)} disputes, looked into {chosen.times} times each",
        f"Right every time: **{steady} of {len(cases)}**",
        table("Dispute", COLUMNS, rows),
        *(["Not right:\n\n" + "\n".join(misses)] if misses else []),
        cost_of(calls),
    ]
    if chosen.only:
        print("\n\n".join(report))
    else:
        save("disputes-built-in" if chosen.built_in else "disputes", "\n\n".join(report))


if __name__ == "__main__":
    main()
