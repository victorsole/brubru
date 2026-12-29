"""
B213, audit 6 (29 December 2026): user_calendar_subscriptions and user_calendar_event_archives
reference eu_calendar_events ON DELETE CASCADE, so deleting a row a user holds deletes their row
too. The removal of the Council file's rows is run here on a real PostgreSQL.
"""

from datetime import date, timedelta

import psycopg2
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from services.scrapers import eu_calendar_sync_service as sync
from tests.pg_cluster import cluster, needs_postgres

pytestmark = needs_postgres

FREE, SUBSCRIBED, ARCHIVED, LATE = (f"00000000-0000-0000-0000-00000000000{n}" for n in range(1, 5))
HELD = [{"external_id": n, "start_date": date.today() + timedelta(days=30)}
        for n in ("free", "subscribed", "archived", "late")]


@pytest.fixture(scope="module")
def engine():
    with cluster() as made:
        yield made


@pytest.fixture
def db(engine):
    with engine.begin() as c:
        c.execute(text("""
            DROP TABLE IF EXISTS user_calendar_subscriptions, user_calendar_event_archives, eu_calendar_events;
            CREATE TABLE eu_calendar_events (id uuid PRIMARY KEY, source text, external_id text);
            CREATE TABLE user_calendar_subscriptions
                (event_id uuid REFERENCES eu_calendar_events(id) ON DELETE CASCADE);
            CREATE TABLE user_calendar_event_archives
                (event_id uuid REFERENCES eu_calendar_events(id) ON DELETE CASCADE);
        """))
        for pk, name in ((FREE, "free"), (SUBSCRIBED, "subscribed"), (ARCHIVED, "archived"), (LATE, "late")):
            c.execute(text("INSERT INTO eu_calendar_events VALUES (:i, 'council_calendar_json', :n)"),
                      {"i": pk, "n": name})
        c.execute(text(f"INSERT INTO user_calendar_subscriptions VALUES ('{SUBSCRIBED}')"))
        c.execute(text(f"INSERT INTO user_calendar_event_archives VALUES ('{ARCHIVED}')"))
    with Session(engine) as session:
        yield session


def _left(db, table="eu_calendar_events", column="external_id"):
    return sorted(str(r[0]) for r in db.execute(text(f"SELECT {column} FROM {table}")))


def test_a_row_a_user_holds_survives_even_when_they_take_it_after_the_read(db, monkeypatch):
    # the subscription arrives between the SELECT and the DELETE (same transaction, so no lock wait)
    monkeypatch.setattr(sync, "_back_up_calendar_rows",
                        lambda rows: db.execute(text(f"INSERT INTO user_calendar_subscriptions VALUES ('{LATE}')")))
    assert sync.EUCalendarSyncService()._remove_file_rows_the_live_calendar_replaces(db, HELD) == 1
    db.commit()
    assert _left(db) == ["archived", "late", "subscribed"]
    assert _left(db, "user_calendar_subscriptions", "event_id") == [SUBSCRIBED, LATE]
    assert _left(db, "user_calendar_event_archives", "event_id") == [ARCHIVED]


def test_nobody_else_can_subscribe_while_the_rows_are_being_removed(db, engine, monkeypatch):
    refused = []

    def another_user(rows):
        with engine.connect() as other:
            other.execute(text("SET lock_timeout = '300ms'"))
            try:
                other.execute(text(f"INSERT INTO user_calendar_subscriptions VALUES ('{FREE}')"))
            except Exception as e:  # noqa: BLE001
                refused.append(isinstance(e.orig, psycopg2.errors.LockNotAvailable))

    monkeypatch.setattr(sync, "_back_up_calendar_rows", another_user)
    sync.EUCalendarSyncService()._remove_file_rows_the_live_calendar_replaces(db, HELD)
    db.commit()
    assert refused == [True]
