"""B245 (30 Dec 2026): the external-action awards page is read newest first and filtered as it comes.
It must list what filtering first and sorting afterwards listed."""
import re
from datetime import datetime, timezone

from sqlalchemy import event, text

from tests.test_tenderator_feed_open_only import _feed, db, server  # noqa: F401

NDICI = "Programme: Neighbourhood, Development and International Cooperation Instrument\n"


def _award(db, name, day, body=NDICI, **extra):
    db.execute(text(
        "INSERT INTO economy_items (body_code, item_type, title, body_txt, document_date, removed_at, superseded_by) "
        "VALUES ('commission', 'funding_recipient', :t, :b, :d, :r, :s)"),
        {"t": name, "b": body + "Subject: " + name, "d": day, "r": extra.get("removed"), "s": extra.get("superseded")})


def test_awards_newest_first_with_ties_nulls_and_marked_rows(db):  # noqa: F811
    day = lambda n: datetime(2026, n, 1, tzinfo=timezone.utc)
    _award(db, "old", day(1))
    _award(db, "tie-a", day(5))
    _award(db, "other-programme", day(9), body="Programme: LIFE\n")
    _award(db, "removed", day(8), removed=day(9))
    _award(db, "superseded", day(8), superseded=1)
    _award(db, "tie-b", day(5))
    _award(db, "undated", None)
    _award(db, "newest", day(7))
    db.commit()
    seen = [[i["title"] for i in _feed(db, source="intl_coop", limit=2, page=p)["items"]] for p in (1, 2, 3, 4)]
    assert seen == [["newest", "tie-b"], ["tie-a", "old"], ["undated"], []]


def test_the_inner_and_outer_sorts_of_the_awards_query_are_the_same(db):  # noqa: F811
    sent = []
    event.listen(db.get_bind(), "before_cursor_execute", lambda c, cur, sql, *a: sent.append(sql))
    _feed(db, source="intl_coop")
    (query,) = [sql for sql in sent if "OFFSET 0" in sql and "funding_recipient" in sql]
    inner, outer = re.findall(r"ORDER BY (.+?) (?:OFFSET 0|LIMIT)", query)
    assert inner == outer


def test_a_searched_awards_page_filters_first_and_lists_the_same(db):  # noqa: F811
    """B258: a search word or a country reads the matches first (trigram indexes, migration 407),
    not the whole ordered list; the page must still be newest first and drop marked rows."""
    day = lambda n: datetime(2026, n, 1, tzinfo=timezone.utc)
    _award(db, "water old", day(1))
    _award(db, "water new", day(6))
    _award(db, "water elsewhere", day(9), body="Programme: LIFE\n")
    _award(db, "water removed", day(8), removed=day(9))
    _award(db, "roads", day(7))
    _award(db, "Beneficiary country: Morocco", day(3), body=NDICI + "Beneficiary country: Morocco\n")
    db.commit()
    sent = []
    event.listen(db.get_bind(), "before_cursor_execute", lambda c, cur, sql, *a: sent.append(sql))
    titles = [i["title"] for i in _feed(db, source="intl_coop", q="water")["items"]]
    assert titles == ["water new", "water old"]
    searched = [sql for sql in sent if "funding_recipient" in sql and "LIMIT" in sql and "count(" not in sql]
    assert searched and all("OFFSET 0" not in sql for sql in searched)
    by_country = [i["title"] for i in _feed(db, source="intl_coop", beneficiary_country="Morocco")["items"]]
    assert by_country == ["Beneficiary country: Morocco"]
