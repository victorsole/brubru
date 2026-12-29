"""A law is found by the name people use, in the six languages (Victor, 29 Dec 2026)."""
import json
import re
import time

import pytest

from services.parsers import law_alias_resolver as r

NAMES = json.loads(r._NAMES_PATH.read_text(encoding="utf-8"))["names"]


@pytest.mark.parametrize("question, celex", [
    ("What are my rights under EU261 if my flight is cancelled?", "32004R0261"),
    ("¿Qué dicen los derechos de los pasajeros aéreos (EU261)?", "32004R0261"),
    ("que dice el reglamento sobre deforestacion", "32023R1115"),
    ("Wat zegt de Ontbossingsverordening over koffie?", "32023R1115"),
    ("Quines obligacions imposa el Reglament sobre desforestació?", "32023R1115"),
    ("Que prévoit la directive sur la transparence des rémunérations ?", "32023L0970"),
    ("does the birds directive allow hunting", "32009L0147"),
    ("Direttiva europea sull\u2019accessibilità: chi è escluso?", "32019L0882"),
    ("When does the Machinery Regulation apply?", "32023R1230"),
    ("When was the Machinery Directive repealed?", "32006L0042"),
    ("What is the GDPR?", "32016R0679"),
    ("Is the AI Act in force?", "32024R1689"),
])
def test_found_by_name(question, celex):
    assert r.resolve_law_reference(question) == celex


@pytest.mark.parametrize("question", ["Who is the rapporteur on fisheries?", "the machinery of government", "a safe product", "my rights as a passenger"])
def test_ordinary_words_name_no_law(question):
    assert r.resolve_law_reference(question) is None


def test_every_name_leads_to_its_own_law():
    wrong = [(c, n, r.resolve_law_reference(n)) for c, ns in NAMES.items() for n in ns
             if r.resolve_law_reference(n) != c]
    assert not wrong, wrong[:10]


def test_shape():
    assert all(re.fullmatch(r"3\d{4}[RLD]\d{4}", c) and ns for c, ns in NAMES.items())
    seen = [n.lower() for ns in NAMES.values() for n in ns]
    assert len(seen) == len(set(seen)), "one name, two laws"


def test_offsets_and_speed_on_a_long_text():
    text = "x " * 300_000 + "l\u2019EU261 et la Birds Directive"
    t = time.perf_counter()
    hits = r.find_alias_matches(text)
    assert time.perf_counter() - t < 5
    assert [text[h.start:h.end] for h in hits] == ["EU261", "Birds Directive"]
