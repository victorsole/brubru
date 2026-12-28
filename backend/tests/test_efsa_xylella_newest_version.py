"""Xylella host plants: the newest Zenodo version, each record under a key that never moves."""
import io

import openpyxl
import pytest

from services.scrapers import economy_common as ec
from services.scrapers import economy_efsa as efsa


def _xlsx(ids):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "observation"
    ws.append(["Full detailed database."])
    ws.append(["RecordID", "Reference", "PlantSpecies"])
    for i in ids:
        ws.append([i, f"ref {i}", f"Plant {i}"])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


class _Resp:
    def __init__(self, status=200, content=b"", payload=None):
        self.status_code, self.content, self._payload = status, content, payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(str(self.status_code))

    def json(self):
        return self._payload


def _zenodo(monkeypatch, versions, list_status=200):
    """versions: {record id: RecordIDs in file order}; an int value is an HTTP status."""
    hits = [{"id": rec, "files": [
        {"key": "new_host_plant_species.xlsx", "links": {"self": "https://z/other"}},
        {"key": f"Xylella spp host plant database_VERSION {rec}.xlsx", "links": {"self": f"https://z/{rec}"}}]}
        for rec in sorted(versions, reverse=True)]

    def get(url, **_):
        if "versions" in url:
            return _Resp(list_status, payload={"hits": {"hits": hits}})
        ids = versions[int(url.rsplit("/", 1)[1])]
        return _Resp(ids) if isinstance(ids, int) else _Resp(content=_xlsx(ids))

    monkeypatch.setattr(efsa.requests, "get", get)
    monkeypatch.setattr(ec.requests, "get", get)


def _run():
    items = efsa.EFSA_DATASET_INGESTORS["xylella_host"]()
    return {i.title: i.public_url.rsplit("=", 1)[1] for i in items}


def test_the_newest_version_is_read_and_a_removed_record_moves_no_key(monkeypatch):
    _zenodo(monkeypatch, {16037066: [1, 2], 18195508: [1, 2, 5, 9],
                          20539663: [1, 5, 9, 12], 30000000: [1, 9, 12, 14]})
    assert _run() == {"Plant 1": "1", "Plant 9": "4", "Plant 12": "5", "Plant 14": "6"}


@pytest.mark.parametrize("versions, status", [
    ({18195508: [1], 20539663: 500}, 200),      # the newest file cannot be read
    ({20539663: [1]}, 200),                     # version 13 gone from the list
    ({18195508: [1]}, 500),
])
def test_an_incomplete_reading_stores_nothing(monkeypatch, versions, status):
    _zenodo(monkeypatch, versions, list_status=status)
    with pytest.raises(RuntimeError):
        _run()


def test_a_refusal_is_a_wall(monkeypatch):
    _zenodo(monkeypatch, {18195508: [1]}, list_status=403)
    with pytest.raises(ec.SourceBlocked):
        _run()
