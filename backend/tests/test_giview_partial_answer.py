"""28 Dec 2026: GIview states how many rows it has; fewer than that is a partial answer, which the
removal job (floor 3,900, at most 5%) would otherwise read as indications having been dropped."""
import pytest

from services.scrapers import economy_euipo as euipo


class _Answer:
    status_code, text = 200, ""

    def __init__(self, sent, total):
        self._j = {"resultRecords": [{"id": f"G{i}", "basicData": {}} for i in range(sent)], "totalRecords": total}

    def json(self):
        return self._j

    def raise_for_status(self):
        pass


@pytest.mark.parametrize("sent,total", [(3950, 4111), (4111, None)])
def test_a_partial_answer_is_refused(monkeypatch, sent, total):
    monkeypatch.setattr(euipo.requests, "post", lambda *a, **k: _Answer(sent, total))
    with pytest.raises(RuntimeError, match=f"sent {sent} of {total}"):
        euipo.ingest_euipo_giview()


def test_a_whole_answer_is_read(monkeypatch):
    monkeypatch.setattr(euipo.requests, "post", lambda *a, **k: _Answer(3, 3))
    assert len(euipo.ingest_euipo_giview()) == 3
