"""Register readers: a refusal or a failed read is never an empty, successful one (A3 round 3)."""
import io
import json
import zipfile

import pytest
import requests

from services.scrapers import economy_common as ec
from services.scrapers import economy_eba as eba
from services.scrapers import economy_esma as esma
from services.scrapers import economy_euipo as euipo

_REJECTED = "<html><head><title>Request Rejected</title></head></html>"


class _Resp:
    def __init__(self, status=200, payload=None, text=None, content=b""):
        self.status_code, self._payload, self.content = status, payload, content
        self.text = text if text is not None else json.dumps(payload)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return json.loads(self.text)


def _post(monkeypatch, *answers):
    queue = list(answers)
    fn = lambda *a, **k: queue.pop(0) if len(queue) > 1 else queue[0]
    monkeypatch.setattr(euipo.requests, "post", fn)
    ec.take_partial_reads()


_POSTED = [euipo.ingest_euipo_trademarks, euipo.ingest_euipo_giview, eba.ingest_eba_credit_institutions]


@pytest.mark.parametrize("reader", _POSTED)
@pytest.mark.parametrize("answer, error", [
    (_Resp(403, text="no"), ec.SourceBlocked),
    (_Resp(500, text="oops"), requests.HTTPError),
    (_Resp(200, payload={}), RuntimeError),
])
def test_nothing_read_raises(monkeypatch, reader, answer, error):
    if reader is eba.ingest_eba_credit_institutions and answer.status_code == 200:
        answer = _Resp(200, payload=[])
    _post(monkeypatch, answer)
    with pytest.raises(error):
        reader()


@pytest.mark.parametrize("reader", [euipo.ingest_euipo_trademarks, euipo.ingest_euipo_giview])
def test_the_firewall_page_is_a_wall(monkeypatch, reader):
    _post(monkeypatch, _Resp(200, text=_REJECTED))
    with pytest.raises(ec.SourceBlocked):
        reader()


def test_a_rejection_part_way_keeps_what_was_read_and_says_so(monkeypatch):
    first = _Resp(200, payload={"tradeMarks": [{"ST13": "EM1", "tmName": "X"}]})
    _post(monkeypatch, first, _Resp(200, text=_REJECTED))
    assert len(euipo.ingest_euipo_trademarks()) == 1
    assert "page 2" in ec.take_partial_reads()[0]


@pytest.mark.parametrize("link, answer, error", [
    (None, None, RuntimeError),
    ("https://x/a.zip", _Resp(403), ec.SourceBlocked),
    ("https://x/a.zip", _Resp(500), requests.HTTPError),
    ("https://x/a.zip", _Resp(200, content=b"not a zip"), zipfile.BadZipFile),
])
def test_a_delta_file_that_cannot_be_read_raises(monkeypatch, link, answer, error):
    monkeypatch.setattr(esma, "_latest_dltins_link", lambda: (link, None))
    monkeypatch.setattr(requests, "get", lambda *a, **k: answer)
    with pytest.raises(error):
        esma.ingest_esma_financial_instruments()
