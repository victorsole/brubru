"""Numbers retired on 29 Dec 2026 (bug B181) still lead to the act, and never to the wrong law."""
import asyncio
import csv
import pathlib
import types

import pytest
from fastapi import HTTPException

from api.v1 import catalan_translations as v1
from services import catalan_renumbered as cr


class _Rows:
    """A session holding a few acts; it reads the number out of the compiled filter, as the database would."""

    def __init__(self, *held):
        self.held = held

    def query(self, _model):
        return self

    def filter(self, *conditions):
        self.wanted = {c.compile().params.popitem()[1] for c in conditions}
        return self

    def first(self):
        hit = [n for n in self.held if n in self.wanted and "main" in self.wanted]
        return types.SimpleNamespace(celex=hit[0], html_size_bytes=9000) if hit else None


@pytest.fixture(autouse=True)
def item(monkeypatch):
    monkeypatch.setattr(v1, "_row_to_item", lambda row: v1.CatalanTranslationItem.model_construct(
        celex=row.celex, ca_url="https://brubru.beresol.eu/x/", source_eurlex_url="https://eur-lex.europa.eu/x"))


def ask(celex, *held):
    return asyncio.run(v1.get_catalan_translation(celex, body=None, body_threshold=500, db=_Rows(*held)))


def test_a_retired_number_returns_the_act_and_says_so():
    got = ask("32015R0810", "32015D0810")
    assert (got.celex, got.renumbered_from) == ("32015D0810", "32015R0810")


def test_the_right_number_carries_no_note():
    got = ask("32015D0810", "32015D0810")
    assert (got.celex, got.renumbered_from) == ("32015D0810", None)


@pytest.mark.parametrize("old,new", [("32006R0217", "32006D0217"), ("32014R0764", "32014D0764"), ("32014R0910", "32014D0910")])
def test_a_number_that_is_another_law_never_returns_the_other_act(old, new):
    with pytest.raises(HTTPException) as e:
        ask(old, new)
    assert e.value.status_code == 404 and new in e.value.detail


def test_the_other_law_is_served_once_we_have_it():
    got = ask("32014R0910", "32014R0910", "32014D0910")
    assert (got.celex, got.renumbered_from) == ("32014R0910", None)


def test_an_unknown_number_is_a_plain_not_found():
    with pytest.raises(HTTPException) as e:
        ask("32016R9999")
    assert "right number" not in e.value.detail


def test_the_list_is_complete_and_only_the_letter_changes():
    rows = list(csv.DictReader(open(cr._LIST, encoding="utf-8")))
    assert len(rows) == 9656 == len({r["old"] for r in rows}) == len({r["new"] for r in rows})
    assert all(r["old"][:5] + r["old"][6:] == r["new"][:5] + r["new"][6:] and r["old"] != r["new"] for r in rows)
    assert sum(r["old_is_another_law"] == "1" for r in rows) == 3629
    assert cr.current_number("32015R0810") == "32015D0810"
    assert cr.current_number("32014R0910") == "32014R0910"
