"""Asking the model. Plain code checks every answer before anything is done with it, and when a
check fails, the other model gets one try. The evals measure these same three functions."""

import logging
from collections.abc import Callable, Sequence

from receivables.application.ports import (
    Dispute,
    LanguageModel,
    ModelUnavailable,
    ReplyContext,
    Trace,
    WritingContext,
)
from receivables.domain.evidence import CheckedInvestigation, check_investigation
from receivables.domain.reading import CheckedReading, InvoiceRef, check_reading
from receivables.domain.wording import Words, problem_with

log = logging.getLogger(__name__)


def understand(
    model: LanguageModel, context: ReplyContext, invoices: Sequence[InvoiceRef], trace: Trace
) -> CheckedReading:
    def read(careful: bool) -> CheckedReading:
        reading = model.read_reply(context, trace, careful=careful)
        return check_reading(
            reading, reply=context.reply, invoices=invoices, said_on=context.said_on
        )

    return _twice_if_needed(read, lambda checked: bool(checked.problems))


def look_into(model: LanguageModel, dispute: Dispute, trace: Trace) -> CheckedInvestigation:
    def look(careful: bool) -> CheckedInvestigation:
        found = model.investigate(dispute, trace, careful=careful)
        return check_investigation(found, dispute.lines, dispute.records)

    return _twice_if_needed(look, lambda checked: bool(checked.problem))


def _twice_if_needed[T](ask: Callable[[bool], T], failed: Callable[[T], bool]) -> T:
    first = ask(False)
    if not failed(first):
        return first
    try:
        second = ask(True)
    except ModelUnavailable:
        return first
    return first if failed(second) else second


def choose_words(
    model: LanguageModel, templates: LanguageModel, context: WritingContext, trace: Trace
) -> tuple[Words, str]:
    """The model's words are used only if they stick to the rules. Code adds every fact."""
    try:
        words = model.write_words(context, trace)
        problem = problem_with(words)
    except ModelUnavailable as error:
        problem = str(error)
    if problem is None:
        return words, model.name
    log.warning("using a template because %s", problem)
    return templates.write_words(context, trace), templates.name
