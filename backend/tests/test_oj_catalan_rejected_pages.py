"""A rejected Catalan OJ page must not be rejected again on every run (B264).

Until 31 December 2026 a page that failed the content gate stayed on disk as
index.html, every later run found "HTML already present", rejected the same
page and cooled it down for 3 hours: 28 acts were rejected on every run for
days, and 7 recent Council acts never got a fresh fetch because their stored
page was the EUR-Lex website, not the act. These tests drive run() over two
pages already on disk: EUR-Lex chrome is moved aside so the next try fetches
again, and a thin page stays on disk and waits a week.
"""
import importlib.util
import pathlib
import sys

import pytest

_SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "scripts"

_CHROME = """<html><head><title>Pàgina | Brubru</title></head><body>
<p class="article-text">Inicia la sessió</p>
<p class="article-text">Utilitzem cookies al nostre lloc web per oferir-vos l'experiència més rellevant.</p>
</body></html>"""

_THIN = """<html><head><title>Corrigendum | Brubru</title></head><body>
<p class="article-text">Corrigendum al Reglament (UE) 2026/338 de la Comissió</p>
<p class="article-text">per a:</p>
<p class="article-text">llegeix:</p>
</body></html>"""


@pytest.fixture()
def driver(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(_SCRIPTS))
    spec = importlib.util.spec_from_file_location("translate_oj_daily_acts", _SCRIPTS / "translate_oj_daily_acts.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "OUT_ROOT", tmp_path / "pages")
    monkeypatch.setattr(mod, "FAIL_STATE", tmp_path / "failed.json")
    monkeypatch.setattr(mod, "missing_ftp_settings", lambda: [])
    rows = [
        {"celex": "32026D9001", "key": "32026D9001", "oj_id": None, "oj_date": "2026-12-21", "title": "Chrome"},
        {"celex": "32026R9002R(01)", "key": "32026R9002R(01)", "oj_id": None, "oj_date": "2026-12-20", "title": "Thin"},
    ]
    monkeypatch.setattr(mod, "_pending", lambda limit, date: [dict(r) for r in rows][:limit])

    def _never(*a, **k):
        raise AssertionError("a rejected page must never be registered or uploaded")

    monkeypatch.setattr(mod, "_register", _never)
    monkeypatch.setattr(mod, "upload_page", _never)
    for celex, body in (("32026D9001", _CHROME), ("32026R9002R(01)", _THIN)):
        d = tmp_path / "pages" / celex
        d.mkdir(parents=True)
        (d / "index.html").write_text(body, encoding="utf-8")
    return mod


def test_a_chrome_page_is_moved_aside_and_a_thin_page_waits_a_week(driver, tmp_path, capsys):
    assert driver.run(10, None) == 0
    out = capsys.readouterr().out

    chrome = tmp_path / "pages" / "32026D9001"
    assert not (chrome / "index.html").exists(), "chrome must not be reused by the next run"
    assert "Inicia la sessió" in (chrome / driver.REJECTED_NAME).read_text(encoding="utf-8")

    thin = tmp_path / "pages" / "32026R9002R(01)"
    assert (thin / "index.html").exists(), "a thin page stays on disk for inspection"

    fails = driver._load_failures()
    assert fails["32026D9001"]["h"] == driver.FAIL_COOLDOWN_H
    assert fails["32026R9002R(01)"]["h"] == driver.REJECT_COOLDOWN_H == 168
    assert "moved aside" in out and "retried after 168h" in out


def test_the_next_run_skips_both_while_they_cool_down(driver, capsys):
    driver.run(10, None)
    capsys.readouterr()
    assert driver.run(10, None) == 0
    out = capsys.readouterr().out
    assert "2 in Cellar-404 cooldown" in out
    assert "[INFO] 0 pending OJ L-series acts" in out
