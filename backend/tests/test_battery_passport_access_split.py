"""B163 audit (29 Dec 2026): who may read the battery passport's data, counted from the dataset by the
point of Annex XIII of Regulation (EU) 2023/1542 each row cites. The guide had points 2 and 3 reversed."""
import collections
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
ROWS = json.loads((ROOT / "config" / "battery_passport_data_points.json").read_text(encoding="utf-8"))
GUIDE = (ROOT / "knowledge_base" / "guides" / "ecodesign_digital_product_passport.md").read_text(encoding="utf-8")


def _group(source: str) -> str:
    if source.startswith("BR Annex VI A"):
        return "annex VI A"
    m = re.match(r"BR Annex XIII (\d)", source)
    return f"point {m.group(1)}" if m else source


def test_every_row_names_its_source_and_the_split_adds_up():
    assert collections.Counter(_group(r["source"]) for r in ROWS) == {
        "point 1": 29, "annex VI A": 13, "point 2": 5, "point 3": 1, "point 4": 21, "BR Article 77 (3)": 2}


def test_the_guide_gives_the_same_split_to_the_model_within_its_first_4000_characters():
    head = GUIDE[:4000]
    assert "PUBLIC: 42 (29 of Annex XIII point 1 plus the 13 of Annex VI Part A" in head
    assert "Commission, NOT the authorities: 5 (point 2)" in head
    assert "market surveillance authorities and the Commission: 1 (point 3, test reports)" in head
    assert "legitimate interest only: 21 (point 4" in head and "Article 77(3): 2." in head
