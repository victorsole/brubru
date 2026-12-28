"""The Council reader calls only models its key may use, waits out a 429 and drops a 403 (28 Dec 2026:
mistral-large-4 answered 403 code 1910 and the fallback 429 on the first paid trial)."""
import logging
import pathlib
import sys

import httpx
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import reread_council_votes as reread  # noqa: E402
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

    def get(self, url, **kw):
        self.gets += 1
        assert url.endswith("/v1/models")
        if isinstance(self.listing, Exception):
            raise self.listing
        return self.listing

    def post(self, url, headers, json, timeout):
        self.posts.append((json["model"], self.now))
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
