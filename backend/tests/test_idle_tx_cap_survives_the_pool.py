"""The 5-minute idle-in-transaction cap holds on every pooled checkout (B221, 29 Dec 2026).

The connect listener's SET ran in the transaction psycopg2 opened for it; the pool's reset-on-return
rolled it back, so from the second checkout on the cap was 0 and production sessions sat idle in
transaction for 26 minutes, each holding one of the session pooler's 15 clients.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import pg_cluster

BACKEND = Path(__file__).resolve().parents[1]
PROBE = """
from sqlalchemy import text
from core.database import SessionLocal, engine
vals = []
for _ in range(3):
    s = SessionLocal()
    vals.append(s.execute(text("show idle_in_transaction_session_timeout")).scalar())
    s.rollback(); s.close()
print(type(engine.pool).__name__, ",".join(vals))
"""

available = all(pg_cluster.find_binary(b) for b in ("initdb", "pg_ctl", "postgres"))


@pytest.mark.skipif(pg_cluster.should_skip(available), reason="no PostgreSQL binaries (CI fails instead)")
@pytest.mark.parametrize("extra", [{"BRUBRU_LOCAL_POOL": "1"}, {"RAILWAY_ENVIRONMENT": "production"}, {}])
def test_cap_holds_on_every_checkout(extra):
    with pg_cluster.server() as srv:
        url = f"postgresql+psycopg2://{srv['user']}@{srv['host']}:{srv['port']}/{srv['dbname']}"
        env = {k: v for k, v in os.environ.items() if k not in ("RAILWAY_ENVIRONMENT", "BRUBRU_LOCAL_POOL")}
        env.update(extra, DATABASE_URL=url)
        out = subprocess.run([sys.executable, "-c", PROBE], cwd=BACKEND, env=env,
                             capture_output=True, text=True, timeout=120)
        assert out.returncode == 0, out.stderr[-800:]
        pool, vals = out.stdout.strip().splitlines()[-1].split()
        assert vals.split(",") == ["5min"] * 3, (pool, vals)
