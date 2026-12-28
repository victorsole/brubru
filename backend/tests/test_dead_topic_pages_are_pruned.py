"""The one-off prune: a moved page is replaced only once its new row is stored, a gone one is marked,
a dry run writes nothing, and no pruned address is still on a curated list."""
import importlib

from scripts import prune_dead_topic_pages as prune


class _Db:
    def __init__(self, held):
        self.held, self.writes = held, []

    def execute(self, stmt, params=None):
        if str(stmt).startswith("UPDATE"):
            self.writes.append((str(stmt).split("SET ")[1].split(" =")[0], params))
            return None
        row = self.held.get(params["u"])
        return type("R", (), {"mappings": lambda s: type("M", (), {"first": lambda m: row})()})()


def _row(i):
    return {"id": i, "superseded_by": None, "removed_at": None}


def test_moved_waits_for_the_new_row_and_gone_is_marked():
    (_, old, new), (_, old2, _new2) = prune.MOVED[0], prune.MOVED[1]
    gone = prune.GONE[0][1]
    held = {old: _row(1), new: _row(2), old2: _row(3), gone: _row(4)}
    dry = _Db(held)
    lines = prune.run(dry, apply=False)
    assert not dry.writes and any(l.startswith("waiting") and " 3 " in l for l in lines)
    wet = _Db(held)
    prune.run(wet, apply=True)
    assert wet.writes == [("superseded_by", {"k": 2, "i": 1}), ("removed_at", {"i": 4})]


def test_no_pruned_address_is_still_curated():
    modules = ["economy_esdc", "economy_enisa", "economy_edps", "economy_epso", "economy_eccc", "economy_eas",
               "euaa_content"]
    curated = set()
    for name in modules:
        mod = importlib.import_module(f"services.scrapers.{name}")
        paths = getattr(mod, "_TOPIC_PATHS", None) or mod._TOPIC_URLS
        curated |= {p if p.startswith("http") else mod._BASE + p for p in paths}
    for _, old, new in prune.MOVED:
        assert old not in curated and new in curated, old
    assert not curated & {u for _, u in prune.GONE}
