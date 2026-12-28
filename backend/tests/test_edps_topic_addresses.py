"""EDPS moved its pages: the reader asks the new addresses, and the repair script moves the stored
rows to the same ones, keeping their ids (28 Dec 2026)."""
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from scripts import fix_edps_rows_r3 as fix
from services.scrapers.economy_edps import _BASE, _TOPIC_PATHS


def test_the_reader_and_the_repair_agree_on_every_moved_page():
    asked = {_BASE + p for p in _TOPIC_PATHS}
    assert len(asked) == len(_TOPIC_PATHS) == 16   # 15 moved or kept, plus the cooperation page (A5)
    for old, new in fix.MOVED.values():
        assert new in asked and old not in asked
    assert not asked & set(fix.GONE.values())


def _table():
    """A real table with the upsert's own conflict key, so both orders of script and batch can be run."""
    engine = create_engine("sqlite://", poolclass=StaticPool)
    event.listen(engine, "connect", lambda c, _: c.create_function("now", 0, lambda: "2026-12-29"))
    Session = sessionmaker(bind=engine)
    with engine.begin() as c:
        c.execute(text("CREATE TABLE economy_items (id INTEGER PRIMARY KEY, body_code TEXT, item_type TEXT, "
                       "title TEXT, public_url TEXT, guid TEXT, removed_at TEXT, superseded_by INTEGER, "
                       "updated_at TEXT, UNIQUE (body_code, item_type, public_url))"))
        for i, (column, old, _new) in fix.FIXES.items():
            c.execute(text("INSERT INTO economy_items (id, body_code, item_type, title, public_url) "
                           "VALUES (:i, 'edps', 'topic', :t, :u)"),
                      {"i": i, "t": old if column == "title" else f"t{i}",
                       "u": old if column == "public_url" else f"u{i}"})
        for i, url in fix.GONE.items():
            c.execute(text("INSERT INTO economy_items (id, body_code, item_type, public_url) "
                           "VALUES (:i, 'edps', 'topic', :u)"), {"i": i, "u": url})
    return Session


def _batch(Session):
    """What the next economy_edps run does: upsert every page at its new address."""
    db = Session()
    for _old, new in fix.MOVED.values():
        db.execute(text("INSERT INTO economy_items (body_code, item_type, title, public_url) "
                        "VALUES ('edps', 'topic', 'page', :u) "
                        "ON CONFLICT (body_code, item_type, public_url) DO UPDATE SET title = 'page'"), {"u": new})
    db.commit()


def _live(Session):
    return Session().execute(text("SELECT id, public_url FROM economy_items WHERE removed_at IS NULL "
                                  "AND superseded_by IS NULL")).all()


def _run(monkeypatch, Session, *argv):
    monkeypatch.setattr(fix, "SessionLocal", Session)
    assert fix.main(list(argv)) == 0


def test_script_first_keeps_the_ids_and_the_batch_adds_no_second_row(monkeypatch):
    Session = _table()
    _run(monkeypatch, Session, "--apply")
    _batch(Session)
    live = _live(Session)
    urls = [u for _, u in live]
    for row_id, (_old, new) in fix.MOVED.items():
        assert (row_id, new) in live and urls.count(new) == 1
    assert not set(fix.GONE) & {i for i, _ in live}
    assert Session().execute(text("SELECT count(*) FROM economy_items")).scalar() == len(fix.FIXES) + len(fix.GONE)


def test_batch_first_points_the_old_rows_at_the_new_ones(monkeypatch, capsys):
    Session = _table()
    _batch(Session)
    before = Session().execute(text("SELECT count(*) FROM economy_items")).scalar()
    _run(monkeypatch, Session, "--apply")
    db = Session()
    assert db.execute(text("SELECT count(*) FROM economy_items")).scalar() == before     # nothing inserted
    urls = [u for _, u in _live(Session)]
    for row_id, (old, new) in fix.MOVED.items():
        url, by = db.execute(text("SELECT public_url, superseded_by FROM economy_items WHERE id = :i"),
                             {"i": row_id}).one()
        assert url == old and db.execute(text("SELECT public_url FROM economy_items WHERE id = :i"),
                                         {"i": by}).scalar() == new
        assert urls.count(new) == 1 and old not in urls
    _batch(Session)
    capsys.readouterr()
    _run(monkeypatch, Session, "--apply")
    assert "0 row(s) changed" in capsys.readouterr().out        # a row already pointed is not rewritten
    assert [u for _, u in _live(Session)].count(next(iter(fix.MOVED.values()))[1]) == 1


class _ReadOnly:
    """The dry run: the same table, and the session refuses any write."""
    def __init__(self, session):
        self.session = session

    def execute(self, statement, params=None):
        sql = str(statement)
        if sql.startswith("SET TRANSACTION"):
            return None
        assert sql.lstrip().upper().startswith("SELECT"), sql
        return self.session.execute(statement, params or {})

    def close(self):
        self.session.close()


@pytest.mark.parametrize("batch_first", [False, True])
def test_nothing_is_written_without_apply(monkeypatch, capsys, batch_first):
    Session = _table()
    if batch_first:
        _batch(Session)
    _run(monkeypatch, lambda: _ReadOnly(Session()))
    assert "18 row(s) would change" in capsys.readouterr().out
