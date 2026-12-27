"""Puts the pieces together: a real service for every key that is set, and a stand-in otherwise.

The libraries of Stripe and Gemini are only loaded if they're needed. They would double the time
that a copy without keys takes to start.
"""

from datetime import UTC, datetime

from receivables.adapters.agentmail import AgentMailbox
from receivables.adapters.built_in import BuiltInModel
from receivables.adapters.harvest import HarvestTimeLog
from receivables.adapters.stand_ins import StandInBilling, StandInMailbox, StandInTimeLog
from receivables.application.ports import Billing, LanguageModel, Mailbox, TimeLog
from receivables.application.services import Delivery, Services
from receivables.config import Settings
from receivables.db.session import make_engine, make_sessions


def real_now() -> datetime:
    return datetime.now(UTC)


def build_services(settings: Settings) -> Services:
    engine = make_engine(settings.database_url)
    sessions = make_sessions(engine)
    billing: Billing = StandInBilling(sessions, real_now, settings.app_url)
    mailbox: Mailbox = StandInMailbox(sessions, real_now)
    time_log: TimeLog = StandInTimeLog(sessions)
    model: LanguageModel = BuiltInModel()
    delivery = Delivery(anyone=True, owner=settings.owner_email)  # the stand-in reaches nobody

    if settings.stripe_secret_key:
        from receivables.adapters.stripe_billing import StripeBilling

        secret = settings.stripe_webhook_secret
        billing = StripeBilling(
            settings.stripe_secret_key.get_secret_value(),
            secret.get_secret_value() if secret else None,
        )
    if settings.agentmail_api_key and settings.agentmail_inbox:
        mailbox = AgentMailbox(
            settings.agentmail_api_key.get_secret_value(), settings.agentmail_inbox
        )
        approved = {part.strip().lower() for part in settings.allowed_recipients.split(",")}
        delivery = Delivery(
            redirect_to=settings.demo_customer_email,
            allowed=frozenset(approved - {"", "*"}),
            anyone="*" in approved,
            owner=settings.owner_email,
        )
    if settings.harvest_access_token and settings.harvest_account_id:
        time_log = HarvestTimeLog(
            settings.harvest_access_token.get_secret_value(), settings.harvest_account_id
        )
    if settings.gemini_api_key:
        from receivables.adapters.gemini import GeminiModel

        model = GeminiModel(
            settings.gemini_api_key.get_secret_value(),
            settings.gemini_model,
            settings.gemini_backup_model,
        )
    return Services(
        engine=engine,
        sessions=sessions,
        billing=billing,
        mailbox=mailbox,
        time_log=time_log,
        model=model,
        templates=BuiltInModel(),
        delivery=delivery,
        app_url=settings.app_url,
        real_now=real_now,
    )
