"""The non-research funded-project crawl (ft_projects_nonh2020) reads the index over plain HTTPS.

On 27 Dec 2026 it ran inside a headless Chromium posing as a Mac Chrome, hung on every
year, was killed at 3,600 s and stored nothing. The index answers our own client, so
these tests run main() as the weekly tier does, against a fake urlopen."""
import io
import json
import sys
from pathlib import Path
from urllib import error

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

import ingest_ft_projects_nonh2020 as nonh  # noqa: E402


class _Conn:
    def __init__(self, held=()):
        self.executed, self.held = [], list(held)

    def set_session(self, **kw):
        pass

    def cursor(self):
        conn = self

        class _Cur:
            def execute(self, sql, params=None):
                if params is not None:
                    conn.executed.append(params["project_id"])

            def fetchall(self):
                return [(p,) for p in conn.held]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return _Cur()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def _record(pid):
    return {"reference": pid, "metadata": {"projectId": [pid], "title": [f"Project {pid}"],
                                           "programAbbreviation": ["CERV"], "startDate": ["2025-01-01T00:00:00.000+0100"]}}


def _wire(monkeypatch, answer):
    """answer(query, page) -> (total, results) or an Exception to raise."""
    seen = []

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=0):
        body = req.data.decode("utf-8", "replace")
        page = int(req.full_url.split("pageNumber=")[1])
        query = json.loads(body.split('name="query"')[1].split("\r\n\r\n", 1)[1].split("\r\n--")[0])
        seen.append((req.get_header("User-agent"), query, page))
        out = answer(query, page)
        if isinstance(out, Exception):
            raise out
        total, results = out
        return _Resp(json.dumps({"totalResults": total, "results": results}).encode())

    conn = _Conn()
    monkeypatch.setattr(nonh.request, "urlopen", urlopen)
    monkeypatch.setattr(nonh.psycopg2, "connect", lambda *a, **k: conn)
    monkeypatch.setattr(nonh, "get_env", lambda k: "postgresql://x")
    monkeypatch.setattr(nonh.time, "sleep", lambda s: None)
    return conn, seen


def _year(query):
    for must in query["bool"]["must"]:
        if "range" in must:
            import datetime as dt
            return dt.datetime.fromtimestamp(must["range"]["startDate"]["gte"] / 1000).year
    return None


def _http(code):
    return error.HTTPError("u", code, "x", {}, io.BytesIO(b""))


def test_every_slice_is_read_with_our_own_user_agent_and_the_projects_outside_the_years_too(monkeypatch, capsys):
    conn, seen = _wire(monkeypatch, lambda q, p: (1, [_record(f"p-{_year(q) or 'outside'}")]))
    assert nonh.main(["--apply"]) == 0
    assert "p-2027" in conn.executed and "p-2014" in conn.executed and "p-outside" in conn.executed
    assert all(ua and "Brubru" in ua and "Chrome" not in ua for ua, _, _ in seen)
    assert "degraded" not in capsys.readouterr().out


def test_a_504_is_retried_and_the_run_stays_clean(monkeypatch, capsys):
    tries = []

    def answer(q, p):
        if _year(q) == 2026 and not tries:
            tries.append(1)
            return _http(504)
        return (1, [_record(f"p-{_year(q) or 'outside'}")])

    conn, _ = _wire(monkeypatch, answer)
    assert nonh.main(["--apply"]) == 0
    assert "p-2026" in conn.executed and "degraded" not in capsys.readouterr().out


def test_a_refused_year_is_named_and_the_others_are_still_stored(monkeypatch, capsys):
    conn, _ = _wire(monkeypatch, lambda q, p: _http(500) if _year(q) == 2022 else (1, [_record(f"p-{_year(q) or 'outside'}")]))
    assert nonh.main(["--apply"]) == 0
    out = capsys.readouterr().out
    assert "[SYNC_STATUS] degraded" in out and "2022 p1 refused" in out
    assert "p-2021" in conn.executed and "p-2022" not in conn.executed


def test_a_dead_index_stops_after_three_slices_and_fails(monkeypatch, capsys):
    conn, seen = _wire(monkeypatch, lambda q, p: _http(500))
    assert nonh.main(["--apply"]) == 1
    out = capsys.readouterr().out
    assert "index down, not read: 2024" in out and "[ERROR] no project written" in out
    assert len(seen) == 9          # three slices, three tries each


def test_the_time_budget_stops_the_run_cleanly_and_names_what_was_not_read(monkeypatch, capsys):
    clock = [0.0]

    def answer(q, p):
        clock[0] += 400
        return (1, [_record(f"p-{_year(q) or 'outside'}")])

    conn, _ = _wire(monkeypatch, answer)
    monkeypatch.setattr(nonh.time, "monotonic", lambda: clock[0])
    assert nonh.main(["--apply", "--budget", "1000"]) == 0
    out = capsys.readouterr().out
    assert "time budget of 1000s reached, not read: 2024" in out and "outside" in out
    assert conn.executed == ["p-2027", "p-2026", "p-2025"]


def test_the_default_run_writes_nothing(monkeypatch, capsys):
    conn, _ = _wire(monkeypatch, lambda q, p: (1, [_record(f"p-{_year(q) or 'outside'}")]))
    monkeypatch.setattr(nonh, "_held_ids", lambda: {"p-2027"})
    assert nonh.main([]) == 0
    assert conn.executed == []
    assert "Nothing written" in capsys.readouterr().out


def test_the_crawl_needs_no_browser():
    source = (BACKEND / "scripts" / "ingest_ft_projects_nonh2020.py").read_text(encoding="utf-8")
    assert "playwright" not in source


def test_the_read_is_sorted_by_project_id_and_a_repeated_page_is_reported_as_short(monkeypatch, capsys):
    sorts = []
    conn, _ = _wire(monkeypatch, lambda q, p: (2, [_record(f"a-{_year(q) or 'outside'}")] * 2))
    real = nonh.request.urlopen

    def spy(req, timeout=0):
        body = req.data.decode()
        sorts.append(json.loads(body.split('name="sort"')[1].split("\r\n\r\n", 1)[1].split("\r\n--")[0]))
        return real(req, timeout=timeout)

    monkeypatch.setattr(nonh.request, "urlopen", spy)
    assert nonh.main(["--apply", "--page-size", "2"]) == 0
    assert all(s == {"order": "ASC", "field": "projectId"} for s in sorts)
    assert "2027 short: 1 distinct projects of 2" in capsys.readouterr().out


def test_a_project_retention_deletes_is_not_written_back(monkeypatch, capsys):
    def answer(q, p):
        if _year(q) != 2015:
            return (0, [])
        old, held, recent = _record("old"), _record("held"), _record("recent")
        old["metadata"]["endDate"] = held["metadata"]["endDate"] = ["2016-12-31T00:00:00.000+0100"]
        recent["metadata"]["endDate"] = ["2026-12-31T00:00:00.000+0100"]
        return (3, [old, held, recent])
    conn, _ = _wire(monkeypatch, answer)
    conn.held = ["held"]
    assert nonh.main(["--apply"]) == 0
    assert sorted(conn.executed) == ["held", "recent"]
    assert "1 project(s) ended before 2019 and not held" in capsys.readouterr().out
