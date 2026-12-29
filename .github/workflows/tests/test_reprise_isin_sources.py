# -*- coding: utf-8 -*-
"""Tests du 2026-12-20 (2) : chaîne ISIN sans clé, reprise persistante des historiques, diagnostics, avertissement ISIN."""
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
import market_data_sources as sources  # noqa: E402
import merge_shards  # noqa: E402
import persist_history as ph  # noqa: E402

VALID_ISIN = "FR0000120073"      # Air Liquide
VALID_ISIN_2 = "NL0000235190"    # Airbus


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(bp, "CACHE_FILE", tmp_path / "cache.sqlite3")
    monkeypatch.setattr(bp, "DEADLINE", None)
    monkeypatch.setattr(bp, "OFFLINE_DATA_DIR", None)
    monkeypatch.setattr(bp, "yahoo_circuit_is_open", lambda: False)
    monkeypatch.setattr(bp, "wait_for_yahoo_request", lambda label="": None)
    bp.reset_history_failures()
    sources.reset_twelvedata_state()
    bp.cache_connection().close()
    return tmp_path


def make_history(rows=260, volume=1000):
    index = pd.bdate_range(end=pd.Timestamp.now().normalize() - pd.Timedelta(days=3), periods=rows)
    close = np.linspace(10, 12, rows)
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99, "Close": close, "Volume": [volume] * rows}, index=index)


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("pas de JSON")
        return self._payload


# ---------------------------------------------------------------- Twelve Data (sans clé)

@pytest.fixture
def twelve(monkeypatch):
    sources.reset_twelvedata_state()
    monkeypatch.setattr(sources, "TWELVEDATA_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(sources, "TWELVEDATA_ENABLED", True)
    monkeypatch.setattr(sources, "TWELVEDATA_MAX_CALLS_PER_RUN", 200)
    return sources


def row(symbol="AIR", mic="XPAR", currency="EUR", isin=VALID_ISIN_2):
    return {"symbol": symbol, "mic_code": mic, "currency": currency, "isin": isin}


def test_twelvedata_returns_unique_valid_isin(twelve, monkeypatch):
    seen = {}

    def fake_get(url, params, timeout, headers):
        seen.update(params)
        return FakeResponse(200, {"data": [row()], "status": "ok"})

    monkeypatch.setattr(sources.requests, "get", fake_get)
    assert sources.resolve_isin_twelvedata("AIR.PA") == (VALID_ISIN_2, "twelvedata_reference")
    assert seen == {"symbol": "AIR", "mic_code": "XPAR"}


def test_twelvedata_ignores_other_market_and_non_eur(twelve, monkeypatch):
    rows = [row(mic="XNAS"), row(currency="USD"), row(isin="XX1234567890")]
    monkeypatch.setattr(sources.requests, "get", lambda *a, **k: FakeResponse(200, {"data": rows}))
    assert sources.resolve_isin_twelvedata("AIR.PA") == (None, "unknown")


def test_twelvedata_refuses_ambiguous_results(twelve, monkeypatch):
    rows = [row(isin=VALID_ISIN_2), row(isin=VALID_ISIN)]
    monkeypatch.setattr(sources.requests, "get", lambda *a, **k: FakeResponse(200, {"data": rows}))
    assert sources.resolve_isin_twelvedata("AIR.PA") == (None, "ambiguous")


def test_twelvedata_is_abandoned_when_a_key_is_required(twelve, monkeypatch):
    calls = []

    def fake_get(*args, **kwargs):
        calls.append(1)
        return FakeResponse(401, {"status": "error", "code": 401})

    monkeypatch.setattr(sources.requests, "get", fake_get)
    assert sources.resolve_isin_twelvedata("AIR.PA") == (None, "unavailable")
    assert sources.resolve_isin_twelvedata("OR.PA") == (None, "unavailable")
    assert len(calls) == 1   # aucune nouvelle requête après le refus


def test_twelvedata_is_abandoned_after_repeated_failures(twelve, monkeypatch):
    calls = []

    def fake_get(*args, **kwargs):
        calls.append(1)
        return FakeResponse(500)

    monkeypatch.setattr(sources.requests, "get", fake_get)
    for _ in range(6):
        sources.resolve_isin_twelvedata("AIR.PA")
    assert len(calls) == sources.TWELVEDATA_MAX_FAILURES


def test_twelvedata_respects_the_per_run_quota(twelve, monkeypatch):
    monkeypatch.setattr(sources, "TWELVEDATA_MAX_CALLS_PER_RUN", 2)
    monkeypatch.setattr(sources.requests, "get", lambda *a, **k: FakeResponse(200, {"data": []}))
    assert sources.resolve_isin_twelvedata("A.PA")[1] == "unknown"
    assert sources.resolve_isin_twelvedata("B.PA")[1] == "unknown"
    assert sources.resolve_isin_twelvedata("C.PA") == (None, "quota_run")


def test_twelvedata_can_be_disabled(twelve, monkeypatch):
    monkeypatch.setattr(sources, "TWELVEDATA_ENABLED", False)
    monkeypatch.setattr(sources.requests, "get", lambda *a, **k: pytest.fail("aucun appel attendu"))
    assert sources.resolve_isin_twelvedata("AIR.PA") == (None, "unavailable")


# ---------------------------------------------------------------- chaîne ISIN

class FakeYfTicker:
    def __init__(self, isin):
        self.isin = isin


def patch_sources(monkeypatch, yahoo="-", aandelen=(None, "unknown"), euronext=(None, "unknown"), twelve_result=(None, "unknown")):
    calls = {"yahoo": 0, "aandelen": 0, "euronext": 0, "twelve": 0}

    def fake_ticker(symbol):
        calls["yahoo"] += 1
        return FakeYfTicker(yahoo)

    def fake_aandelen(ticker, exchange="", name=""):
        calls["aandelen"] += 1
        return aandelen

    def fake_euronext(ticker):
        calls["euronext"] += 1
        return euronext

    def fake_twelve(ticker, name=""):
        calls["twelve"] += 1
        return twelve_result

    monkeypatch.setattr(bp.yf, "Ticker", fake_ticker)
    monkeypatch.setattr(bp.extra_sources, "resolve_isin", fake_aandelen)
    monkeypatch.setattr(bp.extra_sources, "resolve_isin_euronext", fake_euronext)
    monkeypatch.setattr(bp.extra_sources, "resolve_isin_twelvedata", fake_twelve)
    return calls


def test_isin_chain_prefers_yahoo_info_without_any_request(cache, monkeypatch):
    calls = patch_sources(monkeypatch)
    assert bp.resolve_isin_chain("AI.PA", info={"isin": VALID_ISIN}) == (VALID_ISIN, "yahoo_info")
    assert calls == {"yahoo": 0, "aandelen": 0, "euronext": 0, "twelve": 0}


def test_isin_chain_uses_registry_before_any_source(cache, monkeypatch):
    calls = patch_sources(monkeypatch)
    bp._save_isin_many({"AI.PA": (VALID_ISIN, "yahoo_screener")})
    assert bp.resolve_isin_chain("AI.PA") == (VALID_ISIN, "yahoo_screener")
    assert calls == {"yahoo": 0, "aandelen": 0, "euronext": 0, "twelve": 0}


def test_isin_chain_falls_back_in_order_and_stores_the_result(cache, monkeypatch):
    calls = patch_sources(monkeypatch, yahoo="-", aandelen=(None, "unknown"), twelve_result=(VALID_ISIN_2, "twelvedata_reference"))
    assert bp.resolve_isin_chain("AIR.PA", "Airbus") == (VALID_ISIN_2, "twelvedata_reference")
    assert calls == {"yahoo": 1, "aandelen": 1, "euronext": 1, "twelve": 1}
    assert bp.get_cached_isin("AIR.PA") == VALID_ISIN_2
    assert bp.get_cached_isin_source("AIR.PA") == "twelvedata_reference"


def test_isin_chain_uses_the_official_euronext_list_before_twelve_data(cache, monkeypatch):
    calls = patch_sources(monkeypatch, yahoo="-", aandelen=(None, "unknown"), euronext=(VALID_ISIN, "euronext"))
    assert bp.resolve_isin_chain("AI.PA", "Air Liquide") == (VALID_ISIN, "euronext")
    assert calls == {"yahoo": 1, "aandelen": 1, "euronext": 1, "twelve": 0}
    assert bp.get_cached_isin("AI.PA") == VALID_ISIN
    assert bp.get_cached_isin_source("AI.PA") == "euronext"


def test_isin_chain_stops_at_the_first_source_that_answers(cache, monkeypatch):
    calls = patch_sources(monkeypatch, yahoo=VALID_ISIN)
    assert bp.resolve_isin_chain("AI.PA") == (VALID_ISIN, "yfinance")
    assert calls == {"yahoo": 1, "aandelen": 0, "euronext": 0, "twelve": 0}


def test_isin_chain_rejects_invalid_isin_and_remembers_the_miss(cache, monkeypatch):
    calls = patch_sources(monkeypatch, yahoo="FR0000120074", aandelen=("XX0000000000", "aandelenpagina"))
    assert bp.resolve_isin_chain("ZZZ.PA") == ("", "introuvable")
    assert calls == {"yahoo": 1, "aandelen": 1, "euronext": 1, "twelve": 1}
    assert bp.get_cached_isin("ZZZ.PA") == ""
    # deuxième appel dans les 24 h : aucune nouvelle requête externe
    assert bp.resolve_isin_chain("ZZZ.PA") == ("", "introuvable")
    assert calls == {"yahoo": 1, "aandelen": 1, "euronext": 1, "twelve": 1}


def test_isin_chain_survives_source_errors(cache, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("source indisponible")

    monkeypatch.setattr(bp.yf, "Ticker", boom)
    monkeypatch.setattr(bp.extra_sources, "resolve_isin", boom)
    monkeypatch.setattr(bp.extra_sources, "resolve_isin_euronext", boom)
    monkeypatch.setattr(bp.extra_sources, "resolve_isin_twelvedata", boom)
    assert bp.resolve_isin_chain("AIR.PA") == ("", "introuvable")


def test_isin_chain_skips_yahoo_when_circuit_is_open(cache, monkeypatch):
    monkeypatch.setattr(bp, "yahoo_circuit_is_open", lambda: True)
    calls = patch_sources(monkeypatch, aandelen=(VALID_ISIN, "aandelenpagina"))
    assert bp.resolve_isin_chain("AI.PA") == (VALID_ISIN, "aandelenpagina")
    assert calls["yahoo"] == 0


# ---------------------------------------------------------------- avertissement ISIN dans les alertes

def alert(isin):
    return {"name": "Société Test", "isin": isin, "ticker": "TST.PA", "price": 10.0, "max_entry": 10.2, "exit_price": 11.5,
            "stop_pct": 5.0, "net_gain": 60.0, "net_pct": 3.0, "score": 70, "p_win": 0.65, "summary": "Description", "last_date": "2026-12-18"}


def test_alert_without_isin_shows_a_warning(cache):
    text = bp.format_alerts([alert("")])
    assert "⚠️ Information manquante : ISIN" in text


def test_alert_with_isin_has_no_warning(cache):
    text = bp.format_alerts([alert(VALID_ISIN)])
    assert "⚠️" not in text
    assert f"({VALID_ISIN})" in text


# ---------------------------------------------------------------- file de reprise persistante

def test_retry_queue_backoff_and_due_selection(cache):
    t0 = 1_000_000.0
    bp.history_retry_record({"AAA.PA": "lot_vide_ou_erreur"}, current=t0)
    assert bp.history_retry_due(current=t0 + 1) == []                      # pas encore à échéance
    assert bp.history_retry_due(current=t0 + 6 * 3600 + 1) == ["AAA.PA"]    # 1re tentative : 6 h
    bp.history_retry_record({"AAA.PA": "lot_vide_ou_erreur"}, current=t0 + 7 * 3600)
    assert bp.history_retry_due(current=t0 + 7 * 3600 + 11 * 3600) == []    # 2e tentative : 12 h
    assert bp.history_retry_due(current=t0 + 7 * 3600 + 12 * 3600 + 1) == ["AAA.PA"]


def test_technical_stop_does_not_count_as_an_attempt(cache):
    t0 = 2_000_000.0
    bp.history_retry_record({"BBB.PA": "arret_circuit_ou_delai"}, current=t0)
    bp.history_retry_record({"BBB.PA": "arret_circuit_ou_delai"}, current=t0 + 10)
    conn = bp.cache_connection()
    try:
        attempts = conn.execute("SELECT attempts FROM history_retry WHERE ticker='BBB.PA'").fetchone()[0]
    finally:
        conn.close()
    assert attempts == 0
    assert bp.history_retry_due(current=t0 + 11) == ["BBB.PA"]


def test_retry_queue_stops_after_max_attempts_and_clears_on_success(cache, monkeypatch):
    monkeypatch.setattr(bp, "HISTORY_RETRY_MAX_ATTEMPTS", 2)
    t0 = 3_000_000.0
    for step in range(3):
        bp.history_retry_record({"CCC.PA": "historique_tres_court_60_a_plancher"}, current=t0 + step)
    assert bp.history_retry_due(current=t0 + 10 * 86400) == []
    assert bp.history_retry_pending_count() == 0
    bp.history_retry_clear(["CCC.PA"])
    conn = bp.cache_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM history_retry").fetchone()[0] == 0
    finally:
        conn.close()


def test_increment_empty_is_never_queued(cache):
    assert bp.history_retry_record({"DDD.PA": "increment_vide"}) == 0
    assert bp.history_retry_due(current=time.time() + 10**7) == []


def test_history_retry_table_is_merged_on_restore():
    assert ("history_retry", "updated_at") in ph.MERGE_TABLES
    assert "history_retry" not in [name for name, _ in ph.ESSENTIAL_TABLES]


# ---------------------------------------------------------------- raisons d'échec des historiques

def test_failed_batch_is_reported_with_its_reason(cache, monkeypatch):
    monkeypatch.setattr(bp.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(bp.yf, "download", lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr(bp, "_load_parquet_cache", lambda *a, **k: None)
    result, missing, _ = bp.download_histories(["AAA.PA", "BBB.PA"])
    assert result == {} and set(missing) == {"AAA.PA", "BBB.PA"}
    assert bp.history_failure_summary() == {"lot_vide_ou_erreur": 2}


def test_circuit_open_is_reported_as_technical_stop(cache, monkeypatch):
    monkeypatch.setattr(bp, "yahoo_circuit_is_open", lambda: True)
    _, missing, _ = bp.download_histories(["AAA.PA"])
    assert missing == ["AAA.PA"]
    assert bp.history_failure_summary() == {"arret_circuit_ou_delai": 1}


def test_ticker_absent_from_yahoo_answer_and_short_history_are_distinguished(cache, monkeypatch):
    monkeypatch.setattr(bp, "_load_parquet_cache", lambda *a, **k: None)
    monkeypatch.setattr(bp, "_save_parquet_cache", lambda *a, **k: None)
    short = make_history(rows=120)
    raw = pd.concat({"SHORT.PA": short}, axis=1)
    monkeypatch.setattr(bp.yf, "download", lambda *a, **k: raw)
    result, missing, _ = bp.download_histories(["SHORT.PA", "GONE.PA"])
    assert result == {}
    assert bp.history_failure_summary() == {"absent_reponse_yahoo": 1, "historique_tres_court_60_a_plancher": 1}


def test_single_history_recovery_saves_a_valid_history(cache, monkeypatch):
    frame = make_history(rows=260)

    class FakeTicker:
        def __init__(self, symbol):
            pass

        def history(self, **kwargs):
            return frame

    monkeypatch.setattr(bp.yf, "Ticker", FakeTicker)
    recovered, reason = bp.download_single_history("AAA.PA")
    assert reason == "ok" and len(recovered) >= 210
    conn = bp.cache_connection()
    try:
        assert bp.load_cached_history(conn, "AAA.PA") is not None
    finally:
        conn.close()


@pytest.mark.parametrize("rows,expected", [(0, "absent_reponse_yahoo"), (100, "historique_tres_court_60_a_plancher"), (40, "historique_tres_court_moins_60")])
def test_single_history_failure_reasons(cache, monkeypatch, rows, expected):
    frame = make_history(rows=rows) if rows else pd.DataFrame()

    class FakeTicker:
        def __init__(self, symbol):
            pass

        def history(self, **kwargs):
            return frame

    monkeypatch.setattr(bp.yf, "Ticker", FakeTicker)
    assert bp.download_single_history("AAA.PA") == (None, expected)


def test_single_history_rate_limit_opens_the_circuit(cache, monkeypatch):
    opened = []

    class FakeTicker:
        def __init__(self, symbol):
            pass

        def history(self, **kwargs):
            raise RuntimeError("HTTP 429 too many requests")

    monkeypatch.setattr(bp.yf, "Ticker", FakeTicker)
    monkeypatch.setattr(bp, "open_yahoo_circuit", lambda reason="": opened.append(reason))
    assert bp.download_single_history("AAA.PA") == (None, "arret_circuit_ou_delai")
    assert opened


# ---------------------------------------------------------------- second passage du collecteur

def test_retry_pass_recovers_processes_and_reports(cache, monkeypatch):
    frames = {"OK.PA": make_history(), "BAD.PA": None}
    monkeypatch.setattr(bp, "download_single_history", lambda ticker: (frames[ticker], "ok") if frames[ticker] is not None else (None, "historique_court"))
    processed = []
    stats = collect.retry_failed_histories(["OK.PA", "BAD.PA", "OK.PA"], lambda t, f, v: processed.append(t) or "ok", {}, max_seconds=60, max_tickers=10)
    assert processed == ["OK.PA"]
    assert stats["attempted"] == 2 and stats["recovered"] == 1
    assert stats["recovered_tickers"] == ["OK.PA"]
    assert stats["still_failing"] == {"BAD.PA": "historique_court"}


def test_retry_pass_respects_the_ticker_limit_and_the_circuit(cache, monkeypatch):
    monkeypatch.setattr(bp, "download_single_history", lambda ticker: (make_history(), "ok"))
    stats = collect.retry_failed_histories(["A.PA", "B.PA", "C.PA"], lambda *a: "ok", {}, max_seconds=60, max_tickers=2)
    assert stats["attempted"] == 2

    def stop_on_circuit(ticker, frame, vol):
        return "circuit"

    stats = collect.retry_failed_histories(["A.PA", "B.PA", "C.PA"], stop_on_circuit, {}, max_seconds=60, max_tickers=10)
    assert stats["interrupted"] is True
    assert stats["still_failing"] == {"B.PA": "arret_circuit_ou_delai", "C.PA": "arret_circuit_ou_delai"}


def test_retry_pass_stops_when_time_is_up(cache, monkeypatch):
    monkeypatch.setattr(bp, "download_single_history", lambda ticker: pytest.fail("aucun appel attendu"))
    stats = collect.retry_failed_histories(["A.PA"], lambda *a: "ok", {}, max_seconds=0, max_tickers=10)
    assert stats["interrupted"] is True and stats["attempted"] == 0


# ---------------------------------------------------------------- export : ISIN injecté, ⚠️ si introuvable

def test_export_injects_registry_isin_and_flags_missing_isin(cache, monkeypatch, tmp_path):
    conn = bp.cache_connection()
    try:
        for symbol in ("WITH.PA", "NONE.PA"):
            bp.save_cached_history(conn, symbol, make_history())
            conn.execute("INSERT INTO universe_membership(ticker,tier,reason,updated_at) VALUES(?,?,?,?)", (symbol, "primary", "", time.time()))
        conn.commit()
    finally:
        conn.close()
    bp._save_isin_many({"WITH.PA": (VALID_ISIN, "twelvedata_reference")})
    out = tmp_path / "out"
    out.mkdir()
    primary, secondary, metadata_count, duplicates = collect.export_cumulative_cache(out, incomplete_symbols={})
    assert primary == 2
    metadata = json.loads((out / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["WITH.PA"]["fundamentals"]["isin"] == VALID_ISIN
    assert metadata["WITH.PA"]["isin_missing"] is False
    assert metadata["NONE.PA"]["isin_missing"] is True
    assert collect.LAST_EXPORT_STATS == {"exported": 2, "isin_missing_exported": 1, "weak_history_exported": 0}


# ---------------------------------------------------------------- fusion des diagnostics

def test_merge_shards_sums_failure_reason_dictionaries():
    manifests = [{"history_failure_reasons": {"lot_vide_ou_erreur": 3, "historique_court": 1}}, {"history_failure_reasons": {"lot_vide_ou_erreur": 2}}, {}]
    assert merge_shards._sum_dicts(manifests, "history_failure_reasons") == {"historique_court": 1, "lot_vide_ou_erreur": 5}


def test_merge_shards_counts_new_retry_counters():
    for key in ("history_retry_attempted", "history_retry_recovered", "isin_missing_exported"):
        assert key in merge_shards.SUM_KEYS
