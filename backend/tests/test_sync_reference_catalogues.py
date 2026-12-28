"""The CN codes, agri-food series and CAP portals mark what their source dropped (28 Dec 2026).
sync_economy only added and updated, so a moved national portal or a dropped CN code stayed served
as current. main() is run with the flags the schedule uses, on a real PostgreSQL."""
import glob
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone

import pytest
import requests

from scripts import sync_reference_catalogues as job
from services.scrapers import commission_taric
from services.scrapers.economy_common import Item

psycopg2 = pytest.importorskip("psycopg2")


def _bin():
    found = shutil.which("pg_ctl")
    places = [os.path.dirname(found)] if found else []
    places += glob.glob("/opt/homebrew/opt/postgresql*/bin") + glob.glob("/usr/lib/postgresql/*/bin")
    return next((p for p in places if os.path.exists(os.path.join(p, "initdb"))), None)


@pytest.fixture(scope="module")
def server():
    pg = _bin()
    if pg is None or os.geteuid() == 0:
        pytest.skip("no local PostgreSQL to start")
    where = tempfile.mkdtemp(prefix="pgcat_", dir="/tmp")
    data = os.path.join(where, "data")
    try:
        subprocess.run([f"{pg}/initdb", "-D", data, "-U", "t", "-A", "trust"], check=True, capture_output=True)
        subprocess.run([f"{pg}/pg_ctl", "-D", data, "-o", f"-k {where} -c listen_addresses=''", "-l",
                        f"{where}/log", "-w", "start"], check=True, capture_output=True)
        try:
            yield where
        finally:
            subprocess.run([f"{pg}/pg_ctl", "-D", data, "-m", "immediate", "stop"], capture_output=True)
    finally:
        shutil.rmtree(where, ignore_errors=True)


@pytest.fixture()
def table(server, monkeypatch):
    def connect():
        return psycopg2.connect(host=server, user="t", dbname="postgres")
    conn = connect()
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("""
        DROP TABLE IF EXISTS economy_items, economy_feed_reads;
        CREATE TABLE economy_items (id serial PRIMARY KEY, body_code text, item_type text, title text, summary text,
            public_url text, body_txt text, body_html text, document_date timestamptz, creation_date timestamptz,
            source_kind text, guid text, fetched_at timestamptz, removed_at timestamptz,
            UNIQUE (body_code, item_type, public_url));
        CREATE TABLE economy_feed_reads (body_code text, item_type text, items_read int,
            scraped_at timestamptz DEFAULT now(), last_updated timestamptz DEFAULT now(),
            PRIMARY KEY (body_code, item_type));""")
    monkeypatch.setattr(job.rw, "connect", connect)
    yield cur
    conn.close()


def _portals(n, edition=None):
    return [Item(body_code="commission", item_type="cap_beneficiary_portal", title=f"Portal {i}", summary="s",
                 public_url=f"https://x.test/{i}", body_txt="b", body_html="<p>b</p>", document_date=edition,
                 creation_date=datetime(2026, 12, 1, tzinfo=timezone.utc), source_kind="cap", guid=str(i))
            for i in range(n)]


def _source(monkeypatch, items, floor=25):
    monkeypatch.setitem(job.CATALOGUES, "cap_beneficiary_portal", ("commission", lambda: items, floor))


def _removed(cur):
    cur.execute("SELECT public_url FROM economy_items WHERE removed_at IS NOT NULL ORDER BY 1")
    return [r[0] for r in cur.fetchall()]


RUN = ["--type", "cap_beneficiary_portal", "--apply"]


def test_a_dropped_portal_is_marked_and_a_returning_one_unmarked(table, monkeypatch):
    _source(monkeypatch, _portals(28))
    assert job.main(RUN) == 0
    moved = _portals(29)[1:]                                  # 0 gone, 28 new: the Cyprus case
    _source(monkeypatch, moved)
    assert job.main(RUN) == 0 and _removed(table) == ["https://x.test/0"]
    _source(monkeypatch, _portals(29))
    assert job.main(RUN) == 0 and _removed(table) == []


def test_a_dry_run_writes_nothing(table, monkeypatch):
    _source(monkeypatch, _portals(28))
    assert job.main(["--type", "cap_beneficiary_portal"]) == 0
    table.execute("SELECT count(*) FROM economy_items")
    assert table.fetchone()[0] == 0


def test_a_short_read_marks_nothing(table, monkeypatch):
    _source(monkeypatch, _portals(28))
    job.main(RUN)
    _source(monkeypatch, _portals(3))
    assert job.main(RUN) == 1 and _removed(table) == []
    _source(monkeypatch, _portals(25))                        # over the floor, but 3 of 28 is over 5%
    assert job.main(RUN) == 1 and _removed(table) == []


def test_an_older_edition_than_the_one_held_is_refused(table, monkeypatch):
    _source(monkeypatch, _portals(28, datetime(2026, 11, 18, tzinfo=timezone.utc)))
    assert job.main(RUN) == 0
    _source(monkeypatch, _portals(29, datetime(2025, 11, 18, tzinfo=timezone.utc)))
    assert job.main(RUN) == 1
    table.execute("SELECT count(*) FROM economy_items")
    assert table.fetchone()[0] == 28


@pytest.mark.parametrize("status,falls_back", [(404, True), (500, False)])
def test_taric_takes_last_years_list_only_when_this_years_is_unpublished(monkeypatch, status, falls_back):
    asked = []

    def resolve(year):
        asked.append(year)
        if len(asked) == 1:
            response = requests.Response()
            response.status_code = status
            raise requests.HTTPError(response=response)
        return "u", None

    monkeypatch.setattr(commission_taric, "_resolve_skos_core_url", resolve)
    monkeypatch.setattr(commission_taric, "_download", lambda *a: False)
    if falls_back:
        assert commission_taric.ingest_taric_tariffs(year=2027) == [] and asked == [2027, 2026]
    else:
        with pytest.raises(requests.HTTPError):
            commission_taric.ingest_taric_tariffs(year=2027)


def test_the_weekly_tier_runs_the_three(monkeypatch):
    from tests.test_commission_heavy_tier import _run
    calls, _ = _run(monkeypatch)
    by_name = {n: (s, a) for n, s, a in calls}
    for t, (body, _reader, _floor) in job.CATALOGUES.items():
        name = f"commission_{t}" if body == "commission" else "euipo_giview_removals"
        assert by_name[name] == ("scripts/sync_reference_catalogues.py", ["--type", t, "--apply"])


def test_a_failed_giview_read_raises_and_is_not_an_empty_list(monkeypatch):
    from services.scrapers import economy_euipo

    def fail(*a, **k):
        raise economy_euipo.requests.ConnectionError("down")

    monkeypatch.setattr(economy_euipo.requests, "post", fail)
    # The merged reader (A3 8b9658ae) lets the connection error itself fail the run.
    with pytest.raises((RuntimeError, economy_euipo.requests.RequestException)):
        economy_euipo.ingest_euipo_giview()
