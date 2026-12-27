"""The daily secondary-acts run also reads acts Cellar modified, and the register fetch tells absence from refusal."""
from datetime import date, datetime, timezone

import scripts.sync_secondary_acts_cellar as sync


class _Query:
    def filter(self, *a):
        return self

    def all(self):
        return []


class _Session:
    def query(self, *a):
        return _Query()

    def close(self):
        pass


def test_an_old_act_modified_this_week_is_read(monkeypatch, caplog):
    queries = []

    def select(query, keys, ask=None):
        queries.append(query)
        if "lastModificationDate" in query:
            return [{"celex": "32024R0001", "ref": "C(2024)1"}]
        return [{"celex": "32026R0002", "ref": "C(2026)2"}]

    monkeypatch.setattr(sync, "_union", select)
    monkeypatch.setattr(sync.cu, "read_passes", lambda read, passes: read())
    caplog.set_level("INFO")
    rc = sync.run(_Session, types=["delegated"], start=date(2026, 11, 12), end=date(2026, 12, 27),
                  all_parents=False, apply=False, modified_since=datetime(2026, 12, 20, tzinfo=timezone.utc))
    assert rc == 0
    assert "published before the window: 1" in caplog.text
    assert "missing 32024R0001" in caplog.text
    assert any('?m >= "2026-12-20T00:00:00Z"' in q for q in queries)
