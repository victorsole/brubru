"""When a legislative file itself began (B210, 29 Dec 2026).

`legislative_carriages.first_seen` is when Brubru made the row, so any backfill showed
files from 2021 as "new this week". Every reader that means "a new file" uses this date:
the file's own first OEIL event, else the publication date of its Commission document,
else the date of its act. A file with none of these has no known date and is never
called new.
"""
from __future__ import annotations

from sqlalchemy import text

_EVENT_DATE = r"ev ->> 'date'"


def started_on_sql(alias: str = "legislative_carriages") -> str:
    """SQL for the start date of the carriage row named `alias` (a date, or NULL)."""
    return f"""COALESCE(
        (SELECT MIN(CAST(left({_EVENT_DATE}, 10) AS date))
           FROM json_array_elements(CASE WHEN json_typeof({alias}.oeil_key_events) = 'array'
                                         THEN {alias}.oeil_key_events ELSE CAST('[]' AS json) END) AS ev
          WHERE {_EVENT_DATE} ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}'),
        (SELECT CAST(MIN(d.publication_date) AS date)
           FROM commission_documents d WHERE d.celex = ANY({alias}.celex_numbers)),
        (SELECT MIN(l.date) FROM eu_laws l WHERE l.celex = ANY({alias}.celex_numbers)))"""


# The procedure types that make law (or the budget). Own-initiative (INI, INL), resolution
# (RSP), discharge (DEC), immunity, rules and delegated-act files are not "legislative files".
LAW_MAKING_TYPES = ("COD", "CNS", "APP", "NLE", "BUD", "SYN", "AVC", "ACI", "CNB")


def procedure_sql(alias: str = "legislative_carriages") -> str:
    """SQL true for a law-making procedure (2026/0138(COD)): what "new legislative files"
    counts. A Commission document (C, SWD, COM) or a row with no type suffix is not one."""
    types = "|".join(LAW_MAKING_TYPES)
    return f"{alias}.oeil_procedure_ref ~ '^[0-9]{{4}}/[0-9]{{4}}[A-Z]?\\(({types})\\)'"


def started_on(db, carriage):
    """The start date of one carriage (a date, or None), by the same rule as the SQL."""
    return db.execute(text(
        f"SELECT {started_on_sql()} FROM legislative_carriages WHERE id = :id"
    ), {"id": carriage.id}).scalar()


def active_on_sql(alias: str = "legislative_carriages") -> str:
    """SQL for the last day something happened in the file (a date, or NULL).

    Its OEIL events, roll-call votes, Commission documents and adopted texts, none in the
    future. `last_updated` is when Brubru last wrote the row: a retitle or a backfill is
    not activity.
    """
    return f"""GREATEST(
        (SELECT MAX(CAST(left({_EVENT_DATE}, 10) AS date))
           FROM json_array_elements(CASE WHEN json_typeof({alias}.oeil_key_events) = 'array'
                                         THEN {alias}.oeil_key_events ELSE CAST('[]' AS json) END) AS ev
          WHERE {_EVENT_DATE} ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}'
            AND CAST(left({_EVENT_DATE}, 10) AS date) <= CURRENT_DATE),
        (SELECT MAX(v.vote_date) FROM ep_roll_call_votes v
          WHERE v.carriage_id = {alias}.id AND v.vote_date <= CURRENT_DATE),
        (SELECT CAST(MAX(d.publication_date) AS date) FROM commission_documents d
          WHERE d.legislative_carriage_id = {alias}.id AND d.publication_date < CURRENT_DATE + 1),
        (SELECT CAST(MAX(t.adoption_date) AS date) FROM texts_adopted t
          WHERE t.legislative_carriage_id = {alias}.id AND t.adoption_date < CURRENT_DATE + 1))"""
