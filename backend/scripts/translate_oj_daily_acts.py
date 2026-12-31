#!/usr/bin/env python3.12
"""
Translate the day's Official Journal L-series acts into Catalan (full text).

The My OJ marriage of the two Catalan pipelines: the acquis corpus at
/legislacio-ue-catala/ is frozen at the LEG_2025-11 dump, while the daily OJ is
always ahead of it. This driver keeps the corpus current: for every L-series
``oj_entries`` row whose CELEX has no ``catalan_translations`` record yet, it
runs the existing ``catalan_translate.py --cellar`` path (Cellar XHTML fetch ->
Softcatala -> HTML at data/legislacio-ue-catala/{celex}/), registers the DB row,
uploads it to SiteGround in the same run, and stamps ``deployed_at`` once the
remote size matches (``_oj_catalan_runtime.upload_page``). It used to leave the
upload to ``deploy_catalan_backlog.py``, which only runs on this Mac; see that
module for why a Railway run could never have shipped a page that way.

My OJ then links each act card to the full Catalan text (api/oj.py adds
``catalan_url`` when the CELEX is deployed).

Softcatala only — no Anthropic, no paid APIs. Runs on Railway (fast tier,
source key ``oj_acts_ca``) and locally, both against the production DB.

Usage (from backend/):
    python3.12 scripts/translate_oj_daily_acts.py --limit 30    # newest first
    python3.12 scripts/translate_oj_daily_acts.py --date 2026-07-22
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import psycopg2
import psycopg2.extras

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _oj_catalan_runtime import (  # noqa: E402
    ActBudget, database_url, in_cooldown, missing_ftp_settings, record_failure,
    run_bounded, stamp_deployed, upload_page,
)

BACKEND = Path(__file__).resolve().parent.parent
OUT_ROOT = BACKEND.parent / "data" / "legislacio-ue-catala"

# Fresh acts 404 on Cellar for a few days after OJ publication; without a
# cooldown they sit at the head of every newest-first run and burn slots.
FAIL_STATE = BACKEND / "logs" / "oj_acts" / "failed_celexes.json"
# Same-day acts have titles but no full-text manifestation yet (Cellar/EUR-Lex
# return 404/202 for a few hours after publication). Retry every ~3h so the
# corpus link appears the moment the Publications Office finishes building it.
FAIL_COOLDOWN_H = 3


def _load_failures() -> dict:
    try:
        return json.loads(FAIL_STATE.read_text())
    except Exception:
        return {}


# An act that runs out of time on Railway will run out of time again: retry it
# rarely, and let a local /oj-cat run (no --budget) clear it.
TIMEOUT_COOLDOWN_H = 72

# A page on disk is reused by every later run ("HTML already present"), so a
# rejected page used to be rejected again every 3 hours, for ever (B264, 31 Dec
# 2026: the same 28 acts on every run since 29 Dec). EUR-Lex chrome is moved
# aside so the next try fetches the act afresh; a thin page stays on disk for
# inspection and is retried weekly, not every run.
REJECT_COOLDOWN_H = 168
REJECTED_NAME = "index.rejected.html"

# Set by --budget (the Railway fast tier passes one). None = no limit, the
# behaviour of a local run before 23 Sep 2026.
_BUDGET: ActBudget | None = None


def _timeout(unbounded: int = 3600) -> int:
    return _BUDGET.act_timeout() if _BUDGET else unbounded


def _record_failure(celex: str, hours: float = FAIL_COOLDOWN_H):
    fails = _load_failures()
    record_failure(fails, celex, hours)
    FAIL_STATE.parent.mkdir(parents=True, exist_ok=True)
    FAIL_STATE.write_text(json.dumps(fails))


def _in_cooldown(celex: str, fails: dict) -> bool:
    return in_cooldown(fails, celex, FAIL_COOLDOWN_H)

_TITLE = re.compile(r"<title>(.*?)\s*\|\s*Brubru</title>", re.S)
_COUNTS = re.compile(r"(\d+)\s+articles?,\s+(\d+)\s+recitals?")


def _db():
    # Environment first: a Railway container has no backend/.env (23 Sep 2026).
    return psycopg2.connect(database_url(), connect_timeout=15)


def _pending(limit: int, date: str | None):
    """L-series OJ acts with no DEPLOYED catalan_translations row, newest first.

    Keyed on COALESCE(celex, oj_id). International agreements, exchanges of
    letters and similar instruments carry NO CELEX, and the old
    "celex IS NOT NULL" filter made them invisible to this job forever — 127 of
    them had accumulated unseen by 8 Sep 2026. They resolve fine on
    /resource/oj/{oj_id}, so translate them keyed on the OJ id instead.
    """
    conn = _db()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        q = """
            SELECT DISTINCT ON (COALESCE(e.celex, e.oj_id))
                   COALESCE(e.celex, e.oj_id) AS key, e.celex, e.oj_id,
                   e.oj_date, e.title
              FROM oj_entries e
             WHERE e.series = 'L'
               AND COALESCE(e.celex, e.oj_id) IS NOT NULL
               -- An act with no English version (a corrigendum to one language
               -- version) cannot be translated from English: skip it (7 Oct 2026).
               AND e.language = 'en'
               -- EEA Joint Committee decisions are IN again (11 Sep 2026). They
               -- were excluded in July for wrong-sector scraper CELEXes that
               -- 404ed; derive_celex has returned None for them since 23 Jul, so
               -- they key on oj_id and resolve on Cellar. 98 sat untranslated.
               -- "Not yet DEPLOYED", not "no row" (23 Sep 2026): a page whose
               -- upload failed is registered but undeployed, and must be picked
               -- up again or it never reaches the site.
               -- Either key counts: 187 acts were translated under their OJ id
               -- before sync_oj stored their real CELEX (7 Oct 2026).
               AND NOT EXISTS (SELECT 1 FROM catalan_translations ct
                                WHERE ct.celex IN (e.celex, e.oj_id)
                                  AND ct.deployed_at IS NOT NULL)
        """
        params: list = []
        if date:
            q += " AND e.oj_date = %s"
            params.append(date)
        q += " ORDER BY COALESCE(e.celex, e.oj_id), e.oj_date DESC"
        cur.execute(q, params)
        rows = sorted(cur.fetchall(), key=lambda r: r["oj_date"], reverse=True)
        # Downstream keys everything (page dir, DB row, deploy) on "celex";
        # for a CELEX-less act that key IS the OJ id.
        for r in rows:
            r["celex"] = r["key"]
        return rows[:limit]
    finally:
        conn.close()


def _register(celex: str, html_path: Path, articles: int, recitals: int):
    """Create or refresh the catalan_translations row (undeployed until upload_page succeeds).

    Uses the driver's own psycopg2 connection (connect_timeout + keepalives) —
    batch_catalan_translate.import_to_db goes through SQLAlchemy SessionLocal,
    which hangs indefinitely when the Supabase pooler drops the connection
    during the long CPU translation phase (incident 23 Jul 2026: driver froze
    25 min on a completed act)."""
    from batch_catalan_translate import celex_type_conflict, classify_act, detect_doc_type, detect_subcategory
    html = html_path.read_text(encoding="utf-8")
    m = _TITLE.search(html)
    title_ca = (m.group(1).strip() if m else celex)[:2000]
    cat_ca, cat_en = classify_act(title_ca)
    # The number comes from the Official Journal here, so a conflict means the TITLE is badly translated.
    conflict = celex_type_conflict(celex, title_ca)
    if conflict:
        print(f"  [WARNING] check the title: {conflict}", flush=True)
    doc_type = detect_doc_type(title_ca)
    subcategory = detect_subcategory(title_ca)
    size = len(html.encode("utf-8"))
    url = f"https://brubru.beresol.eu/legislacio-ue-catala/{celex}/"
    conn = _db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id FROM catalan_translations WHERE celex = %s", (celex,))
        row = cur.fetchone()
        if row:
            cur.execute("""
                UPDATE catalan_translations
                   SET title_ca=%s, articles_count=%s, recitals_count=%s,
                       html_size_bytes=%s, category=%s, category_en=%s,
                       subcategory=COALESCE(%s, subcategory), updated_at=now()
                 WHERE id=%s
            """, (title_ca, articles, recitals, size, cat_ca, cat_en, subcategory, row[0]))
        else:
            cur.execute("""
                INSERT INTO catalan_translations
                    (celex, title_en, title_ca, short_name, doc_type, category,
                     category_en, subcategory, file_type, articles_count,
                     recitals_count, html_size_bytes, engine, source_format,
                     siteground_url)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'main',%s,%s,%s,'softcatala','formex',%s)
            """, (celex, title_ca, title_ca, celex, doc_type, cat_ca, cat_en,
                  subcategory, articles, recitals, size, url))
        conn.commit()
    finally:
        conn.close()


def _cellar_ojid_fallback(celex: str, oj_id: str) -> str | None:
    """Fetch from Cellar by OJ id when the CELEX 404s, then translate.

    UN/ECE Regulations annexed to EU law 404 on /resource/celex/ but are served
    in full on /resource/oj/{oj_id}. Before this, every UN Regulation fell
    through to the Playwright fallbacks, which EUR-Lex answers with 202/0 bytes
    behind its WAF — so they looked permanently unreachable when they were one
    URL away. Plain HTTP, no browser, so it is tried BEFORE Chromium.
    """
    if not oj_id:
        return None
    import httpx
    url = f"https://publications.europa.eu/resource/oj/{oj_id}"
    print(f"  [INFO] Cellar CELEX miss; trying Cellar OJ id {oj_id}", flush=True)
    try:
        r = httpx.get(url, headers={
            "User-Agent": "Brubru/1.0 (EU Policy Assistant; +https://brubru.eu)",
            "Accept": "application/xhtml+xml, text/html",
            "Accept-Language": "eng"}, follow_redirects=True, timeout=180)
    except Exception as e:
        print(f"  [WARN] Cellar OJ-id error: {str(e)[:80]}", flush=True)
        return None
    if r.status_code != 200 or len(r.text) < 5000:
        print(f"  [WARN] Cellar OJ id {oj_id}: HTTP {r.status_code}, {len(r.text)} bytes", flush=True)
        return None
    tmp = f"/tmp/{celex}_ojid.html"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(r.text)
    p = run_bounded(
        [sys.executable, "scripts/catalan_translate.py", "--html", tmp,
         "--celex", celex, "--ref", oj_id],
        cwd=BACKEND, timeout=_timeout(7200))
    return (p.stdout + p.stderr) if p.returncode == 0 else None


def _eurlex_fallback(celex: str) -> str | None:
    """Fetch the act's HTML from EUR-Lex (WAF browser bypass) and translate it.
    Returns the translate subprocess output on success, None on failure."""
    try:
        sys.path.insert(0, str(BACKEND))
        from services.scrapers.waf_browser_fetcher import WafBrowserFetcher
        url = f"https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:{celex}"
        print("  [INFO] Cellar miss; trying EUR-Lex HTML via WAF fetcher", flush=True)
        # Two attempts: under heavy local load (a concurrent deploy pegging the
        # CPU) the WAF fetch returns a short challenge page instead of the act,
        # which is transient. 39 of 40 failures in the 26 Aug backlog run were
        # this, and every one succeeded on a quiet retry.
        html = ""
        for attempt in (1, 2):
            with WafBrowserFetcher() as f:
                r = f.fetch(url)
            html = (r.html or "")
            if "Article" in html and len(html) >= 5000:
                break
            # Say WHY, or this returns None indistinguishably from "no such act"
            # and the caller reports the useless "Cellar + EUR-Lex both failed".
            print(f"  [WARN] EUR-Lex attempt {attempt}: {len(html)} bytes, "
                  f"Article={'Article' in html} (WAF challenge or empty)", flush=True)
            if attempt == 1:
                time.sleep(20)
        if "Article" not in html or len(html) < 5000:
            return None
        tmp = f"/tmp/{celex}_eurlex.html"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(html)
        p = run_bounded(
            [sys.executable, "scripts/catalan_translate.py", "--html", tmp, "--celex", celex],
            cwd=BACKEND, timeout=_timeout(3600))
        return (p.stdout + p.stderr) if p.returncode == 0 else None
    except subprocess.TimeoutExpired:
        raise  # the act is out of time; do not fall through to another fallback
    except Exception as e:
        print(f"  [WARN] EUR-Lex fallback error: {str(e)[:80]}", flush=True)
        return None


def _ojid_fallback(oj_id: str, celex: str) -> str | None:
    """Translate an act by its OJ id when its CELEX does not resolve.

    derive_celex() builds a sector-3 CELEX (3{year}{letter}{num}) from the OJ
    number, which is right for ordinary EU legislation but WRONG for acts of
    bodies that live in other CELEX sectors: CETA / EEA / Association Committee
    decisions, EFTA Surveillance Authority decisions, decisions of the
    Representatives of the Governments of the Member States. EUR-Lex answers
    those fabricated CELEXes with a ~95KB "The requested document does not
    exist" page, which is why they failed both paths and looked like fetch
    errors (26-27 Aug: 12 of 12 skips were this family).

    Every one of them does carry a real oj_id, and OJ:{oj_id} resolves. Keying
    the page on the oj_id also means the page's own "original text" link points
    at a URL that exists, instead of a dead CELEX link.
    """
    sys.path.insert(0, str(BACKEND))
    from services.scrapers.waf_browser_fetcher import WafBrowserFetcher
    url = f"https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=OJ:{oj_id}"
    print(f"  [INFO] CELEX did not resolve; trying OJ id {oj_id}", flush=True)
    for attempt in (1, 2):
        with WafBrowserFetcher() as f:
            r = f.fetch(url)
        html = r.html or ""
        if len(html) >= 5000 and "does not exist" not in html[:20000]:
            tmp = f"/tmp/{oj_id}_oj.html"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(html)
            p = run_bounded(
                [sys.executable, "scripts/catalan_translate.py", "--html", tmp,
                 "--celex", celex, "--ref", oj_id],
                cwd=BACKEND, timeout=_timeout(3600))
            return (p.stdout + p.stderr) if p.returncode == 0 else None
        print(f"  [WARN] OJ-id attempt {attempt}: {len(html)} bytes", flush=True)
        if attempt == 1:
            time.sleep(15)
    return None



# --- content gate (added 10 September 2026, after the incident) -------------
# 52 pages were generated for the day's OJ and 44 reached the live site. NONE
# contained the act: 49 were the EUR-Lex WEBSITE -- cookie notice, language
# picker, "Inicia la sessio" -- translated into Catalan and published under the
# banner "Aquesta traduccio ha estat preparada per Brubru", and 3 were
# correct-titled empty shells.
#
# The pipeline had already said so. `_eurlex_fallback` logs
# `Article=False (WAF challenge or empty)` when the fetched page has no article
# structure, and the run then printed `[OK] registered` anyway. The signal
# existed and nothing acted on it.
#
# Nor did file size catch it: a chrome page is ~15KB, so "no file under 6KB"
# passes happily. Only reading the BODY distinguishes an act from a cookie
# banner, so that is what this does. A page that fails is left on disk for
# inspection but never registered, so `catalan_url` never appears on the card
# and the reader keeps the EUR-Lex link -- the C-series behaviour, which is
# honest.
_CHROME_MARKERS = (
    "Inicia la sessió", "Les meves cerques recents", "EUR-Lex home",
    "cookies al nostre lloc web", "característiques experimentals",
)


def _page_has_act_text(path: Path) -> tuple[bool, str]:
    """True when the generated page really holds the act. Reads the body.

    Two routes, because only one of them can carry EUR-Lex chrome (11 Sep 2026):

    - STRUCTURED pages carry `visa`/`recital` paragraphs. Only the structured
      parser emits those classes, and it fills them from OJ act markup, so a
      cookie banner cannot produce one. An act here is short by nature: the
      length thresholds below rejected 5 of 16 complete, source-faithful acts
      of 11 Sep (an ECB decision at 1,480 chars while its twin passed at 1,549;
      a 141-paragraph list of projects with no paragraph over 200 chars). Here
      the test is only "more than an empty shell".
    - FLATTENED pages (the generic parser) are where chrome lands, so they keep
      the strict thresholds. All 122 flattened acts of 10 Sep clear them.
    """
    import html as _html
    try:
        t = path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        return False, f"unreadable: {exc}"

    def _texts(cls):
        return [_html.unescape(re.sub(r"<[^>]+>", "", x)).strip()
                for x in re.findall(r'<p class="%s">(.*?)</p>' % cls, t, re.S)]

    clean = _texts("article-text")
    skeleton = _texts("visa") + _texts("recital")
    joined = " ".join(clean + skeleton)
    for marker in _CHROME_MARKERS:
        if marker in joined:
            return False, "EUR-Lex site chrome, not the act"
    if skeleton and any(clean):
        chars = sum(len(c) for c in clean + skeleton)
        if chars <= 300:
            return False, f"thin body ({chars} chars in a structured page)"
        return True, f"structured, {chars} chars, {len(skeleton)} citations/recitals"
    substantive = [c for c in clean if len(c) > 200]
    chars = sum(len(c) for c in clean)
    # 2 x >200 and >800 chars (14 Sep 2026): the old 3 / 1,500 held back genuine
    # short notices ("Information concerning the entry into force of ..."). Chrome
    # is caught by the markers above whatever its length: 0 flattened pages carry
    # them, and the lower bar admits 98 short protocols, corrigenda and notices.
    if len(substantive) < 2 or chars <= 800:
        return False, f"thin body ({chars} chars, {len(substantive)} substantive paragraphs)"
    return True, f"{chars} chars, {len(substantive)} substantive paragraphs"


def _translate(celex: str, r: dict, html_path: Path) -> str | None:
    """Produce html_path for one act. Returns the translator's output ("" when
    the page was already on disk), or None when every route failed (the failure
    is recorded and cooled down). Raises subprocess.TimeoutExpired when the act
    runs out of its time budget."""
    if html_path.exists():
        print("  [INFO] HTML already present, registering only", flush=True)
        return ""
    # Cellar fetch + Softcatala translate via the canonical pipeline.
    p = run_bounded(
        [sys.executable, "scripts/catalan_translate.py", "--cellar", celex],
        cwd=BACKEND, timeout=_timeout(3600))
    out = p.stdout + p.stderr
    if p.returncode == 0 and html_path.exists():
        return out
    # Fresh acts 404 on Cellar for days; EUR-Lex HTML via the WAF
    # browser fetcher is available from day one.
    out = _cellar_ojid_fallback(celex, r.get("oj_id") or "")
    if out is None or not html_path.exists():
        out = _eurlex_fallback(celex)
    if (out is None or not html_path.exists()) and r.get("oj_id"):
        # CELEX is likely fabricated (wrong sector). Re-key on oj_id.
        # Storage key stays the CELEX so every existing lookup
        # (api/oj.py, carriages, the deploy loop) keeps matching;
        # only the page's shown reference and link use the oj_id.
        out = _ojid_fallback(r["oj_id"], celex)
    if out is None or not html_path.exists():
        reason = [l for l in (out or "").splitlines()
                  if "ERROR" in l or "raise" in l][-1:] or ["Cellar + EUR-Lex both failed"]
        print(f"  [SKIP] translate failed: {reason[0][:100]}", flush=True)
        _record_failure(celex)
        return None
    return out


def run(limit: int, date: str | None) -> int:
    missing = missing_ftp_settings()
    if missing:
        # Translating without being able to upload would register pages that
        # vanish with the container. Fail before spending any CPU.
        print(f"[ERROR] cannot deploy, not set: {', '.join(missing)}", flush=True)
        return 1
    fails = _load_failures()
    rows = _pending(limit + len(fails), date)
    skipped = [r for r in rows if _in_cooldown(r["celex"], fails)]
    rows = [r for r in rows if not _in_cooldown(r["celex"], fails)][:limit]
    if skipped:
        print(f"[INFO] {len(skipped)} in Cellar-404 cooldown, retried after {FAIL_COOLDOWN_H}h", flush=True)
    print(f"[INFO] {len(rows)} pending OJ L-series acts", flush=True)
    ok = failed = deploy_failed = 0
    t0 = time.time()
    for i, r in enumerate(rows, 1):
        celex = r["celex"]
        if _BUDGET and _BUDGET.remaining() < 180:
            print(f"[INFO] run budget spent; {len(rows) - i + 1} act(s) left for the next run", flush=True)
            break
        print(f"\n[{i}/{len(rows)}] {celex} ({r['oj_date']}) {r['title'][:70]}", flush=True)
        html_path = OUT_ROOT / celex / "index.html"
        articles = recitals = 0
        try:
            out = _translate(celex, r, html_path)
        except subprocess.TimeoutExpired:
            if _BUDGET and _BUDGET.cut_by_run:
                print(f"[INFO] run budget spent mid-act; {len(rows) - i + 1} act(s) left "
                      f"for the next run, no cooldown", flush=True)
                break
            # A run without --budget still caps each step at an hour, so "a local
            # run" alone cannot clear it: name the command that can (B264).
            print(f"  [SKIP] out of time; retry in {TIMEOUT_COOLDOWN_H}h, or clear it with "
                  f"'python3.12 scripts/catalan_translate.py --cellar {celex}' (no time limit), "
                  f"then the next run registers the page", flush=True)
            _record_failure(celex, TIMEOUT_COOLDOWN_H)
            failed += 1
            continue
        if out is None:
            failed += 1
            continue
        if out:
            mc = _COUNTS.search(out)
            if mc:
                articles, recitals = int(mc.group(1)), int(mc.group(2))
        good, why = _page_has_act_text(html_path)
        if not good:
            # Never register a page that does not contain the act.
            if why.startswith("EUR-Lex site chrome"):
                # Never reuse a chrome page: move it aside so the next try fetches.
                html_path.replace(html_path.with_name(REJECTED_NAME))
                print(f"  [REJECT] {why}; moved aside to {REJECTED_NAME}, fetched again "
                      f"after {FAIL_COOLDOWN_H}h; card keeps its EUR-Lex link", flush=True)
                _record_failure(celex)
            else:
                print(f"  [REJECT] {why}; not registered, retried after {REJECT_COOLDOWN_H}h; "
                      f"card keeps its EUR-Lex link", flush=True)
                _record_failure(celex, REJECT_COOLDOWN_H)
            failed += 1
            continue
        try:
            _register(celex, html_path, articles, recitals)
        except Exception as e:
            failed += 1
            print(f"  [SKIP] db register failed: {str(e)[:100]}", flush=True)
            continue
        shipped, detail = upload_page(celex, html_path)
        if not shipped:
            # Row stays undeployed and the page stays on disk, so the next run
            # (which finds the HTML present) retries the upload.
            deploy_failed += 1
            print(f"  [ERROR] deploy: {detail}", flush=True)
            continue
        conn = _db()
        try:
            stamp_deployed(conn, celex)
        finally:
            conn.close()
        ok += 1
        print(f"  [OK] registered + deployed ({why}; {detail}) "
              f"({(time.time()-t0)/i:.0f}s/act avg)", flush=True)
    print(f"\n[DONE] ok={ok} failed={failed} deploy_failed={deploy_failed} "
          f"in {(time.time()-t0)/60:.1f}min", flush=True)
    # Translation failures on fresh acts are expected (Cellar lags publication)
    # and are cooled down. An upload failure is infrastructure and must show red.
    return 1 if deploy_failed else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--date", type=str, default=None, help="only this OJ date (YYYY-MM-DD)")
    ap.add_argument("--budget", type=int, default=None,
                    help="seconds for the whole run; stops starting new acts near the end and caps "
                         "each act (Railway passes 1500 against the tier's 1800s kill)")
    ap.add_argument("--per-act", type=int, default=900, help="per-act ceiling when --budget is set")
    args = ap.parse_args()
    os.chdir(BACKEND)
    global _BUDGET
    if args.budget:
        _BUDGET = ActBudget(args.budget, args.per_act)
    return run(args.limit, args.date)


if __name__ == "__main__":
    sys.exit(main())
