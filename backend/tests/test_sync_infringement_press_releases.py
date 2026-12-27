"""Infringement press releases: main() against a fake register, press corner and store."""
from datetime import date

import requests

import scripts.sync_infringement_press_releases as job


class _Conn:
    def close(self):
        pass


def _run(monkeypatch, argv=("--apply",), down=(), wanted=None, held=("IP_25_1",)):
    wanted = {"IP_25_1": {"day": date(2025, 1, 1), "states": {"ES"}},
              "IP_26_2626": {"day": date(2026, 12, 16), "states": {"PT"}},
              "INF_26_5": {"day": date(2026, 7, 1), "states": {"PT", "ES"}},
              "IP_12_9": {"day": date(2012, 1, 1), "states": set()}} if wanted is None else wanted
    stored, asked = [], []

    class _Resp:
        def __init__(self, ref):
            self.ref = ref
            self.content = b"" if ref == "IP/12/9" else b"x"

        def raise_for_status(self):
            pass

        def json(self):
            return {"eventDate": "2026-12-16", "docuLanguageResource": {
                "title": "Commission decides to refer  Portugal to the Court",
                "htmlContent": "<p>Today the Commission decided.</p>"}}

    def get(url, params, **kw):
        asked.append(params["reference"])
        if params["reference"] in down or "*" in down:
            raise requests.ConnectionError("down")
        return _Resp(params["reference"])

    monkeypatch.setattr(job.requests, "get", get)
    monkeypatch.setattr(job.time, "sleep", lambda s: None)
    monkeypatch.setattr(job.rw, "connect", lambda: _Conn())
    monkeypatch.setattr(job, "read_wanted", lambda c: (wanted, set(held)))
    monkeypatch.setattr(job, "store", stored.extend)
    return job.main(list(argv)), stored, asked


def test_references_are_read_in_one_form():
    assert [job.ref_of(v) for v in ("IP-12-1017", "ip_26_2843", "IP/21/224",
                                    "https://ec.europa.eu/commission/presscorner/detail/EN/inf_25_2747", "n/a")] \
        == ["IP_12_1017", "IP_26_2843", "IP_21_224", "INF_25_2747", None]


def test_missing_releases_are_read_newest_first_with_their_whole_text(monkeypatch):
    rc, stored, asked = _run(monkeypatch)
    assert rc == 0 and asked == ["IP/26/2626", "INF/26/5", "IP/12/9"]
    first, package = stored
    assert first["inf_reference"] == "IP_26_2626" and first["member_state"] == "PT"
    assert first["procedure_stage"] == "referral_to_court" and first["summary"] == "Today the Commission decided."
    assert first["title"] == "Commission decides to refer Portugal to the Court"
    assert package["member_state"] is None and package["procedure_stage"] is None


def test_a_dry_run_and_an_empty_register_write_nothing(monkeypatch):
    assert _run(monkeypatch, argv=())[:2] == (0, [])
    assert _run(monkeypatch, wanted={})[:2] == (1, [])


def test_unanswered_is_degraded_and_nothing_answered_fails(monkeypatch, capsys):
    rc, stored, _ = _run(monkeypatch, down=("IP/26/2626",))
    assert rc == 0 and [r["inf_reference"] for r in stored] == ["INF_26_5"]
    assert "[SYNC_STATUS] degraded: 1 releases unanswered" in capsys.readouterr().out
    assert _run(monkeypatch, down=("*",))[0] == 1
