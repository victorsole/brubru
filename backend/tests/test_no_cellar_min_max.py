"""No MIN or MAX in a Cellar query (O320, B095). On 27 Dec 2026 Cellar's grouped MIN(?d) returned
wrong dates at random (125 to 830 wrong per read) and MIN(?t) a title in another language. Read
with SELECT DISTINCT and take the smallest in Python.

SAMPLE and GROUP_CONCAT are not banned: the three readers that use them were measured the same day
with 0 wrong (who_is_who_ingest, sync_secondary_acts_cellar, check_rsb_opinions_cellar; table in
docs/data_quality/odp_reform/round2/coordinator_r2_audit_a3.md, audit 9)."""
import pathlib
import re

BACKEND = pathlib.Path(__file__).resolve().parents[1]
# MIN(?x), MAX(DISTINCT ?x), MIN(STR(?x)): the "?" is SPARQL's; SQL columns have none.
AGGREGATE = re.compile(r"\b(?:MIN|MAX)\s*\(\s*(?:DISTINCT\s+)?(?:[A-Za-z]+\s*\(\s*)?\?[A-Za-z]", re.I)
ALLOWED: dict[str, str] = {}      # path relative to backend/ -> why its MIN or MAX is safe


def _offenders(root):
    found = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if path.suffix not in (".py", ".rq", ".sparql") or {"tests", "venv", ".venv", "node_modules"} & set(rel.parts):
            continue
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            if AGGREGATE.search(line) and not line.lstrip().startswith("#") and str(rel) not in ALLOWED:
                found.append(f"{rel}:{n}")
    return found


def test_no_cellar_query_aggregates_with_min_or_max():
    assert _offenders(BACKEND) == []


def test_the_scan_sees_them(tmp_path):
    (tmp_path / "q.py").write_text('Q = "SELECT (MIN(?d) AS ?date) (max(DISTINCT STR(?t)) AS ?t2)"\nSQL = "MIN(date)"\n')
    assert _offenders(tmp_path) == ["q.py:1"]
