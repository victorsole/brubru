"""The EDPS press-release listing closed in August 2026: the route says where new items are."""
from api.v2.edps import router


def _listing(path):
    return next(r for r in router.routes if r.path == path).description


def test_the_frozen_resources_say_so():
    assert "nothing new is added here" in _listing("/edps/press-releases")
    assert "/api/v2/edps/news" in _listing("/edps/press-releases")
    assert "Publications Office" in _listing("/edps/publications")
