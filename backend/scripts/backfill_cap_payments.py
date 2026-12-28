"""
Backfill ``eu_cap_payments`` from the DG REGIO Cohesion Open Data Platform
(Socrata): EAGF (qgpc-e9qr) and EAFRD (7wr2-9vpr). One row per fund x Member
State. Amounts in EUR. Full refresh per fund. Backs /api/v2/funding/eagf and
/api/v2/funding/eafrd.

Run:
    python3.12 backend/scripts/backfill_cap_payments.py --fund EAGF            # dry-run
    python3.12 backend/scripts/backfill_cap_payments.py --fund EAGF --apply
    python3.12 backend/scripts/backfill_cap_payments.py --all --apply
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib import request as ureq

from psycopg2.extras import Json

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _specialised_helpers import ChunkedDb  # noqa: E402

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")

# fund -> (socrata dataset id, name, cohesiondata page slug)
FUNDS = {
    "EAGF":  ("qgpc-e9qr", "European Agricultural Guarantee Fund", "eagf"),
    "EAFRD": ("7wr2-9vpr", "European Agricultural Fund for Rural Development", "eafrd"),
}


def _num(v):
    if v in (None, ""):
        return None
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def _eur(n):
    if n is None:
        return "n/a"
    if n >= 1e9:
        return f"EUR {n/1e9:,.2f} billion"
    if n >= 1e6:
        return f"EUR {n/1e6:,.0f} million"
    return f"EUR {n:,.0f}"


def fetch(dataset: str) -> list[dict]:
    url = f"https://cohesiondata.ec.europa.eu/resource/{dataset}.json?$limit=1000"
    req = ureq.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with ureq.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def _map_eagf(row: dict) -> dict:
    return {
        "ms": row.get("ms"),
        "planned_eu_amount": None, "net_pre_financing": None, "net_interim_payments": None,
        "total_eur": _num(row.get("total")), "payment_rate": None,
        "fy_2023": _num(row.get("fy_2023")), "fy_2024": _num(row.get("fy_2024")),
        "fy_2025": _num(row.get("fy_2025")), "fy_2026": _num(row.get("fy_2026")),
        "fy_2027": _num(row.get("fy_2027")),
    }


def _map_eafrd(row: dict) -> dict:
    # NB: in 7wr2-9vpr the column literally named "fund" holds the Member State code.
    return {
        "ms": row.get("fund"),
        "planned_eu_amount": _num(row.get("actual_plan_eu_amt_latest_adop")),
        "net_pre_financing": _num(row.get("net_pre_financing")),
        "net_interim_payments": _num(row.get("net_interim_payments")),
        "total_eur": _num(row.get("total_net_payments")),
        "payment_rate": _num(row.get("eu_payment_rate_actual_plan_eu_amt")),
        "fy_2023": None, "fy_2024": None, "fy_2025": None, "fy_2026": None, "fy_2027": None,
    }


def compose_body(fund: str, name: str, m: dict) -> tuple[str, str]:
    ms = m.get("ms") or "?"
    if fund == "EAGF":
        years = " · ".join(f"FY{y}: {_eur(m.get('fy_'+str(y)))}" for y in range(2023, 2028) if m.get("fy_"+str(y)) is not None)
        txt = (f"{name} (EAGF) — {ms}. Total EU payments 2023-2027: {_eur(m['total_eur'])}. "
               f"Annual: {years}.")
        html = (f"<article><h3>{name} (EAGF) &mdash; {ms}</h3>"
                f"<p>Total EU payments 2023-2027: <strong>{_eur(m['total_eur'])}</strong>.</p>"
                f"<p>Annual: {years}.</p></article>")
    else:  # EAFRD
        rate = m.get("payment_rate")
        rate_txt = f" (payment rate {rate*100:.0f}%)" if rate is not None else ""
        txt = (f"{name} (EAFRD) — {ms}. Planned EU amount: {_eur(m['planned_eu_amount'])}. "
               f"Net payments to date: {_eur(m['total_eur'])}{rate_txt}.")
        html = (f"<article><h3>{name} (EAFRD) &mdash; {ms}</h3>"
                f"<p>Planned EU amount: <strong>{_eur(m['planned_eu_amount'])}</strong>.</p>"
                f"<p>Net payments to date: <strong>{_eur(m['total_eur'])}</strong>{rate_txt}.</p></article>")
    return txt, html


_STATED_AS_OF = re.compile(r"TOTAL\s*\((\d{1,2})/(\d{1,2})/(\d{2,4})\)", re.I)


def figures_date(rows: list[dict]):
    """The day the Commission states these figures as of: its EU-total row's label.

    Each refresh of the dataset restates every Member State as of one day and writes that day
    into the total row, "TOTAL (23/10/26)" (read 23 Oct 2026: EAGF 10/10/26, EAFRD 23/10/26, the
    same days as the platform's own last-refresh stamp). It is the publication date of every row
    of that refresh, so it is each row's document_date. The rows carry no other date; a file
    without the label gives None, never a made-up date.
    """
    for row in rows:
        label = str(row.get("ms") or row.get("fund") or "")
        m = _STATED_AS_OF.search(label)
        if m:
            d, mo, y = (int(g) for g in m.groups())
            try:
                return datetime(y + 2000 if y < 100 else y, mo, d, tzinfo=timezone.utc)
            except ValueError:
                return None
    return None


def _ms_key(ms):
    """A Member State code, or TOTAL for the source's EU-wide total row, which it labels with the
    day it was computed ("TOTAL (20/10/26)"): keyed on that label, it was a new row every run."""
    ms = (ms or "").strip()
    return "TOTAL" if ms.upper().startswith("TOTAL") else ms


def upsert(db: ChunkedDb, fund: str) -> int:
    dataset, name, slug = FUNDS[fund]
    public_url = f"https://cohesiondata.ec.europa.eu/funds/{slug}/21-27"
    rows = fetch(dataset)
    as_of = figures_date(rows)
    if as_of is None:
        print(f"[SYNC_STATUS] degraded: {fund} figures carry no 'TOTAL (dd/mm/yy)' date; document_date left empty")
    # Upsert on (fund, ms), then drop the Member States the source no longer lists (20 Oct
    # 2026, migration 307): deleting and re-inserting the fund each run gave new ids every week
    # and made every row read "changed". The source has no per-country page: the fund's page.
    db.execute("SELECT now()")
    started = db.cur.fetchone()[0]
    for row in rows:
        m = _map_eagf(row) if fund == "EAGF" else _map_eafrd(row)
        bt, bh = compose_body(fund, name, m)
        db.execute(
            """
            INSERT INTO eu_cap_payments
              (fund, ms, planned_eu_amount, net_pre_financing, net_interim_payments,
               total_eur, payment_rate, fy_2023, fy_2024, fy_2025, fy_2026, fy_2027,
               public_url, body_txt, body_html, body_source, source_dataset, raw, document_date)
            VALUES
              (%(fund)s,%(ms)s,%(plan)s,%(npf)s,%(nip)s,%(total)s,%(rate)s,
               %(y23)s,%(y24)s,%(y25)s,%(y26)s,%(y27)s,
               %(url)s,%(bt)s,%(bh)s,'composed',%(ds)s,%(raw)s,%(as_of)s)
            ON CONFLICT (fund, ms) DO UPDATE SET
              planned_eu_amount = EXCLUDED.planned_eu_amount, net_pre_financing = EXCLUDED.net_pre_financing,
              net_interim_payments = EXCLUDED.net_interim_payments, total_eur = EXCLUDED.total_eur,
              payment_rate = EXCLUDED.payment_rate, fy_2023 = EXCLUDED.fy_2023, fy_2024 = EXCLUDED.fy_2024,
              fy_2025 = EXCLUDED.fy_2025, fy_2026 = EXCLUDED.fy_2026, fy_2027 = EXCLUDED.fy_2027,
              public_url = EXCLUDED.public_url, body_txt = EXCLUDED.body_txt, body_html = EXCLUDED.body_html,
              body_source = EXCLUDED.body_source, source_dataset = EXCLUDED.source_dataset,
              raw = EXCLUDED.raw, document_date = EXCLUDED.document_date, fetched_at = now()
            """,
            {"fund": fund, "ms": _ms_key(m["ms"]), "plan": m["planned_eu_amount"],
             "npf": m["net_pre_financing"], "nip": m["net_interim_payments"],
             "total": m["total_eur"], "rate": m["payment_rate"],
             "y23": m["fy_2023"], "y24": m["fy_2024"], "y25": m["fy_2025"],
             "y26": m["fy_2026"], "y27": m["fy_2027"],
             "url": public_url, "bt": bt, "bh": bh, "ds": dataset, "raw": Json(row), "as_of": as_of},
        )
    # A short or empty answer must not delete a fund's rows (28 Dec 2026: it did, unguarded).
    db.execute("SELECT count(*) FILTER (WHERE fetched_at < %s), count(*) FROM eu_cap_payments WHERE fund = %s",
               (started, fund))
    gone, held = db.cur.fetchone()
    if gone and gone > 0.1 * held:
        db.conn.rollback()
        raise RuntimeError(f"{fund}: {gone} of {held} rows are not in the answer: nothing written")
    db.execute("DELETE FROM eu_cap_payments WHERE fund = %s AND fetched_at < %s", (fund, started))
    return len(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fund", default="EAGF", choices=list(FUNDS))
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    funds = list(FUNDS) if args.all else [args.fund]
    db = ChunkedDb() if args.apply else None
    try:
        for fund in funds:
            if args.apply:
                n = upsert(db, fund); db.commit()
                print(f"[{fund}] [OK] wrote {n} rows")
            else:
                rows = fetch(FUNDS[fund][0])
                as_of = figures_date(rows)
                print(f"[{fund}] [DRY-RUN] would write {len(rows)} rows, figures as of "
                      f"{as_of.date() if as_of else 'NOT STATED'} (use --apply)")
    finally:
        if db:
            db.close()


if __name__ == "__main__":
    main()
