"""B190: a tracker title that names another file is found; nothing is written without being named."""
from types import SimpleNamespace

import pytest

from scripts import check_carriage_titles_against_oeil as check
from services.scrapers.oeil_probe import ProbeBlocked

CHEMICALS = "Simplification of certain requirements and procedures for chemical products (Omnibus VI)"
CO2 = "CO2 emission performance standards for new light duty vehicles and vehicle labelling"


@pytest.mark.parametrize("title, oeil, kind", [
    (CO2, CHEMICALS, "different"),
    ("Critical Medicines Act", "Framework to strengthen the security of supply of critical medicinal products", "agrees"),
    ("Payment services in the internal market and amending Regulation (EU) No 1093/2010",
     "Payment services in the Internal Market", "agrees"),
    ("Digital euro package", "Establishment of the digital euro", "agrees"),
    ("Procedure File: 2025/0531(COD)", CHEMICALS, "placeholder"),
])
def test_verdict(title, oeil, kind):
    assert check.verdict(title, oeil) == kind


class _Rows(list):
    def mappings(self):
        return self


ROW = {"id": "i", "ref": "2025/0531(COD)", "title": CO2, "description": CO2}


class _DB:
    def __init__(self, written):
        self.written = written

    def execute(self, statement, params=None):
        sql = str(statement)
        if sql.lstrip().startswith("UPDATE"):
            self.written.append(params)
        elif "oeil_procedures" in sql:
            return _Rows([])
        return _Rows([ROW, {**ROW, "id": "j", "ref": "2025/0532(COD)"}])

    def commit(self):
        pass

    def close(self):
        pass


class _Prober:
    def probe(self, ref):
        if ref == "2025/0532(COD)":
            raise ProbeBlocked(f"{ref}: HTTP 202")
        return SimpleNamespace(kind="hit", record={"title": CHEMICALS})


@pytest.fixture
def written(monkeypatch):
    out = []
    monkeypatch.setattr(check, "SessionLocal", lambda: _DB(out))
    return out


def test_the_dry_run_writes_nothing_and_a_wall_is_reported(written, capsys, tmp_path):
    assert check.main(["--out", str(tmp_path / "o.tsv")], prober=_Prober()) == 1
    out = capsys.readouterr().out
    assert "different: 1" in out and "not read: 1" in out and "[SYNC_STATUS] degraded" in out
    assert not written and (tmp_path / "o.tsv").read_text().startswith("different\t2025/0531(COD)")


def test_apply_needs_named_files_and_writes_only_those(written):
    with pytest.raises(SystemExit):
        check.main(["--apply"], prober=_Prober())
    assert not written
    assert check.main(["--apply", "--only", "2025/0531(COD)"], prober=_Prober()) == 0
    assert written == [{"id": "i", "title": CHEMICALS, "description": CHEMICALS}]
