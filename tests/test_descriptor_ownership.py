"""Stores must close only descriptors they own and must not drop live SQLite locks."""

from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys

import pytest

from subllm import adaptive, health
from subllm.interaction_store import InteractionStore
from subllm.kpi_usage import GatewayCostObserver

POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="POSIX record locks")


def test_health_state_never_closes_a_descriptor_twice(monkeypatch, tmp_path):
    real_close, stray = os.close, []

    def close(descriptor):
        try:
            os.fstat(descriptor)
        except OSError:
            stray.append(descriptor)
        real_close(descriptor)

    monkeypatch.setattr(health.os, "close", close)
    environ = {"SUBLLM_HEALTH_STATE_FILE": str(tmp_path / "health.json")}
    health._with_persisted_state(lambda state: None, environ=environ)
    health._with_persisted_state(environ=environ)
    assert stray == []
    assert stat.S_IMODE((tmp_path / "health.json.lock").stat().st_mode) == 0o600


def _other_process_can_write(path) -> bool:
    script = ("import sqlite3,sys\n"
              "db=sqlite3.connect(sys.argv[1],timeout=0)\n"
              "try: db.execute('BEGIN IMMEDIATE')\n"
              "except sqlite3.OperationalError: sys.exit(3)\n")
    return subprocess.run([sys.executable, "-c", script, str(path)], check=False).returncode == 0


@POSIX_ONLY
def test_adaptive_state_keeps_the_write_lock_while_another_caller_connects(tmp_path):
    config = {"state": str(tmp_path / "adaptive.sqlite3")}
    with adaptive._connect(config):
        pass
    assert stat.S_IMODE((tmp_path / "adaptive.sqlite3").stat().st_mode) == 0o600
    with adaptive._connect(config) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with adaptive._connect(config) as reader:
            reader.execute("SELECT count(*) FROM sweeps").fetchone()
        assert not _other_process_can_write(config["state"])


@POSIX_ONLY
def test_kpi_ledger_keeps_the_write_lock_while_it_is_reopened(tmp_path):
    path = tmp_path / "kpi.sqlite3"
    GatewayCostObserver(path, {})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    writer = sqlite3.connect(path, isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(GatewayCostObserver, "_db", _refuse_database)
            with pytest.raises(_Stop):
                GatewayCostObserver(path, {})
        assert not _other_process_can_write(path)
    finally:
        writer.close()


@POSIX_ONLY
def test_interaction_store_keeps_the_write_lock_while_another_caller_prepares_the_file(tmp_path, monkeypatch):
    from subllm import interaction_store

    directory = tmp_path / "interactions"
    directory.mkdir(mode=0o700)
    store = InteractionStore(directory)
    with store.connect("2026-12-19", write=True):
        pass
    path = directory / "2026-12-19.sqlite3"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    writer = sqlite3.connect(path, isolation_level=None)
    try:
        writer.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(interaction_store, "_sqlite_write_slot", _refuse_database)
        with pytest.raises(_Stop), store.connect("2026-12-19", write=True):
            pass
        assert not _other_process_can_write(path)
    finally:
        writer.close()


class _Stop(Exception):
    """End the constructor right after it has prepared the file."""


def _refuse_database(*_args, **_kwargs):
    raise _Stop
