# -*- coding: utf-8 -*-
"""Tests des corrections du 2026-12-26 : suivi, site, dossier d'exclusion, fusion, persistance."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import agents_bourse as bp  # noqa: E402
import market_data_sources as sources  # noqa: E402
import merge_shards  # noqa: E402
import merge_universe  # noqa: E402
import suivi  # noqa: E402


# --- suivi : séances après l'heure d'alerte et fichier local corrompu -----

def test_seances_count_only_sessions_after_alert_time(tmp_path, monkeypatch):
    data_file = tmp_path / "suivi.json"
    monkeypatch.setattr(suivi, "DATA_FILE", data_file)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_WRITE_DEFER", raising=False)
    offline = tmp_path / "offline"
    (offline / "histories").mkdir(parents=True)
    dates = pd.date_range("2026-12-21", periods=4, freq="B")
    frame = pd.DataFrame({"Close": [10.0, 10.5, 11.0, 11.2]}, index=dates)
    frame.to_csv(offline / "histories" / "TST.PA.csv.gz", compression="gzip")
    alert = {
        "ticker": "TST.PA", "nom": "Test", "date_alerte": "2026-12-22T23:00:00+01:00",
        "prix_alerte": 10.0, "prix_cible": 20.0, "prix_stop": 5.0, "quantite": 25,
        "horizon": 30, "prix_actuel": 10.0, "seances": 0, "statut": "achat", "historique": [],
    }
    data_file.write_text(json.dumps({"alertes": [alert]}), encoding="utf-8")
    suivi.actualiser_suivi(offline_data_dir=offline)
    saved = json.loads(data_file.read_text(encoding="utf-8"))
    assert saved["alertes"][0]["seances"] == 2  # séances du 23 et du 24 seulement
    assert saved["alertes"][0]["prix_actuel"] == 11.2


def test_corrupted_local_suivi_is_backed_up_before_rewrite(tmp_path, monkeypatch):
    data_file = tmp_path / "suivi.json"
    monkeypatch.setattr(suivi, "DATA_FILE", data_file)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_WRITE_DEFER", raising=False)
    data_file.write_text("{ pas du json", encoding="utf-8")
    suivi.enregistrer_alerte({"ticker": "NEW.PA", "date_alerte": "2026-12-26T10:00:00+01:00", "prix_alerte": 10.0})
    backup = tmp_path / "suivi.json.corrompu"
    assert backup.exists() and backup.read_text(encoding="utf-8") == "{ pas du json"
    saved = json.loads(data_file.read_text(encoding="utf-8"))
    assert [a["ticker"] for a in saved["alertes"]] == ["NEW.PA"]


# --- site : p_win null sans trajectoire, actions lues, pas de onclick inline ─

def test_dashboard_handles_null_p_win_and_reads_actions():
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    assert "a.p_win === null" in source
    assert "const evaluee = Number.isFinite(probability);" in source
    assert "if (evaluee) {" in source
    assert "const trajectoireSvg = evaluee" in source
    assert 'trajectoire non calculée' in source
    assert "chargerActions" in source and "fusionnerActions" in source
    assert "onclick=" not in source
    assert "&#39;" in source


# --- dossier d'exclusion : échec fermé -------------------------------------

def test_exclusion_folder_fails_closed_when_github_read_fails(monkeypatch):
    monkeypatch.setattr(bp, "github_enabled", lambda: True)
    monkeypatch.setattr(bp, "github_read", lambda name: (None, None))
    monkeypatch.setattr(bp, "_github_file_state", lambda name: ("error", None))
    with pytest.raises(bp.ExclusionFolderError):
        bp.load_exclusion_tickers()


def test_exclusion_folder_accepts_absent_suivi(monkeypatch):
    monkeypatch.setattr(bp, "github_enabled", lambda: True)
    monkeypatch.setattr(bp, "github_read", lambda name: (None, None))
    monkeypatch.setattr(bp, "_github_file_state", lambda name: ("absent", None))
    assert bp.load_exclusion_tickers() == set()


# --- fusion : transaction annulée, bandes reprises, écart de comptage ---

def test_merge_universe_rolls_back_on_bad_shard_update(tmp_path, monkeypatch):
    monkeypatch.setattr(bp, "CACHE_FILE", tmp_path / "cache.sqlite3")
    bp.cache_connection().close()
    shards_dir = tmp_path / "shards"
    shards_dir.mkdir()
    out_dir = tmp_path / "out"
    payload = {
        "version": 1, "generation_id": "GEN1", "created_at": "2026-12-26T10:00:00+01:00",
        "updated_at": "2026-12-26T10:00:00+01:00", "shard": 0, "total_shards": 1,
        "bands": [[1.0, 2.0]], "discovery_status": "complete", "collection_complete": True,
        "candidates": [], "symbols": {}, "incomplete_symbols": {}, "diagnostics": {},
        "band_report": {"completed": [[1.0, 2.0]], "incomplete": [], "quotes": {}},
        "trash_updates": [
            ["GOOD.PA", "prix_hors_plage", "", 1000.0, 2000.0],
            ["BAD.PA", "prix_hors_plage", "", "pas_un_nombre", 2000.0],
        ],
        "isin_updates": [], "isin_lookup_updates": [],
    }
    (shards_dir / "universe_shard_0.json").write_text(json.dumps(payload), encoding="utf-8")
    result = merge_universe.merge(shards_dir, out_dir, expected_shards=1)
    assert result["ok"] is False
    conn = bp.cache_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM trash_memory").fetchone()[0] == 0
    finally:
        conn.close()


def test_merge_shards_returns_error_on_mismatch_even_with_missing_shard(tmp_path, monkeypatch):
    shards = tmp_path / "shards"
    directory = shards / "bourse-pepites-shard-0"
    (directory / "histories").mkdir(parents=True)
    manifest = {
        "created_at": "2026-12-26T10:00:00+01:00", "histories_available": 2,
        "tickers_requested": 2, "tickers_processed": 2, "failed_or_pending": 0,
        "primary_collection_complete": True, "universe_generation_id": "G1",
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (directory / "metadata.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["merge_shards.py", "merge", "--shards-root", str(shards), "--out", str(tmp_path / "out"), "--expected", "2"])
    assert merge_shards.main() == 2


# --- persist_history : checkpoint WAL contrôlé -----------------------------

def test_save_refuses_unchecked_wal_checkpoint():
    source = (ROOT / "persist_history.py").read_text(encoding="utf-8")
    assert "Checkpoint WAL incomplet" in source
    assert "Fichier WAL encore présent après checkpoint" in source


# --- collecte : pause des fondamentaux sans arrêter les historiques -------

def test_fundamentals_pause_does_not_open_yahoo_circuit():
    source = (ROOT / "collect_market_data.py").read_text(encoding="utf-8")
    assert "Fondamentaux Yahoo en pause" in source
    assert "FUNDAMENTALS_PAUSED = True" in source
    assert 'open_yahoo_circuit(f"fondamentaux' not in source


# --- sources : 404 Euronext et correspondance par nom seule ---------------

def test_euronext_404_is_not_counted_as_failure(monkeypatch):
    sources.reset_euronext_state()

    class Resp:
        status_code = 404
        content = b""

    monkeypatch.setattr(sources.requests, "get", lambda *a, **k: Resp())
    assert sources.fetch_euronext_history("FR0000120073", "XPAR", "2025-01-01", "2026-01-01") == []
    assert sources._euronext_failures == 0


def test_resolve_isin_rejects_name_only_without_confirmed_venue(monkeypatch):
    sources._last_reference_call = 0.0

    class Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return [{"ticker": "AUTRE", "name": "Acme Corporation", "venue": "", "key": "FR0000120073"}]

    monkeypatch.setattr(sources.requests, "get", lambda *a, **k: Resp())
    monkeypatch.setattr(sources, "_last_reference_call", 0.0)
    isin, statut = sources.resolve_isin("ACME.PA", exchange="PAR", company_name="Acme Corporation")
    assert isin is None and statut in {"unknown", "ambiguous"}


# --- workflows et seuils ---------------------------------------------------

def test_no_workflow_uses_schedule_trigger():
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        assert "schedule:" not in path.read_text(encoding="utf-8"), path.name


def test_test_telegram_workflow_is_bounded():
    source = (ROOT / ".github/workflows/test-telegram.yml").read_text(encoding="utf-8")
    assert "timeout-minutes:" in source
    assert "permissions:" in source
    assert "concurrency:" in source


def test_scan_workflow_validates_json_before_commit():
    source = (ROOT / ".github/workflows/bourse-pepites.yml").read_text(encoding="utf-8")
    assert "JSON de suivi valides" in source
    assert "json.loads(path.read_text(encoding=\"utf-8\"))" in source


def test_net_gain_is_checked_at_max_entry_price():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "net, net_pct = net_gain(max_entry, exit_price, qty)" in source
