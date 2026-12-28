"""/euco-members from EU Whoiswho (28 Dec 2026).

The route served one page of consilium.europa.eu read on 5 June 2026; the site now answers Brubru with
a human check. The Publications Office's directory, which Brubru reads every night into
who_is_who_officials, lists the European Council seat by seat. The entry is composed from it, under
the id the old entry had. The old entry's text is never served again: it lists only 15 Member States
and a President. A seat the directory does not fill is named as not listed, with the date.
"""
from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import text

STATES = ("Austria", "Belgium", "Bulgaria", "Croatia", "Cyprus", "Czechia", "Denmark", "Estonia",
          "Finland", "France", "Germany", "Greece", "Hungary", "Ireland", "Italy", "Latvia", "Lithuania",
          "Luxembourg", "Malta", "Netherlands", "Poland", "Portugal", "Romania", "Slovakia", "Slovenia",
          "Spain", "Sweden")
# Unit of the directory that holds each President's seat.
PRESIDENTS = (("President", "President of the European Council"),
              ("European Commission", "President of the European Commission"))
DIRECTORY_PAGE = "https://op.europa.eu/en/web/who-is-who/organization/-/organization/EURCOU"

_SEATS = """
    SELECT o.name, o.position, d.name AS seat, o.fetched_at, o.content_updated_at, o.removed_at
      FROM who_is_who_officials o LEFT JOIN who_is_who_departments d ON d.id = o.department_id
     WHERE o.institution_uri LIKE '%/corporate-body/EURCOU'
     ORDER BY d.name, o.name"""


def compose(db, stored):
    """`stored` (the old entry, a CouncilRegisterItemModel) rebuilt from the directory."""
    rows = [dict(r) for r in db.execute(text(_SEATS)).mappings()]
    held: dict = {}
    for r in rows:
        if r["removed_at"] is None:
            held.setdefault(r["seat"], []).append(r)
    read = max((r["fetched_at"] for r in rows if r["fetched_at"]), default=None)
    missing = f"not listed in EU Whoiswho on {(read or datetime.now(timezone.utc)).date().isoformat()}"

    def person(r) -> str:
        return f"{r['name']}, {r['position']}" if r["position"] else r["name"]

    seats = [(label, "; ".join(r["name"] for r in held.get(seat, ())) or missing) for seat, label in PRESIDENTS]
    seats += [(state, "; ".join(person(r) for r in held.get(state, ())) or missing) for state in STATES]
    if not held:    # nothing read at all: say that once, not twenty-nine times
        seats = [("Members", "Brubru holds no EU Whoiswho listing of the European Council at present")]
    changed = max(filter(None, [r["content_updated_at"] for r in rows] + [r["removed_at"] for r in rows]),
                  default=None)
    note = ("Members under Article 15(2) of the Treaty on European Union: the Heads of State or Government, "
            "the President of the European Council and the President of the Commission. The High "
            "Representative takes part in its work.")
    source = "Source: EU Whoiswho, the directory of the Publications Office"
    source += f", read by Brubru on {read.date().isoformat()}." if read else "."
    body = "\n".join([stored.title, note] + [f"{k}: {v}" for k, v in seats] + [source])
    markup = (f"<h2>{html.escape(stored.title)}</h2><p>{html.escape(note)}</p><ul>"
              + "".join(f"<li><strong>{html.escape(k)}:</strong> {html.escape(v)}</li>" for k, v in seats)
              + f"</ul><p>{html.escape(source)}</p>")
    return stored.model_copy(update={"body_txt": body, "body_html": markup, "public_url": DIRECTORY_PAGE,
                                     "source_url": DIRECTORY_PAGE, "updated_date": changed or stored.updated_date})


def matches(item, q: Optional[str], published_from, published_to, updated_from, updated_to) -> bool:
    """The list filters, applied to the composed entry (it carries no document date)."""
    if q and q.lower() not in f"{item.title} {item.body_txt}".lower():
        return False
    if published_from or published_to:
        return False
    stamp = item.updated_date
    if (updated_from or updated_to) and stamp is None:
        return False
    if updated_from and stamp < updated_from.replace(tzinfo=updated_from.tzinfo or stamp.tzinfo):
        return False
    return not (updated_to and stamp > updated_to.replace(tzinfo=updated_to.tzinfo or stamp.tzinfo))
