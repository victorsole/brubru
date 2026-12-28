"""EIB listings: a refusal or an unreadable page is never an empty, successful read (A3 round 3)."""
import pytest

from services.scrapers import economy_common as ec
from services.scrapers import economy_eib as eib

_READERS = [(eib.ingest_eib_news, "items"), (eib.ingest_eib_events, "items"),
            (eib.ingest_eib_publications, "items"), (eib.ingest_eib_projects, "data")]


class _Resp:
    def __init__(self, status=200, rows=(), key="items", text=""):
        self.status_code, self._json, self.text = status, {key: list(rows)}, text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise eib.requests.HTTPError(str(self.status_code))

    def json(self):
        return self._json


def _row(key):
    return ({"url": "/en/x", "title": "X", "id": 1} if key == "items"
            else {"id": 1, "title": "X"})


def _serve(monkeypatch, *answers):
    queue, asked = list(answers), []

    def send(url, **_):
        asked.append(url)
        return queue.pop(0) if len(queue) > 1 else queue[0]

    monkeypatch.setattr(eib.requests, "post", send)
    monkeypatch.setattr(eib.requests, "get", send)
    monkeypatch.setattr(eib.time, "sleep", lambda *_: None)
    ec.take_partial_reads()
    return asked


@pytest.mark.parametrize("reader, key", _READERS)
def test_a_403_is_a_wall_and_is_asked_once(monkeypatch, reader, key):
    asked = _serve(monkeypatch, _Resp(403))
    with pytest.raises(ec.SourceBlocked):
        reader(fetch_bodies=False)
    assert len(asked) == 1


@pytest.mark.parametrize("reader, key", _READERS)
@pytest.mark.parametrize("status", [500, 200])
def test_an_unreadable_or_empty_listing_raises(monkeypatch, reader, key, status):
    _serve(monkeypatch, _Resp(status, key=key))
    with pytest.raises(RuntimeError):
        reader(fetch_bodies=False)


@pytest.mark.parametrize("reader, key", _READERS)
def test_a_refusal_on_a_later_page_keeps_what_was_read_and_asks_no_more(monkeypatch, reader, key):
    pages = []
    monkeypatch.setattr(eib, "fetch_detail_dated", lambda url: pages.append(url))
    _serve(monkeypatch, _Resp(rows=[_row(key)], key=key), _Resp(403))
    assert len(reader()) == 1
    assert "stopped part-way" in ec.take_partial_reads()[0]
    assert pages == []


@pytest.mark.parametrize("reader, key", _READERS)
def test_rows_sent_with_an_error_status_are_not_taken(monkeypatch, reader, key):
    _serve(monkeypatch, _Resp(500, rows=[_row(key)], key=key))
    with pytest.raises(RuntimeError):
        reader(fetch_bodies=False)
