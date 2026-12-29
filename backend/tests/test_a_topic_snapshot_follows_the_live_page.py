"""A topic row is a snapshot of a live page: the newer text wins, even when shorter (28 Dec 2026).

With "the longer body wins" a page that dropped last year's call kept it for good. Runs the real
upsert statement of sync_economy on a throwaway local PostgreSQL."""
from __future__ import annotations


import psycopg2
import pytest
from psycopg2.extras import execute_values

from scripts.sync_economy import _UPSERT_BATCH
from tests import pg_cluster

pytestmark = pg_cluster.needs_postgres

OLD = "2025 call for proposals, closed on 12 November 2025. " * 40
NEW = "HORIZON-CL3-2027-01 call, deadline 4 November 2027. " * 18


@pytest.fixture(scope="module")
def conn():
    with pg_cluster.server() as at:
        c = psycopg2.connect(**at)
        c.autocommit = True
        cur = c.cursor()
        _create(cur)
        yield c
        c.close()


def _create(cur):
    cur.execute("""CREATE TABLE economy_items (
        id bigserial PRIMARY KEY, body_code text, item_type text, title text, summary text, public_url text,
        body_txt text, body_html text, document_date timestamptz, creation_date timestamptz, source_kind text,
        guid text, fetched_at timestamptz DEFAULT now(), tender_reference text, status text, deadline timestamptz,
        UNIQUE (body_code, item_type, public_url))""")


def _upsert(c, item_type, url, title, txt):
    cur = c.cursor()
    row = ("rea", item_type, title, None, url, txt, f"<p>{txt}</p>" if txt else None,
           None, None, "html", url, None, None, None)
    out = execute_values(cur, _UPSERT_BATCH, [row], fetch=True)
    cur.execute("SELECT body_txt, body_html FROM economy_items WHERE public_url = %s", (url,))
    return out, cur.fetchone()


def test_a_shorter_topic_page_replaces_the_stored_one(conn):
    _upsert(conn, "topic", "u1", "Disaster resilient society", OLD)
    written, (txt, html) = _upsert(conn, "topic", "u1", "Disaster resilient society", NEW)
    assert txt == NEW.strip() and "2027" in html and len(written) == 1


def test_the_same_topic_page_again_writes_nothing(conn):
    _upsert(conn, "topic", "u2", "Page", NEW)
    written, _ = _upsert(conn, "topic", "u2", "Page", NEW)
    assert written == []


@pytest.mark.parametrize("title,incoming", [
    ("Page not found", NEW),                      # another page (error, maintenance)
    ("Page", "You are offline. " * 3),            # a stub
    ("Page", "x " * 120),                         # a fraction of what is held
    ("Page", None),                               # nothing read
])
def test_a_page_that_is_not_the_same_article_keeps_the_stored_text(conn, title, incoming):
    url = f"k{title}{len(incoming or '')}"
    _upsert(conn, "topic", url, "Page", OLD)
    _, (txt, html) = _upsert(conn, "topic", url, title, incoming)
    assert txt == OLD and html == f"<p>{OLD}</p>"


def test_an_article_still_keeps_the_longer_body(conn):
    _upsert(conn, "news", "n1", "News", OLD)
    _, (txt, _) = _upsert(conn, "news", "n1", "News", NEW)
    assert txt == OLD
