"""The Council reader calls only models its key may use, waits out a 429 and drops a 403 (28 Dec 2026:
mistral-large-4 answered 403 code 1910 and the fallback 429 on the first paid trial)."""
import logging
import pathlib
import sys
from datetime import date, datetime

import httpx
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import reread_council_votes as reread  # noqa: E402
from scripts import sync_council_votes as job  # noqa: E402
from services.scrapers import council_votes_client as client  # noqa: E402

FIRST, SECOND, THIRD = client.ENGINES


class _Reply:
    def __init__(self, status=200, body=None, headers=None, text=""):
        self.status_code, self.body, self.headers, self.text = status, body, headers or {}, text

    def json(self):
        return self.body


def _listing(*ids, aliases=()):
    return _Reply(body={"data": [{"id": i, "aliases": list(aliases)} for i in ids]})


def _ok(content='{"countries": []}'):
    return _Reply(body={"choices": [{"message": {"content": content}}]})


class _Api:
    """httpx.get / httpx.post and the clock, so nothing leaves the machine and nothing waits."""
    def __init__(self, monkeypatch, listing=None, answers=()):
        self.listing, self.answers = listing or _listing(*client.ENGINES), list(answers)
        self.gets, self.posts, self.slept, self.now = 0, [], [], 1000.0
        monkeypatch.setattr(httpx, "get", self.get)
        monkeypatch.setattr(httpx, "post", self.post)
        monkeypatch.setattr(client.time, "sleep", self.sleep)
        monkeypatch.setattr(client.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(client, "_listed", {})
        monkeypatch.setattr(client, "_refused", set())
        monkeypatch.setattr(client, "_last_call", 0.0)
        monkeypatch.setattr(client, "_gap", {})
        monkeypatch.setattr(client, "_deadline", None)
        self.latency = 0.0

    def get(self, url, **kw):
        self.gets += 1
        assert url.endswith("/v1/models")
        if isinstance(self.listing, Exception):
            raise self.listing
        return self.listing

    def post(self, url, headers, json, timeout):
        self.posts.append((json["model"], self.now))
        self.now += self.latency
        return self.answers.pop(0)

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def waits(self):
        return [s for s in self.slept if s > client.CALL_GAP + 0.01]


def test_only_listed_models_are_called_the_list_is_read_once_and_a_missing_one_is_logged(monkeypatch, caplog):
    api = _Api(monkeypatch, listing=_listing(SECOND))
    with caplog.at_level(logging.WARNING):
        assert client.usable_engines("k") == (SECOND,) and client.usable_engines("k") == (SECOND,)
    assert api.gets == 1 and f"{FIRST} is not listed for this key" in caplog.text


def test_a_model_listed_under_an_alias_counts(monkeypatch):
    _Api(monkeypatch, listing=_listing("mistral-medium-latest", SECOND, THIRD, aliases=[FIRST]))
    assert client.usable_engines("k") == client.ENGINES


@pytest.mark.parametrize("listing", [_Reply(status=500), httpx.ConnectError("down")])
def test_an_unread_list_leaves_every_engine_and_is_asked_again(monkeypatch, listing):
    api = _Api(monkeypatch, listing=listing)
    assert client.usable_engines("k") == client.ENGINES and client.usable_engines("k") == client.ENGINES
    assert api.gets == 2


def test_a_429_is_retried_after_the_time_asked(monkeypatch):
    api = _Api(monkeypatch, answers=[_Reply(429, headers={"retry-after": "7"}), _ok()])
    assert client._vision_call("x", FIRST, "k") == {"countries": []}
    assert len(api.posts) == 2 and api.waits() == [7.0]


def test_a_429_is_given_up_after_three_retries_with_growing_waits_and_nothing_counts_as_answered(monkeypatch):
    api = _Api(monkeypatch, answers=[_Reply(429)] * 4)
    answered = []
    assert client._vision_call("x", FIRST, "k", answered) is None
    assert len(api.posts) == 4 and api.waits() == [2.0, 4.0, 8.0] and answered == []


def test_a_long_retry_after_is_capped(monkeypatch):
    api = _Api(monkeypatch, answers=[_Reply(429, headers={"retry-after": "3600"}), _ok()])
    client._vision_call("x", FIRST, "k")
    assert api.waits() == [client.MAX_WAIT]


def test_after_the_retries_the_next_model_is_tried(monkeypatch):
    api = _Api(monkeypatch, answers=[_Reply(429)] * 4 + [_ok()])
    api.answers.append(_ok())
    client.vision_extract(b"png", "k")
    assert [m for m, _ in api.posts] == [FIRST] * 4 + [SECOND, THIRD]


def test_a_403_is_logged_once_and_the_model_is_not_asked_again(monkeypatch, caplog):
    refused = _Reply(403, text='{"code":1910,"message":"This model is not available in your subscription tier"}')
    api = _Api(monkeypatch, answers=[refused] + [_ok()] * 4)
    with caplog.at_level(logging.WARNING):
        client.vision_extract(b"png", "k")
        client.vision_extract(b"png", "k")
    assert [m for m, _ in api.posts] == [FIRST, SECOND, THIRD, SECOND, THIRD]
    assert caplog.text.count("HTTP 403, skipped") == 1


def test_calls_are_spaced(monkeypatch):
    api = _Api(monkeypatch, answers=[_ok(), _ok()])
    client._vision_call("x", FIRST, "k")
    client._vision_call("x", FIRST, "k")
    assert api.posts[1][1] - api.posts[0][1] >= client.CALL_GAP


def test_the_re_read_stops_when_the_key_lists_no_engine(monkeypatch, capsys):
    _Api(monkeypatch, listing=_listing("mistral-tiny"))
    monkeypatch.setenv("MISTRAL_API_KEY", "k")
    monkeypatch.setattr(reread, "SessionLocal", lambda: pytest.fail("the database was opened"))
    assert reread.main(["--apply"]) == 1
    assert "lists none of" in capsys.readouterr().out


def test_a_limit_of_no_requests_drops_the_model_without_retrying(monkeypatch, caplog):
    none = _Reply(429, headers={"x-ratelimit-limit-req-minute": "0"})
    api = _Api(monkeypatch, answers=[none, none, _ok(), _ok()])
    with caplog.at_level(logging.WARNING):
        client.vision_extract(b"png", "k")
        client.vision_extract(b"png", "k")
    assert [m for m, _ in api.posts] == [FIRST, SECOND, THIRD, THIRD]
    assert caplog.text.count("limit of 0 requests") == 2 and api.waits() == []


def test_calls_are_spaced_by_the_models_own_limit(monkeypatch):
    two = _ok()
    two.headers = {"x-ratelimit-limit-req-minute": "2"}
    api = _Api(monkeypatch, answers=[two, two, two])
    for _ in range(3):
        client._vision_call("x", THIRD, "k")
    times = [t for _, t in api.posts]
    assert times[1] - times[0] == times[2] - times[1] == 30.5


def test_the_sheet_is_cut_to_its_content_and_enlarged():
    from PIL import Image
    sheet = Image.new("RGB", (600, 850), "white")
    sheet.paste("black", (100, 100, 400, 700))
    out = Image.open(__import__("io").BytesIO(client.prepare_image(sheet)))
    assert out.size == (770, client.IMAGE_SIDE) and out.getpixel((0, 0)) == (0, 0, 0)


def test_the_picture_taken_from_page_two_is_the_prepared_one():
    import io
    from PIL import Image
    text, sheet = Image.new("RGB", (600, 850), "white"), Image.new("RGB", (600, 850), "white")
    sheet.paste("black", (100, 100, 400, 700))
    pdf = io.BytesIO()
    text.save(pdf, format="PDF", save_all=True, append_images=[sheet])
    got = Image.open(io.BytesIO(client.parse_pdf(pdf.getvalue())["vote_image"]))
    assert max(got.size) == client.IMAGE_SIDE and got.size[0] < 800


def test_the_gap_counts_from_the_start_of_a_request(monkeypatch):
    two = _ok()
    two.headers = {"x-ratelimit-limit-req-minute": "2"}
    api = _Api(monkeypatch, answers=[two, two, two])
    api.latency = 8.0
    for _ in range(3):
        client._vision_call("x", THIRD, "k")
    times = [t for _, t in api.posts]
    assert times[1] - times[0] == times[2] - times[1] == 30.5


def test_past_the_deadline_there_is_no_retry_and_no_further_model(monkeypatch):
    api = _Api(monkeypatch, answers=[_Reply(429, headers={"retry-after": "60"})])
    client.set_deadline(api.now + 30)
    assert client._vision_call("x", THIRD, "k") is None
    assert len(api.posts) == 1 and api.waits() == []
    client.set_deadline(api.now - 1)
    assert client.vision_extract(b"png", "k") is None and len(api.posts) == 1


class _Db:
    def __init__(self, ids):
        self.ids, self.added = ids, []

    def execute(self, statement, params=None):
        sql, ids = str(statement).lstrip(), self.ids

        class R(list):
            def scalar(self):
                return datetime(2026, 12, 18)

            def mappings(self):
                return self

            def scalars(self):
                return self
        return R([{"external_id": i, "url": "u", "title": "t", "published_date": datetime(2026, 12, 18)} for i in ids]
                 if sql.startswith("SELECT s.external_id, s.url") else [])

    def add(self, row):
        self.added.append(row)

    def flush(self):
        pass

    def commit(self):
        pass

    def close(self):
        pass


def _job(monkeypatch, sheets, read, seconds_each=0.0):
    api = _Api(monkeypatch)
    db = _Db([f"ST-{n}-2026-INIT" for n in range(sheets)])
    years = []

    def extract(png, key, answered=None, day=None):
        years.append(day)
        assert client._deadline is not None, "the client was not given the job's deadline"
        api.now += seconds_each
        return read.pop(0)
    monkeypatch.setattr(job, "SessionLocal", lambda: db)
    monkeypatch.setattr(job, "fetch_pdf", lambda url: b"pdf")
    monkeypatch.setattr(job, "parse_pdf", lambda pdf: {"has_vote_image": True, "vote_image": b"png"})
    monkeypatch.setattr(job, "vision_extract", extract)
    return job.main(["--apply"], today=date(2026, 12, 27)), db, years


_GOOD = {"confidence": "high", "country_breakdown": {"BE": "for"}, "votes_for": 1, "votes_against": 0,
         "votes_abstention": 0, "qmv": {}, "model": "m", "printed_totals": {}, "problems": []}


def test_the_job_stops_at_its_budget_and_says_how_many_are_left(monkeypatch, capsys):
    code, db, years = _job(monkeypatch, sheets=12, read=[dict(_GOOD) for _ in range(12)], seconds_each=100.0)
    out = capsys.readouterr().out
    assert job.BUDGET_SECONDS == 600 and code == 0 and len(years) == 7 and years[0] == date(2026, 12, 18)
    assert "[SYNC_STATUS] degraded: time budget of 600 s reached, 5 sheet(s) left" in out
    assert client._deadline is None


def test_an_unread_sheet_degrades_the_run_even_when_others_are_stored(monkeypatch, capsys):
    code, db, _ = _job(monkeypatch, sheets=2, read=[dict(_GOOD), None])
    out = capsys.readouterr().out
    assert code == 0 and "[SYNC_STATUS] degraded: 1 sheet(s) not read" in out and "added=1" in out


def test_a_clean_run_is_not_degraded(monkeypatch, capsys):
    _job(monkeypatch, sheets=1, read=[dict(_GOOD)])
    assert "[SYNC_STATUS]" not in capsys.readouterr().out


def test_a_pause_that_crosses_the_deadline_sends_nothing(monkeypatch):
    two = _ok()
    two.headers = {"x-ratelimit-limit-req-minute": "2"}
    api = _Api(monkeypatch, answers=[two])
    client._vision_call("x", THIRD, "k")
    client.set_deadline(api.now + 10)          # open now; the 30.5 s pause ends after it
    answered = []
    assert client._vision_call("x", THIRD, "k", answered) is None
    assert len(api.posts) == 1 and answered == [] and api.slept[-1] == 30.5


def test_the_re_read_and_the_job_give_the_reader_the_sheets_date(monkeypatch, tmp_path):
    days = []
    row = {"id": "1", "vote_key": "council-x", "source_url": "u", "vote_date": "2026-03-05",
           "votes_for": None, "votes_against": None, "votes_abstention": None, "country_breakdown": {}}

    class Db:
        def execute(self, *a, **k):
            class R:
                def mappings(self):
                    return self

                def all(self):
                    return [row]
            return R()

        def rollback(self):
            pass

        def close(self):
            pass
    monkeypatch.setattr(reread, "SessionLocal", Db)
    monkeypatch.setattr(reread, "fetch_pdf", lambda url: b"pdf")
    monkeypatch.setattr(reread, "parse_pdf", lambda pdf: {"has_vote_image": True, "vote_image": b"png"})
    monkeypatch.setattr(reread, "usable_engines", lambda key: client.ENGINES)
    monkeypatch.setattr(reread, "vision_extract", lambda png, key, answered=None, day=None: days.append(day))
    monkeypatch.setenv("MISTRAL_API_KEY", "k")
    reread.main(["--read", str(tmp_path / "r.json"), "--pause", "0"])
    assert days == [date(2026, 3, 5)]
