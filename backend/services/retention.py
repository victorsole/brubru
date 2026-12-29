"""What Brubru no longer keeps: rows dated before 1 January 2019 that are no longer live.

Victor, 8 Dec 2026: "delete only the pre-2019 rows that are no longer live". A row dated before the
floor stays when it is still in effect or still valid today: a law in force, a protected name, an
agreement in force, a registered organisation, an open infringement case, a project that ended in
2019 or later, anything a user tracks, and any row with no date.

One rule per table, children before parents, so nothing is left to a silent ON DELETE CASCADE:
every row that goes is first exported by scripts/purge_before_2019.py. The same rules run daily, so
a scraper that reads its source's whole history again cannot bring the rows back for long.

Held back on purpose (not provably dead, or referenced by identifier from other tables): repealed
laws, state aid cases, EIB projects, registers inside economy_items (medicines, credit institutions,
trade marks, sanctions), delegated acts, datasets, budget commitments.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

FLOOR = "2019-01-01"
# A date before this is a placeholder or a parsing fault (1900-01-01, year 1003): such a row is undated, and stays.
EARLIEST = "1950-01-01"

# economy_items types that are events in time, never a standing register entry.
DATED_ITEM_TYPES = ("news", "event", "eic_event", "press_release", "publication", "supporting_analysis", "tender",
                    "eoi_call", "grant", "consultation", "jrc_study_document", "rasff_notification")


def expired_consultation(status, published=None, start=None, end=None) -> bool:
    """A consultation the rule on public_consultations would delete. A sweep must not INSERT one
    (Victor, 27 Dec 2026): until then each full sweep brought the deleted rows back as new."""
    days = [d.date() if isinstance(d, datetime) else d for d in (published, start, end)]
    published, start, end = days
    first = published or start or end
    last = end or published or start
    floor = date.fromisoformat(FLOOR)
    return (str(getattr(status, "value", status)).lower() == "closed" and first is not None
            and first < floor and last < floor)


def expired_item(item_type, published=None, deadline=None) -> bool:
    """An economy_items row the rule below would delete. A sweep must not INSERT one that is not
    held: until 27 Dec 2026 the whole-archive reads brought the deleted rows back as new each day."""
    days = [d.date() if isinstance(d, datetime) else d for d in (published, deadline)]
    published, deadline = days
    if item_type not in DATED_ITEM_TYPES or published is None:
        return False
    floor = date.fromisoformat(FLOOR)
    return date.fromisoformat(EARLIEST) <= published < floor and (deadline or published) < floor


def expired_project(end_date) -> bool:
    """A funded project the rule on ft_funded_projects would delete."""
    day = end_date.date() if isinstance(end_date, datetime) else end_date
    if isinstance(day, str):
        day = date.fromisoformat(day[:10])
    return day is not None and day < date.fromisoformat(FLOOR)


# Two rules govern eu_comitology_documents, on purpose (B169, 29 Dec 2026). What the SYNC stores starts
# at COMITOLOGY_FROM (scripts/backfill_eu_comitology.py). What the PURGE deletes is still cut at FLOOR
# (the Rule below), so the 2019 to 2023 rows already held stay until Victor decides on them.
COMITOLOGY_FROM = "2024-01-01"


def expired_comitology(created, meeting_start=None, meeting_end=None, floor: str = FLOOR) -> bool:
    """A committee document whose own date and meeting are both before `floor`. With FLOOR, what the
    rule on eu_comitology_documents would delete (O319); with COMITOLOGY_FROM, what is not stored."""
    def day(d):
        if isinstance(d, datetime):
            return d.date()
        return date.fromisoformat(d[:10]) if isinstance(d, str) and d else d or None
    created, last = day(created), day(meeting_end) or day(meeting_start) or day(created)
    floor = date.fromisoformat(floor)
    return created is not None and created < floor and last < floor


@dataclass(frozen=True)
class Rule:
    table: str
    pk: str
    where: str      # over the table's own columns, unaliased
    why: str


_CLOSED_CASES = f"active_case IS FALSE AND latest_decision_date < DATE '{FLOOR}'"
_OLD_ITEMS = (f"document_date >= DATE '{EARLIEST}' AND document_date < DATE '{FLOOR}' AND coalesce(deadline, document_date) < DATE '{FLOOR}' "
              "AND item_type IN (" + ", ".join(f"'{t}'" for t in DATED_ITEM_TYPES) + ")")
_OLD_PROJECTS = f"end_date < DATE '{FLOOR}'"
_OLD_CONSULTATIONS = (
    f"status = 'closed' AND coalesce(published_date, start_date) < DATE '{FLOOR}' "
    f"AND coalesce(end_date, feedback_end_date, published_date, start_date) < DATE '{FLOOR}' "
    "AND NOT EXISTS (SELECT 1 FROM user_consultation_tracks u WHERE u.consultation_id = public_consultations.id) "
    "AND NOT EXISTS (SELECT 1 FROM user_consultation_inputs u WHERE u.consultation_id = public_consultations.id)")

RULES: tuple[Rule, ...] = (
    Rule("infringement_decisions", "id",
         f"decision_date < DATE '{FLOOR}' AND infringement_number IN "
         f"(SELECT infringement_number FROM infringement_cases WHERE {_CLOSED_CASES})",
         "decisions of cases closed before 2019"),
    Rule("infringement_cases", "id",
         _CLOSED_CASES + f" AND NOT EXISTS (SELECT 1 FROM infringement_decisions d WHERE "
         f"d.infringement_number = infringement_cases.infringement_number AND d.decision_date >= DATE '{FLOOR}')",
         "cases closed, last decision before 2019"),
    Rule("ft_funded_projects_translations", "id",
         f"project_uuid IN (SELECT id FROM ft_funded_projects WHERE {_OLD_PROJECTS})",
         "translations of projects that ended before 2019"),
    Rule("ft_funded_projects", "id", _OLD_PROJECTS, "projects that ended before 2019"),
    # The purge cuts at FLOOR, not at COMITOLOGY_FROM (the sync's start): see the note above.
    Rule("eu_comitology_documents", "id",
         f"creation_date < DATE '{FLOOR}' AND coalesce(meeting_end_date, meeting_start_date, creation_date) < DATE '{FLOOR}'",
         "committee documents of meetings before 2019"),
    Rule("economy_items_translations", "id",
         f"item_id IN (SELECT id FROM economy_items WHERE {_OLD_ITEMS})",
         "translations of dated items before 2019"),
    Rule("procurement_documents", "id",
         f"(document_date >= DATE '{EARLIEST}' AND document_date < DATE '{FLOOR}') OR economy_item_id IN (SELECT id FROM economy_items WHERE {_OLD_ITEMS})",
         "tender documents before 2019"),
    Rule("economy_items", "id",
         _OLD_ITEMS + " AND NOT EXISTS (SELECT 1 FROM fts_commitments f WHERE f.economy_item_id = economy_items.id)",
         "news, events, publications and closed tenders before 2019"),
    Rule("eu_eesc_opinions", "id", f"document_date >= DATE '{EARLIEST}' AND document_date < DATE '{FLOOR}'", "opinions before 2019"),
    Rule("eu_cor_opinions", "id", f"document_date >= DATE '{EARLIEST}' AND document_date < DATE '{FLOOR}'", "opinions before 2019"),
    Rule("eu_general_publications", "id", f"publication_date < DATE '{FLOOR}'", "publications before 2019"),
    Rule("institutional_publications", "id", f"published_date < DATE '{FLOOR}'", "Council documents before 2019"),
    Rule("transparency_meetings", "id", f"meeting_date < DATE '{FLOOR}'", "lobby meetings before 2019"),
    Rule("council_feed_meetings", "id", f"start_date < DATE '{FLOOR}'", "European Council, Euro Summit and Eurogroup meetings before 2019"),
    Rule("consultation_documents", "id",
         f"consultation_id IN (SELECT id FROM public_consultations WHERE {_OLD_CONSULTATIONS})",
         "documents of consultations closed before 2019"),
    Rule("consultation_status_history", "id",
         f"consultation_id IN (SELECT id FROM public_consultations WHERE {_OLD_CONSULTATIONS})",
         "history of consultations closed before 2019"),
    Rule("public_consultations", "id", _OLD_CONSULTATIONS, "consultations closed before 2019, tracked by no user"),
    Rule("eu_trade_defence_measures", "id",
         f"document_date < DATE '{FLOOR}' AND in_force IS FALSE AND date_end_validity < DATE '{FLOOR}'",
         "measures that ended before 2019"),
    Rule("eu_trade_agreements", "id",
         f"document_date < DATE '{FLOOR}' AND in_force IS FALSE AND date_end_validity < DATE '{FLOOR}'",
         "agreements that ended before 2019"),
)
