"""28 Dec 2026: 13 datasets the cohesion catalogue no longer listed were served as current, and every
weekly run moved updated_date on all 1,502. The job's main() and the real routes, on a PostgreSQL."""
import copy
import io
import json
from pathlib import Path
from types import SimpleNamespace

import psycopg2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from scripts import backfill_eu_cohesion_datasets as job
from tests.test_sync_reference_catalogues import server  # noqa: F401  (the local PostgreSQL)

REAL_FETCH = job.fetch_catalog
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


class _Db:
    def __init__(self, dsn):
        self.conn = psycopg2.connect(**dsn)
        self.cur = self.conn.cursor()

    def execute(self, sql, params=None):
        self.cur.execute(sql, params)

    def commit(self): self.conn.commit()
    def rollback(self): self.conn.rollback()
    def close(self): self.conn.close()


def _catalogue(n, **change):
    out = [{"id": f"aaaa-{i:04d}", "name": f"Set {i}", "description": "d" * 300, "category": "Finances",
            "viewCount": 5, "downloadCount": 2, "rowsUpdatedAt": 1_790_000_000, "createdAt": 1_700_000_000,
            "columns": [{"name": "a", "cachedContents": {"count": "7"}}]} for i in range(n)]
    for i, fields in change.items():
        out[int(i[1:])].update(fields)
    return out


@pytest.fixture()
def world(server, monkeypatch):  # noqa: F811
    dsn = dict(server)  # the shared fixture yields psycopg2 keywords since 4dfd7730d
    admin = psycopg2.connect(**dsn)
    admin.autocommit = True
    cur = admin.cursor()
    cur.execute("DROP TABLE IF EXISTS eu_cohesion_datasets")
    for name in ("060_eu_cohesion_datasets.sql", "400_cohesion_datasets_removed_at.sql"):
        sql = (MIGRATIONS / name).read_text()
        cur.execute(sql.split("-- Row level security")[0] if name.startswith("060") else sql)
    monkeypatch.setattr(job, "ChunkedDb", lambda: _Db(dsn))
    monkeypatch.setattr(job, "FLOOR", 20)

    def run(rows, *args):
        monkeypatch.setattr(job, "fetch_catalog", lambda: copy.deepcopy(rows))
        return job.main(list(args or ["--apply", "--limit", "50"]))

    def q(sql):
        cur.execute(sql)
        return cur.fetchall()

    yield SimpleNamespace(run=run, q=q, url=f"postgresql+psycopg2://{dsn['user']}@/{dsn['dbname']}?host={dsn['host']}&port={dsn.get('port', 5432)}")
    admin.close()


STAMPS = "SELECT socrata_id, updated_at FROM eu_cohesion_datasets ORDER BY 1"


def test_only_what_changed_is_stamped_and_what_left_is_marked(world):
    assert world.run(_catalogue(40)) == 0
    before = dict(world.q(STAMPS))
    assert world.run(_catalogue(40)) == 0 and dict(world.q(STAMPS)) == before        # nothing moved
    assert world.run(_catalogue(40, i5={"viewCount": 99})) == 0 and dict(world.q(STAMPS)) == before   # a counter
    assert world.q("SELECT view_count FROM eu_cohesion_datasets WHERE socrata_id = 'aaaa-0005'") == [(99,)]
    second = _catalogue(40, i3={"name": "Renamed"})[1:]                              # 0 gone, 3 renamed
    assert world.run(second) == 0
    after = dict(world.q(STAMPS))
    assert sorted(k for k in after if after[k] != before[k]) == ["aaaa-0000", "aaaa-0003"]
    assert world.q("SELECT socrata_id FROM eu_cohesion_datasets WHERE removed_at IS NOT NULL") == [("aaaa-0000",)]
    assert world.run(_catalogue(40)) == 0                                             # it came back
    assert world.q("SELECT count(*) FROM eu_cohesion_datasets WHERE removed_at IS NOT NULL") == [(0,)]


def test_dry_run_short_read_and_mass_loss_mark_nothing(world):
    assert world.run(_catalogue(40), "--limit", "5") == 0
    assert world.q("SELECT count(*) FROM eu_cohesion_datasets") == [(0,)]
    world.run(_catalogue(40))
    assert world.run(_catalogue(10)) == 1                                             # under the floor
    assert world.run(_catalogue(30)) == 1                                             # 10 of 40 gone
    assert world.q("SELECT count(*) FROM eu_cohesion_datasets WHERE removed_at IS NOT NULL") == [(0,)]


def test_a_failed_page_writes_and_marks_nothing(world, monkeypatch):
    world.run(_catalogue(250))
    pages = [_catalogue(250)[:200]]

    def fake_open(request, timeout):
        if not pages:
            raise OSError("page 2 did not answer")
        return io.BytesIO(json.dumps(pages.pop()).encode())

    monkeypatch.setattr(job, "fetch_catalog", REAL_FETCH)
    monkeypatch.setattr(job.ureq, "urlopen", fake_open)
    assert job.main(["--apply"]) == 1
    assert world.q("SELECT count(*) FILTER (WHERE removed_at IS NOT NULL), count(*) FROM eu_cohesion_datasets") == [(0, 250)]


def test_the_routes_leave_out_what_the_catalogue_dropped(world):
    from api.v1._deps import api_user_with_rate_limit
    from api.v2.open_data import cohesion_datasets
    from core.database import get_db
    world.run(_catalogue(40))
    world.run(_catalogue(40)[1:])
    engine = create_engine(world.url)
    app = FastAPI()
    app.include_router(cohesion_datasets.router)
    app.dependency_overrides[get_db] = lambda: Session(engine)
    app.dependency_overrides[api_user_with_rate_limit] = lambda: SimpleNamespace(id=1, role="admin")
    client = TestClient(app)
    assert client.get("/cohesion-datasets", params={"limit": 200}).json()["total"] == 39
    everything = client.get("/cohesion-datasets", params={"limit": 200, "include_removed": "true"}).json()
    assert everything["total"] == 40
    marked = [i for i in everything["data"] if i["removed_date"]]
    assert [i["socrata_id"] for i in marked] == ["aaaa-0000"]
    assert client.get("/cohesion-datasets/categories").json() == [{"category": "Finances", "datasets": 39}]
    assert client.get("/cohesion-datasets/aaaa-0000").json()["removed_date"]
    engine.dispose()


def test_a_listing_that_never_ends_is_refused_at_page_51(monkeypatch):
    asked = []

    def fake_open(request, timeout):
        asked.append(request.full_url)
        return io.BytesIO(json.dumps([{"id": "x"}] * 200).encode())

    monkeypatch.setattr(job.ureq, "urlopen", fake_open)
    with pytest.raises(RuntimeError, match="50 pages"):
        REAL_FETCH()
    assert len(asked) == 50
