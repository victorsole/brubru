"""The EU Canon publish gate (22 Oct 2026): placeholders, the publisher, the EU credit and
untranslated blocks, each a defect found live on that day."""
import pathlib
import sys

BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from scripts.audit_canon_pages import head_problems, problems, text_blocks, untranslated_blocks  # noqa: E402

EN = ("<html><body><p>The Regulation sits at the intersection of chemicals regulation, consumer "
      "information and the circular economy agenda of the Union.</p>"
      "<p>Manufacturers must draw up technical documentation and keep it for ten years after placing.</p>"
      "<footer><p>Built by Beresol BV</p>\n<p>Apeldoorn, Netherlands</p>"
      "<p>EU legal texts &copy; European Union, EUR-Lex, reused under Decision 2011/833/EU.</p></footer>"
      "</body></html>")
IT = ("<html><body><p>Il regolamento si colloca all'incrocio tra la disciplina delle sostanze chimiche, "
      "l'informazione dei consumatori e l'economia circolare dell'Unione.</p>"
      "<p>I fabbricanti devono redigere la documentazione tecnica e conservarla per dieci anni.</p>"
      "<footer><p>Sviluppato da Beresol BV</p>\n<p>Apeldoorn, Paesi Bassi</p>"
      "<p>Testi giuridici dell'UE &copy; Unione europea, EUR-Lex, riutilizzati ai sensi della decisione 2011/833/UE.</p></footer>"
      "</body></html>")


def _page(tmp_path, html, name="it.html"):
    p = tmp_path / name
    p.write_text(html, encoding="utf-8")
    return p


def test_a_clean_translation_passes(tmp_path):
    assert problems(_page(tmp_path, IT), text_blocks(EN)) == []
    assert problems(_page(tmp_path, EN, "index.html"), None) == []


def test_a_placeholder_left_by_the_translator_fails(tmp_path):
    page = _page(tmp_path, IT.replace("Sviluppato da Beresol BV", "Sviluppato da __MASK0__CBrubru"))
    assert any("placeholder" in p for p in problems(page, text_blocks(EN)))


def test_the_wrong_publisher_and_seat_fail(tmp_path):
    page = _page(tmp_path, IT.replace("Beresol BV", "Beresol SL").replace("Apeldoorn, Paesi Bassi", "Bruxelles, Belgio"))
    found = problems(page, text_blocks(EN))
    assert any("Beresol SL" in p for p in found) and any("Brussels" in p for p in found)


def test_a_footer_without_the_eu_credit_fails(tmp_path):
    page = _page(tmp_path, IT.replace("2011/833/UE", "XXXX"))
    assert any("credit" in p for p in problems(page, text_blocks(EN)))


def test_english_left_in_a_translation_fails_and_shared_names_do_not(tmp_path):
    english_block = ("The Regulation sits at the intersection of chemicals regulation, consumer "
                     "information and the circular economy agenda of the Union.")
    half = IT.replace(IT[IT.index("Il regolamento"):IT.index("</p>")], english_block)
    many = "".join(f"<p>{english_block}</p>" for _ in range(6))
    en_many = EN.replace("<footer>", many + "<footer>")
    it_many = half.replace("<footer>", many + "<footer>")
    assert any("still in English" in p for p in problems(_page(tmp_path, it_many), text_blocks(en_many)))
    # translated titles that keep the act's number and the brand are not English, however many
    en_titles = "".join("<p>The Detergents Regulation (2026) explained | Brubru EU Canon</p>" for _ in range(6))
    it_titles = "".join("<p>Explica el Reglament de Detergents (2026) | Brubru EU Canon</p>" for _ in range(6))
    en_title = EN.replace("<footer>", en_titles + "<footer>")
    it_title = IT.replace("<footer>", it_titles + "<footer>")
    assert problems(_page(tmp_path, it_title), text_blocks(en_title)) == []


# --- head and switcher (16 Nov 2026) ---
URL = "https://brubru.beresol.eu/eucanon/2004-139_eumr/"
HEAD = ('<!DOCTYPE html><html lang="es"><head>'
        '<link href="' + URL + 'es.html" rel="canonical"/>'
        '<meta content="' + URL + 'es.html" property="og:url"/>'
        '<meta content="es_ES" property="og:locale"/>'
        '<link rel="alternate" hreflang="en" href="' + URL + '">'
        '<link rel="alternate" hreflang="x-default" href="' + URL + '">'
        + "".join(f'<link rel="alternate" hreflang="{l}" href="{URL}{l}.html">' for l in ("es", "fr", "it", "nl", "ca"))
        +
        '</head><body><select class="header__lang">'
        '<option value="./index.html">English</option>'
        '<option value="./es.html" selected>Español</option>'
        '<option value="./fr.html">Français</option></select></body></html>')


def test_a_page_that_names_itself_passes_in_either_attribute_order():
    assert head_problems(HEAD, "es", URL + "es.html") == []
    swapped = HEAD.replace('<link href="' + URL + 'es.html" rel="canonical"/>',
                           '<link rel="canonical" href="' + URL + 'es.html">')
    assert head_problems(swapped, "es", URL + "es.html") == []


def test_a_translation_pointing_at_the_english_page_fails_although_hreflang_names_it():
    page = HEAD.replace('<link href="' + URL + 'es.html" rel="canonical"/>',
                        '<link href="' + URL + '" rel="canonical"/>'
                        '<link rel="alternate" hreflang="es" href="' + URL + 'es.html">')
    assert any(p.startswith("canonical") for p in head_problems(page, "es", URL + "es.html"))


def test_the_wrong_og_url_locale_and_lang_fail():
    page = (HEAD.replace('content="' + URL + 'es.html" property="og:url"', 'content="' + URL + '" property="og:url"')
            .replace("es_ES", "en_GB").replace('lang="es"', 'lang="en"'))
    found = head_problems(page, "es", URL + "es.html")
    assert any("og:url" in p for p in found) and any("og:locale" in p for p in found) \
        and any("<html lang>" in p for p in found)


def test_two_selected_options_none_selected_and_a_selected_attribute_first_fail_or_pass_as_they_should():
    two = HEAD.replace('<option value="./index.html">', '<option selected="" value="./index.html">')
    none = HEAD.replace(" selected>", ">")
    first = HEAD.replace('<option value="./es.html" selected>', '<option selected="" value="./es.html">')
    assert any("switcher" in p for p in head_problems(two, "es", URL + "es.html"))
    assert any("switcher" in p for p in head_problems(none, "es", URL + "es.html"))
    assert head_problems(first, "es", URL + "es.html") == []


def test_button_switchers_and_a_missing_switcher():
    buttons = (HEAD.split("<body>")[0] + '<body><a class="lang-btn" href="index.html">English</a>'
               '<a class="lang-btn active" href="es.html">Español</a></body></html>')
    assert head_problems(buttons, "es", URL + "es.html") == []
    wrong = buttons.replace('"lang-btn active" href="es.html"', '"lang-btn" href="es.html"') \
                   .replace('"lang-btn" href="index.html"', '"lang-btn active" href="index.html"')
    assert any("switcher" in p for p in head_problems(wrong, "es", URL + "es.html"))
    bare = HEAD.split("<body>")[0] + "<body></body></html>"
    assert "no language switcher" in head_problems(bare, "es", URL + "es.html")


def test_hreflang_english_must_use_the_sitemap_url():
    page = HEAD.replace('hreflang="en" href="' + URL + '"', 'hreflang="en" href="' + URL + 'index.html"')
    assert any("hreflang" in p for p in head_problems(page, "es", URL + "es.html"))


def test_a_translation_that_repeats_company_names_is_not_english(tmp_path):
    en_block = ("Jushi Egypt and Hengshi Egypt, both CNBM subsidiaries operating in the Suez Economic "
                "and Trade Cooperation Zone, were investigated together.")
    ca_block = ("Jushi Egypt i Hengshi Egypt, totes dues filials de CNBM que operen a la Suez Economic "
                "and Trade Cooperation Zone, van ser investigades conjuntament.")
    en = EN.replace("<footer>", "".join(f"<p>{en_block}</p>" for _ in range(6)) + "<footer>")
    ca = IT.replace("<footer>", "".join(f"<p>{ca_block}</p>" for _ in range(6)) + "<footer>")
    assert not any("still in English" in p for p in problems(_page(tmp_path, ca), text_blocks(en)))


def test_an_em_dash_fails_also_when_written_as_an_entity(tmp_path):
    for dash in ("\u2014", "&mdash;", "&#8212;"):
        page = _page(tmp_path, IT.replace("Sviluppato da", f"Sviluppato {dash} da"))
        assert any("em-dash" in p for p in problems(page, text_blocks(EN))), dash


def test_english_left_is_caught_even_when_one_block_was_dropped(tmp_path):
    # one block fewer than the English shifts every later pair: the positional check alone saw nothing
    sentences = [
        "Manufacturers must keep the technical documentation available for ten years after placing.",
        "The competent authority may suspend the authorisation where the conditions are no longer met.",
        "Importers shall verify that the product bears the marking and is accompanied by instructions.",
        "Member States shall lay down rules on penalties applicable to infringements of this Regulation.",
        "The Commission shall be assisted by a committee within the meaning of the comitology rules.",
        "Distributors shall act with due care in relation to the requirements applicable to products.",
    ]
    many = "".join(f"<p>{x}</p>" for x in sentences)
    en = EN.replace("<footer>", "<p>An extra English paragraph that the translation dropped entirely here.</p>" + many + "<footer>")
    it = IT.replace("<footer>", many + "<footer>")
    assert len(untranslated_blocks(text_blocks(en), text_blocks(it))) <= 4   # the blind spot
    assert any("still in English" in p for p in problems(_page(tmp_path, it), text_blocks(en)))
