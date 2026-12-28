"""Four agencies publish news on two lists and Brubru read one of them (28 Dec 2026): eu-LISA's
Highlights, Eurojust's current affairs, ERA's press releases, and ACER's press releases (a PDF
whose first link is an icon with no text). Each test calls the reader the daily job calls."""
from types import SimpleNamespace

import pytest

from services.scrapers import economy_acer, economy_era, economy_eulisa, economy_eurojust


def _serve(monkeypatch, module, pages):
    def fake(url):
        for part, html in pages.items():
            if part in url and "page=" not in url:
                return SimpleNamespace(text=html)
        return None
    monkeypatch.setattr(module, "http_get", fake)


def _node(path, title, date="2026-12-18T12:00:00Z"):
    return (f'<article class="node node--type-news"><h3><a href="{path}">{title}</a></h3>'
            f'<time datetime="{date}"></time></article>')


def test_eulisa_reads_highlights_and_press_releases(monkeypatch):
    _serve(monkeypatch, economy_eulisa, {
        "tp=76": f"<main>{_node('/news-and-events/news/highlight', 'A highlight from December')}</main>",
        "tp=77": f"<main>{_node('/news-and-events/news/release', 'A press release from September')}</main>",
    })
    urls = {i.public_url.rsplit('/', 1)[-1] for i in economy_eulisa.ingest_eulisa_news(fetch_bodies=False)}
    assert urls == {"highlight", "release"}


def test_eurojust_reads_current_affairs_too(monkeypatch):
    def page(slug):
        return (f'<div class="views-row"><h3><a href="/news/{slug}">A story called {slug}</a></h3>'
                '<span>16 December 2026</span></div>')
    _serve(monkeypatch, economy_eurojust, {
        "press-releases-and-news": page("arrests"),
        "current-affairs": page("study-visit"),
    })
    urls = {i.public_url.rsplit('/', 1)[-1] for i in economy_eurojust.ingest_eurojust_news(fetch_bodies=False)}
    assert urls == {"arrests", "study-visit"}


def test_era_reads_the_press_release_list_too(monkeypatch):
    def card(slug):
        return (f'<article class="card"><a class="card-title" href="/content/{slug}">A story called {slug}</a>'
                '<time datetime="2026-09-25T10:00:00Z"></time></article>')
    _serve(monkeypatch, economy_era, {"news_en": card("notice"), "press-releases_en": card("release")})
    urls = {i.public_url.rsplit('/', 1)[-1] for i in economy_era.ingest_era_news(fetch_bodies=False)}
    assert urls == {"notice", "release"}


def test_acer_press_release_card_gives_its_title_date_and_pdf(monkeypatch):
    card = ('<main><div class="views-row"><div class="document"><div class="date">28.11.2025</div>'
            '<div class="image_container"><a href="/sites/default/files/PR-01.pdf"><img src="x.png"/></a></div>'
            '<div class="title"><a href="/sites/default/files/PR-01.pdf">Trading tops the agenda</a></div>'
            '</div></div></main>')
    _serve(monkeypatch, economy_acer, {"press-releases": card})
    (item,) = economy_acer.ingest_acer_news(fetch_bodies=False)
    assert item.title == "Trading tops the agenda"
    assert item.public_url.endswith("PR-01.pdf")
    assert str(item.document_date)[:10] == "2025-11-28"
