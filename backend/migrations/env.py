"""Runs database migrations against DATABASE_URL, or the URL a test passes in."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine

from receivables.config import Settings
from receivables.db.models import Base
from receivables.db.session import normalise_url

config = context.config
if config.config_file_name and not config.attributes.get("quiet"):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

url = normalise_url(config.attributes.get("url") or Settings().database_url)

with create_engine(url).connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()
