"""EuroVoc taxonomy: the Cellar writer and the routes, run against a real (SQLite) table."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from api.v2.legislative import eurovoc as route
from scripts import load_eurovoc_taxonomy as load
from services.sync import cellar_union as cu

T0 = datetime(2026, 7, 4, tzinfo=timezone.utc)
E = "http://eurovoc.europa.eu/"


@pytest.fixture
def factory():
    engine = create_engine("sqlite://")
    load.concepts.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def _put(factory, tail, notation, kind, labels, **extra):
    with factory() as s:
        s.execute(load.concepts.insert().values(concept_uri=E + tail, notation=notation, concept_type=kind,
                                                labels=labels, deprecated=False, created_at=T0, updated_at=T0, **extra))
        s.commit()


def _fake_cellar(query: str) -> list[dict]:
    """Answers the loader's queries from a four-concept thesaurus."""
    if 'STRENDS' in query or '!REGEX' in query:
        if 'STRENDS(STR(?c), "0")' not in query:      # every concept in this fake ends in 0
            return []
    if "schema#Domain>" in query:
        return [{"c": E + "100144", "lg": "en", "label": "10 EUROPEAN UNION"}]
    if "euvoc:domain" in query:
        return [{"c": E + "100200", "d": E + "100144"}]
    if "owl:deprecated" in query:
        return [{"c": E + "10", "r": E + "20"}]
    if "skos:broader" in query:
        return [{"c": E + "20", "o": E + "10"}]
    if "?o a <http://eurovoc.europa.eu/schema#MicroThesaurus>" in query:
        return [{"c": E + "10", "o": E + "100200"}, {"c": E + "20", "o": E + "100200"}]
    if "schema#MicroThesaurus>" in query:
        return [{"c": E + "100200", "lg": "en", "label": "1006 institutions"}]
    if 'LANG(?label) = "en"' in query:
        return [{"c": E + "10", "label": "old term"}, {"c": E + "20", "label": "digital euro"}]
    return []


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(cu.time, "sleep", lambda s: None)


def _rows(factory):
    with factory() as s:
        return {r["concept_uri"][len(E):]: dict(r) for r in s.execute(select(load.concepts)).mappings()}


def test_dry_run_writes_nothing(factory):
    assert load.run(factory, apply=False, ask=_fake_cellar, minimum=1) == 0
    assert _rows(factory) == {}


def test_apply_marks_deprecated_keeps_catalan_and_touches_only_changes(factory):
    _put(factory, "10", "10", "descriptor", {"en": "old term", "ca": "terme antic"}, microthesaurus_uri=E + "100200",
         domain_uri=E + "100144")
    assert load.run(factory, apply=True, ask=_fake_cellar, minimum=1) == 0
    rows = _rows(factory)
    assert set(rows) == {"10", "20", "100144", "100200"}
    assert rows["10"]["deprecated"] and rows["10"]["replaced_by"] == E + "20"
    assert rows["10"]["labels"]["ca"] == "terme antic"
    assert rows["20"]["broader_uri"] == E + "10" and rows["20"]["domain_uri"] == E + "100144"
    stamps = {k: r["updated_at"] for k, r in rows.items()}
    assert load.run(factory, apply=True, ask=_fake_cellar, minimum=1) == 0
    assert {k: r["updated_at"] for k, r in _rows(factory).items()} == stamps      # a re-run changes nothing


def test_too_few_concepts_is_a_failure(factory):
    assert load.run(factory, apply=True, ask=_fake_cellar) == 1
    assert _rows(factory) == {}


def _req():
    return Request({"type": "http", "method": "GET", "path": "/api/v2/legislative/eurovoc/taxonomy/x",
                    "query_string": b"", "headers": [], "scheme": "https", "server": ("api.test", 443),
                    "root_path": ""})


def _descriptors(db, **kw):
    args = dict(request=_req(), microthesaurus=None, q=None, lang="en", limit=50, page=1, include_deprecated=True,
                created_from=None, created_to=None, updated_from=None, updated_to=None, order=None, user=None, db=db)
    args.update(kw)
    return route.taxonomy_descriptors(**args)


def _concept(db, notation, concept_type=None):
    return route.taxonomy_concept(request=_req(), notation=notation, lang="en", concept_type=concept_type,
                                  user=None, db=db)


def test_routes(factory):
    load.run(factory, apply=True, ask=_fake_cellar, minimum=1)
    with factory() as db:
        both = _descriptors(db)
        assert [i.id for i in both.data] == ["10", "20"]
        assert both.data[0].deprecated and both.data[0].updated_date
        assert [i.id for i in _descriptors(db, include_deprecated=False).data] == ["20"]
        assert _descriptors(db, order="updated_asc", updated_from=datetime(2030, 1, 1, tzinfo=timezone.utc)).total == 0

        # "10" is a domain code and a descriptor id: the code keeps meaning the domain
        assert _concept(db, "10").data[0].concept_type == "domain"
        descriptor = _concept(db, "10", "descriptor").data[0]
        assert descriptor.replaced_by == E + "20"
        assert descriptor.self == "https://api.test/api/v2/legislative/eurovoc/taxonomy/concept/10?type=descriptor"
        # a domain's own id resolves too
        assert _concept(db, "100144").data[0].id == "100144"
        with pytest.raises(HTTPException) as err:
            _concept(db, "999999")
        assert err.value.status_code == 404


def test_routes_work_before_migration_351():
    engine = create_engine("sqlite://")
    with engine.begin() as c:
        c.execute(text("CREATE TABLE eurovoc_concepts (id INTEGER PRIMARY KEY, concept_uri TEXT, notation TEXT, "
                       "concept_type TEXT, labels JSON, alt_labels JSON, domain_uri TEXT, microthesaurus_uri TEXT, "
                       "broader_uri TEXT, created_at TIMESTAMP, updated_at TIMESTAMP)"))
        c.execute(text("INSERT INTO eurovoc_concepts (concept_uri, notation, concept_type, labels) VALUES "
                       "(:u, '10', 'descriptor', :l)"), {"u": E + "10", "l": json.dumps({"en": "term"})})
    with sessionmaker(bind=engine)() as db:
        for include in (True, False):
            out = _descriptors(db, include_deprecated=include)
            assert out.total == 1 and not out.data[0].deprecated and out.data[0].replaced_by is None
        assert _concept(db, "10").data[0].id == "10"
