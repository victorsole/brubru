"""14 Dec 2026: the MCP server and the website must state the same number of laws.

Victor's rule of 10 Dec: every public count of laws is the live count of regulations, directives and decisions with
full text. The docs pages carried it (28,421 on 14 Dec) while the MCP server counted every CELEX in the table (32,063:
corrigenda, budget acts and recommendations included), so a client saw two numbers for the same thing.
"""
import importlib
import re

stats = importlib.import_module("services.mcp.stats")
SHAPE = re.compile(r"^3[0-9]{4}[RLD][0-9]{4,6}$")


def test_the_count_keeps_only_binding_acts_with_text():
    sql = stats.LAWS_SQL
    assert "count(DISTINCT celex)" in sql
    assert "'^3[0-9]{4}[RLD][0-9]{4,6}$'" in sql
    assert "octet_length(body_txt) > 0" in sql


def test_the_stored_text_is_never_opened_to_count_it():
    flat = stats.LAWS_SQL.replace("octet_length(", "")
    assert "length(" not in flat and "body_txt <>" not in flat and "btrim(" not in flat


def test_the_shape_is_the_one_the_pages_count():
    for celex in ("32016R0679", "32024L1760", "32026D06409", "32026R2704"):
        assert SHAPE.match(celex), celex
    for celex in ("32016R0679R(01)", "52026PC0100", "62024CJ0001", "32026Q1234", "22026D0001"):
        assert not SHAPE.match(celex), celex
