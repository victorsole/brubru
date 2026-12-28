"""Register readers give Brubru's own name, never a browser's (D12, A3 round 3)."""
import pytest

from services.scrapers import economy_eba as eba
from services.scrapers import economy_esma as esma
from services.scrapers import economy_euipo as euipo


@pytest.mark.parametrize("headers", [euipo._TMVIEW_HEADERS])
def test_tmview(headers):
    assert headers["User-Agent"] == "Brubru/1.0 (+https://brubru.beresol.eu)"


def test_giview():
    assert euipo._GIVIEW_HEADERS["User-Agent"] == euipo._TMVIEW_HEADERS["User-Agent"]


def test_euipo_browser_gives_our_name():
    import inspect
    source = inspect.getsource(euipo)
    assert "Chrome/" not in source and "Mozilla" not in source


def test_euclid():
    assert eba._EUCLID_HEADERS["User-Agent"] == euipo._TMVIEW_HEADERS["User-Agent"]


def test_firds():
    assert esma._FIRDS_HEADERS["User-Agent"] == euipo._TMVIEW_HEADERS["User-Agent"]


class _R:
    def __init__(self, status, topics=()):
        self.status_code, self.text, self._topics = status, "", list(topics)

    def raise_for_status(self):
        import requests
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return {"HealthTopics": self._topics}


def _atlas(monkeypatch, *answers):
    import requests
    from services.scrapers import economy_common as ec
    queue, asked = list(answers), []
    monkeypatch.setattr(requests, "get", lambda url, headers=None, **_: (asked.append(headers["User-Agent"]), queue.pop(0))[1])
    ec.take_partial_reads()
    return asked, ec


def test_atlas_gives_our_name_and_says_a_part_read(monkeypatch):
    from services.scrapers import economy_ecdc as ecdc
    asked, ec = _atlas(monkeypatch, _R(200, [{"Code": "MEAS", "Label": "Measles"}]), _R(503))
    assert len(ecdc.ingest_ecdc_surveillance()) == 1
    assert asked[0] == euipo._TMVIEW_HEADERS["User-Agent"] and "part" in ec.take_partial_reads()[0]


@pytest.mark.parametrize("answers, error", [((_R(403),), "SourceBlocked"), ((_R(503), _R(503)), "RuntimeError"),
                                            ((_R(200), _R(200)), "RuntimeError")])
def test_atlas_nothing_read_is_never_a_success(monkeypatch, answers, error):
    from services.scrapers import economy_ecdc as ecdc
    _, ec = _atlas(monkeypatch, *answers)
    with pytest.raises(ec.SourceBlocked if error == "SourceBlocked" else RuntimeError):
        ecdc.ingest_ecdc_surveillance()


def test_an_instrument_names_the_one_file_it_came_from(monkeypatch):
    import io
    import zipfile
    import requests
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("a.xml", "<D><FinInstrm><FinInstrmGnlAttrbts><Id>XX0000000001</Id><FullNm>N</FullNm>"
                            "</FinInstrmGnlAttrbts></FinInstrm></D>")
    r = _R(200)
    r.content = out.getvalue()
    monkeypatch.setattr(esma, "_latest_dltins_link", lambda: ("https://f/DLTINS_20261228_01of01.zip", None))
    monkeypatch.setattr(requests, "get", lambda *a, **k: r)
    item = esma.ingest_esma_financial_instruments()[0]
    assert "DLTINS_20261228_01of01.zip (a sample" in item.body_txt
