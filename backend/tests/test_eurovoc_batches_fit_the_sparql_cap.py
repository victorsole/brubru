"""14 Dec 2026: the EuroVoc job failed on every run from 10 Dec 13:07 because the Publications Office's SPARQL endpoint
now answers 403 to a request over 8 KB, and a batch of 150 laws with the new, longer numbers (five-digit C series,
corrigenda "R(01)") is about 8.6 KB. Each failure two runs in a row made the brubru-cron-sync run red.

The batch is now cut before it is sent. The fake endpoint below refuses exactly what the real one refused when
measured (8,410 bytes refused, 7,930 answered)."""
import importlib
import urllib.parse

import httpx

ev = importlib.import_module("scripts.sync_eu_law_eurovoc")

LONG = [f"32026D{n:05d}" for n in range(6000, 6075)] + [f"32024D{n:05d}R(01)" for n in range(3000, 3075)]


class CappedEndpoint:
    """Answers like Cellar: one EuroVoc descriptor per law asked, 403 when the encoded body is over 8 KB."""

    def __init__(self):
        self.sizes = []

    def post(self, url, data, headers, timeout):
        body = urllib.parse.urlencode(data)
        self.sizes.append(len(body))
        req = httpx.Request("POST", url)
        if len(body) > 8192:
            return httpx.Response(403, request=req)
        asked = [c.split('"')[1] for c in data["query"].split("VALUES ?c { ")[1].split(" }")[0].split(" ")]
        rows = [{"c": {"value": c}, "ev": {"value": f"http://eurovoc.europa.eu/{i}"}} for i, c in enumerate(asked)]
        return httpx.Response(200, json={"results": {"bindings": rows}}, request=req)


def test_a_batch_of_150_long_numbers_was_over_the_cap():
    assert ev.request_bytes(LONG) > 8192          # the batch the job sent from 10 Dec


def test_every_part_is_within_the_limit_and_nothing_is_lost_or_reordered():
    parts = ev.fitted(LONG)
    assert len(parts) > 1
    assert all(ev.request_bytes(p) <= ev.MAX_REQUEST_BYTES for p in parts)
    assert [c for p in parts for c in p] == LONG


def test_a_batch_already_within_the_limit_is_sent_whole():
    short = LONG[:40]
    assert ev.fitted(short) == [short]
    assert ev.fitted([]) == []


def test_the_job_reads_every_law_through_a_capped_endpoint_without_one_refusal():
    endpoint = CappedEndpoint()
    got = ev.descriptors_for(endpoint, LONG)
    assert set(got) == set(LONG)
    assert max(endpoint.sizes) <= ev.MAX_REQUEST_BYTES < 8192
    assert len(endpoint.sizes) == len(ev.fitted(LONG))   # no refused call, so no retry
