"""MEUB Databases > EU Canon: "laws explained" counts laws, not every manifest entry (29 Dec 2026).

The Chrome audit found the tab saying 41 while 58 laws were published (stale manifest), and the
rebuilt manifest carries the Digital Product Passport hub, which has no CELEX: it is listed, but it
is not a law and must not be counted as one.
"""
from api import databases


def _manifest():
    law = {"report_type": "canon", "slug": "2024-1781_espr", "title": "ESPR", "celex": "32024R1781",
           "languages": ["en"], "public_url": "https://brubru.beresol.eu/eucanon/2024-1781_espr/index.html"}
    hub = {"report_type": "canon", "slug": "digital-product-passport", "title": "DPP", "celex": None,
           "languages": ["en"], "public_url": "https://brubru.beresol.eu/eucanon/digital-product-passport/index.html"}
    deep = {"report_type": "deep_dive", "slug": "eu-inc", "title": "EU Inc", "celex": None,
            "languages": ["en"], "public_url": "https://brubru.beresol.eu/eu-inc/index.html"}
    return [law, hub, deep]


def test_canon_route_counts_laws_and_lists_the_hub(monkeypatch):
    monkeypatch.setattr(databases, "_manifest", _manifest)
    monkeypatch.setattr(databases, "_eucanon_index_cards", lambda: {})
    out = databases.canon(current_user=None)
    assert out["count"] == 1
    assert {i["slug"] for i in out["items"]} == {"2024-1781_espr", "digital-product-passport"}


def test_library_stats_counts_laws_only(monkeypatch):
    monkeypatch.setattr(databases, "_manifest", _manifest)

    class _NoDb:
        def query(self, *a, **k):
            raise RuntimeError("no db in this test")

        def rollback(self):
            pass

    out = databases.library_stats(current_user=None, db=_NoDb())
    assert out["canon"]["count"] == 1
    assert out["deep_dive"]["count"] == 1


def test_committed_manifest_lists_every_published_canon_page():
    """Every tracked eucanon page with an index.html is in the manifest (the stale-manifest fault)."""
    import json
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    tracked = subprocess.run(["git", "ls-files", "frontend/public/eucanon"], cwd=root,
                             capture_output=True, text=True).stdout.split()
    pages = {p.split("/")[3] for p in tracked if p.count("/") == 4 and p.endswith("/index.html")}
    manifest = json.loads((root / "backend/knowledge_base/canon_reports.json").read_text(encoding="utf-8"))
    listed = {r["slug"] for r in manifest["reports"] if r["report_type"] == "canon"}
    assert pages - listed == set(), f"run python3.12 -m scripts.build_canon_manifest: {sorted(pages - listed)}"
