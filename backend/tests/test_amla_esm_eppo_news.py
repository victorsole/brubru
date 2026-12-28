"""AMLA's whole news list daily; ESM and EPPO history through the agency walk (A3 round 3)."""
import pytest

from scripts import backfill_agency_news_history as walk
from services.scrapers import economy_amla as amla
from services.scrapers import economy_common as ec


class _Resp:
    def __init__(self, text):
        self.text = text


def _ecl(*numbers):
    return "".join(f'<article class="ecl-content-item"><div class="ecl-content-block__title">'
                   f'<a href="/n{n}_en">News {n}</a></div><time datetime="2026-12-0{n % 9 + 1}T12:00:00Z"></time></article>'
                   for n in numbers)


def _esm(n, day):
    return (f'<article class="node--type-news"><h3><a href="/press-releases/{n}">T{n}</a></h3>'
            f'<time datetime="{day}T00:00:00Z"></time></article>')


def test_amla_reads_every_page_of_the_news_list(monkeypatch):
    pages = {0: _ecl(1, 2), 1: _ecl(3), 2: ""}
    monkeypatch.setattr(ec, "http_get", lambda url: _Resp(pages[int(url.split("page=")[1]) if "page=" in url else 0]))
    monkeypatch.setattr(ec.time, "sleep", lambda *_: None)
    items = amla.ingest_amla_news(fetch_bodies=False)
    assert [i.title for i in items] == ["News 1", "News 2", "News 3"]


def test_amla_nothing_listed_is_a_failure(monkeypatch):
    monkeypatch.setattr(ec, "http_get", lambda url: None)
    with pytest.raises(RuntimeError):
        amla.ingest_amla_news(fetch_bodies=False)


def test_the_walk_reads_esm_back_to_the_floor():
    pages = [_esm(1, "2026-01-02"), _esm(2, "2019-01-01") + _esm(3, "2018-12-31"), _esm(4, "2018-01-01"), _esm(5, "2017-01-01")]
    asked = []

    def get(url):
        n = int(url.split("page=")[1]) if "page=" in url else 0
        asked.append(n)
        return _Resp(pages[n])

    found, unread = walk.listed("esm", get=get)
    assert sorted(v[0] for v in found.values()) == ["T1", "T2"] and unread == [] and asked == [0, 1, 2]


def test_the_walk_knows_eppo():
    found, _ = walk.listed("eppo", get=lambda url: _Resp(_ecl(1) if "page=" not in url else ""))
    assert len(found) == 1


class _Cursor:
    def __init__(self, held):
        self.held = held

    def execute(self, *a):
        pass

    def fetchall(self):
        return [(u,) for u in self.held]


class _Conn:
    def __init__(self, held):
        self.cur = _Cursor(held)

    def cursor(self):
        return self.cur

    def rollback(self):
        pass

    def close(self):
        pass


def test_a_respelled_esm_address_is_the_held_page(capsys):
    cards = (_esm("esm-raises-eur1-billion-tap", "2025-10-14") + _esm("another", "2026-01-02"))
    get = lambda url: _Resp(cards if "page=" not in url else "")  # noqa: E731
    held = ["https://www.esm.europa.eu/press-releases/esm-raises-eu1-billion-tap"]
    walk.main(["--body", "esm"], conn=_Conn(held), get=get)
    assert "missing=1 " in capsys.readouterr().out
