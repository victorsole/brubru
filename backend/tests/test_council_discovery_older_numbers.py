"""Council papers released late are asked for again, the cover line is read, and the press-release
reader is scheduled (27 Dec 2026). The run is main() itself with the database and data.consilium replaced."""
import pathlib
import sys
from datetime import date, timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import discover_council_documents as d  # noqa: E402
from services.sync.source_registry import get_source  # noqa: E402


class _Engine:
    def connect(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Response:
    status_code, content = 404, b""


def test_a_week_of_runs_asks_every_older_unheld_number_once():
    have = {5000, 4000, 1500}
    seen = []
    for run in range(d.OLD_PARTS):
        day, slot = date(2026, 12, 27) + timedelta(days=run // d.SLOTS), run % d.SLOTS
        seen += d.older_part(have, 5000, "ST", day, slot)
    wanted = [k for k in range(1000, 4201) if k not in have]
    assert sorted(seen) == wanted


def test_the_scheduled_run_asks_the_older_part_and_check_asks_nothing(monkeypatch, capsys):
    asked = []

    class _Client:
        def __init__(self, **k): pass
        def get(self, url, headers=None):
            asked.append(url)
            return _Response()
        def close(self): pass

    monkeypatch.setattr(d, "_engine", lambda: _Engine())
    monkeypatch.setattr(d, "held", lambda conn, series, year: {f"ST-5000-{year}-INIT"})
    monkeypatch.setattr(d.httpx, "Client", _Client)
    monkeypatch.setattr(d, "MISS_LIMIT", {"ST": 1, "CM": 1, "WK": 1})
    assert d.main(["--check", "--series", "ST"]) == 0
    assert not asked and "last 4,000 1000-5000: 1 held, 4000 unheld" in capsys.readouterr().out
    assert d.main(["--series", "ST", "--pace", "0", "--slot", "0"]) == 0
    out = capsys.readouterr().out
    assert "[older] ST-" in out and any("ST-1" in u or "ST-2" in u or "ST-3" in u for u in asked)


def test_the_cover_gives_subject_codes_and_the_file():
    head = ("16638 /26 1 COMM.2.C.001 EN Council of the European Union Brussels, 30 November 2026 (OR. en) 16638 /26 "
            "VOTE 79 INF 371 PUBLIC 92 CODEC 2338 Interinstitutional File: 2026/0044 (COD) NOTE From: General "
            "Secretariat of the Council To: Delegations Subject: Voting result")
    meta = d.parse("ST-16638-2026-INIT", head)
    assert meta["subject_matters"] == ["VOTE", "INF", "PUBLIC", "CODEC"]
    assert meta["interinstitutional_ref"] == "2026/0044(COD)"
    assert d.cover("Brussels (OR. en) 5003/25 LIMITE JAI 1 NOTE")[0] == ["JAI"]


def test_the_press_releases_are_scheduled_to_write():
    spec = get_source("council_press")
    assert spec and spec.args == ("--apply",) and spec.script == "scripts/sync_council_press_releases.py"
    assert get_source("votes_council").args[0] == "--apply"
