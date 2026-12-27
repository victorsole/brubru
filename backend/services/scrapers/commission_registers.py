"""
The Register of Commission Expert Groups and the Comitology register: the public JSON behind the two
register applications (they need the X-Requested-With header). This module reads and composes;
scripts/sync_commission_registers.py is the one writer of the two economy_items types.

Expert groups: a search lists every group (id, code, name, lead DG, type); the same search filtered by
status (ACTIVE, DISABLED = closed, ON_HOLD) gives each group's status; expertGroups/{id} gives the full
record, and an EMPTY 200 answer for a group the register no longer serves.
Committees: a search lists every committee with the date it was abolished; committees/{code} gives the
full record (404 for one the register no longer serves).

A closed group or an abolished committee is still served: it is shown with that status, never removed.
"""
from __future__ import annotations

import html
import time
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import requests

from services.scrapers.economy_common import Item, clean, raise_if_blocked

BRUSSELS = ZoneInfo("Europe/Brussels")
_EG = "https://ec.europa.eu/transparency/expert-groups-register/"
_CM = "https://ec.europa.eu/transparency/comitology-register/"
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/151.0.0.0 Safari/537.36")
PAUSE_SECONDS = 1.05
EXPERT_STATUSES = {"ACTIVE": "Active", "DISABLED": "Closed", "ON_HOLD": "On Hold"}
_last = 0.0


def _call(method: str, url: str, referer: str, **kwargs):
    """One request, at most one a second."""
    global _last
    wait = PAUSE_SECONDS - (time.monotonic() - _last)
    if wait > 0:
        time.sleep(wait)
    headers = {"User-Agent": _UA, "Accept": "application/json", "Content-Type": "application/json",
               "X-Requested-With": "XMLHttpRequest", "Referer": referer}
    r = requests.request(method, url, headers=headers, timeout=120, **kwargs)
    _last = time.monotonic()
    raise_if_blocked(url, r.status_code)
    return r


def _search(base: str, path: str, referer: str, body: str) -> tuple[list, int]:
    rows, page = [], 0
    while True:
        r = _call("POST", base + path, referer, params={"page": page, "size": 500}, data=body)
        r.raise_for_status()
        data = r.json()
        content = data.get("content") or []
        rows += content
        if data.get("last") or not content:
            return rows, int(data.get("totalElements") or len(rows))
        page += 1


def _text(value) -> str:
    return " ".join(clean(str(value)).split()) if value else ""


def _names(values) -> str:
    """The words of a list of {"label"|"title"|"code"} entries."""
    out = []
    for v in values if isinstance(values, list) else [values]:
        word = v.get("label") or v.get("title") or v.get("description") or v.get("code") if isinstance(v, dict) else v
        word = _text(word)
        if word and word not in out:
            out.append(word)
    return "; ".join(out)


def _item(item_type: str, title: str, url: str, summary: str | None, lines: list | None, when, guid: str,
          source_kind: str | None) -> Item:
    return Item(body_code="commission", item_type=item_type, title=title, public_url=url, summary=summary,
                body_txt="\n".join(lines) if lines else None,
                body_html="".join(f"<p>{html.escape(line)}</p>" for line in lines) if lines else None,
                document_date=when, creation_date=datetime.now(timezone.utc), source_kind=source_kind, guid=guid)


def _day_utc(day: date):
    return datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)


class ExpertGroups:
    item_type = "expert_group"
    floor = 1_500
    budget = 300                    # detail records a run; 2,010 groups come round in about eight weeks
    detail_kind = "expert_groups_detail"
    list_kind = "expert_groups"
    rotation = 8                    # slices of the slow refresh, one per ISO week
    screen = _EG + "screen/expert-groups"

    def url(self, gid: str) -> str:
        return f"{self.screen}/consult?lang=en&groupID={gid}"

    def slice_now(self, today: date) -> int:
        return today.isocalendar()[1] % self.rotation

    def listing(self) -> dict:
        path = "core/api/front/expertGroups/search"
        rows, total = _search(_EG, path, self.screen, "{}")
        statuses, counted = {}, 0
        for code, label in EXPERT_STATUSES.items():
            found, n = _search(_EG, path, self.screen, f'{{"status":["{code}"]}}')
            counted += n
            statuses.update({str(g["id"]): label for g in found})
        if counted != total:
            raise ValueError(f"the statuses count {counted:,} groups and the register {total:,}: "
                             "the status filter no longer works as read on 27 Dec 2026")
        out = {}
        for g in rows:
            gid = str(g.get("id") or "").strip()
            if gid:
                out[gid] = dict(g, status=statuses.get(gid))
        return out

    def record(self, gid: str) -> dict | None:
        r = _call("GET", f"{_EG}core/api/front/expertGroups/{gid}", self.screen)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json() if r.content.strip() else None

    def status_in(self, summary: str | None) -> str | None:
        last = (summary or "").rsplit(" | ", 1)[-1]
        return last if last in EXPERT_STATUSES.values() else None

    def _head(self, row: dict) -> tuple[str, str, str, str]:
        code, lead = _text(row.get("codeGroup")), _text(row.get("leadDg"))
        kind = _text(row.get("type")).replace("_", " ").title()
        title = (_text(row.get("name")) or code or f"Expert group {row.get('id')}")[:120].rstrip()
        return code, lead, kind, title

    def from_list(self, gid: str, row: dict, is_new: bool) -> Item:
        code, lead, kind, title = self._head(row)
        lines = None
        if is_new:
            lines = [l for l in (f"Group code: {code}" if code else "", f"Name: {title}",
                                 f"Status: {row['status']}" if row.get("status") else "",
                                 f"Lead DG: {lead}" if lead else "", f"Type: {kind}" if kind else "") if l]
        summary = " | ".join(x for x in (code, lead, kind, row.get("status")) if x)
        return _item(self.item_type, title, self.url(gid), summary, lines, None, gid,
                     self.list_kind if is_new else None)

    def from_record(self, gid: str, row: dict, rec: dict) -> Item:
        code, lead, kind, title = self._head(row)
        status = _text((rec.get("status") or {}).get("label")) or row.get("status") or ""
        published = None
        try:
            published = datetime.strptime(rec.get("publicationDate") or "", "%d/%m/%Y").date()
        except ValueError:
            pass
        fields = (("Group code", code), ("Name", _text(rec.get("title")) or title),
                  ("Abbreviation", _text(rec.get("abbreviation"))), ("Status", status), ("Type", kind),
                  ("Lead DG", _names(rec.get("leadDgs") or []) or lead),
                  ("Associated DGs", _names(rec.get("associatedDgs") or [])),
                  ("Policy areas", _names(rec.get("policyAreas") or [])
                   + (f"; {_text(rec.get('policyAreaOther'))}" if rec.get("policyAreaOther") else "")),
                  ("Nature", _names(rec.get("types") or [])), ("Membership scope", _names(rec.get("scope") or [])),
                  ("Published in the register", published.isoformat() if published else ""),
                  ("Last updated in the register", _text(rec.get("updateDate"))[:10]),
                  ("Creating act", _text(rec.get("creatingAct"))), ("Mission", _text(rec.get("mission"))),
                  ("Tasks", _names(rec.get("tasks") or [])), ("Terms of reference", _text(rec.get("torLink"))),
                  ("Links", "; ".join(_text(l) for l in rec.get("links") or [] if l)))
        lines = [f"{name}: {value}" for name, value in fields if value]
        summary = " | ".join(x for x in (code, lead, kind, status) if x)
        return _item(self.item_type, title, self.url(gid), summary, lines,
                     _day_utc(published) if published else None, gid, self.detail_kind)


class Committees:
    item_type = "comitology_committee"
    floor = 400
    budget = 100                    # 637 committees come round in about a week of daily runs
    detail_kind = "comitology_detail"
    list_kind = "comitology"
    rotation = 7
    screen = _CM + "screen/committees"

    def url(self, code: str) -> str:
        return f"{self.screen}/{code}/consult"

    def slice_now(self, today: date) -> int:
        return today.toordinal() % self.rotation

    def listing(self) -> dict:
        rows, total = _search(_CM, "core/api/front/committees/search", self.screen, '{"reset":false}')
        out = {(c.get("committeeCode") or "").strip(): c for c in rows}
        out.pop("", None)
        if len(out) < total - 5:
            raise ValueError(f"read {len(out):,} committee codes of {total:,}")
        for c in out.values():
            c["status"] = self._status(c.get("abolishedSince"))
        return out

    def record(self, code: str) -> dict | None:
        r = _call("GET", f"{_CM}core/api/front/committees/{code}", self.screen)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json() if r.content.strip() else None

    def _status(self, since: str | None) -> str:
        if not since:
            return "Active"
        # The register gives the day as Brussels midnight: the day is the Brussels one.
        day = datetime.fromisoformat(since.replace("Z", "+00:00")).astimezone(BRUSSELS).date()
        return f"Abolished since {day.isoformat()}"

    def status_in(self, summary: str | None) -> str | None:
        last = (summary or "").rsplit(" | ", 1)[-1]
        return "Active" if last == "Active" else "Abolished" if last.startswith("Abolished") else None

    def _head(self, code: str, row: dict) -> tuple[str, str, str]:
        dg = _text(row.get("dgTitle"))
        title = (_text(row.get("committeeTitle")) or code)[:120].rstrip()
        return title, dg, f"{dg} ({row.get('dgCode')})" if dg else ""

    def from_list(self, code: str, row: dict, is_new: bool) -> Item:
        title, dg, lead = self._head(code, row)
        lines = None
        if is_new:
            lines = [l for l in (f"Committee code: {code}", f"Committee: {title}",
                                 f"Lead DG: {lead}" if lead else "", f"Status: {row['status']}") if l]
        return _item(self.item_type, title, self.url(code), " | ".join(x for x in (code, dg, row["status"]) if x),
                     lines, None, code, self.list_kind if is_new else None)

    def from_record(self, code: str, row: dict, rec: dict) -> Item:
        title, dg, lead = self._head(code, row)
        status = self._status(rec.get("abolishedSince"))
        rules = rec.get("rulesProcedures") or {}
        parent = rec.get("parentCommittee")
        others = [f"{t.get('language')}: {_text(t.get('title'))}" for t in rec.get("committeeTitles") or []
                  if t.get("title") and t.get("language") != "EN"]
        fields = (("Committee code", code), ("Committee", title), ("Status", status), ("Lead DG", lead),
                  ("Parent committee", _names(parent) if parent else ""),
                  ("Basic acts", _names(rec.get("basicLegalActProcedures") or [])),
                  ("Rules of procedure", " ".join(x for x in (_text(rules.get("rulesProcedureDesc")),
                                                              _text(rules.get("filename"))) if x)),
                  ("Titles in other languages", "; ".join(sorted(others))))
        lines = [f"{name}: {value}" for name, value in fields if value]
        return _item(self.item_type, title, self.url(code), " | ".join(x for x in (code, dg, status) if x),
                     lines, None, code, self.detail_kind)


REGISTERS = {"comitology": Committees, "expert_groups": ExpertGroups}
