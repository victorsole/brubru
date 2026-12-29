"""The throwaway-PostgreSQL tests may skip on a developer's machine, never in CI."""
from __future__ import annotations

import pytest

from tests import pg_cluster


def test_a_missing_binary_skips_locally_and_not_in_ci():
    assert pg_cluster.should_skip(False, environ={})
    assert not pg_cluster.should_skip(False, environ={"CI": "true"})
    assert not pg_cluster.should_skip(True, environ={})


def test_without_binaries_the_cluster_raises(monkeypatch):
    monkeypatch.setattr(pg_cluster, "AVAILABLE", False)
    with pytest.raises(RuntimeError, match="may not be skipped"):
        with pg_cluster.cluster():
            pass


def test_ubuntu_binaries_are_found_off_path_newest_first(monkeypatch, tmp_path):
    for version in ("9.6", "16"):
        binary = tmp_path / version / "bin" / "initdb"
        binary.parent.mkdir(parents=True)
        binary.write_text("")
    monkeypatch.setattr(pg_cluster.shutil, "which", lambda name: None)
    monkeypatch.setattr(pg_cluster, "UBUNTU_BINARIES", f"{tmp_path}/*/bin")
    assert pg_cluster.find_binary("initdb") == f"{tmp_path}/16/bin/initdb"
    assert pg_cluster.find_binary("pg_ctl") is None
