"""Settings, read from the environment or a .env file. There are no secrets in the code.

A missing key is not an error: that service is replaced by its stand-in, so a fresh copy just runs.
"""

from pathlib import Path
from typing import Self

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8-sig",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,  # otherwise a mistake here would print the keys
        populate_by_name=True,
    )

    database_url: str = "postgresql+psycopg://receivables:receivables@127.0.0.1:5433/receivables"
    # Render tells the app its own address, so it doesn't have to be filled in there.
    app_url: str = Field(
        default="http://localhost:8000",
        validation_alias=AliasChoices("APP_URL", "RENDER_EXTERNAL_URL"),
    )
    web_dir: Path = Path(__file__).parents[3] / "frontend" / "dist"

    stripe_secret_key: SecretStr | None = None
    stripe_webhook_secret: SecretStr | None = None
    agentmail_api_key: SecretStr | None = None
    agentmail_inbox: str | None = None
    harvest_access_token: SecretStr | None = None
    harvest_account_id: str | None = None
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_backup_model: str = "gemini-3.1-flash-lite"

    # Real email only goes to approved addresses. With neither of these set, it goes nowhere.
    demo_customer_email: str | None = None  # every customer email is delivered here instead
    allowed_recipients: str = ""  # comma separated, or * for anyone
    owner_email: str | None = None  # receives the daily summary

    owner_password: SecretStr | None = None
    session_secret: SecretStr | None = None
    cron_secret: SecretStr | None = None
    run_every_minutes: int = 60  # 0 turns the built-in schedule off

    @property
    def uses_real_services(self) -> bool:
        return any(
            (
                self.stripe_secret_key,
                self.agentmail_api_key,
                self.harvest_access_token,
                self.gemini_api_key,
            )
        )

    @model_validator(mode="after")
    def _real_services_need_a_password(self) -> Self:
        if self.uses_real_services and self.owner_password is None:
            raise ValueError("Set OWNER_PASSWORD: real services must not be open to everyone")
        if self.agentmail_api_key and not self.agentmail_inbox:
            raise ValueError("Set AGENTMAIL_INBOX to the agent's own address")
        if self.harvest_access_token and not self.harvest_account_id:
            raise ValueError("Set HARVEST_ACCOUNT_ID, which Harvest shows next to the token")
        return self
