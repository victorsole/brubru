"""One page stored under /index.php/ and /index%2Ephp/ addresses as well as its own (28 Dec 2026)."""
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from scripts import fix_index_php_copies as fix

ROWS = [(1, "berec", "news", "/index%2Ephp/x", None), (2, "berec", "news", "/index%2ephp/x", None),
        (3, "berec", "news", "/x", None), (4, "eba", "news", "/index.php/y", None), (5, "eba", "news", "/y", None),
        (6, "eba", "event", "/index.php/y", None),            # same address, another type: no twin
        (7, "ecdc", "news", "/index.php/z", None), (8, "ecdc", "news", "/z", "removed"),
        (9, "eu_lisa", "news", "/index.php/w", None)]


def _table():
    engine = create_engine("sqlite://", poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _: c.create_function("now", 0, lambda: "2026-12-29"))
    with engine.begin() as c:
        c.execute(text("CREATE TABLE economy_items (id INTEGER PRIMARY KEY, body_code TEXT, item_type TEXT, "
                       "public_url TEXT, removed_at TEXT, superseded_by INTEGER, updated_at TEXT, "
                       "UNIQUE (body_code, item_type, public_url))"))
        for i, body, kind, url, removed in ROWS:
            c.execute(text("INSERT INTO economy_items (id, body_code, item_type, public_url, removed_at) "
                           "VALUES (:i, :b, :t, :u, :r)"), {"i": i, "b": body, "t": kind, "u": url, "r": removed})
    return sessionmaker(bind=engine)


def _pointed(Session):
    return dict(Session().execute(text("SELECT id, superseded_by FROM economy_items "
                                       "WHERE superseded_by IS NOT NULL")).all())


def test_each_copy_points_at_its_plain_twin_and_nothing_else_changes(monkeypatch, capsys):
    Session = _table()
    monkeypatch.setattr(fix, "SessionLocal", Session)
    assert fix.main(["--apply"]) == 0
    assert _pointed(Session) == {1: 3, 2: 3, 4: 5}
    out = capsys.readouterr().out
    assert "3 copies pointed at their page: berec 2, eba 1; 3 without a twin" in out
    assert Session().execute(text("SELECT count(*) FROM economy_items")).scalar() == len(ROWS)
    # after a reader writes a missing plain address, the next run takes that copy too; the rest stay
    db = Session()
    db.execute(text("INSERT INTO economy_items (id, body_code, item_type, public_url) "
                    "VALUES (10, 'eu_lisa', 'news', '/w')"))
    db.commit()
    assert fix.main(["--apply"]) == 0 and _pointed(Session) == {1: 3, 2: 3, 4: 5, 9: 10}
    assert "1 copies pointed at their page: eu_lisa 1; 2 without" in capsys.readouterr().out


def test_without_apply_nothing_is_written(monkeypatch, capsys):
    Session = _table()

    class ReadOnly:
        def __init__(self):
            self.db = Session()

        def execute(self, statement, params=None):
            sql = str(statement)
            if sql.startswith("SET TRANSACTION"):
                return None
            assert sql.startswith("SELECT"), sql
            return self.db.execute(statement, params or {})

        def close(self):
            self.db.close()

    monkeypatch.setattr(fix, "SessionLocal", ReadOnly)
    assert fix.main([]) == 0 and not _pointed(Session)
    assert "3 copies would be pointed (dry run) at their page: berec 2, eba 1" in capsys.readouterr().out
