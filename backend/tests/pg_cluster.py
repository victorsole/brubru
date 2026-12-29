"""A throwaway PostgreSQL for tests that run real queries.

The binaries are taken from PATH, else from /usr/lib/postgresql/<version>/bin, where Debian and
Ubuntu (GitHub's runners) keep them off PATH. Without them these tests skip on a developer's
machine and FAIL in CI: a skip there would let the code they cover ship untested.
"""
from __future__ import annotations

import contextlib
import glob
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

import pytest
from sqlalchemy import create_engine


UBUNTU_BINARIES = "/usr/lib/postgresql/*/bin"


def _version(path: str) -> float:
    try:
        return float(Path(path).parent.parent.name)
    except ValueError:
        return 0.0


def find_binary(name: str):
    found = shutil.which(name)
    if found:
        return found
    hits = sorted(glob.glob(f"{UBUNTU_BINARIES}/{name}"), key=_version)   # 16 after 9.6, not before
    return hits[-1] if hits else None


def should_skip(available: bool, environ=None) -> bool:
    environ = os.environ if environ is None else environ
    return not available and environ.get("CI", "").lower() != "true"


INITDB, PG_CTL = find_binary("initdb"), find_binary("pg_ctl")
AVAILABLE = bool(INITDB and PG_CTL)
needs_postgres = pytest.mark.skipif(should_skip(AVAILABLE), reason="no PostgreSQL binaries")


@contextlib.contextmanager
def server():
    """A new cluster on a free port, as the arguments psycopg2.connect takes; deleted afterwards."""
    if not AVAILABLE:
        raise RuntimeError("No PostgreSQL binaries (initdb, pg_ctl) on PATH or under "
                           f"{UBUNTU_BINARIES}: these tests cannot run, and in CI they may not be skipped.")
    root = Path(tempfile.mkdtemp(prefix="brubru_pg_"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "LC_ALL": "C"}
    subprocess.run([INITDB, "-D", str(root / "data"), "-U", "t", "--auth=trust", "--no-locale", "-E", "UTF8"],
                   check=True, capture_output=True, env=env)
    subprocess.run([PG_CTL, "-D", str(root / "data"), "-l", str(root / "log"), "-w", "-o",
                    f"-p {port} -h 127.0.0.1 -k ''", "start"], check=True, capture_output=True, env=env)
    try:
        yield {"host": "127.0.0.1", "port": port, "user": "t", "dbname": "postgres"}
    finally:
        subprocess.run([PG_CTL, "-D", str(root / "data"), "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(root, ignore_errors=True)


@contextlib.contextmanager
def cluster():
    """An SQLAlchemy engine on a new cluster."""
    with server() as at:
        engine = create_engine(f"postgresql+psycopg2://t@{at['host']}:{at['port']}/postgres")
        try:
            yield engine
        finally:
            engine.dispose()
