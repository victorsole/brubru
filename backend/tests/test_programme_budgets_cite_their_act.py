"""B167 (29 Dec 2026): a programme budget is its act's figure as amended, with the price basis and
the article, or it says it is indicative and why."""
from api.v2.programmes import _load, _to_item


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
