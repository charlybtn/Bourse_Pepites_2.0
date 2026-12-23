# -*- coding: utf-8 -*-
"""Tests des corrections du 2026-12-23 : suivi différé, horizon, curseur de shard, tri, poubelle."""
from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import agents_bourse as bp  # noqa: E402
import suivi  # noqa: E402


class _RemoteResp:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload


def test_deferred_write_keeps_both_new_alerts(tmp_path, monkeypatch):
    suivi_file = tmp_path / "suivi.json"
    monkeypatch.setattr(suivi, "DATA_FILE", suivi_file)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_WRITE_DEFER", "1")
    remote = {"alertes": [{"ticker": "OLD.PA", "date_alerte": "2026-12-20T10:00:00+01:00", "statut": "achat"}], "maj": "2026-12-20T10:00:00+01:00"}
    resp = _RemoteResp({"sha": "abc", "content": base64.b64encode(json.dumps(remote).encode()).decode()})
    remote_reads = []
    monkeypatch.setattr(suivi.requests, "get", lambda *a, **k: remote_reads.append(1) or resp)
    monkeypatch.setattr(suivi.requests, "put", lambda *a, **k: pytest.fail("écriture GitHub interdite en différé"))
    suivi_file.write_text(json.dumps(remote), encoding="utf-8")
    suivi.enregistrer_alerte({"ticker": "AAA.PA", "date_alerte": "2026-12-23T10:00:00+01:00", "prix_alerte": 10.0})
    suivi.enregistrer_alerte({"ticker": "BBB.PA", "date_alerte": "2026-12-23T11:00:00+01:00", "prix_alerte": 20.0})
    saved = json.loads(suivi_file.read_text(encoding="utf-8"))
    assert {a["ticker"] for a in saved["alertes"]} == {"OLD.PA", "AAA.PA", "BBB.PA"}
    assert remote_reads == []


def test_alert_expires_on_sessions_since_alert_not_context(tmp_path, monkeypatch):
    suivi_file = tmp_path / "suivi.json"
    monkeypatch.setattr(suivi, "DATA_FILE", suivi_file)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.setenv("GITHUB_WRITE_DEFER", "1")
    dates = pd.bdate_range(end="2026-12-11", periods=40)
    alert_day = dates[25].date().isoformat()
    frame = pd.DataFrame({"Close": [10.0 + i * 0.01 for i in range(len(dates))]}, index=dates)
    base = {
        "nom": "Test", "date_alerte": alert_day + "T10:00:00+01:00", "prix_alerte": 10.2,
        "prix_cible": 100.0, "prix_stop": 1.0, "quantite": 20, "prix_actuel": 10.2,
        "seances": 0, "statut": "achat", "historique": [],
    }
    alertes = [
        {**base, "ticker": "AAA.PA", "horizon": 20},
        {**base, "ticker": "BBB.PA", "horizon": 15},
    ]
    suivi_file.write_text(json.dumps({"alertes": alertes, "maj": ""}), encoding="utf-8")
    monkeypatch.setattr(suivi, "_history_for_ticker", lambda *a, **k: frame)
    suivi.actualiser_suivi()
    saved = {a["ticker"]: a for a in json.loads(suivi_file.read_text(encoding="utf-8"))["alertes"]}
    assert saved["AAA.PA"]["seances"] == 15
    assert len(saved["AAA.PA"]["historique"]) == 25
    assert saved["AAA.PA"]["statut"] == "achat"  # 25 lignes dont 10 de contexte : ne doit pas expirer
    assert saved["BBB.PA"]["statut"] == "delai_depasse"  # 15 séances atteintes pour un horizon de 15


def test_shard_progress_is_read_back_from_discovery_state(tmp_path, monkeypatch):
    monkeypatch.setattr(bp, "CACHE_FILE", tmp_path / "cache.sqlite3")
    monkeypatch.setattr(bp, "STATE_FILE", tmp_path / "missing_state.json")
    monkeypatch.setattr(bp, "github_read", lambda name: (None, None))
    bp.cache_connection().close()
    universe = {
        "generation_id": "G3",
        "discovery_status": "complete",
        "candidates": ["AAA.PA", "BBB.PA", "CCC.PA"],
        "review": [],
        "incomplete_symbols": {},
        "memory": {},
    }
    state = {
        "version": 6, "cree_le": "2026-12-23T10:00:00+01:00", "curseur": 2,
        "candidats": ["AAA.PA", "BBB.PA", "CCC.PA"],
        "a_reessayer": [], "a_verifier": [], "candidats_secondaires": [],
        "raisons_secondaires": {}, "curseur_secondaire": 0, "a_reessayer_secondaire": [],
        "screener_diagnostics": {}, "raisons_verification": {}, "incomplete_symbols": {},
        "universe_generation_id": "G3", "memoire_decouverte": "G3",
    }
    conn = bp.cache_connection()
    conn.execute(
        "INSERT INTO discovery_state(key,payload,updated_at) VALUES(?,?,?)",
        (f"progress:{bp.STATE_FILE.name}", json.dumps(state), time.time()),
    )
    conn.commit()
    conn.close()
    tickers, cursor, loaded = bp.load_shard_universe(universe, 0, 1)
    assert cursor == 2
    assert tickers == ["AAA.PA", "BBB.PA", "CCC.PA"]
    assert loaded["curseur"] == 2


def test_new_shard_universe_orders_candidates_without_history_then_oldest(tmp_path, monkeypatch):
    monkeypatch.setattr(bp, "CACHE_FILE", tmp_path / "cache.sqlite3")
    monkeypatch.setattr(bp, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(bp, "github_read", lambda name: (None, None))
    now_ts = time.time()
    conn = bp.cache_connection()
    conn.execute("INSERT INTO histories(ticker,fetched_at,payload) VALUES(?,?,?)", ("NEWEST.PA", now_ts, b"x"))
    conn.execute("INSERT INTO histories(ticker,fetched_at,payload) VALUES(?,?,?)", ("OLDEST.PA", now_ts - 86400, b"x"))
    conn.commit()
    conn.close()
    universe = {
        "generation_id": "G4", "discovery_status": "complete",
        "candidates": ["MISSING.PA", "NEWEST.PA", "OLDEST.PA"],
        "review": [], "incomplete_symbols": {}, "memory": {},
    }
    tickers, cursor, state = bp.load_shard_universe(universe, 0, 1)
    assert cursor == 0
    assert tickers == ["MISSING.PA", "OLDEST.PA", "NEWEST.PA"]


def test_not_pea_trash_entries_are_purged(tmp_path, monkeypatch):
    monkeypatch.setattr(bp, "CACHE_FILE", tmp_path / "cache.sqlite3")
    now_ts = time.time()
    conn = bp.cache_connection()
    conn.execute(
        "INSERT INTO trash_memory(ticker,rejected_at,expires_at,reason,isin) VALUES(?,?,?,?,?)",
        ("PEA.PA", now_ts, now_ts + 86400, "not_pea", ""),
    )
    conn.commit()
    conn.close()
    assert "PEA.PA" not in bp._active_trash_tickers()


def test_telemetry_exposes_score_min_and_volume_ratio():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert '"score_min": CFG.score_min' in source
    assert '"min_volume_ratio": CFG.min_volume_ratio' in source
