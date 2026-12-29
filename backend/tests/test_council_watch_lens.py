"""Council Watch under the interest lens: matched in the database through an index, once for both calls (B212)."""
from __future__ import annotations

import pathlib
import re
import threading
import time
import types

import pytest

from api import council_watch as cw

_USER = types.SimpleNamespace(id="u")
_MIGRATION = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "403_council_register_lens_index.sql"


def _flat(sql: str) -> str:
    return re.sub(r"\s+", "", sql)


def test_the_query_and_the_index_use_one_expression_and_one_predicate():
    ddl = _flat(_MIGRATION.read_text())
    assert _flat(cw._LENS_TSV) in ddl and _flat("WHERE " + cw._REGISTER) in ddl


@pytest.mark.parametrize("keyword, query, confirm", [
    ("industr", "industr:*", False), (" ai ", "ai", False), ("data act", "data & act:*", True),
    ("e-privacy", "e & privacy:*", True), ("  ", "", False)])
def test_a_keyword_asks_the_index_without_a_phrase(keyword, query, confirm):
    assert cw._tsquery(keyword) == (query, confirm)


def test_a_short_document_needs_three_distinct_words_and_several_words_are_confirmed_by_their_pattern():
    with_, condition, params = cw._lens_sql({"TTE"}, {"digital", "data act", "cyber"})
    short = with_.split("short_hits AS (")[1]
    assert short.count("UNION ALL") == 2 and "HAVING count(*) >= 3" in short
    assert short.count("AND octet_length(html_content) < 15000 AND") == 3 and short.count("html_content ~* :p") == 1
    assert params["q1"] == "data & act:*" and params["p1"] == r"\ydata\ act" and "p0" not in params
    assert "<->" not in "".join(params[k] for k in params if k.startswith("q"))
    assert params["codes"] == "(oj <-> cons <-> tte)" and "id IN (SELECT id FROM code_hits)" in condition
    assert "title ~* :kwrx" in condition and params["cn0"] == "%Transport, Telecommunications and Energy%"
    assert "short_hits" not in cw._lens_sql(set(), {"digital", "cyber"})[0]      # two words can never make three


def test_no_interest_words_and_no_configuration_match_nothing(monkeypatch):
    monkeypatch.setattr(cw, "_pi", lambda _u: (set(), set()))
    assert cw._register_items(None, _USER, True, None) == []


def test_the_list_and_the_tiles_share_one_matching(monkeypatch):
    calls = []
    row = {"external_id": "ST 1", "title": "t", "url": None, "published_date": None, "meeting_date": None,
           "summary": "", "matched": 7, "upcoming": 2}

    class _DB:
        def execute(self, sql, params=None):
            calls.append(1)
            time.sleep(0.2)
            return types.SimpleNamespace(mappings=lambda: types.SimpleNamespace(all=lambda: [row]))

    monkeypatch.setattr(cw, "_pi", lambda _u: ({"TTE"}, {"digital"}))
    cw._LENS_CACHE.clear()
    got = []
    threads = [threading.Thread(target=lambda: got.append(cw._register_figures(_DB(), _USER, True, "2026-12-29")))
               for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert got == [(7, 2), (7, 2)] and len(calls) == 1
    assert [r["reference"] for r in cw._register_items(_DB(), _USER, True, None)] == ["ST 1"] and len(calls) == 1
    cw._register_items(_DB(), _USER, True, "cbam")                    # a search is its own matching
    assert len(calls) == 2
    monkeypatch.setattr(cw.time, "monotonic", lambda: 1e12)           # and it is not kept for good
    cw._register_items(_DB(), _USER, True, None)
    assert len(calls) == 3
    monkeypatch.setattr(cw, "_pi", lambda _u: ({"ENV"}, {"climate"}))  # nor shared between interest sets
    cw._register_items(_DB(), _USER, True, None)
    assert len(calls) == 4
    cw._LENS_CACHE.clear()
