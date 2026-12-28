"""EUSPA lists events that live on partner sites; 43 of 46 were stored with no text (28 Dec 2026)."""
from services.scrapers import economy_euspa as euspa

CARD = ('<article><h3><a href="{href}">19th European Space Conference</a></h3><time datetime="2027-01-25T23:00:00Z">'
        '26  Jan 2027</time> <span>Brussels &amp; Belgium</span> <div>Add to Calendar Google iCal</div></article>')


def test_a_partner_event_carries_what_the_list_says(monkeypatch):
    page = type("R", (), {"text": CARD.format(href="https://spaceconference.eu/")
                                  + CARD.format(href="/newsroom-events/events/own")})()
    monkeypatch.setattr(euspa, "http_get", lambda url: page)
    asked = []
    monkeypatch.setattr(euspa, "fetch_detail", lambda url: (asked.append(url), ("own page", "<p/>", "html"))[1])
    partner, own = euspa.ingest_euspa_events()
    assert partner.body_txt == "19th European Space Conference 26 Jan 2027 Brussels & Belgium"
    assert partner.body_html == "<p>19th European Space Conference 26 Jan 2027 Brussels &amp; Belgium</p>"
    assert own.body_txt == "own page" and asked == [own.public_url]
    assert euspa.ingest_euspa_events(fetch_bodies=False)[0].body_txt is None
