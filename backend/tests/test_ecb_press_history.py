"""ECB press releases, speeches, interviews and blog since the floor, from the ECB's own database."""
from datetime import datetime, timezone

from scripts import backfill_agency_news_history as walk
from services.scrapers import economy_ecb as ecb

HEADER = ["id", "pub_timestamp", "documentTypes", "publicationProperties"]


def _ts(*ymd):
    return int(datetime(*ymd, 12, tzinfo=timezone.utc).timestamp())


def _row(n, path, stamp):
    return [n, stamp, [path, path.replace(".en.html", ".de.html")], {"Title": f"T{n}", "Subtitle": ["sub"]}]


CHUNKS = [
    _row(1, "/press/pr/date/2026/html/a.en.html", _ts(2026, 12, 1))
    + _row(2, "/press/stats/date/2026/html/b.en.html", _ts(2026, 11, 1)),
    _row(3, "/press/key/date/2019/html//c.en.html", _ts(2019, 1, 1))
    + _row(4, "/press/inter/date/2018/html/d.en.html", _ts(2018, 12, 30)),
    _row(5, "/press/blog/date/2018/html/e.en.html", _ts(2018, 1, 1))
    + _row(6, "/press/pr/date/2018/html/f.en.html", _ts(2018, 1, 1)),
    _row(7, "/press/pr/date/2017/html/g.en.html", _ts(2017, 1, 1))
    + _row(8, "/press/pr/date/2017/html/h.en.html", _ts(2017, 1, 1)),
]


class _Resp:
    def __init__(self, value):
        self.value = value

    def json(self):
        return self.value


def _get(asked, missing=None):
    def get(url):
        asked.append(url.rsplit("/", 1)[1])
        if url.endswith("versions.json"):
            return _Resp([{"version": "1", "hash": "h"}])
        if url.endswith("metadata.json"):
            return _Resp({"header": HEADER, "chunk_size": 2, "total_records": 8, "chunk_group_size": 1000})
        n = int(url.rsplit("_", 1)[1].split(".")[0])
        return None if n == missing else _Resp(CHUNKS[n])
    return get


def test_the_four_sections_since_the_floor_and_no_further():
    asked = []
    found, unread = walk.listed("ecb", get=_get(asked))
    assert sorted(v[0] for v in found.values()) == ["T1", "T3"] and unread == []
    assert "https://www.ecb.europa.eu/press/key/date/2019/html/c.en.html" in found   # normalised
    assert asked[-1] == "chunk_2.json"                                               # stopped at the floor


def test_a_chunk_not_read_is_not_a_short_list():
    found, unread = walk.listed("ecb", get=_get([], missing=1))
    assert found == {} and "not read" in unread[0]


def test_an_ecb_page_held_as_a_publication_is_not_written_again():
    assert "item_type" not in walk._held_sql("ecb") and "item_type = 'news'" in walk._held_sql("esm")


def test_the_daily_reader_and_the_history_key_one_item_once():
    found, _ = ecb.list_press_history(_get([]))
    assert ecb.norm_url("https://www.ecb.europa.eu//press/pr/date/2026/html/a.en.html") in found
