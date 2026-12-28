"""EMA news and events come from EMA's data files, not the website listing (A3 round 3)."""
import pytest

from services.scrapers import economy_common as ec
from services.scrapers import economy_ema as ema


class _Resp:
    def __init__(self, rows, status=200):
        self.status_code, self._rows = status, rows

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(str(self.status_code))

    def json(self):
        return {"meta": {}, "data": self._rows}


def _ev(n, when):
    return {"title": f"E{n}", "event_url": f"https://www.ema.europa.eu/en/events/e{n}",
            "date_start_end_dates": when, "location": "Amsterdam"}


def _serve(monkeypatch, rows, status=200, pages=None):
    asked = []
    monkeypatch.setattr(ema.requests, "get", lambda url, **_: _Resp(rows, status))
    monkeypatch.setattr(ema, "fetch_detail", lambda url: (asked.append(url), (pages or {}).get(url, ("text", "<p>text</p>", "html")))[1])
    monkeypatch.setattr(ema.time, "sleep", lambda *_: None)
    ec.take_partial_reads()
    return asked


@pytest.mark.parametrize("text, day", [
    ("Fri, Dec 18 2026, 2 - 4pm", "2026-12-18"),
    ("Mon, Dec 14 - Thu, Dec 17 2026, All day", "2026-12-14"),
    ("Wed, Dec 30 - Sat, Jan 2 2027, 9am - 5pm", "2026-12-30"),
    ("All day, Mon, Mar 1 2027, All day, Tue, Mar 2 2027", "2027-03-01"),
])
def test_the_first_day_of_an_event(text, day):
    assert str(ema._event_day(text).date()) == day


def test_the_whole_file_is_listed_and_only_the_allowance_is_read(monkeypatch):
    rows = [_ev(n, "Fri, Dec 18 2026, 2 - 4pm") for n in range(200)] + [_ev(900, "Fri, Dec 14 2018, All day")]
    asked = _serve(monkeypatch, rows)
    items = ema.ingest_ema_events()
    assert len(items) == 200 and len(asked) == ema._PAGES_PER_RUN
    assert sum(1 for i in items if i.body_txt is None) == 200 - ema._PAGES_PER_RUN
    assert items[0].summary == "Fri, Dec 18 2026, 2 - 4pm | Amsterdam"


def test_an_item_already_held_uses_no_allowance(monkeypatch):
    rows = [_ev(n, "Fri, Dec 18 2026") for n in range(100)]
    held = {r["event_url"]: (None, None, "known") for r in rows[:50]}
    asked = _serve(monkeypatch, rows, pages=held)
    ema.ingest_ema_events()
    assert len(asked) == 100


def test_unanswered_pages_stop_the_reading_and_say_so(monkeypatch):
    rows = [_ev(n, "Fri, Dec 18 2026") for n in range(30)]
    asked = _serve(monkeypatch, rows, pages={r["event_url"]: (None, None, "unreachable") for r in rows})
    ema.ingest_ema_events()
    assert len(asked) == 5 and "stopped" in ec.take_partial_reads()[0]


def test_a_row_without_a_date_is_said(monkeypatch):
    _serve(monkeypatch, [_ev(1, "Fri, Dec 18 2026"), _ev(2, "to be confirmed")])
    assert len(ema.ingest_ema_events(fetch_bodies=False)) == 1
    assert "1 row(s)" in ec.take_partial_reads()[0]


def test_news_takes_the_publication_day_and_summary(monkeypatch):
    _serve(monkeypatch, [{"title": "N", "news_url": "https://www.ema.europa.eu/en/news/n",
                          "first_published_date": "11/12/2026", "news_summary": "S"}])
    item = ema.ingest_ema_news(fetch_bodies=False)[0]
    assert (str(item.document_date.date()), item.summary, item.item_type) == ("2026-12-11", "S", "news")


@pytest.mark.parametrize("rows, status, error", [([], 200, RuntimeError), ([], 429, ec.SourceBlocked),
                                                  ([], 500, RuntimeError)])
def test_nothing_read_is_never_a_success(monkeypatch, rows, status, error):
    _serve(monkeypatch, rows, status)
    with pytest.raises(error):
        ema.ingest_ema_news()
