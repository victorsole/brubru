"""Local scripts hold no idle connections (29 Dec 2026, EMAXCONNSESSION three times in a morning).

The Supabase session pooler admits 15 clients, production included. Off Railway the engine must be
NullPool; on Railway (and for a local backend that opts in) it keeps the bounded QueuePool.
"""
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
PROBE = "import core.database as d; print(type(d.engine.pool).__name__)"


def _pool_class(**extra):
    env = {k: v for k, v in os.environ.items() if k not in ("RAILWAY_ENVIRONMENT", "BRUBRU_LOCAL_POOL")}
    env.update(extra)
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=BACKEND, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]
    return out.stdout.strip().splitlines()[-1]


def test_local_script_engine_is_nullpool():
    assert _pool_class() == "NullPool"


def test_railway_keeps_its_queue_pool():
    assert _pool_class(RAILWAY_ENVIRONMENT="production") == "QueuePool"


def test_local_backend_can_opt_into_a_pool():
    assert _pool_class(BRUBRU_LOCAL_POOL="1") == "QueuePool"
