"""The "My interests" lens of the Tenderator feed (B218).

Until 29 December 2026 it was one ILIKE per keyword per column (514 of them for an account with 34
interests), which ran past two minutes and ended in a 500. Now:

- TED notices are matched on the CPV divisions the interests map to, resolved once. Keywords are read only
  for an interest with no CPV division.
- Smaller text tables take one case-insensitive pattern holding every keyword.
- Funded projects use their full-text index's own expression.
"""
from __future__ import annotations

import re
from typing import Iterable, List, Optional, Sequence

from sqlalchemy import func, literal_column, or_

from services.tracking.pi_committee_crosswalk import cpv_for_interests, keywords_for_interests

# The expression of ix_ftp_fts, word for word: any other wording makes the index unusable.
_PROJECT_VECTOR = ("to_tsvector('english'::regconfig, ((COALESCE(ft_funded_projects.title, ''::text) || ' '::text) "
                   "|| COALESCE(ft_funded_projects.objective, ''::text) || ' '::text) || "
                   "COALESCE(ft_funded_projects.keywords, ''::text))")


def pattern(keywords: Iterable[str]) -> Optional[str]:
    """One regular expression for "contains any of these", to run on a lowercased column."""
    words = sorted({k.lower() for k in keywords if k})
    return "|".join(re.escape(w) for w in words) if words else None


def text_match(columns: Sequence, regex: str):
    return or_(*[func.lower(col).regexp_match(regex) for col in columns])


def ted_keywords(interests: List[str]) -> set:
    """The keywords TED still needs: those of the interests that map to no CPV division."""
    return keywords_for_interests([i for i in interests if not cpv_for_interests([i])])


def ted_match(tender, interests: List[str]):
    """The SQL condition for a TED notice, or None when the interests give nothing to match on."""
    ored = []
    by_length: dict = {}
    for prefix in cpv_for_interests(interests):
        by_length.setdefault(len(prefix), []).append(prefix)
    for length, prefixes in sorted(by_length.items()):
        ored.append(func.substr(tender.cpv_main, 1, length).in_(sorted(prefixes)))
    regex = pattern(ted_keywords(interests))
    if regex:
        ored.append(text_match((tender.title, tender.description), regex))
    return or_(*ored) if ored else None


def tsquery(keywords: Iterable[str]) -> str:
    """The keywords as one to_tsquery string. A keyword of more than four letters matches from the start of
    a word ("industr" finds "industrial"); a short one only the word itself, so "ai" is not "aim"."""
    terms = []
    for keyword in sorted({k.strip().lower() for k in keywords if k and k.strip()}):
        words = re.findall(r"\w+", keyword)
        if words:
            terms.append("(" + " <-> ".join(w + (":*" if len(w) > 4 else "") for w in words) + ")")
    return " | ".join(terms)


def project_match(db, project, keywords: Iterable[str]):
    if db.get_bind().dialect.name != "postgresql":       # the tests' SQLite has no full-text search
        return text_match((project.title, project.objective), pattern(keywords))
    return literal_column(_PROJECT_VECTOR).op("@@")(func.to_tsquery(literal_column("'english'"), tsquery(keywords)))
