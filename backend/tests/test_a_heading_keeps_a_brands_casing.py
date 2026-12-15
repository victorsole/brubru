"""A summary starts with the body's name, capitalised: "the Comitology register" reads "The Comitology register".
A brand whose first letter is small and second is capital keeps its casing (15 Dec 2026: "eAmbrosia" was served as
"EAmbrosia" in every summary, the docs, the console and the public Postman collection)."""
from api.v2.economy_endpoints import _heading


def test_a_plain_name_is_capitalised():
    assert _heading("the Comitology register") == "The Comitology register"
    assert _heading("eurostat") == "Eurostat"


def test_a_brand_keeps_its_casing():
    assert _heading("eAmbrosia (third-country GIs)") == "eAmbrosia (third-country GIs)"
    assert _heading("eMeeting") == "eMeeting"


def test_the_gi_routes_carry_the_brand_as_written():
    from fastapi import FastAPI
    from api.v2.geographical_indications import router
    app = FastAPI(); app.include_router(router, prefix="/api/v2")
    summaries = [op["get"]["summary"] for p, op in app.openapi()["paths"].items() if "get" in op and "third-country" in (op["get"].get("summary") or "")]
    assert summaries and all(s.startswith("eAmbrosia") for s in summaries), summaries


def test_one_of_the_analyses_is_an_analysis():
    """'one committee supporting analyse' (15 Dec 2026): the console's Catalan read it as 'the committee that supports'."""
    from api.v2.economy_endpoints import singular
    assert singular("committee supporting analyses") == "committee supporting analysis"
    assert singular("agri-food data series") == "agri-food data series"
    assert singular("security advisories") == "security advisory"


def test_the_supporting_analysis_route_says_analysis():
    from fastapi import FastAPI
    from api.v2.parliament.supporting_analyses import router
    app = FastAPI(); app.include_router(router, prefix="/api/v2")
    summaries = [op["get"]["summary"] for op in app.openapi()["paths"].values() if "get" in op]
    assert any("one committee supporting analysis (" in s for s in summaries), summaries
    assert not any("analyse (" in s for s in summaries), summaries
