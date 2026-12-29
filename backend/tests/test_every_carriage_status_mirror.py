"""A carriage status is copied in many places; none may lack a value (B225 added REJECTED)."""
import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from models.legislative_train import CarriageStatusEnum
from schemas.scrapers.legislative_train_schemas import CarriageStatus
from tests.pg_cluster import cluster, needs_postgres

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend" / "src"
VALUES = {s.value for s in CarriageStatusEnum}
LANGUAGES = ("en", "ca", "es", "fr", "it", "nl")


def read(path):
    return path.read_text(encoding="utf-8")


def test_models_schema_and_api_list_agree():
    from api.v1.metadata import PROCEDURE_STATUSES

    assert "rejected" in VALUES
    assert {s.value for s in CarriageStatus} == VALUES
    assert {s["slug"] for s in PROCEDURE_STATUSES} == VALUES
    assert f"the {len(VALUES)} procedure-status labels" in read(BACKEND / "api/v1/metadata.py")


@pytest.mark.parametrize("path", ["api/v1/procedures.py", "api/v2/legislative/oeil.py"])
def test_the_filter_descriptions_name_every_value(path):
    described = re.search(r'Where the file stands: ([a-z_ |]+)\.', read(BACKEND / path)).group(1)
    assert set(described.split(" | ")) == VALUES


def test_a_migration_adds_the_new_label_to_the_database_type():
    added = [label for path in BACKEND.glob("migrations/*.sql") for label in re.findall(
        r"ALTER TYPE carriagestatusenum ADD VALUE(?: IF NOT EXISTS)? '(\w+)'", read(path))]
    assert "REJECTED" in added


@needs_postgres
def test_the_migration_adds_the_label_and_can_run_twice():
    migration = read(BACKEND / "migrations/404_carriage_status_rejected.sql")
    with cluster() as engine:
        with engine.begin() as c:
            c.execute(text("CREATE TYPE carriagestatusenum AS ENUM ('TABLED', 'WITHDRAWN')"))
        for _ in range(2):
            with engine.begin() as c:
                c.exec_driver_sql(migration)
        with engine.connect() as c:
            assert c.execute(text("SELECT 'REJECTED'::carriagestatusenum::text")).scalar() == "REJECTED"


@pytest.mark.parametrize("component", ["legislative_trains", "legislative_file_detail",
                                       "amendments_tab", "my_tracked_files_tab"])
def test_every_colour_map_has_every_value(component):
    source = read(FRONTEND / f"components/bubble/{component}.tsx")
    block = source[source.index("const getStatusColor"):]
    block = block[:block.index("};")]
    assert set(re.findall(r"^\s*'?(\w+)'?: '#", block, re.MULTILINE)) == VALUES


@pytest.mark.parametrize("component", ["tracked_files_loader", "legislative_context_banner"])
def test_the_class_switches_know_the_closed_statuses(component):
    source = read(FRONTEND / f"components/amendator/{component}.tsx")
    for value in ("adopted", "completed", "withdrawn", "rejected", "blocked"):
        assert f"case '{value}':" in source, value


def test_the_pipeline_and_the_prediction_type_know_rejected():
    pipeline = read(FRONTEND / "components/bubble/stage_pipeline.tsx")
    assert "includes('rejected')" in pipeline and "amendmentsTab.statusRejected" in pipeline
    service = read(FRONTEND / "services/prediction_service.ts")
    assert "'rejected'" in re.search(r"export type OutcomeType = ([^;]+);", service).group(1)
    tab = read(FRONTEND / "components/bubble/predictions_tab.tsx")
    assert "predictionsTab.outcomeClass." in tab and "stage === 'rejected'" in tab
    for language in LANGUAGES:
        words = json.loads(read(FRONTEND / f"i18n/locales/{language}.json"))["predictionsTab"]
        assert words["outcomeClass"]["rejected"] == words["rejected"] and "{{rejected}}" in words["outcomeCounts"]


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_language_has_the_status_text(language):
    words = json.loads(read(FRONTEND / f"i18n/locales/{language}.json"))
    options = words["api"]["console"]["options"]
    assert not (VALUES - {"announced", "legislative_initiative"}) - set(options)
    assert options["rejected"] == words["amendmentsTab"]["statusRejected"] == {
        "en": "Rejected", "ca": "Rebutjat", "es": "Rechazado", "fr": "Rejeté", "it": "Respinto",
        "nl": "Verworpen"}[language]


def test_the_message_translations_have_rejected_in_every_language():
    for path in ("api/personalization.py", "services/proactive/trigger_engine.py"):
        source = read(BACKEND / path)
        assert source.count('"close to adoption":') == source.count('"rejected":') == 5, path


def test_the_notifier_and_the_impact_block_name_every_closed_status():
    from services.impact import personalised_impact as impact
    from services.notifications import carriage_status_notifier as notifier

    assert "REJECTED" in notifier._STATUS_PROSE and "REJECTED" in notifier._HIGH_PRIORITY_STATUSES
    assert set(impact._STATUS_NEXT_STEP) == VALUES


def test_the_predictor_the_seeder_the_cascade_and_the_analyzer_treat_rejected_as_over():
    from services.predictions.outcome_predictor import OutcomePredictor
    from services.tracking.tracked_files_seeder import CONCLUDED_STATUSES

    features = SimpleNamespace(current_status="rejected", days_in_current_status=900, procedure_ref="2026/0001(COD)",
                               carriage_id="x")
    predictor = OutcomePredictor.__new__(OutcomePredictor)
    predictor._model_version = "test"
    predicted = predictor._get_baseline_prediction(features)
    assert predicted.predicted_outcome == "rejected" and predicted.confidence > 0.95
    assert "REJECTED" in CONCLUDED_STATUSES
    for path, needle in (("services/compliance/regulatory_cascade.py", '"withdrawn", "rejected"}'),
                         ("services/scrapers/legislative_train_analyzer.py", "CarriageStatusEnum.REJECTED"),
                         ("services/predictions/timeline_predictor.py", '"REJECTED", "BLOCKED"'),
                         ("scripts/rescrape_carriages.py", "'rejected': CarriageStatusEnum.REJECTED"),
                         ("scripts/populate_carriages_fast.py", "'rejected': CarriageStatusEnum.REJECTED")):
        assert needle in read(BACKEND / path), path


def test_the_sweep_writes_a_rejection_from_any_step_and_then_leaves_the_row():
    from services.scrapers.oeil_procedure_parser import advance_status

    for current in ("tabled", "close_to_adoption", "completed", "adopted"):
        assert advance_status(current, "rejected") == "rejected"
    for current in ("rejected", "withdrawn", "blocked"):
        assert advance_status(current, "rejected") is None
        assert advance_status(current, "adopted") is None


def test_the_remaining_writers_and_readers_name_rejected():
    from services.scrapers.legislative_train_scraper import LegislativeTrainScraper

    assert LegislativeTrainScraper().status_mapping["rejected"].value == "rejected"
    sweep = read(BACKEND / "scripts/update_carriage_statuses_from_oeil.py")
    assert "current_status != CarriageStatusEnum.REJECTED" in sweep and "'WITHDRAWN', 'REJECTED')" in sweep
    assert "NOT IN ('ADOPTED', 'WITHDRAWN', 'REJECTED')" in read(BACKEND / "services/ai/context_builder.py")
    assert "may be rejected, withdrawn or blocked" in read(BACKEND / "services/compliance/proposal_preview.py")
    assert "'WITHDRAWN', 'REJECTED'])" in read(BACKEND / "services/predictions/feature_extractor.py")


def _status_lists(source):
    """Every list of status names in a module: Python literals and SQL IN (...) lists."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Set, ast.Tuple, ast.List)):
            names = [e.value if isinstance(e, ast.Constant) else getattr(e, "attr", None) for e in node.elts]
            yield node.lineno, {n.lower() for n in names if isinstance(n, str)}
    for found in re.finditer(r"\bIN\s*\(((?:\s*'\w+'\s*,?)+)\)", source):
        yield source.count("\n", 0, found.start()) + 1, {n.lower() for n in re.findall(r"'(\w+)'", found.group(1))}


def test_no_list_of_finished_statuses_leaves_rejected_out():
    """The cron scripts that archive and link files were missed by a hand-made list of mirrors."""
    seen, missing = 0, []
    for path in BACKEND.rglob("*.py"):
        if {"tests", "venv", ".venv", "node_modules"} & set(path.relative_to(BACKEND).parts):
            continue
        source = path.read_text(encoding="utf-8", errors="ignore")
        if not re.search(r"legislative_carriages|LegislativeCarriage|CarriageStatusEnum", source):
            continue
        for line, names in _status_lists(source):
            # "blocked" beside them and nothing else finished: the model's outcome classes
            if {"adopted", "withdrawn"} <= names and names != {"adopted", "blocked", "withdrawn"}:
                seen += 1
                if "rejected" not in names:
                    missing.append(f"{path.relative_to(BACKEND)}:{line}")
    assert seen >= 6 and not missing, (seen, missing)


def test_the_cron_scripts_and_the_small_mirrors_name_rejected():
    assert "'ADOPTED', 'WITHDRAWN', 'REJECTED')" in read(BACKEND / "scripts/link_consultations_to_files.py")
    assert '"WITHDRAWN", "REJECTED")' in read(BACKEND / "scripts/auto_archive_old_items.py")
    assert '"rejected": "red"' in read(BACKEND / "scripts/build_carriage_inventory_html.py")
    assert "withdrawn or rejected." in read(BACKEND / "api/predictions.py")


def test_the_timeline_treats_every_finished_status_as_finished():
    from datetime import date, timedelta

    from services.predictions import stage_timeline as st

    assert set(st.FINISHED_STATUSES) == {"adopted", "completed", "withdrawn", "rejected"}
    events = [{"date": "2026-03-05", "event_type": "Vote in committee"}]
    for status in st.FINISHED_STATUSES:
        forecast = st.forecast("2026/0001(INI)", status, events, [], {}, date(2026, 6, 1))
        outlook = st.outlook("2026/0001(INI)", status, events, {}, date(2026, 6, 1))
        assert forecast.stage in ("concluded", "withdrawn", "rejected") and outlook.observed, status
        assert not any(f.open_since for f in st.build_fates([("2026/0001(INI)", status, events)]).values()), status


def test_a_rejected_own_initiative_file_is_neither_open_nor_adopted():
    from datetime import date

    from services.predictions import stage_timeline as st

    ref, today = "2026/2072(INI)", date(2026, 12, 29)
    events = [{"date": "2026-12-01", "event_type": "Vote in committee"},
              {"date": "2026-12-17", "event_type": "Decision by Parliament"}]
    forecast = st.forecast(ref, "rejected", events, [], {}, today)
    assert (forecast.stage, forecast.stage_date, forecast.days_remaining) == ("rejected", date(2026, 12, 17), None)
    assert forecast.basis.startswith("Rejected on 2026-12-17")
    assert st.outlook(ref, "rejected", events, {}, today).outcome == "rejected"

    fates = st.build_fates([(ref, "rejected", iter(events))])
    committee = fates[("INI", st.COMMITTEE)]
    assert (committee.rejected, committee.adopted, committee.open_since) == ([16], [], [])
    other = st.outlook("2026/0009(INI)", "tabled", events[:1], fates, date(2026, 12, 3))
    assert (other.rejected, other.adopted, other.sample_size) == (1, 0, 1) and "1 rejected" in other.basis

    # no end date held: left out altogether; a refusal to open negotiations is not the end
    assert st.build_fates([(ref, "rejected", events[:1])]) == {}
    assert st.rejected_on([{"date": "2026-01-01", "event_type":
                            "Rejection by committee to open interinstitutional negotiations"}]) is None


def test_the_train_prediction_of_a_rejected_file_names_the_day_it_ended(monkeypatch):
    import uuid
    from datetime import date, datetime
    from types import SimpleNamespace

    from models.legislative_train import CarriageStatusEnum
    from services.predictions import stage_timeline as st
    from services.scrapers import legislative_train_analyzer as analyzer

    held = SimpleNamespace(oeil_procedure_ref="2026/2072(INI)", current_status=CarriageStatusEnum.REJECTED,
                           title="t", last_updated=datetime(2026, 12, 28))
    db = SimpleNamespace(query=lambda *a: SimpleNamespace(filter=lambda *f: SimpleNamespace(first=lambda: held)))
    found = st.forecast("2026/2072(INI)", "rejected",
                        [{"date": "2026-12-17", "event_type": "Decision by Parliament"}], [], {}, date(2026, 12, 29))
    monkeypatch.setattr(analyzer, "forecast_for", lambda db, ref: ("rejected", found))
    got = analyzer.LegislativeTrainAnalyzer(db).predict_timeline(uuid.uuid4())
    assert (got.estimated_completion_date, got.confidence, got.remaining_steps) == (datetime(2026, 12, 17), 1.0, [])
    monkeypatch.setattr(analyzer, "forecast_for", lambda db, ref: None)
    assert analyzer.LegislativeTrainAnalyzer(db).predict_timeline(uuid.uuid4()).estimated_completion_date is None
