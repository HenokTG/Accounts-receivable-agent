"""Typed JSON for the parts of the state that aren't worth a table of their own.

Everything is checked again when it's read, so a row that doesn't fit fails loudly.
"""

from collections.abc import Mapping
from typing import Any, get_args

from pydantic import TypeAdapter

from receivables.domain import effects, events, state
from receivables.domain.bill import Line


class Tagged[T]:
    """One of several dataclasses, stored together with its name."""

    def __init__(self, kinds: tuple[type, ...]) -> None:
        self._kinds = {kind.__name__: TypeAdapter[Any](kind) for kind in kinds}

    def dump(self, value: T) -> dict[str, Any]:
        name = type(value).__name__
        return {"type": name, **self._kinds[name].dump_python(value, mode="json")}

    def load(self, data: Mapping[str, Any]) -> T:
        fields = dict(data)
        loaded: T = self._kinds[fields.pop("type")].validate_python(fields)
        return loaded


WORK = Tagged[effects.Work](get_args(effects.Work.__value__))
CASE_DATA = Tagged[state.CaseData](get_args(state.CaseData.__value__))
LINES = TypeAdapter(tuple[Line, ...])
BLOCKS = TypeAdapter(tuple[state.Block, ...])
QUESTION = TypeAdapter(state.Question)
REPLY = TypeAdapter(state.Reply)

_HAPPENINGS = Tagged[events.Happening](
    tuple(k for k in get_args(events.Happening.__value__) if k is not events.WorkFailed)
)


def dump_happening(what: events.Happening) -> dict[str, Any]:
    if isinstance(what, events.WorkFailed):  # writing and sending an email look the same inside
        return {"type": "WorkFailed", "work": WORK.dump(what.work), "why": what.why}
    return _HAPPENINGS.dump(what)


def load_happening(data: Mapping[str, Any]) -> events.Happening:
    if data["type"] == "WorkFailed":
        return events.WorkFailed(WORK.load(data["work"]), data["why"])
    return _HAPPENINGS.load(data)
