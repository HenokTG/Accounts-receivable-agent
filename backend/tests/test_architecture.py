"""The inner layers must not know about the outer ones. This test keeps it that way."""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1] / "src" / "receivables"
MAY_IMPORT = {
    "domain": {"domain"},
    "application": {"domain", "application", "db"},
    "db": {"domain", "db"},
}
NO_OUTSIDE_WORLD = {"stripe", "httpx", "google", "fastapi", "requests"}


def imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


@pytest.mark.parametrize("layer", MAY_IMPORT)
def test_layers_only_look_inwards(layer: str) -> None:
    for path in (ROOT / layer).rglob("*.py"):
        found = imports(path)
        ours = {name.split(".")[1] for name in found if name.startswith("receivables.")}
        assert ours <= MAY_IMPORT[layer], f"{path.name} reaches outwards"
        assert not {name.split(".")[0] for name in found} & NO_OUTSIDE_WORLD, path.name


def test_the_rules_touch_no_database() -> None:
    for path in (ROOT / "domain").rglob("*.py"):
        assert not any(name.startswith("sqlalchemy") for name in imports(path)), path.name
