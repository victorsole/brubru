"""Register readers give Brubru's own name, never a browser's (D12, A3 round 3)."""
import pytest

from services.scrapers import economy_eba as eba
from services.scrapers import economy_esma as esma
from services.scrapers import economy_euipo as euipo


@pytest.mark.parametrize("headers", [euipo._TMVIEW_HEADERS])
def test_tmview(headers):
    assert headers["User-Agent"] == "Brubru/1.0 (+https://brubru.beresol.eu)"


def test_giview():
    assert euipo._GIVIEW_HEADERS["User-Agent"] == euipo._TMVIEW_HEADERS["User-Agent"]
