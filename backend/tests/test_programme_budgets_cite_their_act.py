"""B167 (29 Dec 2026): a programme budget is its act's figure as amended, with the price basis and
the article, or it says it is indicative and why."""
import json
import pathlib

from api.v2.programmes import _load, _to_item

CONFIG = pathlib.Path(__file__).resolve().parents[1] / "config" / "funding_programmes.json"


def _p():
    return {p["acronym"]: p for p in _load()}


def test_every_budget_is_sourced_or_says_why_not():
    for p in _load():
        if p.get("budget_eur_bn") is None:
            continue
        if p.get("budget_source"):
            assert p["budget_price_basis"] in ("current prices", "2018 prices", "not stated by the act"), p["acronym"]
            assert "Art. " in p["budget_source"], p["acronym"]
        else:
            assert p["budget_price_basis"] is None and p["budget_note"].startswith("Indicative figure"), p["acronym"]


def test_amended_amounts_and_price_bases():
    p = _p()
    for acronym, amount, amending in (("EDF", 9.453, "2024/795"), ("InvestEU", 29.052, "2025/2005"),
                                      ("DIGITAL", 8.168, "2023/1781"), ("EuroHPC", 4.122, "2026/150"),
                                      ("Chips", 4.175, "2023/1782")):
        assert p[acronym]["budget_eur_bn"] == amount and amending in p[acronym]["budget_source"], acronym
    assert {p[a]["budget_price_basis"] for a in ("JTF", "Interreg", "CF", "ESF+")} == {"2018 prices"}
    item = _to_item(p["JTF"])
    assert item.budget_price_basis == "2018 prices" and "Art. 109(1)" in item.budget_source


def test_the_funding_directory_serves_the_same_read_figure_and_no_indicative_one():
    from api.v2.funding.funding_programmes import _to_item
    by = {p["acronym"]: p for p in json.loads(CONFIG.read_text(encoding="utf-8"))["programmes"]}
    emfaf = _to_item(by["EMFAF"], with_body=False)
    assert (emfaf.amount_eur, emfaf.budget_price_basis) == (6_108_000_000, "current prices")
    assert emfaf.budget_source == "Regulation (EU) 2021/1139, Art. 4(1)"
    health = _to_item(by["EU4Health"], with_body=False)
    assert health.amount_eur is None and health.budget_source is None
    assert "2024/765" in by["EU4Health"]["budget_note"] and "2.055" in by["EU4Health"]["budget_note"]
