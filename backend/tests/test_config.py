"""Settings: real services need a password, and no mistake ever prints a key."""

from typing import Any

import pytest
from pydantic import ValidationError

from receivables.config import Settings


@pytest.fixture(autouse=True)
def nothing_set(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*Settings.model_fields, "RENDER_EXTERNAL_URL"):
        monkeypatch.delenv(name.upper(), raising=False)


def settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_a_fresh_copy_needs_no_settings() -> None:
    assert not settings().uses_real_services


@pytest.mark.parametrize(
    "keys",
    [
        {"stripe_secret_key": "a-secret-value"},
        {"gemini_api_key": "a-secret-value"},
        {"agentmail_api_key": "a-secret-value", "agentmail_inbox": "a@agentmail.to"},
        {"harvest_access_token": "a-secret-value", "harvest_account_id": "42"},
    ],
)
def test_real_services_need_a_password(keys: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="Set OWNER_PASSWORD") as mistake:
        settings(**keys)
    assert "a-secret-value" not in str(mistake.value)

    allowed = settings(**keys, owner_password="another-secret-value")
    assert allowed.uses_real_services
    assert "secret-value" not in repr(allowed)


def test_an_empty_line_counts_as_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "")
    assert settings().stripe_secret_key is None


def test_on_render_the_app_knows_its_own_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_URL", "")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://agent.onrender.example")
    assert settings().app_url == "https://agent.onrender.example"
    monkeypatch.setenv("APP_URL", "https://agent.example")
    assert settings().app_url == "https://agent.example"


@pytest.mark.parametrize(
    ("keys", "missing"),
    [
        ({"agentmail_api_key": "a-secret-value"}, "AGENTMAIL_INBOX"),
        ({"harvest_access_token": "a-secret-value"}, "HARVEST_ACCOUNT_ID"),
    ],
)
def test_half_of_a_pair_is_a_mistake(keys: dict[str, str], missing: str) -> None:
    with pytest.raises(ValidationError, match=missing) as mistake:
        settings(**keys, owner_password="another-secret-value")
    assert "secret-value" not in str(mistake.value)
