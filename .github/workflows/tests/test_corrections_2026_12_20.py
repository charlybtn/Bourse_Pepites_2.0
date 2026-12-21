# -*- coding: utf-8 -*-
"""Tests des corrections du 2026-12-20 (échec du run Mémoire #92).

Couvre : reset puis sauvegarde, garde des 50 %, cohérence des workflows, github_delete.
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github" / "workflows"
sys.path.insert(0, str(ROOT))


def _load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@pytest.fixture()
def persist_env(tmp_path, monkeypatch):
    """Dépôt de travail + origine bare locale, avec persist_history pointé dessus."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    _git("init", "-q", "--bare", str(origin), cwd=tmp_path)
    work.mkdir()
    _git("init", "-q", cwd=work)
    _git("config", "user.email", "test@example.com", cwd=work)
    _git("config", "user.name", "test", cwd=work)
    (work / "README.txt").write_text("x", encoding="utf-8")
    _git("add", ".", cwd=work)
    _git("commit", "-qm", "init", cwd=work)
    _git("remote", "add", "origin", str(origin), cwd=work)
    import persist_history as ph

    monkeypatch.setattr(ph, "ROOT", work)
    monkeypatch.setattr(ph, "DB", work / "cache_bourse.sqlite3")
    monkeypatch.setattr(ph, "BRANCH", "history-store-discovery")
    monkeypatch.delenv("FORCE_SNAPSHOT_SAVE", raising=False)
    return ph, work


def _fill_discovery_db(db_path, trash=3000, universe=800, isin=800):
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE trash_memory (ticker TEXT PRIMARY KEY, rejected_at REAL NOT NULL, expires_at REAL NOT NULL, reason TEXT NOT NULL, isin TEXT NOT NULL DEFAULT '')")
    conn.execute("CREATE TABLE universe_membership (ticker TEXT PRIMARY KEY, tier TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL)")
    conn.execute("CREATE TABLE isin_registry (ticker TEXT PRIMARY KEY, isin TEXT NOT NULL, source TEXT NOT NULL, verified_at REAL NOT NULL)")
    now = time.time()
    conn.executemany("INSERT INTO trash_memory VALUES (?,?,?,?,?)", [(f"T{i}.PA", now, now + 86400, "prix_hors_plage", "") for i in range(trash)])
    conn.executemany("INSERT INTO universe_membership VALUES (?,?,?,?)", [(f"U{i}.PA", "ok", "", now) for i in range(universe)])
    conn.executemany("INSERT INTO isin_registry VALUES (?,?,?,?)", [(f"U{i}.PA", "FR0000000000", "yahoo", now) for i in range(isin)])
    conn.commit()
    conn.close()


def _clear_universe_tables(db_path):
    conn = sqlite3.connect(db_path)
    for table in ("trash_memory", "universe_membership"):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    conn.close()


def test_save_refused_after_reset_without_force(persist_env):
    """Reproduit l'échec du run #92 : reset puis save sans FORCE_SNAPSHOT_SAVE."""
    ph, work = persist_env
    _fill_discovery_db(ph.DB)
    ph.save()
    _clear_universe_tables(ph.DB)
    with pytest.raises(ph.PersistError, match="FORCE_SNAPSHOT_SAVE"):
        ph.save()


def test_save_accepted_after_reset_with_force(persist_env, monkeypatch):
    """Correction : avec FORCE_SNAPSHOT_SAVE=1, le snapshot réinitialisé est publié."""
    ph, work = persist_env
    _fill_discovery_db(ph.DB)
    ph.save()
    _clear_universe_tables(ph.DB)
    monkeypatch.setenv("FORCE_SNAPSHOT_SAVE", "1")
    assert ph.save() == 0
    meta = ph._read_remote_meta(ph._fetch_branch())
    assert meta is not None
    assert meta["rows"] == 800  # seules les lignes de isin_registry subsistent


def test_guard_still_blocks_without_force_when_db_is_much_smaller(persist_env):
    ph, work = persist_env
    _fill_discovery_db(ph.DB, trash=4000, universe=1000, isin=1000)
    ph.save()
    ph.DB.unlink()
    _fill_discovery_db(ph.DB, trash=10, universe=10, isin=10)
    with pytest.raises(ph.PersistError):
        ph.save()


def test_reset_workflow_forces_save_only_in_reset_job():
    wf = _load("bourse-pepites-memoire.yml")
    reset_steps = wf["jobs"]["reset-universe"]["steps"]
    forced = [s for s in reset_steps if s.get("env", {}).get("FORCE_SNAPSHOT_SAVE") == "1"]
    assert forced, "reset-universe doit forcer la sauvegarde"
    for job_name, job in wf["jobs"].items():
        if job_name == "reset-universe":
            continue
        for step in job["steps"]:
            assert "FORCE_SNAPSHOT_SAVE" not in str(step.get("env", {})), f"FORCE_SNAPSHOT_SAVE interdit dans {job_name}"


def test_reset_workflow_resets_all_twelve_shard_databases():
    wf = _load("bourse-pepites-memoire.yml")
    text = "\n".join(str(s.get("run", "")) for s in wf["jobs"]["reset-universe"]["steps"])
    assert "seq 0 11" in text
    assert "reset_universe.py" in text


def test_discover_universe_uses_discovery_branch():
    wf = _load("bourse-pepites-memoire.yml")
    assert wf["jobs"]["discover-universe"]["env"]["SHARD"] == "discovery"


def test_cache_not_restored_after_reset_all():
    wf = _load("bourse-pepites-memoire.yml")
    for job_name in ("discover-universe", "collect"):
        cache_steps = [s for s in wf["jobs"][job_name]["steps"] if str(s.get("uses", "")).startswith("actions/cache@")]
        assert cache_steps, job_name
        assert "inputs.reset_all != true" in str(cache_steps[0].get("if", "")), job_name


def test_merge_universe_saves_only_on_success():
    wf = _load("bourse-pepites-memoire.yml")
    steps = wf["jobs"]["merge-universe"]["steps"]
    save = [s for s in steps if "persist_history.py save" in str(s.get("run", ""))]
    assert len(save) == 1
    assert str(save[0].get("if", "")).strip() == "success()"


def test_scanner_workflow_fails_loudly_without_artifact():
    wf = _load("bourse-pepites.yml")
    steps = wf["jobs"]["scan"]["steps"]
    guard = [s for s in steps if "artifact_found != 'true'" in str(s.get("if", ""))]
    assert guard, "le scanner doit échouer explicitement sans artefact"
    assert "exit 1" in guard[0]["run"]


class _Resp:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


@pytest.fixture()
def bp(monkeypatch):
    import agents_bourse as bp

    monkeypatch.setattr(bp, "DRY_RUN", False)
    monkeypatch.setattr(bp, "github_enabled", lambda: True)
    monkeypatch.setattr(bp, "github_headers", lambda: {"Authorization": "Bearer x"})
    monkeypatch.setattr(bp, "github_read", lambda name: (None, None))
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    return bp


def test_github_delete_returns_true_only_when_file_confirmed_absent(bp, monkeypatch):
    monkeypatch.setattr(bp.requests, "get", lambda *a, **k: _Resp(404))
    assert bp.github_delete("x.json", "m") is True


def test_github_delete_returns_false_when_state_is_unknown(bp, monkeypatch):
    monkeypatch.setattr(bp.requests, "get", lambda *a, **k: _Resp(500))
    assert bp.github_delete("x.json", "m") is False


def test_github_delete_returns_false_on_network_error(bp, monkeypatch):
    def boom(*a, **k):
        raise bp.requests.RequestException("réseau")

    monkeypatch.setattr(bp.requests, "get", boom)
    assert bp.github_delete("x.json", "m") is False


def test_github_delete_returns_false_when_api_refuses_deletion(bp, monkeypatch):
    monkeypatch.setattr(bp, "github_read", lambda name: (None, "sha123"))
    monkeypatch.setattr(bp.requests, "delete", lambda *a, **k: _Resp(403))
    assert bp.github_delete("x.json", "m") is False


def test_github_delete_uses_sha_found_by_state_lookup(bp, monkeypatch):
    monkeypatch.setattr(bp.requests, "get", lambda *a, **k: _Resp(200, {"sha": "abc"}))
    sent = {}

    def fake_delete(url, headers, json, timeout):
        sent.update(json)
        return _Resp(200)

    monkeypatch.setattr(bp.requests, "delete", fake_delete)
    assert bp.github_delete("x.json", "m") is True
    assert sent["sha"] == "abc"
