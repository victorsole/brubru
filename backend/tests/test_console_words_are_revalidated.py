"""B037 (15 Dec 2026): the API Console's word files must be checked with the server before a cached copy is used.

SiteGround serves a file asked for by its exact name with a 180-day browser cache, ahead of .htaccess. The word files
(`/api/console_words/<lang>.json`, `<lang>_full.json`) keep one name and change after each translation run, and each
route's words carry a key made from its English text: a returning visitor's old file no longer matched, so every
route whose text had changed showed in English (Catalan, /parliament/committee-agendas, seen in Chrome on 15 Dec).

The behaviour was checked in the browser after the upload (the request goes to the server instead of the cache);
this test keeps the option from being dropped by a later edit.
"""
import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "services" / "api_console.ts"


def test_every_console_words_fetch_revalidates_with_the_server():
    text = SRC.read_text()
    calls = re.findall(r"fetch\(\s*`/api/console_words/[^`]*`\s*(,\s*\{[^}]*\})?\s*\)", text)
    assert calls, "the console no longer fetches its word files here: move this test with it"
    assert all("cache: 'no-cache'" in options for options in calls), calls
