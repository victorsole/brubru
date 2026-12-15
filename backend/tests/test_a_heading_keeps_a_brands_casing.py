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
