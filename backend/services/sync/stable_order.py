"""Keep a stored row's list order when the source only re-ordered it (27 Dec 2026).

The sanctions file and TRON give a row's names, births, countries and references in an order that
moves from one release to the next. Writing that order would tell every client thousands of rows
changed when nothing did.
"""
from __future__ import annotations

import hashlib


def _restore(new_body: str, old_body: str, separators: dict) -> str:
    old = {line.split(": ", 1)[0]: line for line in old_body.split("\n") if ": " in line}
    out = []
    for line in new_body.split("\n"):
        label, _, value = line.partition(": ")
        sep, was = separators.get(label), old.get(label)
        if sep and was and sorted(was.split(": ", 1)[1].split(sep)) == sorted(value.split(sep)):
            line = was
        out.append(line)
    return "\n".join(out)


def keep_stored_order(items: list, conn, body_code: str, item_type: str, separators: dict) -> None:
    """Rewrite each held item's body (and html) with the stored order of the lists that hold the
    same entries. When title and body then match the stored row, its summary is kept too."""
    with conn.cursor() as cur:
        cur.execute("SELECT public_url, title, summary, body_txt FROM economy_items "
                    "WHERE body_code = %s AND item_type = %s", (body_code, item_type))
        held = {r[0]: r[1:] for r in cur.fetchall()}
    conn.rollback()
    for it in items:
        row = held.get(it.public_url)
        if not row or not row[2] or not it.body_txt:
            continue
        title, summary, body = row
        it.body_txt = _restore(it.body_txt, body, separators)
        it.body_html = "<ul>" + "".join(f"<li>{line}</li>" for line in it.body_txt.split("\n")) + "</ul>"
        if title == it.title and hashlib.md5(body.encode()).digest() == hashlib.md5(it.body_txt.encode()).digest():
            it.summary = summary
