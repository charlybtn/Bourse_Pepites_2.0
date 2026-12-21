# -*- coding: utf-8 -*-
"""Tests du 2026-12-21 : un historique faible (plancher à 209 séances) passe avec l'avertissement ⚠️ au lieu d'être rejeté."""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import agents_bourse as bp  # noqa: E402
import collect_market_data as collect  # noqa: E402
import merge_shards  # noqa: E402

FLOOR = bp.HISTORY_WEAK_MIN_SESSIONS
FULL = bp.HISTORY_FULL_SESSIONS


def history(rows, seed=7):
    rng = np.random.default_rng(seed)
    index = pd.bdate_range(end=pd.Timestamp.now().normalize() - pd.Timedelta(days=3), periods=rows)
    close = 20 * np.exp(np.cumsum(rng.normal(0.0004, 0.012, rows)))
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99, "Close": close, "Volume": rng.integers(5000, 9000, rows)}, index=index)


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(bp, "CACHE_FILE", tmp_path / "cache.sqlite3")
    monkeypatch.setattr(bp, "DEADLINE", None)
    monkeypatch.setattr(bp, "OFFLINE_DATA_DIR", None)
    monkeypatch.setattr(bp, "yahoo_circuit_is_open", lambda: False)
    monkeypatch.setattr(bp, "wait_for_yahoo_request", lambda label="": None)
    bp.reset_history_failures()
    bp.STATS = {}
    bp.cache_connection().close()
    return tmp_path


def test_floor_is_above_the_simulation_minimum():
    # bootstrap_probability exige 150 rendements ; le plancher garde une marge pour la séance partielle
    assert FLOOR >= 152
    assert FULL == 210


def test_indicators_accept_a_weak_history_and_flag_it():
    ind = bp.indicators(history(FLOOR + 20))
    assert ind is not None
    assert ind["weak_history"] is True
    assert ind["history_sessions"] >= FLOOR
    assert ind["trend"] is False   # moyenne mobile 200 jours indisponible : prudence


def test_indicators_reject_below_the_floor_and_do_not_flag_full_history():
    assert bp.indicators(history(FLOOR - 5)) is None
    full = bp.indicators(history(FULL + 30))
    assert full is not None and full["weak_history"] is False


def test_probability_simulation_runs_on_a_weak_history():
    boot = bp.bootstrap_probability(history(FLOOR + 20), target_pct=4.0, stop_pct=2.0)
    assert boot is not None and 0.0 <= boot["p_win"] <= 1.0


def test_technical_score_works_on_a_weak_history():
    ind = bp.indicators(history(FLOOR + 20))
    score, reasons = bp.technical_score(ind)
    assert isinstance(score, int) and "cours au-dessus de la MM200" not in reasons


def test_cached_history_accepts_weak_and_rejects_very_short(cache):
    conn = bp.cache_connection()
    try:
        bp.save_cached_history(conn, "WEAK.PA", history(FLOOR + 10))
        bp.save_cached_history(conn, "TINY.PA", history(FLOOR - 20))
        assert bp.load_cached_history(conn, "WEAK.PA") is not None
        assert bp.load_cached_history(conn, "TINY.PA") is None
    finally:
        conn.close()


def test_download_keeps_weak_history_and_counts_it(cache, monkeypatch):
    monkeypatch.setattr(bp, "_load_parquet_cache", lambda *a, **k: None)
    monkeypatch.setattr(bp, "_save_parquet_cache", lambda *a, **k: None)
    raw = pd.concat({"WEAK.PA": history(FLOOR + 15), "MID.PA": history(FLOOR - 30), "TINY.PA": history(40)}, axis=1)
    monkeypatch.setattr(bp.yf, "download", lambda *a, **k: raw)
    result, missing, _ = bp.download_histories(["WEAK.PA", "MID.PA", "TINY.PA"])
    assert list(result) == ["WEAK.PA"]
    assert set(missing) == {"MID.PA", "TINY.PA"}
    assert bp.STATS.get("history_weak_accepted") == 1
    assert bp.history_failure_summary() == {"historique_tres_court_60_a_plancher": 1, "historique_tres_court_moins_60": 1}


def test_very_short_reasons_are_not_retried_in_the_same_run():
    assert bp.is_very_short_reason("historique_tres_court_moins_60")
    assert bp.is_very_short_reason("historique_tres_court_60_a_plancher")
    assert not bp.is_very_short_reason("lot_vide_ou_erreur")
    assert not bp.is_very_short_reason("absent_reponse_yahoo")


def alert(weak, sessions=180, isin="FR0000120073"):
    return {"name": "Société Test", "isin": isin, "ticker": "TST.PA", "price": 10.0, "max_entry": 10.2, "exit_price": 11.5,
            "stop_pct": 5.0, "net_gain": 60.0, "net_pct": 3.0, "score": 70, "p_win": 0.65, "summary": "Description",
            "last_date": "2026-12-18", "weak_history": weak, "history_sessions": sessions}


def test_alert_shows_the_weak_history_warning(cache):
    text = bp.format_alerts([alert(True, 180)])
    assert "⚠️ Attention historique faible : 180 séances (moins de 210)" in text


def test_alert_without_weak_history_has_no_warning(cache):
    assert "historique faible" not in bp.format_alerts([alert(False, 260)])


def test_alert_can_show_both_warnings(cache):
    text = bp.format_alerts([alert(True, 180, isin="")])
    assert "⚠️ Attention historique faible" in text and "⚠️ Information manquante : ISIN" in text


def test_export_transmits_weak_histories_and_flags_them(cache, tmp_path):
    conn = bp.cache_connection()
    try:
        for symbol, rows in (("FULL.PA", FULL + 40), ("WEAK.PA", FLOOR + 10), ("TINY.PA", FLOOR - 20)):
            bp.save_cached_history(conn, symbol, history(rows))
            conn.execute("INSERT INTO universe_membership(ticker,tier,reason,updated_at) VALUES(?,?,?,?)", (symbol, "primary", "", time.time()))
        conn.commit()
    finally:
        conn.close()
    out = tmp_path / "out"
    out.mkdir()
    primary, _, _, _ = collect.export_cumulative_cache(out, incomplete_symbols={})
    assert primary == 2   # TINY.PA est sous le plancher : jamais exporté
    metadata = json.loads((out / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["WEAK.PA"]["weak_history"] is True
    assert metadata["FULL.PA"]["weak_history"] is False
    assert "TINY.PA" not in metadata
    assert collect.LAST_EXPORT_STATS["weak_history_exported"] == 1


def test_merge_shards_sums_weak_history_counter():
    assert "weak_history_exported" in merge_shards.SUM_KEYS
