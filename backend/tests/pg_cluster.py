"""A throwaway PostgreSQL for tests that run real queries. AVAILABLE is False where no binaries are."""
from __future__ import annotations

import contextlib
import glob
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

from sqlalchemy import create_engine


def _binary(name: str):
    found = shutil.which(name)
    if found:
        return found
    hits = sorted(glob.glob(f"/usr/lib/postgresql/*/bin/{name}"))
    return hits[-1] if hits else None


INITDB, PG_CTL = _binary("initdb"), _binary("pg_ctl")
AVAILABLE = bool(INITDB and PG_CTL)


@contextlib.contextmanager
def cluster():
    """An engine on a new cluster on a free port; the cluster is deleted afterwards."""
    root = Path(tempfile.mkdtemp(prefix="brubru_pg_"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "LC_ALL": "C"}
    subprocess.run([INITDB, "-D", str(root / "data"), "-U", "t", "--auth=trust", "-E", "UTF8"],
                   check=True, capture_output=True, env=env)
    subprocess.run([PG_CTL, "-D", str(root / "data"), "-l", str(root / "log"), "-w", "-o",
                    f"-p {port} -h 127.0.0.1 -k ''", "start"], check=True, capture_output=True, env=env)
    engine = create_engine(f"postgresql://t@127.0.0.1:{port}/postgres")
    try:
        yield engine
    finally:
        engine.dispose()
        subprocess.run([PG_CTL, "-D", str(root / "data"), "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(root, ignore_errors=True)
