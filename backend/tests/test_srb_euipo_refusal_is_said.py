"""SRB and EUIPO search: a refusal is never the end of the list (A3 round 3, B160)."""
import pytest
import requests

from services.scrapers import economy_common as ec
from services.scrapers import economy_euipo as euipo
from services.scrapers import economy_srb as srb


class _Resp:
    def __init__(self, status=200, text="", payload=None):
        self.status_code, self.text, self._payload = status, text, payload
        self.headers, self.content = {"content-type": "text/html"}, b""

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self._payload


_EVENT = ('<div class="node--type-srb-event"><a href="/en/events/{n}">x</a>'
          '<h3>Event {n}</h3><time datetime="2026-12-01T00:00:00Z"></time></div>')
_ROW = ('<div class="views-row"><h3><a href="/en/doc{n}">Doc {n}</a></h3>'
        '<time datetime="2026-12-01T00:00:00Z"></time></div>')
_SRB = [(srb.ingest_srb_events, _EVENT), (srb.ingest_srb_publications, _ROW)]


def _page(html, *numbers):
    return _Resp(200, "<main>" + "".join(html.format(n=n) for n in numbers) + "</main>")


def _serve(monkeypatch, *answers):
    queue, asked = list(answers), []

    def send(url, **_):
        asked.append(url)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(srb.requests, "get", send)
    monkeypatch.setattr(euipo.requests, "post", send)
    monkeypatch.setattr(srb.time, "sleep", lambda *_: None)
    monkeypatch.setattr(srb, "needs_fetch", lambda *_: True)
    ec.take_partial_reads()
    return asked


@pytest.mark.parametrize("reader, html", _SRB)
@pytest.mark.parametrize("status", [401, 403, 429])
def test_a_refusal_is_a_wall_asked_once(monkeypatch, reader, html, status):
    asked = _serve(monkeypatch, _Resp(status))
    with pytest.raises(ec.SourceBlocked):
        reader()
    assert len(asked) == 1


@pytest.mark.parametrize("reader, html", _SRB)
@pytest.mark.parametrize("answer", [_Resp(500), _Resp(200, "<main></main>")])
def test_nothing_listed_is_a_failure(monkeypatch, reader, html, answer):
    _serve(monkeypatch, answer)
    with pytest.raises(RuntimeError):
        reader()


@pytest.mark.parametrize("reader, html", _SRB)
def test_a_refusal_on_a_later_page_keeps_the_first(monkeypatch, reader, html):
    _serve(monkeypatch, _page(html, 1), _Resp(403))
    assert len(reader(fetch_bodies=False)) == 1
    assert "stopped part-way" in ec.take_partial_reads()[0]


@pytest.mark.parametrize("reader, html", _SRB)
def test_a_refused_item_page_stops_the_item_pages(monkeypatch, reader, html):
    two = _page(html, 1, 2)
    asked = _serve(monkeypatch, two, two, _Resp(429))     # page 2 repeats page 1, then the item page
    assert len(reader()) == 2
    assert len(asked) == 3
    assert "item pages stopped" in ec.take_partial_reads()[0]


@pytest.mark.parametrize("reader", [euipo.ingest_euipo_news, euipo.ingest_euipo_events])
@pytest.mark.parametrize("answer, error", [(_Resp(403), ec.SourceBlocked), (_Resp(429), ec.SourceBlocked),
                                           (_Resp(500), requests.HTTPError),
                                           (_Resp(200, payload={"hits": []}), RuntimeError)])
def test_euipo_search_nothing_read_raises(monkeypatch, reader, answer, error):
    _serve(monkeypatch, answer)
    with pytest.raises(error):
        reader()


def test_euipo_search_refused_part_way_keeps_and_says(monkeypatch):
    first = _Resp(200, payload={"hits": [{"fullSlug": "a", "title": "A"}], "nbPages": 3})
    _serve(monkeypatch, first, _Resp(403))
    assert len(euipo.ingest_euipo_news()) == 1
    assert "page 2" in ec.take_partial_reads()[0]
