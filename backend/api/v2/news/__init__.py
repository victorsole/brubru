"""
/api/v2/news — every EU body's news in one folder.

A cross-body AGGREGATOR (ingests nothing): a query-time view over the news Brubru
already keeps fresh in economy_items (agencies) and eu_news_items (the institutions, the
EEAS and the bodies' own newsrooms -- see _INSTITUTIONAL_NEWS; an item whose URL is
already in economy_items is served once, from there), where "News" bundles item_type 'news' and
'press_release' (latest news, press releases, stories, speeches and statements are
all folded into 'news' at ingest). Same proprietary body/family picker as the
events folder. The 5 mandatory datapoints. Scope: read:economy.
"""
from __future__ import annotations

from core.identifiers import PK_MAX
import re

from api.v1._row_dates import row_updated
from api.v1._search import like_all_words, title_first
from api.v1._body import plain_summary, body_from_html_or_text, body_from_pdf_text, compose_html_from_sections, looks_like_html, _strip_html_to_text, strip_active_html
from services.news.page_widgets import clean_text

from datetime import date, datetime, timedelta
from typing import List, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.database import get_db
from models.user import User
from api.v1._date_bounds import UpperBoundDatetime
from api.v1._deps import api_user_with_rate_limit
from api.v1._envelope import PaginatedResponse, build_envelope
from api.v2._removed_column import INCLUDE_REMOVED_DOC, RemovalMarks, live_where, removal_cols
from services.economy.body_families import (
    FAMILIES, bodies_for_family, unknown_families, body_codes, families_for_body, CALENDAR_ONLY_BODY_NAMES,
)

router = APIRouter(prefix="/news", tags=["v2-news"])

# Three kinds as of 29 Sep 2026. `publication` was always in the stock (456
# institutional + 6,383 agency rows) and served by nothing: /news/all filtered it
# out, so a caller asking "what has this body published" got none of it.
_NEWS_TYPES = ["news", "press_release", "publication"]
_KINDS = {"news", "press_release", "publication", "all"}
# Every order carries an `id` tiebreak. Without one, two rows with equal sort
# keys can come back in a different relative order on each call, and LIMIT/OFFSET
# pagination then repeats or skips rows across pages. `title` had no tiebreak; it
# happened to be stable on today's data, which is luck rather than a guarantee,
# and the UNION makes ties more likely because two independent tables interleave.
# `_build_where` filters on coalesce(document_date, creation_date) so an item whose
# upstream feed published no date is still admitted by a dated window. The ORDER BY
# must use the SAME expression, or those rows are admitted and then sorted behind
# every dated row. Measured 8 September 2026: 1,761 of 12,509 news rows (14.1%,
# across 17 bodies) carry no document_date, so a mixed window pushed all of them
# to the last page while reporting them in `total`.
_DATE_SORT = "coalesce(document_date, creation_date)"
_ORDERS = {"recent": f"{_DATE_SORT} DESC NULLS LAST, id DESC",
           "oldest": f"{_DATE_SORT} ASC NULLS LAST, id ASC",
           "title": "title ASC, id ASC"}


class NewsItem(RemovalMarks):
    id: Union[int, str] = Field(..., description=(
        "Stable Brubru item id (use on the detail endpoint). An INTEGER for agency "
        "items and a UUID STRING for items from the institutional news store (the "
        "Commission, Parliament, Council, EEAS and other bodies' own newsrooms). Pass "
        "whichever you got through unchanged."))
    body_code: str = Field(..., description="Canonical body code the item belongs to.")
    body_name: Optional[str] = Field(None, description="Human-readable body name.")
    families: List[str] = Field(default_factory=list, description="Brubru policy families this body belongs to.")
    kind: str = Field(..., description="news | press_release | publication.")
    title: str
    summary: Optional[str] = None
    public_url: Optional[str] = Field(None, description="Canonical URL on the source website.")
    body_txt: Optional[str] = Field(None, description="Plain-text body: the stored text, or composed from the item's own fields. Never null.")
    body_html: Optional[str] = Field(None, description="HTML body (full on detail; null on list).")
    document_date: Optional[datetime] = Field(None, description=(
        "The item's own published date, as the publisher states it. Null when the publisher "
        "states none; it is never filled with the date Brubru captured the item (that is "
        "`creation_date`)."))
    creation_date: Optional[datetime] = Field(None, description="When Brubru first ingested the item.")
    updated_date: Optional[datetime] = Field(None, description="When this record last changed, for incremental sync. Null when the source table keeps no change signal.")


_NEWS_FEED = "https://brubru-production.up.railway.app/api/v2/news/all"


class _FacetDatapoints(BaseModel):
    """The five datapoints on a pick-list entry, which carried none.

    A walk of /news/bodies found 81 bodies and the families with only code, name, families and
    item_count, the contracted fields ABSENT rather than null. An entry is a lookup, not a
    document: public_url is the feed that serves its items, the body is a one-line composition,
    and the dates are null because a count of items has no publication date and the pick-list
    is computed live from the two news stores, which record no change time for it.
    """
    public_url: Optional[str] = Field(None, description="The /news/all feed that serves this entry's items.")
    body_txt: Optional[str] = Field(None, description="One-line plain-text description of the entry.")
    body_html: Optional[str] = Field(None, description="The same, as HTML.")
    document_date: Optional[date] = Field(None, description="Null: a pick-list entry has no publication date.")
    creation_date: Optional[datetime] = Field(None, description="Null: computed live, no first-seen time is recorded.")
    updated_date: Optional[datetime] = Field(None, description="Null: computed live, no change signal is recorded.")


def _facet_body(label: str, kind: str, count: int, members: str):
    import html as _h
    txt = f"{label}: {count} news items across {kind} {members}.".replace(" .", ".")
    return txt, f"<p>{_h.escape(txt)}</p>"


class NewsBody(_FacetDatapoints):
    code: str
    name: Optional[str] = None
    families: List[str] = Field(default_factory=list)
    item_count: int = 0


class NewsFamily(_FacetDatapoints):
    slug: str
    label: str
    bodies: List[str]
    item_count: int = 0


def _body_names(db: Session) -> dict:
    names = dict(CALENDAR_ONLY_BODY_NAMES)
    for r in db.execute(text("SELECT code, name FROM economy_bodies")).fetchall():
        names.setdefault(r.code, r.name)
    return names


def _resolve_scope(bodies, family):
    codes: set[str] = set()
    if family:
        for slug in [s.strip() for s in family.split(",") if s.strip()]:
            codes |= bodies_for_family(slug)
    if bodies:
        codes |= body_codes(bodies)
    return codes or None


def _dedup_sql(db) -> str:
    """Only a LIVE agency row hides its institutional twin: a removed or replaced one is not served,
    so it must not take the twin out of the feed with it."""
    live = live_where(db, "e") if db is not None else []
    return _DEDUP_SQL[:-1] + "".join(f" AND {c}" for c in live) + ")"


def _build_where(codes, kinds, since, until, q, updated_from=None, updated_to=None):
    # The pinned kind, not item_type: the two must select the same rows, or a row
    # could be served under one predicate and deduped under another (migration 255).
    where = ["news_kind = ANY(:types)"]
    params = {"types": kinds}
    if codes is not None:
        where.append("body_code = ANY(:codes)"); params["codes"] = list(codes)
    # 37,573 of 564,719 economy_items rows (6.7%) carry NO document_date,
    # because the upstream feed published none. A bare `document_date >= :since`
    # is NULL for those rows, so every dated window silently dropped 6.7% of the
    # corpus -- including whole bodies whose feeds never carry a date at all.
    # `creation_date` (when Brubru ingested the row) is a fact we actually know,
    # so it is safe to FILTER on. It is deliberately not written into
    # document_date: inventing a publication date we were never given is what
    # feedback_backfill_no_hallucination forbids. The payload still returns
    # document_date as NULL, so the caller can see the date is unknown.
    if since:
        where.append("coalesce(document_date, creation_date) >= :since"); params["since"] = since
    if until:
        # `to` is "on/before this DATE", so the whole day is in. `<= :until` compared a
        # timestamp with midnight at the START of that day and dropped everything later
        # that day: measured 11 Sep 2026, 4,853 news rows carry a time of day, the ECB
        # published 8 items on 24 Jul 2026 and `from=to=2026-07-24` returned 0, and the
        # Commission's 26 items of 1 Jun returned 14.
        where.append("coalesce(document_date, creation_date) < CAST(:until AS date) + 1")
        params["until"] = until
    if q:
        where.append("search_vector @@ plainto_tsquery('english', :q)"); params["q"] = q
    # The CHANGE window, which is a different question from the publication window
    # above. GovClipping passed updated_from/updated_to and got the whole 25,087-row
    # corpus back: the parameters were never declared, and FastAPI drops an unknown
    # query param silently with HTTP 200, so a window in 2030 looked like a full
    # match. updated_at is maintained by brubru_touch_if_changed (migration 271), so a
    # re-scrape that finds an identical article does not read as a change.
    # COALESCE, not a bare updated_at. The column is new (migration 271) and the
    # 601,949 existing rows have no value in it: seeding them was attempted and
    # abandoned, because an UPDATE over a 3.5 GB table shared with production times out
    # even 500 rows at a time, and taking the table lock to bypass the trigger would
    # block every live writer. Filtering on the bare column would therefore have
    # returned almost nothing, which is a worse answer than the unfiltered one it
    # replaced.
    #
    # fetched_at is the honest fallback bound: for a row that has not changed since we
    # stored it, that IS when its record last changed. The trigger maintains updated_at
    # from now on and COALESCE yields to it the moment a row really changes, so no row
    # that has moved is ever reported under its old fetch time.
    if updated_from:
        where.append("coalesce(updated_at, fetched_at, creation_date) >= :updated_from")
        params["updated_from"] = updated_from
    if updated_to:
        where.append("coalesce(updated_at, fetched_at, creation_date) <= :updated_to")
        params["updated_to"] = updated_to
    return " AND ".join(where), params


# ---------------------------------------------------------------------------
# The three institutions that generate most EU news live in a DIFFERENT table
# ---------------------------------------------------------------------------
# `economy_items` has never held a single news row for the Commission, the
# Parliament or the Council -- 12,021 news rows across 72 bodies, and zero for
# those three, ever. The 72 that do produce news are the agencies, so an endpoint
# named `/news/all` was in truth an AGENCY-news aggregator, and MEUB News
# consumed a feed missing the three institutions that generate most EU news.
# Measured on 25 Aug 2026: a direct scrape found 62 Commission items in 24 hours
# while `/api/v2/news/all?days=1` held 4.
#
# The news itself was never missing -- it is in `eu_news_items` (Commission 1,730
# rows, newest today; EP 381; Council 81), written by a different pipeline.
#
# So this unions the two stores at read time rather than copying 2,000+ rows into
# economy_items. Duplicating them would create a second source of truth for the
# same fact, and `dpp_watch.py` already reports the same item appearing three
# times across these two stores.
#
# INVARIANT (replaced 15 September 2026): no URL is served by both halves.
#
# The first invariant was per BODY: only bodies with zero news rows in economy_items
# could appear here. Measured 11 Sep 2026 it did neither job. It served 274 duplicates
# anyway (Commission-tagged rows whose URL is an economy_items news row of HaDEA 124,
# CINEA 58, REA 47, EACEA 24), and it kept 2,077 official items out of the API because
# their body also had SOME rows in economy_items (EEAS 719, EEA 500, EESC 343, ECB 89,
# EASA 78...). So the rule is now per URL: `_DEDUP_SQL` drops an institutional row whose
# `news_url_key` matches an economy_items news row (migration 232 adds the function and
# the index that makes the lookup an index probe). The agency copy wins because it
# carries the full scraped article; the institutional one carries a summary.
# `tests/test_v2_news_institutional_union.py` asserts no URL is served twice.
#
# WHICH bodies belong here. Every official body in eu_news_items is admitted (15 Sep
# 2026), keyed by its economy_bodies code so body_name, families and the `body` filter
# work. The 8 September decision still stands for the three stores that are NOT
# official news, and the reasons are the point:
#
#   fra      ADDED. 64 rows of genuine Fundamental Rights Agency news, all dated, zero
#            news rows in economy_items. (Its scraper is separately broken: newest item
#            31 Dec 2025 while last ingested 26 Aug 2026, i.e. it runs and fetches
#            nothing. That is a scraper defect, not a reason to hide the rows.)
#
#   OUTLET   EXCLUDED, and must stay excluded. 3,158 rows, the largest and freshest
#            news store Brubru holds, and every one is THIRD-PARTY JOURNALISM:
#            Politico Europe 1,691 (including subscriber.politicopro.com, a paid
#            product), Euractiv 830, EU Observer 637. /api/v2/news/all is a METERED
#            endpoint sold to third parties, so unioning these in would redistribute
#            paywalled commercial content to paying customers. A licensing problem, not
#            a coverage gap. Fine for internal review; not fine on the public API.
#
#   FUNDING  EXCLUDED. 773 rows, official EU content from the Funding & Tenders Portal,
#            but they are funding opportunities and they already have their own folder
#            at /api/v2/funding/*. Adding them here would create a second source of
#            truth for the same fact, which is what the union was built to avoid.
#
#   EU       EXCLUDED as a body, because it is not one. 33 rows whose `institution` is
#            the generic literal 'EU' with source_key EC / REGIO / ENV, i.e. Commission
#            news mislabelled at ingest. The fix is to normalise the label to
#            COMMISSION in the ingest, not to publish a body called "EU". Filed.
#
# CODE NORMALISATION, before anyone extends this dict: the two stores punctuate body
# codes differently. eu_news_items writes EULISA and EU-OSHA where economy_items writes
# eu_lisa and eu_osha, so a naive upper() comparison reports "zero economy news rows"
# for a body that has 55. That produced two false positives when this list was first
# measured. Compare on the code with '-' and '_' stripped before trusting the invariant.
_INSTITUTIONAL_NEWS = {
    # The first four, admitted 25 Aug and 8 Sep 2026 under the per-body rule.
    "commission": "COMMISSION",
    "parliament": "EP",
    "council": "COUNCIL",
    "fra": "FRA",
    # Every other official body in eu_news_items, admitted 15 Sep 2026 under the per-URL
    # rule. Codes follow economy_bodies, which punctuates differently (EU-OSHA -> eu_osha,
    # EULISA -> eu_lisa). A body whose items are all in economy_items already (CEDEFOP
    # 88/88, CJEU 110/110) adds nothing and costs nothing: the dedup removes every row.
    "eeas": "EEAS", "eea": "EEA", "eesc": "EESC", "eib": "EIB", "cjeu": "CJEU",
    "ecb": "ECB", "cedefop": "CEDEFOP", "easa": "EASA", "eit": "EIT",
    "europol": "EUROPOL", "cor": "COR", "eiopa": "EIOPA", "esma": "ESMA",
    "eppo": "EPPO", "frontex": "FRONTEX", "eba": "EBA", "euda": "EUDA",
    "eurojust": "EUROJUST", "eu_osha": "EU-OSHA", "amla": "AMLA", "eige": "EIGE",
    "ema": "EMA", "eu_lisa": "EULISA", "enisa": "ENISA", "eca": "ECA",
    "euipo": "EUIPO", "ombudsman": "OMBUDSMAN", "srb": "SRB", "acer": "ACER",
    "efca": "EFCA", "euaa": "EUAA", "cepol": "CEPOL", "ecdc": "ECDC",
    "edps": "EDPS", "emsa": "EMSA", "efsa": "EFSA", "berec": "BEREC",
    "etf": "ETF", "cpvo": "CPVO", "ela": "ELA", "cdt": "CDT", "echa": "ECHA",
    "euspa": "EUSPA", "era": "ERA",
}

# eu_news_items stores that are NOT official news and must never be unioned in (see the
# 8 September reasons above). Named so a test can assert they stay out.
_EXCLUDED_EU_NEWS_INSTITUTIONS = ("OUTLET", "FUNDING", "EU")

# eu_news_items uses its own item_type vocabulary; map it onto the v2 contract
# (`news` | `press_release` | `publication`). 'publication' and 'report' became a third
# kind on 29 Sep 2026 -- they were in the stock all along and served by nothing. 'campaign'
# stays excluded: a campaign hub is a landing page, not a document.
# 'statement' and 'speech' ARE news -- this module's docstring has always said so -- but
# were missing from the list, which dropped the EEAS's 303 statements and 85 speeches
# (15 Sep 2026). 'oped' stays out: an opinion piece is not in the documented contract.
# 'report' maps to publication alongside 'publication' itself: the scraper's own rule
# has always classed report/study/factsheet as a publication, so the 68 rows stored as
# 'report' are legacy stock of the same thing, not a separate kind.
#
# The kind is now READ, not derived: migration 254 gave both tables a `news_kind`
# column that is set once at insert and frozen by a trigger, because a client keys its
# own documents on the kind we serve and an item that moves between kinds leaves them a
# duplicate that nothing deletes. Deriving it per request meant any of the ten writers
# of item_type could move it. The mapping itself lives in brubru_news_kind_of() and is
# applied at write time; this expression only reads the result.
_EU_NEWS_KIND_SQL = "n.news_kind"
# The eu_news_items item_types that map into the feed. Since migration 254 this is no
# longer a request filter -- membership is the pinned `news_kind` -- but it is still the
# vocabulary that migration's backfill and brubru_news_kind_of() work from, so the two
# must stay identical.
_EU_NEWS_SOURCE_TYPES = ["news", "press", "story", "statement", "speech",
                         "publication", "report"]

# An institutional row is served only if the agency half does not already serve its URL.
# The item_type predicate is LITERAL on purpose: the index is partial on exactly this
# predicate, and a bound parameter would not let the planner prove the match (the index is
# ix_economy_items_news_url_key_v2, migration 252: keep the two lists identical). It covers
# ALL THREE agency kinds whatever `kind` the caller asked for, so a row is either served
# once or not at all and `kind=all` stays the sum of the three.
# news_url_key() drops the query string, which is where some EU sites keep the
# article's identity (chips-ju.europa.eu/NewsDetails?id=... collapses ten articles onto
# one key), so on its own it suppressed institutional rows that were not twins. It stays
# as the INDEXED prefilter and exactness rides on top: only 2 suppressions in the corpus
# depended on the query being stripped. See migration 255.
_DEDUP_SQL = (
    "NOT EXISTS (SELECT 1 FROM economy_items e "
    "WHERE e.news_kind IS NOT NULL "
    "AND public.news_url_key(e.public_url) = public.news_url_key(n.source_url) "
    "AND public.news_url_key_exact(e.public_url) = public.news_url_key_exact(n.source_url))"
)

# Both halves must expose the SAME column types for UNION ALL, and the two id
# spaces are different types: economy_items.id is an integer, eu_news_items.id is
# a UUID. They are therefore unioned as TEXT and converted back on the way out by
# `_coerce_id`, so an agency item still serialises as the integer callers already
# depend on. (A first cut negated the id to disambiguate, which cannot work on a
# UUID -- `operator does not exist: - uuid`.)
_ECONOMY_COLS = ("id::text AS id, body_code, news_kind AS item_type, title, summary, "
                 "public_url, document_date, creation_date, fetched_at, "
                 "coalesce(updated_at, fetched_at, creation_date) AS updated_at, "
                 "body_txt, body_html")
# include_body=false: the same shape without the texts, which the database would otherwise send
# and the list drop (17 Oct 2026, Supabase egress over quota).
_NO_BODY = "NULL::text AS body_txt, NULL::text AS body_html"


def _coerce_id(raw):
    """Digits -> int (agency item); anything else -> str (institutional UUID)."""
    txt = str(raw)
    return int(txt) if txt.isdigit() else txt


def _institutional_sql(codes, kinds, since, until, q, updated_from=None, updated_to=None, with_body=True,
                       db=None):
    """Projection of eu_news_items onto the economy_items news shape.

    Returns (sql, params), or (None, {}) when the requested scope excludes all
    three institutions -- in which case the caller skips the union entirely.
    """
    wanted = {c: inst for c, inst in _INSTITUTIONAL_NEWS.items()
              if codes is None or c in codes}
    if not wanted:
        return None, {}

    # Built from the mapping, so the dict above stays the single source of truth.
    case_body = "CASE n.institution " + " ".join(
        f"WHEN '{inst}' THEN '{code}'" for code, inst in wanted.items()
    ) + " END"

    # Membership of the feed is the pinned kind, not item_type. Filtering on item_type
    # as well would undo the pin: a row whose internal type was later corrected to
    # something outside the list would silently leave the feed, which is the same
    # disappearance a client sees as a deleted document.
    where = ["n.institution = ANY(:i_insts)",
             f"({_EU_NEWS_KIND_SQL}) = ANY(:i_kinds)", _dedup_sql(db)]
    params = {"i_insts": list(wanted.values()),
              "i_kinds": list(kinds)}

    # 883 rows across 17 bodies carry news_date IS NULL for every row they have.
    # COALESCE to created_at keeps them visible and orderable -- the same fix
    # api/eu_news.py made on 19 Aug 2026 -- instead of dropping them silently.
    date_expr = "COALESCE(n.news_date::timestamptz, n.created_at)"
    if since:
        where.append(f"{date_expr} >= :i_since"); params["i_since"] = since
    if until:
        # Whole day inclusive, as in _build_where: an undated item falls back to
        # created_at, a timestamp, which `<= :i_until` excluded on its own day.
        where.append(f"{date_expr} < CAST(:i_until AS date) + 1"); params["i_until"] = until
    if q:
        # eu_news_items has no tsvector column, so this is ILIKE rather than
        # the FTS the economy half uses. Deliberately not silent about it: see
        # the `search_mode` note in the endpoint description.
        where.append(like_all_words(q, ["n.title", "coalesce(n.summary,'')"], params, "i_q"))
    # The change window, matching the economy half. Both halves must apply it or the
    # union would serve a filtered agency feed beside an unfiltered institutional one,
    # which reads as "the filter half-works" and is harder to spot than no filter.
    if updated_from:
        where.append("coalesce(n.updated_at, n.fetched_at, n.created_at) >= :i_updated_from")
        params["i_updated_from"] = updated_from
    if updated_to:
        where.append("coalesce(n.updated_at, n.fetched_at, n.created_at) <= :i_updated_to")
        params["i_updated_to"] = updated_to

    sql = (
        f"SELECT n.id::text AS id, {case_body} AS body_code, "
        f"{_EU_NEWS_KIND_SQL} AS item_type, n.title, n.summary, "
        # The publisher's date, or NULL. NOT `date_expr`, which is for filtering only.
        #
        # Until 11 Sep 2026 this projected COALESCE(news_date, created_at) AS
        # document_date. Two consequences, both silent: /news/latest counts
        # `document_date IS NULL` over this union, so it reported 13 undated items
        # while eu_news_items held hundreds; and /news/all handed callers Brubru's
        # INGEST time as the item's published date (131 of 460 undated rows that day).
        # The economy half has always done this right: `_build_where` and `_DATE_SORT`
        # fall back to creation_date to FILTER and SORT, and the payload reports
        # document_date exactly as stored. The outer ORDER BY applies `_DATE_SORT` to
        # both halves, and creation_date here IS created_at, so ordering is unchanged.
        f"n.source_url AS public_url, n.news_date::timestamptz AS document_date, "
        "n.created_at AS creation_date, "
        # The real last-fetch anchor, added by migration 229 and stamped by all four
        # writers on every SIGHTING -- including rows they leave unchanged, which is
        # the case `scraped_at` could never cover (it is `default=` only, so
        # first-seen, and the upserts return "skipped" without touching the row).
        #
        # Until 9 Sep 2026 this projected NULL, which was honest but useless: the
        # institutional half could only ever read `fetch_time_unknown`, so when
        # Council news went 70 days without a row the endpoint could not say whether
        # that was our cron or the Council's silence. It was our cron.
        #
        # Still NULL on rows no sync has touched since the migration -- deliberately
        # not backfilled, because inventing a fetch time would fabricate the reading
        # this column exists to make trustworthy. `_classify` maps NULL to
        # `fetch_time_unknown`, never to `not_fetched`.
        "n.fetched_at AS fetched_at, "
        # The change signal, so both halves of the union project the same shape
        # and row_updated() can read it off either.
        "coalesce(n.updated_at, n.fetched_at, n.created_at) AS updated_at, "
        # Migration 228 gave eu_news_items real body columns, composed by
        # scripts/backfill_eu_news_bodies.py from the title, summary, institution,
        # date and source link. Before that this served `summary AS body_txt` and a
        # hardcoded NULL body_html, so two of the five mandatory datapoints were
        # absent from this whole half of the corpus: body_html NULL on 100% of
        # 10,143 rows, body_txt empty on 29%.
        #
        # coalesce back to `summary` because a row written by the ingest pipeline
        # since the last backfill run has body_source IS NULL, and serving the
        # summary beats serving nothing. TODO: compose on write in the eu_news
        # ingest so the fallback stops being reachable.
        + ("coalesce(n.body_txt, n.summary) AS body_txt, n.body_html " if with_body else _NO_BODY + " ")
        # the institutional store marks nothing removed or replaced; the union needs the two columns
        + (", CAST(NULL AS timestamptz) AS removed_at, CAST(NULL AS bigint) AS superseded_by " if db is not None else "")
        + f"FROM eu_news_items n WHERE {' AND '.join(where)}"
    )
    return sql, params


def _news_source_sql(codes, kinds, since, until, q, updated_from=None, updated_to=None, with_body=True,
                     db=None, include_removed=False):
    """The full news corpus: agencies (economy_items) + institutions (eu_news_items)."""
    clause, params = _build_where(codes, kinds, since, until, q, updated_from, updated_to)
    cols = _ECONOMY_COLS if with_body else _ECONOMY_COLS.replace("body_txt, body_html", _NO_BODY)
    if db is not None:
        cols += removal_cols(db)
        clause += "".join(f" AND {c}" for c in live_where(db, include_removed=include_removed))
    econ = f"SELECT {cols} FROM economy_items WHERE {clause}"
    inst_sql, inst_params = _institutional_sql(codes, kinds, since, until, q, updated_from, updated_to, with_body,
                                               db=db)
    if inst_sql is None:
        return f"({econ})", params
    return f"({econ} UNION ALL {inst_sql})", {**params, **inst_params}


# The Commission presscorner template leaks a placeholder into its text
# ("<@rel_link@>", 154 stored rows on 5 Oct 2026). Stripped on the way out so a
# re-scrape cannot bring it back.
_TEMPLATE_MARKER = re.compile(r"(?:<|&lt;)@[a-z_]+@(?:>|&gt;)")
_SHARE_LINK = re.compile(r'(?is)<a\b[^>]*href="[^"]*(?:facebook\.com/shar|x\.com/intent|twitter\.com/(?:intent|share)'
                         r'|linkedin\.com/share|api\.whatsapp\.com/send|bsky\.app/intent|reddit\.com/submit)[^"]*"[^>]*>.*?</a>')
_FILE_LINK_STUB = re.compile(r'^\s*<p>(?:PDF document|Document): <a href="[^"]*">[^<]*</a></p>\s*$')


def _news_body(r, body_name):
    """(body_txt, body_html), never null (Victor's rule, 5 Oct 2026).

    The stored text wins; a missing HTML form is marked up from it. An item with no
    text at all (324 agency news and ~1,000 publications on 5 Oct) is composed from
    its own title, summary, publisher, date and source link, inventing nothing.
    """
    stored_html = getattr(r, "body_html", None)
    if stored_html and _FILE_LINK_STUB.match(stored_html) and (getattr(r, "body_txt", None) or "").strip():
        # A PDF item stores a link as its HTML ("<p>PDF document: <a ...>") and the PDF's
        # text in body_txt: 169 Court of Justice press releases and ~1,400 agency
        # publications. Served as the text in paragraphs, as every PDF row is (2 Oct 2026).
        stored_html = body_from_pdf_text(r.body_txt)[0]
    html, txt, _ = body_from_html_or_text(stored_html or getattr(r, "body_txt", None))
    stored_txt = (getattr(r, "body_txt", None) or "").strip()
    if stored_txt and len(stored_txt) > 500 and len((txt or "").strip()) < len(stored_txt) // 5:
        # HTML that holds almost nothing of the text ("<p>&lt;body&gt;</p>" on EDA items,
        # a link card): marked up from the text instead (16 Oct 2026).
        html, txt, _ = body_from_html_or_text(stored_txt)
    if txt and txt.strip():
        if not html:
            html = body_from_html_or_text(txt)[0]
        body_txt = getattr(r, "body_txt", None) or txt
        # Cheap on the way out (lines and regexes, no parser): share-menu lines and active
        # markup still stored on some agency rows (16 Oct 2026).
        return (clean_text(_TEMPLATE_MARKER.sub("", body_txt)),
                strip_active_html(_SHARE_LINK.sub("", _TEMPLATE_MARKER.sub("", html))))
    d = r.document_date
    html, txt, _ = compose_html_from_sections([
        ("Title", r.title),
        ("Summary", _strip_html_to_text(r.summary) if looks_like_html(r.summary) else r.summary),
        ("Published by", body_name),
        ("Date", d.strftime("%d %B %Y") if d else None),
        ("Source", r.public_url),
    ])
    return txt, html


def _to_item(r, names, *, with_body):
    body_txt, body_html = _news_body(r, names.get(r.body_code)) if with_body else (None, None)
    return NewsItem(
        id=_coerce_id(r.id), body_code=r.body_code, body_name=names.get(r.body_code),
        families=families_for_body(r.body_code), kind=r.item_type, title=r.title, summary=plain_summary(r.summary),
        public_url=r.public_url, document_date=r.document_date, creation_date=r.creation_date,
        updated_date=row_updated(r),
        body_txt=body_txt, body_html=body_html,
        removed_date=getattr(r, "removed_at", None), superseded_by=getattr(r, "superseded_by", None),
    )


class NewsDirectory(BaseModel):
    total_items: int
    news: int
    press_releases: int
    publications: int
    bodies_with_news: int
    families: int
    earliest: Optional[datetime] = None
    latest: Optional[datetime] = None


@router.get("", response_model=NewsDirectory, tags=["v2-news"],
            summary="News folder directory — every EU body's news, aggregated",
            description=(
                "**What it does**\nOne-call overview of the cross-body news feed: totals by kind, bodies "
                "and policy families covered, and the date span.\n\n**When to use it**\nBefore querying, "
                "to see the shape of what is there.\n\n**Input**\nNo parameters.\n\n**Try it**\n```\n"
                "GET /api/v2/news\n```\n\n**You get back**\nA summary object. Then call `/api/v2/news/all`, "
                "`/api/v2/news/bodies`, or `/api/v2/news/{id}`.\n\n**Data freshness**\nLive, across both news stores."))
async def directory(request: Request, db: Session = Depends(get_db),
                    user: User = Depends(api_user_with_rate_limit)):
    src, src_params = _news_source_sql(None, _NEWS_TYPES, None, None, None, db=db)
    row = db.execute(text(
        "SELECT count(*) total, count(*) FILTER (WHERE item_type='news') n, "
        "count(*) FILTER (WHERE item_type='press_release') pr, "
        "count(*) FILTER (WHERE item_type='publication') pub, "
        "count(distinct body_code) bodies, min(document_date) lo, max(document_date) hi "
        f"FROM {src} u"), src_params).fetchone()
    return NewsDirectory(total_items=row.total, news=row.n, press_releases=row.pr,
                         publications=row.pub,
                         bodies_with_news=row.bodies, families=len(FAMILIES),
                         earliest=row.lo, latest=row.hi)


@router.get("/all", response_model=PaginatedResponse[NewsItem], tags=["v2-news"],
            summary="All news, all bodies (pick your scope)",
            description=(
                "**What it does**\nThe unified news feed across every EU body, newest first. 'News' "
                "bundles latest news, press releases, stories, speeches and statements.\n\n**When to use "
                "it**\nOne call for 'all news from the bodies I care about'. Scope with `body` "
                "(comma-separated codes) and/or `family` (a Brubru policy family); omit both for every "
                "body.\n\n**Input**\n`body`, `family`, `kind` (news | press_release | publication | all), `from` / `to` "
                "(YYYY-MM-DD), `days` (shorthand for the last N days; ignored when `from` is given), "
                "`q` (free text), `order` (recent | oldest | title), `page`, `limit` (max "
                "100), `updated_from` / `updated_to` (only what changed in that window) and `include_removed` "
                "(default false: an item its source no longer publishes, or one another item has replaced, is "
                "left out; true lists it, marked).\n\n**Try it**\n```\nGET /api/v2/news/all?days=3\n"
                "GET /api/v2/news/all?family=finance-economy&order=recent\n"
                "GET /api/v2/news/all?body=commission,ecb&q=inflation\n"
                "GET /api/v2/news/all?updated_from=2026-12-01T00:00:00Z&include_removed=true\n```\n\n**You get back**\nA paginated "
                "envelope. Each item carries the 5 datapoints. `document_date` is the date the publisher states and is **null when it states none**; such items are still found by `from` / `to` / `days` and ordered, by `creation_date` (when Brubru captured them). **`body_txt` / `body_html` are returned on every item by default**; pass `include_body=false` for a light list of titles and dates only. (Until 1 October 2026 they were null unless `include_body=true` was passed, which broke the five-datapoint contract and was reported by a subscriber who read the list and found the text missing while the source had it.) Agency items carry the full scraped article; items from the institutional news store (Commission, Parliament, Council, EEAS and other bodies' own newsrooms) carry the article read from the institution's own page, three times a day; an item whose page could not be read yet (the Council's site challenges automated readers) carries the title, summary and link until it is. Each item also carries body_code, body_name, the policy families and kind. `published_from` / `published_to` echo the date window actually applied, so you can confirm your filter took effect. With `include_removed=true`, a marked item also carries `removed_date` (the day Brubru found it gone from its source) or `superseded_by` (the id of the item that replaces it). To keep a copy in step, pull `updated_from` with `include_removed=true` and drop or swap what comes back marked.\n\n**Coverage**\nThe Commission's press corner is held in full from 15 July 2024 (press releases, statements, speeches, daily news). The other newsrooms are read from their RSS feeds, which carry only recent items: Parliament, Council, EEAS, the Court of Justice and the EIB are held in full from late May 2026 and only in part before. Read `coverage_note` and `coverage_complete` in the envelope."
                "\n\n**Data freshness**\nLive. Agency news comes from Brubru's economy store; the Commission, Parliament, Council, EEAS and 44 other bodies' own newsroom items are unioned in from the institutional news store, so this feed covers both; an article held in both stores is served once, from the economy store, which carries the full article. Agency items keep their INTEGER `id`; institutional items carry a UUID STRING `id`. Either way, pass the id you were given through to `/api/v2/news/{id}` unchanged. Note `q` is full-text over the agency half and a substring match over the institutional half."))
async def list_news(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(api_user_with_rate_limit),
    body: Optional[str] = Query(None, description="Comma-separated body codes (e.g. commission,ecb,cedefop)."),
    family: Optional[str] = Query(None, description="Comma-separated Brubru policy family slugs (see /api/v2/news/bodies)."),
    kind: str = Query("all", description="news | press_release | publication | all."),
    from_: Optional[date] = Query(None, alias="from", description="Only items on/after this date (YYYY-MM-DD)."),
    to: Optional[date] = Query(None, description="Only items on/before this date (YYYY-MM-DD)."),
    days: Optional[int] = Query(None, ge=1, le=3650, description="Shorthand for a recent window: only items from the last N days. Ignored if `from` is given."),
    # See the note in api/v2/economy_endpoints.py: v2 is split between `since`/`until`
    # (332 operations) and `from`/`to` (the cross-body aggregators). An unknown query
    # param is dropped SILENTLY with HTTP 200, so accept both spellings here too.
    since: Optional[date] = Query(None, alias="since", include_in_schema=False),
    until: Optional[date] = Query(None, alias="until", include_in_schema=False),
    q: Optional[str] = Query(None, description="Free-text search over title, summary and body."),
    # The CHANGE window, for incremental sync. Reported by GovClipping on 1 October
    # 2026: they passed updated_from/updated_to, the parameters were not declared, and
    # FastAPI drops an unknown query param silently with HTTP 200 -- so a window in the
    # year 2030 returned all 25,087 rows and every run re-pulled the whole corpus
    # believing it was a delta. This is the FOURTH silent-drop on this one endpoint
    # (`days` until 28 July 2026, `since`/`until` until 8 September 2026).
    updated_from: Optional[datetime] = Query(
        None, description="Only items whose record changed on/after this timestamp (incremental sync)."),
    updated_to: Optional[UpperBoundDatetime] = Query(
        None, description="Only items whose record changed on/before this timestamp."),
    updated_end: Optional[UpperBoundDatetime] = Query(
        None, description="Older name of `updated_to`, kept for existing integrations.", include_in_schema=False),
    order: str = Query("recent", description="recent | oldest | title."),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    include_body: bool = Query(
        True,
        description=(
            "Return `body_txt` / `body_html` on every item. ON by default: both are "
            "part of the five datapoints every item is contracted to carry, so a list "
            "that nulls them does not meet the contract. Pass `include_body=false` for "
            "a light list when you only need titles and dates."
        ),
    ),
    include_removed: bool = Query(False, description=INCLUDE_REMOVED_DOC),
):
    if kind not in _KINDS:
        raise HTTPException(400, f"kind must be one of {sorted(_KINDS)}")
    if order not in _ORDERS:
        raise HTTPException(400, f"order must be one of {sorted(_ORDERS)}")
    # `days` is the window callers reach for first, and it silently did nothing
    # until 28 July 2026: it was never declared, so FastAPI dropped it and the
    # caller got the whole 11,900-item corpus back believing it was filtered.
    # An explicit `from` always wins, so existing callers are unaffected.
    # Accept the house `since`/`until` spelling as an alias. An explicit `from`/`to`
    # still wins, so no existing caller changes behaviour. This is the THIRD instance
    # of the silent-drop bug on this one endpoint: `days` had it until 28 July 2026,
    # `since`/`until` had it until 8 September 2026. See fix #2 in the same session
    # (reject unknown query params) for the systemic answer.
    if from_ is None and since is not None:
        from_ = since
    if to is None and until is not None:
        to = until
    if from_ is None and days is not None:
        from_ = date.today() - timedelta(days=days)
    # Same alias rule as updated_to elsewhere in v1/v2: conflicting upper bounds are a
    # caller error worth saying out loud, not something to silently pick a winner from.
    if updated_end and updated_to and updated_end != updated_to:
        raise HTTPException(
            400, f"Conflicting upper-bound parameters: updated_to={updated_to} and updated_end={updated_end}.")
    if updated_end and not updated_to:
        updated_to = updated_end
    kinds = _NEWS_TYPES if kind == "all" else [kind]
    if unknown_families(family):
        raise HTTPException(400, f"family must be one of {sorted(FAMILIES)}")
    codes = _resolve_scope(body, family)
    # Agencies (economy_items) UNION institutions (eu_news_items) -- see
    # _INSTITUTIONAL_NEWS. Before 25 Aug 2026 this read economy_items alone and
    # could not return a single Commission, Parliament or Council item.
    src, params = _news_source_sql(codes, kinds, from_, to, q, updated_from, updated_to, with_body=include_body,
                                   db=db, include_removed=include_removed is True)
    total = db.execute(text(f"SELECT count(*) FROM {src} u"), params).scalar() or 0
    params2 = {**params, "limit": limit, "offset": (page - 1) * limit}
    # Newest first, but a search shows what has the words in its title before what only mentions them.
    ordering = f"{title_first(q, params2)}, {_ORDERS[order]}" if q and order == "recent" else _ORDERS[order]
    rows = db.execute(text(
        f"SELECT * FROM {src} u ORDER BY {ordering} LIMIT :limit OFFSET :offset"),
        params2).fetchall()
    names = _body_names(db)
    # Report the window that was actually applied. These envelope fields existed
    # but were never populated here, so every response claimed a null date range
    # regardless of the filter in force.
    # What the corpus holds (15 Oct 2026): a window reaching back before the newsrooms'
    # RSS history is not complete, and the envelope says so instead of claiming it is.
    complete = from_ is not None and from_ >= _FULL_NEWSROOMS_FROM
    return build_envelope(
        [_to_item(r, names, with_body=include_body) for r in rows], total, page, limit,
        published_from=from_, published_to=to,
        updated_from=updated_from, updated_to=updated_to,
        coverage_complete=complete,
        coverage_note=None if complete else _COVERAGE_NOTE,
    )


@router.get("/ft-portal", response_model=PaginatedResponse[NewsItem], tags=["v2-news"],
            summary="EU Funding & Tenders Portal news",
            description=(
                "**What it does**\nThe news the EU Funding & Tenders Portal publishes (calls opening, programme "
                "updates, info days, results), read daily from the portal's own news index: `/api/v2/news/all` "
                "with `body=ftportal`, in the same shape as every other news item. News, not calls: an item "
                "carries no deadline or status (the calls themselves are at `/api/v2/funding/ft-calls-for-proposals`).\n\n"
                "**When to use it**\nTo follow what the portal announces, beside the other EU newsrooms, without "
                "knowing its body code. Until 29 Oct 2026 these items were served at `/api/v2/funding/ft-news` only "
                "(a funding list's shape); that route still answers, as a legacy route.\n\n"
                "**Input**\n`kind` (news | press_release | publication | all), `from` / `to` (YYYY-MM-DD), `days` "
                "(the last N days), `q` (free text), `updated_from` / `updated_to` (incremental sync), `order` "
                "(recent | oldest | title), `page`, `limit` (default 20, max 100), `include_body` (default true).\n\n"
                "**Try it**\n```\nGET /api/v2/news/ft-portal?days=30\nGET /api/v2/news/ft-portal?q=info%20day\n```\n\n"
                "**You get back**\nA paginated envelope of NewsItem: `id`, `self` (`/api/v2/news/{id}`), `body_code` "
                "(`ftportal`), `body_name`, `families` (`funding`), `kind`, `title`, `summary`, `public_url` (the "
                "article on the portal), `body_txt` / `body_html` (the article), `document_date`, `creation_date`, "
                "`updated_date`.\n\n**Data freshness**\nDaily, from the portal's news index (SEDIA-NEWS)."))
async def list_ft_portal_news(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(api_user_with_rate_limit),
    kind: str = Query("all", description="news | press_release | publication | all."),
    from_: Optional[date] = Query(None, alias="from", description="Only items on/after this date (YYYY-MM-DD)."),
    to: Optional[date] = Query(None, description="Only items on/before this date (YYYY-MM-DD)."),
    days: Optional[int] = Query(None, ge=1, le=3650, description="Shorthand for a recent window: only items from the last N days. Ignored if `from` is given."),
    since: Optional[date] = Query(None, alias="since", include_in_schema=False),
    until: Optional[date] = Query(None, alias="until", include_in_schema=False),
    q: Optional[str] = Query(None, description="Free-text search over title, summary and body."),
    updated_from: Optional[datetime] = Query(None, description="Only items whose record changed on/after this timestamp (incremental sync)."),
    updated_to: Optional[UpperBoundDatetime] = Query(None, description="Only items whose record changed on/before this timestamp."),
    updated_end: Optional[UpperBoundDatetime] = Query(None, description="Alias of updated_to.", include_in_schema=False),
    order: str = Query("recent", description="recent | oldest | title."),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    include_body: bool = Query(True, description="Return `body_txt` / `body_html` on every item (default true)."),
    include_removed: bool = Query(False, description=INCLUDE_REMOVED_DOC),
):
    """/news/all with body=ftportal (Phase 3, proposal of 23 Oct 2026 §2). Every argument is passed: a
    route function called directly binds its Query default for any argument left out."""
    return await list_news(request=request, db=db, user=user, body="ftportal", family=None, kind=kind,
                           from_=from_, to=to, days=days, since=since, until=until, q=q,
                           updated_from=updated_from, updated_to=updated_to, updated_end=updated_end,
                           order=order, page=page, limit=limit, include_body=include_body,
                           include_removed=include_removed)


_FULL_NEWSROOMS_FROM = date(2026, 5, 26)
_COVERAGE_NOTE = (
    "The Commission's press corner is held in full from 15 July 2024. Parliament, Council, "
    "EEAS, Court of Justice and EIB newsrooms are read from their RSS feeds and held in full "
    "from 26 May 2026, only in part before. An empty or thin result before that date is a gap "
    "in this corpus, not silence from the institution.")


@router.get("/latest", response_model=dict, tags=["v2-news"],
            summary="How fresh is the news data?",
            description=(
                "**What it does**\nReports the newest ingested news date, overall and per body, so you "
                "can tell whether the feed is current before you trust an empty result.\n\n"
                "**When to use it**\nWhen a date-filtered query on `/api/v2/news/all` comes back empty. "
                "An empty window plus a stale `latest_date` here means the ingestion is behind, not that "
                "nothing happened.\n\n**Input**\n`stale_after_days` (optional, default 3) - how many days "
                "old the newest item may be before this endpoint reports `stale: true`.\n\n**Try it**\n"
                "```\nGET /api/v2/news/latest\n```\n\n**You get back**\n`latest_date`, `age_days`, "
                "`stale`, `total_items`, `future_dated_items`, the estate counts `bodies_total` / "
                "`bodies_fresh` / `bodies_stale` / `bodies_undated`, plus "
                "`bodies_with_undated_items` and `undated_items_total` (a body with SOME "
                "undated items is not counted by `bodies_undated`, which is a state, so use "
                "these two to see the whole date gap), `by_body_truncated` (always "
                "false), and `by_body`: EVERY body, stalest first, never truncated. Each body "
                "carries `latest_date` + `age_days` (its newest published item), `last_fetched` "
                "+ `fetch_age_days` (when the cron last read the body: its newest item's `fetched_at`, or the feed's last read if later), "
                "`first_seen` (when its newest item was first captured), `undated_items`, a "
                "three-state `state` (fresh | stale | undated) and `likely_cause`.\n\n"
                "The two dates are the point, and `likely_cause` says WHOSE problem it is: "
                "`not_fetched` means the cron is not reaching the body (ours to fix); "
                "`undated_items` means it fetches fine but the items carry no date (ours to fix); "
                "`publisher_quiet` means it fetches fine, the dates are fine, and the SOURCE has "
                "simply published nothing newer (not a defect); `fetch_time_unknown` means the store "
                "behind that body records no last-fetch time, so no verdict is possible. A quiet "
                "agency must not be reported as a broken scraper: read `fetch_age_days` before "
                "debugging anything.\n\n`stale_after_days` (default 3) governs the CORPUS "
                "verdict; `body_stale_after_days` (default 30) governs the per-body one. They are "
                "deliberately different: 3 days answers 'is the feed current', 30 answers 'is this "
                "body broken', and many EU agencies publish monthly.\n\n**Data freshness**\nLive."))
def latest_news(request: Request,
                      stale_after_days: int = Query(
                          3, ge=1, le=60,
                          description="Age in days beyond which the CORPUS is reported as stale."),
                      body_stale_after_days: int = Query(
                          30, ge=1, le=365,
                          description=(
                              "Age in days beyond which an INDIVIDUAL body is reported as stale. "
                              "Separate from stale_after_days, and much longer, because the two ask "
                              "different questions: 3 days is right for 'is the whole feed current' "
                              "and wrong for 'is this agency broken', since plenty of EU agencies "
                              "publish monthly. Measured in production on 8 September 2026: at 3 days 57 "
                              "of 78 bodies read as stale, at 30 days 18 do, and 18 is the real "
                              "number. A check that cries wolf on 73% of the estate gets ignored. "
                              "Those counts move daily, so treat them as the reason for the default, "
                              "not as a current reading.")),
                      db: Session = Depends(get_db),
                      user: User = Depends(api_user_with_rate_limit)):
    """Freshness probe for the cross-body news feed.

    Declared BEFORE `/{item_id}` on purpose: FastAPI matches routes in
    declaration order, so a literal path registered after the int-typed
    parameter route would be swallowed by it. Until 5 Aug 2026 this endpoint
    did not exist at all, and `GET /api/v2/news/latest` fell through to
    `/{item_id}`, returning a Pydantic int-parsing error. The /news skill
    documents this path as its staleness guard, so the guard was unusable.
    """
    def _as_date(v):
        """economy_items.document_date is timestamptz, so max() hands back a
        datetime. Subtracting that from date.today() raises TypeError, which is
        how the first cut of this endpoint 500'd in production on 5 Aug 2026."""
        return v.date() if isinstance(v, datetime) else v

    # The freshness anchor must IGNORE future-dated rows. Many bodies publish
    # calls for expression of interest, dynamic purchasing systems and research
    # projects whose scraped "date" is a DEADLINE or project end, not a
    # publication date -- on 17 Aug 2026 there were 1,486 such rows across 44
    # bodies, the furthest dated 2031. Taking a bare max() let one of them set
    # latest_date to a future day, making age_days negative and `stale` False
    # for ever. The guard reported a clean bill of health while ingestion had
    # been dead for four days. A monitoring check that cannot fail is worse
    # than no check, so the anchor is now the newest row that is not in the
    # future, and the bad rows are reported instead of silently swallowed.
    # Over the SAME union /all serves. Reading economy_items alone made this probe
    # report the agency feed's freshness while calling it the whole corpus -- and
    # `dpp_watch.py` independently read "commission 0 news rows" from it.
    src, src_params = _news_source_sql(None, _NEWS_TYPES, None, None, None, db=db)
    row = db.execute(text(
        "SELECT max(document_date) FILTER (WHERE document_date <= now()) AS latest, "
        "       count(*) AS n, "
        "       count(*) FILTER (WHERE document_date > now()) AS future_dated "
        f"FROM {src} u"), src_params).fetchone()
    latest = _as_date(row.latest) if row and row.latest else None
    age = (date.today() - latest).days if latest else None
    # EVERY body, stalest first, and NOT a LIMIT 10.
    #
    # This used to be `ORDER BY max(document_date) DESC LIMIT 10`, which returns the
    # ten FRESHEST bodies. It is the one truncation that cannot ever show a problem:
    # read alone the endpoint reported 0 stale bodies while 20 were over 30 days old,
    # and it hid 64 of 74 bodies with no marker saying so. Any monitoring built on it
    # was blind by construction. 77 bodies is a small payload; return all of them.
    #
    # `last_fetched` is the second anchor: `fetched_at`, NOT `creation_date`.
    #
    # CORRECTED 8 September 2026, same day this endpoint shipped. The first version
    # read `creation_date` and reported 17 bodies as `dead_fetcher`. That was wrong.
    # `scripts/sync_economy.py` upserts with
    #     creation_date = COALESCE(economy_items.creation_date, EXCLUDED.creation_date),
    #     fetched_at    = now()
    # so `creation_date` is FIRST-SEEN and deliberately preserved on conflict, while
    # `fetched_at` is the last time the cron touched the row. An old creation_date
    # therefore means "no NEW item has appeared since then", which is a statement
    # about the PUBLISHER, not about our scraper.
    #
    # Proved by running all 17 ingestors: 16 returned items (cert_eu 27, eismea 60,
    # f4e 157, eea 465, euaa 572) matching the stored row counts, and their
    # `fetched_at` was 0-16 days old. Only `esm` was genuinely broken. Labelling a
    # quiet agency "dead_fetcher" sends someone to debug a scraper that works.
    per_body = db.execute(text(
        "SELECT body_code, "
        "       max(document_date) FILTER (WHERE document_date <= now()) AS latest, "
        # The later of the newest row's fetched_at and the agency feed's own read
        # (economy_feed_reads, O237 9 Nov 2026): sync_economy no longer rewrites items that
        # did not change, so a quiet feed's rows keep their old fetched_at. Only feeds whose
        # item type is a news kind, the same rule that put their rows in this union.
        "       greatest(max(fetched_at), (SELECT max(r.scraped_at) FROM economy_feed_reads r "
        "                WHERE r.body_code = u.body_code "
        "                  AND brubru_news_kind_of('economy_items', r.item_type) IS NOT NULL)) AS last_fetched, "
        "       max(creation_date) AS first_seen, "
        "       count(*) AS n, "
        "       count(*) FILTER (WHERE document_date IS NULL) AS undated "
        f"FROM {src} u GROUP BY body_code "
        "ORDER BY max(document_date) FILTER (WHERE document_date <= now()) "
        "         ASC NULLS FIRST"),
        src_params).fetchall()
    names = _body_names(db)

    def _classify(r):
        """(state, age_days, fetch_age_days, likely_cause).

        Three states, never two: `undated` is not `stale` and must not be reported as
        if it were (feedback_zero_denominator_is_not_a_pass).

        The cause names say who has the problem, which the first version got wrong:
          not_fetched     the CRON has not reached this body -> ours to fix
          undated_items   fetched fine, items carry no date  -> ours to fix
          publisher_quiet fetched fine, dates fine, the SOURCE has published
                          nothing newer -> NOT a defect, do not send anyone to
                          debug a working scraper
        """
        latest_b = _as_date(r.latest) if r.latest else None
        fetched = _as_date(r.last_fetched) if r.last_fetched else None
        age_b = (date.today() - latest_b).days if latest_b else None
        fetch_age = (date.today() - fetched).days if fetched else None
        if latest_b is None:
            state = "undated"
        elif age_b is not None and age_b > body_stale_after_days:
            state = "stale"
        else:
            state = "fresh"
        cause = None
        if fetch_age is None:
            # UNKNOWN, not failing. The institutional half of the union carries no
            # last-fetch column at all, so claiming "not_fetched" here would invent
            # a defect -- the same error, in the other direction, as reading
            # creation_date as an ingestion anchor.
            if state != "fresh":
                cause = "fetch_time_unknown"
        elif fetch_age > body_stale_after_days:
            # The only cause that means OUR ingestion is failing.
            if state != "fresh":
                cause = "not_fetched"
        elif state == "undated":
            cause = "undated_items"
        elif state == "stale":
            cause = "publisher_quiet"
        return state, age_b, fetch_age, cause

    body_rows = []
    counts = {"fresh": 0, "stale": 0, "undated": 0}
    for r in per_body:
        state, age_b, fetch_age, cause = _classify(r)
        counts[state] += 1
        body_rows.append({
            "code": r.body_code, "name": names.get(r.body_code),
            "latest_date": (_as_date(r.latest).isoformat() if r.latest else None),
            "age_days": age_b,
            "last_fetched": (_as_date(r.last_fetched).isoformat() if r.last_fetched else None),
            "fetch_age_days": fetch_age,
            # first_seen is when the NEWEST row was first captured. Kept because it
            # answers "when did this body last publish something new", but it is NOT
            # the ingestion anchor -- reading it as one is what produced the false
            # "17 dead fetchers".
            "first_seen": (_as_date(r.first_seen).isoformat() if r.first_seen else None),
            "item_count": r.n, "undated_items": r.undated,
            "state": state, "likely_cause": cause,
        })
    return {
        "latest_date": latest.isoformat() if latest else None,
        "age_days": age,
        "stale": (age is None or age > stale_after_days),
        "stale_after_days": stale_after_days,
        # Echo BOTH thresholds: `stale` above is judged by the first,
        # every per-body `state`/`likely_cause` by the second. A verdict whose
        # threshold the caller cannot read is not a reproducible verdict.
        "body_stale_after_days": body_stale_after_days,
        "total_items": row.n if row else 0,
        # Non-zero means dates are being scraped from the wrong field somewhere.
        "future_dated_items": (row.future_dated if row else 0),
        # Estate-level counts, so a caller never has to derive them from a
        # truncated list. `stale` above is the CORPUS anchor (one fresh body keeps it
        # false); these are what tell you whether individual bodies are broken.
        "bodies_total": len(body_rows),
        "bodies_fresh": counts["fresh"],
        "bodies_stale": counts["stale"],
        # A STATE count: bodies where EVERY item lacks a date. It is not the number
        # of bodies with a date problem, and reading it as one understates the
        # estate badly -- measured 9 Sep 2026 it was 3 while 13 bodies held undated
        # rows and 126 of the 154 undated rows sat in bodies this count ignores,
        # because a body with 37 undated rows out of 249 is `stale` or `fresh`, not
        # `undated`, and its likely_cause names the publisher rather than the gap.
        "bodies_undated": counts["undated"],
        # The two counts the state figure cannot express. `undated_items` is already
        # on every by_body row; these save a consumer from summing it, and give a
        # monitor something to alert on that does not go quiet the moment a body
        # acquires its first dated item.
        "bodies_with_undated_items": sum(1 for b in body_rows if b["undated_items"]),
        "undated_items_total": sum(b["undated_items"] or 0 for b in body_rows),
        # False, always, and present so a consumer can assert on it. The previous
        # LIMIT 10 had no such marker, which is why it read as a complete estate.
        "by_body_truncated": False,
        # Every body, STALEST FIRST (was: the 10 freshest). The order changed
        # deliberately: a monitoring consumer needs the broken ones on top.
        "by_body": body_rows,
    }


@router.get("/bodies", response_model=dict, tags=["v2-news"],
            summary="Pick-list: bodies and policy families with news counts",
            description=(
                "**What it does**\nThe discovery endpoint for the `body` and `family` filters: every body "
                "with news (count + families) and every Brubru policy family (bodies + total count).\n\n"
                "**When to use it**\nTo build a picker, or to see what `family=` expands to.\n\n**Input**\n"
                "No parameters.\n\n**Try it**\n```\nGET /api/v2/news/bodies\n```\n\n**You get back**\n"
                "`{bodies: [...], families: [...]}`.\n\n**Data freshness**\nLive, across both news stores."))
def bodies_facet(request: Request, db: Session = Depends(get_db),
                       user: User = Depends(api_user_with_rate_limit)):
    # Same union: a body the picker cannot show is a body nobody can filter to.
    src, src_params = _news_source_sql(None, _NEWS_TYPES, None, None, None, db=db)
    rows = db.execute(text(
        f"SELECT body_code, count(*) n FROM {src} u GROUP BY body_code"),
        src_params).fetchall()
    by_body = {r.body_code: r.n for r in rows}
    names = _body_names(db)
    bodies = [NewsBody(code=c, name=names.get(c), families=families_for_body(c), item_count=n,
                       public_url=f"{_NEWS_FEED}?body={c}",
                       body_txt=_facet_body(names.get(c) or c, "its newsroom", n, f"({c})")[0],
                       body_html=_facet_body(names.get(c) or c, "its newsroom", n, f"({c})")[1])
              for c, n in sorted(by_body.items(), key=lambda kv: -kv[1])]
    fams = []
    for slug, f in FAMILIES.items():
        member = set(f["bodies"])
        n_items = sum(n for c, n in by_body.items() if c in member)
        fams.append(NewsFamily(slug=slug, label=f["label"], bodies=f["bodies"], item_count=n_items,
                               public_url=f"{_NEWS_FEED}?family={slug}",
                               body_txt=_facet_body(f["label"], "the bodies in this policy family", n_items, "")[0],
                               body_html=_facet_body(f["label"], "the bodies in this policy family", n_items, "")[1]))
    fams.sort(key=lambda x: -x.item_count)
    return {"bodies": [b.model_dump() for b in bodies], "families": [f.model_dump() for f in fams]}


@router.get("/{item_id}", response_model=NewsItem, tags=["v2-news"],
            summary="One news item (full text)",
            description=(
                "**What it does**\nReturns one news item in full, including `body_txt` / `body_html`.\n\n"
                "**When to use it**\nAfter finding an id on `/api/v2/news/all`.\n\n**Input**\n`item_id` — "
                "the Brubru item id from the list endpoint.\n\n**Try it**\n```\nGET /api/v2/news/12345\n```\n\n"
                "**You get back**\nA single item with the full 5-datapoint contract.\n\n**Data freshness**\n"
                "Live."))
def get_news(request: Request,
                   item_id: str = PathParam(..., description=(
                       "Brubru item id from the list endpoint: an integer for an item from "
                       "the agency store, a UUID for an item from the institutional news store.")),
                   db: Session = Depends(get_db),
                   user: User = Depends(api_user_with_rate_limit)):
    # `item_id` is typed str, not int, because the institutional half of the feed
    # is keyed by UUID. NOTE: `/latest` and `/bodies` are literal paths declared
    # BEFORE this route and are matched first -- that ordering was already
    # load-bearing when this was int-typed, and it is more so now that a string
    # id would happily match them. Do not move this route above them.
    # An id this API has ever served must keep resolving. A story held in both stores
    # is served by the agency half, so the institutional id it went out under earlier
    # stops resolving on its own the day the twin arrives -- 1,113 ids had been live
    # for more than a day, one of them for 99 days, and every one returned 404.
    # migration 255 records them; follow the alias before deciding an id is unknown.
    alias = db.execute(text(
        "SELECT canonical_id FROM news_id_alias WHERE alias_id = :i"),
        {"i": item_id}).scalar()
    if alias:
        item_id = alias

    if item_id.isdigit() and int(item_id) > PK_MAX:
        r = None  # no such key: a numeric comparison would scan the table without its index
    elif item_id.isdigit():
        r = db.execute(text(
            "SELECT id, body_code, news_kind AS item_type, title, summary, public_url, "
            f"body_txt, body_html, document_date, creation_date, updated_at{removal_cols(db)} FROM economy_items "
            "WHERE id = :id AND news_kind = ANY(:t)"),
            {"id": int(item_id), "t": _NEWS_TYPES}).fetchone()
    else:
        case_body = "CASE n.institution " + " ".join(
            f"WHEN '{inst}' THEN '{code}'" for code, inst in _INSTITUTIONAL_NEWS.items()
        ) + " END"
        try:
            r = db.execute(text(
                f"SELECT n.id::text AS id, {case_body} AS body_code, {_EU_NEWS_KIND_SQL} AS item_type, "
                "n.title, n.summary, n.source_url AS public_url, "
            # The SAME body columns as the list (_institutional_sql). This read
            # `summary` and a hardcoded NULL body_html, so one item showed a composed
            # body with include_body=true on /all and a bare summary here (found in the
            # 15 Sep 2026 audit). Migration 228 composed the body; serve it.
            "coalesce(n.body_txt, n.summary) AS body_txt, n.body_html, "
                # The publisher's date or NULL, never created_at: see _institutional_sql.
                "n.news_date::timestamptz AS document_date, "
                "n.created_at AS creation_date FROM eu_news_items n "
                # The same dedup as the list: an id the list never hands out must not
                # resolve here either, or one article has two ids.
                f"WHERE n.id = :id AND n.institution = ANY(:i) "
                f"AND n.news_kind IS NOT NULL AND {_dedup_sql(db)}"),
                {"id": item_id, "i": list(_INSTITUTIONAL_NEWS.values())}).fetchone()
        except Exception:
            # A malformed UUID is a bad id, not a server fault. Roll back so the
            # session stays usable, then fall through to the 404 below.
            db.rollback()
            r = None
    if r is None:
        raise HTTPException(404, f"No news item with id {item_id}")
    return _to_item(r, _body_names(db), with_body=True)
