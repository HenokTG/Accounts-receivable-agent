"""Tests run against a real Postgres, because the guarantees being tested live there."""

import os
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from receivables.adapters.built_in import BuiltInModel
from receivables.adapters.stand_ins import StandInBilling, StandInMailbox, StandInTimeLog
from receivables.application.books import Books
from receivables.application.ports import LanguageModel
from receivables.application.services import Delivery, Services
from receivables.db.models import Base
from receivables.db.session import make_engine, make_sessions
from tests.agency import World, checked_save

SERVER = os.environ.get(
    "TEST_DATABASE_SERVER", "postgresql+psycopg://receivables:receivables@127.0.0.1:5433"
)
NAME = os.environ.get("TEST_DATABASE_NAME", "receivables_test")  # so that two runs can overlap


def make_database(name: str) -> Engine:
    """Built by the real migrations."""
    server = create_engine(f"{SERVER}/postgres", isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        known = select(text("1")).select_from(text("pg_database")).where(text("datname = :name"))
        if connection.execute(known, {"name": name}).scalar() is None:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        # Nothing here has to survive a power cut, so don't wait for the disk.
        connection.execute(text(f'ALTER DATABASE "{name}" SET synchronous_commit = off'))
    server.dispose()
    config = Config(Path(__file__).parents[1] / "alembic.ini")
    config.attributes.update(url=f"{SERVER}/{name}", quiet=True)
    command.upgrade(config, "head")
    return make_engine(f"{SERVER}/{name}")


@pytest.fixture(scope="session")
def engine(worker_id: str) -> Iterator[Engine]:
    """Each parallel worker has a database of its own."""
    engine = make_database(f"{NAME}_{worker_id}")
    yield engine
    engine.dispose()


def empty(engine: Engine) -> None:
    with engine.begin() as connection:
        for table in reversed(Base.metadata.sorted_tables):
            connection.execute(table.delete())


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    empty(engine)
    return make_sessions(engine)


def make_world(engine: Engine, model: LanguageModel | None = None) -> World:
    raw = make_sessions(engine)

    def now() -> datetime:
        return world.tick()

    billing = StandInBilling(raw, now, "http://localhost:8000")
    mailbox = StandInMailbox(raw, now)
    time_log, model = StandInTimeLog(raw), model or BuiltInModel()
    services = Services(
        engine=engine,
        sessions=make_sessions(engine),
        billing=billing,
        mailbox=mailbox,
        time_log=time_log,
        model=model,
        templates=BuiltInModel(),
        delivery=Delivery(anyone=True),
        real_now=now,
    )
    world = World(services, billing, mailbox, time_log, model, raw)
    return world


@pytest.fixture
def world(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> World:
    """An agency that approves everything itself, as every new one does."""
    empty(engine)
    monkeypatch.setattr(Books, "save", checked_save(Books.save))
    return make_world(engine)


@pytest.fixture
def free(world: World) -> World:
    """The same agency, once the owner lets the agent write to customers and agree small plans."""
    world.let_it_work()
    return world
