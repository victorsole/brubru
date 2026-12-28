"""An F4E release whose file name has no date takes the PDF's dateline; releases older than retention are
not fetched (28 Dec 2026)."""
from services.scrapers import economy_f4e as f4e

PAGE = """<html><main>
<a href="https://f4e.europa.eu/Downloads/Press/Old_release_161020121200.pdf">Old release about magnets</a>
<a href="https://fusionforenergy.europa.eu/wp-content/uploads/2026/10/VacuumVessel_PressRelease_EN.pdf">EN</a>
</main></html>"""


class _R:
    text = PAGE


def test_the_undated_release_is_dated_and_the_old_one_left_alone(monkeypatch):
    fetched = []

    def detail(url):
        fetched.append(url)
        return "Barcelona, 5 October 2026\nThe vacuum vessel sector is ready. " * 3, "<p>x</p>", "pdf"

    monkeypatch.setattr(f4e, "http_get", lambda url: _R())
    monkeypatch.setattr(f4e, "fetch_detail", detail)
    monkeypatch.setattr(f4e.time, "sleep", lambda s: None)
    [item] = f4e.ingest_f4e_press_releases()
    assert str(item.document_date.date()) == "2026-10-05" and item.body_txt
    assert fetched == [item.public_url] and "VacuumVessel" in item.public_url
