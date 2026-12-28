"""ECB legal acts: the whole list since the floor, read twice and joined (A3 round 3)."""
import pytest

from services.scrapers import economy_ecb as ecb
from services.scrapers.economy_common import SourceBlocked


def _row(celex, title="T", date="2020-01-02"):
    return {"celex": {"value": celex}, "title": {"value": title}, "date": {"value": date}}


class _Resp:
    def __init__(self, rows, status=200):
        self.status_code, self._rows = status, rows

    def raise_for_status(self):
        if self.status_code >= 400:
            raise ecb.requests.HTTPError(str(self.status_code))

    def json(self):
        return {"results": {"bindings": self._rows}}


def _serve(monkeypatch, *answers):
    queue, asked = list(answers), []

    def get(url, params=None, **_):
        asked.append(params["query"])
        return queue.pop(0)

    monkeypatch.setattr(ecb.requests, "get", get)
    from services.scrapers import economy_common as ec
    ec.take_partial_reads()
    return asked, ec


def test_the_sync_limit_does_not_cut_the_list_and_two_readings_are_joined(monkeypatch):
    first = [_row(f"32020D{n:04d}") for n in range(300)]
    second = first[:-1] + [_row("32021D9999", date="2021-03-04")]
    asked, ec = _serve(monkeypatch, _Resp(first), _Resp(second))
    items = ecb.fetch_ecb_legal_acts(limit=200)
    assert len(items) == 301
    assert len(asked) == 2 and "2019-01-01" in asked[0] and "LIMIT 200" not in asked[0]
    assert ec.take_partial_reads() == []


def test_one_act_with_two_titles_is_stored_the_same_way_whatever_the_order(monkeypatch):
    rows = [_row("32020D0001", "Zulu"), _row("32020D0001", "Alpha")]
    _serve(monkeypatch, _Resp(rows), _Resp(rows[::-1]))
    assert [i.title for i in ecb.fetch_ecb_legal_acts()] == ["Alpha"]


def test_one_failed_reading_is_said(monkeypatch):
    _, ec = _serve(monkeypatch, _Resp([], status=500), _Resp([_row("32020D0001")]))
    assert len(ecb.fetch_ecb_legal_acts()) == 1
    assert "read once only" in ec.take_partial_reads()[0]


@pytest.mark.parametrize("answers", [(_Resp([], 500), _Resp([], 500)), (_Resp([]), _Resp([]))])
def test_nothing_read_is_never_a_success(monkeypatch, answers):
    _serve(monkeypatch, *answers)
    with pytest.raises(RuntimeError):
        ecb.fetch_ecb_legal_acts()


def test_a_refusal_is_a_wall(monkeypatch):
    _serve(monkeypatch, _Resp([], status=429))
    with pytest.raises(SourceBlocked):
        ecb.fetch_ecb_legal_acts()


def test_an_answer_at_the_ceiling_is_a_cut_list_and_stores_nothing(monkeypatch):
    rows = [_row(f"32020D{n:04d}") for n in range(ecb._LEGAL_CEILING)]
    _serve(monkeypatch, _Resp(rows), _Resp(rows))
    with pytest.raises(RuntimeError, match="ceiling"):
        ecb.fetch_ecb_legal_acts()
