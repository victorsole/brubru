"""The six missing carriages script and the policy-area re-run (29 Dec 2026)."""
from datetime import datetime, timezone

import httpx
import pytest

from scripts import add_missing_oeil_carriages as add
from scripts import reclassify_carriage_policy_areas as re_areas

REF = "2020/0265(COD)"


def _client(status, text=""):
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, text=text)))


@pytest.mark.parametrize("status", [202, 403, 429, 500])
def test_a_wall_or_error_stops_the_run(status):
    with pytest.raises(add.Stop):
        add.fetch_page(_client(status), REF)


def test_cellar_refusal_stops_and_no_celex_asks_nothing():
    with pytest.raises(add.Stop):
        add.celex_at_cellar(_client(403), ["32023R1114"])
    assert add.celex_at_cellar(_client(500), []) == set()


def test_only_celex_cellar_holds_are_returned():
    payload = '{"results":{"bindings":[{"celex":{"value":"32023R1114"}}]}}'
    assert add.celex_at_cellar(_client(200, payload), ["32023R1114", "32099R0001"]) == {"32023R1114"}


def test_a_page_for_another_file_is_refused():
    html = '<h2 class="es_title-h2 mb-3">Something else entirely</h2>'
    with pytest.raises(ValueError):
        add.build(REF, html, datetime.now(timezone.utc))


def test_every_reference_is_well_formed():
    assert len(add.FILES) == 6
    for ref, words in add.FILES.items():
        assert words == words.lower()
        assert add.file_id_for(ref).count("-") == 2


def test_areas_change_on_a_title_signal():
    verdict, areas = re_areas.new_areas("Energy Charter Treaty: withdrawal of the Union", "INTA", [])
    assert verdict == "change" and areas == ["Energy"]


def test_committee_alone_never_widens_stored_areas():
    verdict, areas = re_areas.new_areas("Transfer pricing", "ECON", ["Taxation"])
    assert verdict == "kept" and len(areas) > 1


def test_no_signal_never_blanks():
    assert re_areas.new_areas("Zzz", None, ["Taxation"])[0] == "same"
