"""Binding tariff rulings: a failed or cut download fails, the invalidation fields are kept, the list
says which years it holds, and the count check reads the writer's own items (27 Dec 2026)."""
import csv
import io
import pathlib
import sys
import zipfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api.v1._deps import api_user_with_rate_limit  # noqa: E402
from api.v2 import economy_endpoints as factory  # noqa: E402
from api.v2.commission.tariff_rulings import router  # noqa: E402
from core.database import get_db  # noqa: E402
from scripts import check_tariff_rulings as check  # noqa: E402
from services.scrapers import commission_tariff_rulings as ebti  # noqa: E402

COLS = ["BTI_REFERENCE", "STATUS", "INVALIDATION_REASON", "INVALIDATION_JUSTIFICATION", "LANGUAGE",
        "DESCRIPTION_OF_GOODS", "NAME_AND_ADDRESS"]


def _zip(tmp_path, per_year):
    path = tmp_path / "ebti.zip"
    with zipfile.ZipFile(path, "w") as z:
        for year, n in per_year.items():
            buf = io.StringIO()
            w = csv.DictWriter(buf, COLS)
            w.writeheader()
            for i in range(n):
                w.writerow({"BTI_REFERENCE": f"XX{year}-{i}", "STATUS": "INVALID", "INVALIDATION_REASON": "68",
                            "LANGUAGE": "de", "DESCRIPTION_OF_GOODS": "a good", "NAME_AND_ADDRESS": "A Person, 1 Road"})
            z.writestr(f"EBTI_{year}.csv", buf.getvalue())
    return str(path)


def test_the_invalidation_is_kept_and_the_holder_is_not(tmp_path, monkeypatch):
    monkeypatch.setattr(ebti, "_FULL_YEAR_FLOOR", 2)
    items = ebti.ingest_tariff_rulings(source_zip=_zip(tmp_path, {2024: 1, 2025: 2, 2026: 1}))
    assert len(items) == 3 and "Invalidation reason code: 68" in items[0].body_txt
    assert "A Person" not in items[0].body_txt


def test_a_failed_download_and_a_cut_year_fail(tmp_path, monkeypatch):
    monkeypatch.setattr(ebti, "_download_zip", lambda dest: False)
    with pytest.raises(IOError):
        ebti.ingest_tariff_rulings()
    assert check.run() == 1
    with pytest.raises(IOError):
        ebti.ingest_tariff_rulings(source_zip=_zip(tmp_path, {2025: 3, 2026: 1}))


def test_the_list_says_which_years_it_holds(monkeypatch):
    monkeypatch.setattr(factory, "_list_items", lambda *a, **k: ([], 0))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: object()
    app.dependency_overrides[api_user_with_rate_limit] = lambda: object()
    body = TestClient(app).get("/tariff-rulings").json()
    assert body["coverage_complete"] is False and "2025 and 2026 only" in body["coverage_note"]
