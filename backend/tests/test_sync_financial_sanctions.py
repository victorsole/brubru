"""The sanctions list writer: main() against a fake FSF file and a fake table."""
import pytest
import requests

import scripts.sync_financial_sanctions as job
from services.scrapers import commission_sanctions


def _xml(refs):
    body = "".join(
        f'<sanctionEntity euReferenceNumber="{r}" logicalId="{i}">'
        f'<subjectType code="person"/><nameAlias wholeName="Name {r}" strong="true"/></sanctionEntity>'
        for i, r in enumerate(refs))
    return f'<export xmlns="http://eu.europa.ec/fpi/fsd/export">{body}</export>'.encode()


class _Resp:
    def __init__(self, content, status=200):
        self.content, self.status_code = content, status

    def raise_for_status(self):
        if self.status_code != 200:
            raise requests.HTTPError(str(self.status_code))


class _Conn:
    def close(self):
        pass


def _held(refs):
    return {f"https://data.europa.eu/eu-financial-sanctions/{r}": {
        "id": i, "public_url": f"https://data.europa.eu/eu-financial-sanctions/{r}", "title": f"Name {r}",
        "summary": None, "body_md5": "x", "document_date": None, "removed_at": None, "source_kind": "fsd"}
        for i, r in enumerate(refs)}


REFS = [f"EU.{n}.1" for n in range(100)]


def _run(monkeypatch, content=None, status=200, held=REFS, argv=("--apply",), has_removed=True):
    written = {}
    monkeypatch.setattr(commission_sanctions.requests, "get",
                        lambda *a, **k: _Resp(_xml(REFS) if content is None else content, status))
    monkeypatch.setattr(job, "FLOOR", 90)
    monkeypatch.setattr(job.rw, "connect", lambda: _Conn())
    monkeypatch.setattr(job.stable_order, "keep_stored_order", lambda *a: None)
    monkeypatch.setattr(job.rw, "read_held", lambda *a: (_held(held), has_removed))
    monkeypatch.setattr(job.rw, "backup", lambda rows, t: written.setdefault("backup", rows))
    monkeypatch.setattr(job.rw, "write", lambda conn, b, t, result, mark: written.update(result=result, mark=mark))
    return job.main(list(argv)), written


def test_missing_entries_are_inserted_and_delisted_ones_marked_with_a_backup(monkeypatch):
    rc, w = _run(monkeypatch, content=_xml(REFS + ["EU.999.1"]), held=REFS + ["EU.555.5"])
    assert rc == 0 and w["mark"] is True
    assert [it.guid for it in w["result"]["new"]] == ["EU.999.1"]
    assert [r["public_url"] for r in w["backup"]] == ["https://data.europa.eu/eu-financial-sanctions/EU.555.5"]


@pytest.mark.parametrize("content,status", [(b"<export>cut", 200), (b"", 503), (None, 503)])
def test_an_unread_list_writes_nothing_and_fails(monkeypatch, content, status):
    rc, w = _run(monkeypatch, content=content, status=status)
    assert rc == 1 and not w


def test_a_short_list_is_refused(monkeypatch):
    rc, w = _run(monkeypatch, content=_xml(REFS[:50]))
    assert rc == 1 and not w


def test_over_five_percent_missing_marks_nothing_and_fails(monkeypatch):
    rc, w = _run(monkeypatch, content=_xml(REFS[:93]))
    assert rc == 1 and w["mark"] is False


def test_dry_run_and_a_missing_migration_write_nothing(monkeypatch):
    rc, w = _run(monkeypatch, argv=())
    assert rc == 0 and not w
    rc, w = _run(monkeypatch, has_removed=False)
    assert rc == 1 and not w


def test_the_title_is_a_latin_name_and_the_other_names_are_kept(monkeypatch):
    xml = (b'<export xmlns="x"><sanctionEntity euReferenceNumber="EU.1.1">'
           + '<nameAlias wholeName="ООО Ротор" strong="true" nameLanguage=""/>'.encode()
           + b'<nameAlias wholeName="Rotor Firm LLC" strong="true" nameLanguage="EN"/>'
           b'<nameAlias wholeName="Rotor" strong="false"/></sanctionEntity></export>')
    monkeypatch.setattr(commission_sanctions.requests, "get", lambda *a, **k: _Resp(xml))
    item = commission_sanctions.ingest_financial_sanctions()[0]
    assert item.title == "Rotor Firm LLC"
    assert "Aliases: Rotor; ООО Ротор" in item.body_txt


def test_the_title_is_the_oldest_latin_name_whatever_order_the_file_gives():
    names = [("Ahya Ul Turas", "EN", 896), ("Afghan Support Committee", "EN", 891),
             ("Comite", "FR", 10), ("Αφγανική", "EL", 5)]
    for order in (names, names[::-1]):
        assert commission_sanctions._title_name(order, []) == "Afghan Support Committee"


def test_the_regulation_day_is_stored_at_midnight_utc(monkeypatch):
    xml = (b'<export xmlns="x"><sanctionEntity euReferenceNumber="EU.1.1">'
           b'<regulation entryIntoForceDate="2003-07-07"/><nameAlias wholeName="A B" strong="true"/>'
           b'</sanctionEntity></export>')
    monkeypatch.setattr(commission_sanctions.requests, "get", lambda *a, **k: _Resp(xml))
    when = commission_sanctions.ingest_financial_sanctions()[0].document_date
    assert when.isoformat() == "2003-07-07T00:00:00+00:00"
