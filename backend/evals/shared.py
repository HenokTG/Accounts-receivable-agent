"""What the evals have in common: the model with the free tier's pace, the count and the table."""

import argparse
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from threading import Lock
from typing import Any

from google.genai import types

from receivables.adapters.built_in import BuiltInModel
from receivables.adapters.gemini import GeminiModel
from receivables.application.ports import LanguageModel, ModelCall, ModelUnavailable
from receivables.config import Settings

HERE = Path(__file__).parent
SECONDS_BETWEEN = 4.2  # the free tier allows 15 requests a minute for each model


class PacedGemini(GeminiModel):
    """Waits for its turn, so a run measures the model and not the limit of the free tier."""

    def __init__(self, settings: Settings) -> None:
        assert settings.gemini_api_key  # noqa: S101
        super().__init__(
            settings.gemini_api_key.get_secret_value(),
            settings.gemini_model,
            settings.gemini_backup_model,
            seconds=30,
        )
        self._turn = Lock()
        self._next: dict[str, float] = defaultdict(float)

    def _generate(self, model: str, *rest: Any) -> Any:
        with self._turn:
            start = max(time.monotonic(), self._next[model])
            self._next[model] = start + SECONDS_BETWEEN
        time.sleep(max(0.0, start - time.monotonic()))
        return super()._generate(model, *rest)

    def play(self, role: str, so_far: str) -> str:
        """The backup model plays a customer, so the agent isn't talking to itself. When it's too
        busy, the main one does."""
        return patiently(lambda: self._play(role, so_far))

    def _play(self, role: str, so_far: str) -> str:
        config = types.GenerateContentConfig(system_instruction=role, temperature=0.7)
        try:
            answer, _ = self._generate(self._backup, "Play a customer", so_far, config)
        except ModelUnavailable:
            answer, _ = self._generate(self._main, "Play a customer", so_far, config)
        return (answer.text or "").strip()


def patiently[T](ask: Callable[[], T]) -> T:
    """When Gemini is busy, the app tries again a few minutes later. The evals wait as well, so
    they measure the answers and not how busy it is today."""
    for pause in (15, 30, 60):
        try:
            return ask()
        except ModelUnavailable:
            time.sleep(pause)
    return ask()


def options(what: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=what)
    parser.add_argument("--built-in", action="store_true", help="use the plain rules, not Gemini")
    parser.add_argument(
        "--only", default="", help="only the cases whose name or type contains this"
    )
    return parser


def choose_model(*, built_in: bool) -> LanguageModel:
    if built_in:
        return BuiltInModel()
    settings = Settings()
    if settings.gemini_api_key is None:
        raise SystemExit("Set GEMINI_API_KEY, or try --built-in.")
    return PacedGemini(settings)


def table(first: str, columns: Sequence[str], rows: Iterable[tuple[str, Counter[str]]]) -> str:
    lines = [f"| {first} | {' | '.join(columns)} |", f"|---|{'--:|' * len(columns)}"]
    total: Counter[str] = Counter()
    for name, count in rows:
        total += count
        lines.append(f"| {name} | {' | '.join(str(count[column]) for column in columns)} |")
    lines.append(f"| **all** | {' | '.join(f'**{total[column]}**' for column in columns)} |")
    return "\n".join(lines)


def cost_of(calls: Sequence[ModelCall]) -> str:
    models = Counter(call.model for call in calls)
    tokens = sum(call.tokens_in for call in calls), sum(call.tokens_out for call in calls)
    asked = ", ".join(f"{count} × {model}" for model, count in models.items()) or "none"
    return f"Requests: {asked}. Tokens: {tokens[0]:,} in, {tokens[1]:,} out."


def save(name: str, text: str) -> None:
    folder = HERE / "results"
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.md").write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"\n{text}\n\nSaved in evals/results/{name}.md")
