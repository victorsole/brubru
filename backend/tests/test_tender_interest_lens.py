"""B218: the "My interests" lens ran one ILIKE per keyword per column (514 for 34 interests) and the
feed ended in a 500 after two minutes. TED is now matched on CPV divisions, the other tables on one
pattern, and counting is asked for."""
import inspect
import re
from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy.dialects import postgresql

from models.tender import Tender
from services.tenders import interest_lens
from services.tracking.pi_committee_crosswalk import keywords_for_interests
from tests.test_tender_figures_leave_awards_out import db  # noqa: F401  (the fixture)

INTERESTS = ["Energy", "Health", "Transport", "Environment", "Digital Policy and Digital Economy"]


def test_ted_is_matched_on_cpv_divisions_without_reading_text():
    sql = str(interest_lens.ted_match(Tender, INTERESTS).compile(dialect=postgresql.dialect()))
    assert "substr(tenders.cpv_main" in sql and "title" not in sql and "LIKE" not in sql.upper()
    assert interest_lens.ted_match(Tender, ["no such interest"]) is None


def test_the_text_pattern_means_contains_any_keyword():
    words = keywords_for_interests(INTERESTS)
    regex = interest_lens.pattern(words)
    assert all(re.search(regex, f"x{w}y") for w in words)
    assert not re.search(regex, "zzzz")


def test_a_short_keyword_is_a_whole_word_in_the_project_search():
    assert interest_lens.tsquery([" ai ", "industr", "air quality"]) == "(ai) | (air <-> quality:*) | (industr:*)"


def _feed(db, **given):  # noqa: F811
    from api import tenderator
    kwargs = {k: getattr(p.default, "default", p.default)
              for k, p in inspect.signature(tenderator.get_unified_feed).parameters.items()}
    kwargs.update(db=db, client_filter=False, current_user=SimpleNamespace(
        id="u", private_guide_slug=None, policy_interests=["Energy"], policy_interests_list=["Energy"]))
    kwargs.update(given)
    return tenderator.get_unified_feed(**kwargs)


def test_dated_notices_come_first_and_pages_run_on_into_the_undated(db):  # noqa: F811
    from sqlalchemy import text
    soon, later = (datetime.utcnow() + timedelta(days=n) for n in (3, 30))
    db.execute(text("UPDATE tenders SET cpv_main = '09000000', submission_deadline = NULL WHERE id = 1"))
    for i, when, cpv in ((20, later, "09100000"), (21, soon, "31000000"), (22, soon, "99000000"), (23, None, "65000000")):
        db.execute(text("INSERT INTO tenders (id, form_type, status, title, cpv_main, submission_deadline, publication_number, "
                        "has_lots) VALUES (:i, 'competition', 'open', 't', :c, :d, :p, 0)"),
                   {"i": i, "c": cpv, "d": when.isoformat(sep=" ") if when else None, "p": f"{i}-2026"})
    pages = [[item["external_id"] for item in _feed(db, source="ted", limit=2, page=n)["items"]] for n in (1, 2, 3)]
    assert pages == [["21-2026", "20-2026"], ["1-2026", "23-2026"], []]      # 22 is no energy division


def test_totals_are_counted_only_when_asked(db):  # noqa: F811
    assert _feed(db, source="ted")["totals"]["ted"] is None
    assert _feed(db, source="ted", include_totals=True)["totals"]["ted"] is not None


def test_no_list_of_the_feed_reads_a_notice_source(db):  # noqa: F811
    from sqlalchemy import event
    said = []
    event.listen(db.get_bind(), "before_cursor_execute", lambda c, cur, sql, *a: said.append(sql))
    assert _feed(db, source="ted", personalised=False)["items"]
    rows_read = [s for s in said if not s.startswith("SELECT count(")]      # a count reads no column
    assert any("FROM tenders" in s for s in rows_read)
    assert not any("xml_content" in s or "raw_json" in s for s in rows_read)
