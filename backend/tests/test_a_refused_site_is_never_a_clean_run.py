"""A 403 (or 202, 429, a WAF challenge) makes the economy run degraded, naming the host (D12, 28 Dec 2026).

http_get answered None and said nothing, so a run that read nothing from a refusing site was recorded
`success` (sesarju.eu). Runs sync_economy's main() and the real http_get."""
import importlib
import pathlib
import sys

import pytest

from services.scrapers import economy_common

BACKEND = pathlib.Path(__file__).resolve().parents[1]


class _Answer:
    def __init__(self, status, headers=None):
        self.status_code, self.headers, self.text, self.content = status, headers or {}, "", b""


class _Db:
    def __init__(self, **kw):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _clean():
    economy_common.reset_refusals()
    yield
    economy_common.reset_refusals()


def _run(monkeypatch, capsys, answer):
    sys.path.insert(0, str(BACKEND / "scripts"))
    se = importlib.import_module("sync_economy")
    monkeypatch.setattr(se, "_BLOCKED", [])
    monkeypatch.setattr(se, "_FAILED", [])
    monkeypatch.setattr(se, "ChunkedDb", _Db)
    asked = []

    def get(url, **kw):
        asked.append(url)
        return answer

    monkeypatch.setattr(economy_common.requests, "get", get)

    def run_one(db, body, itype, **kw):
        assert economy_common.http_get("https://www.sesarju.eu/news") is None or answer.status_code == 200
        assert economy_common.http_get("https://www.sesarju.eu/events") is None or answer.status_code == 200
        return 0

    monkeypatch.setattr(se, "_run_one", run_one)
    monkeypatch.setattr(se.sys, "argv", ["sync_economy.py", "--body", "sesar", "--type", "news"])
    se.main()
    degraded = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("[SYNC_STATUS] degraded:")]
    return degraded, asked


@pytest.mark.parametrize("answer", [_Answer(403), _Answer(429), _Answer(202),
                                    _Answer(200, {"x-amzn-waf-action": "challenge"})])
def test_a_refusal_degrades_the_run_and_the_host_is_asked_once(monkeypatch, capsys, answer):
    degraded, asked = _run(monkeypatch, capsys, answer)
    assert len(degraded) == 1 and f"www.sesarju.eu HTTP {answer.status_code}" in degraded[0]
    assert len(asked) == 1


def test_an_answer_leaves_the_run_clean(monkeypatch, capsys):
    degraded, asked = _run(monkeypatch, capsys, _Answer(200))
    assert degraded == [] and len(asked) == 2
