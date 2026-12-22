# -*- coding: utf-8 -*-
"""Tests des actions choisies : fichier d'entrée et statistiques hausse/baisse à chaque run."""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import agents_bourse as bp  # noqa: E402


def make_history(rows=40, slope=0.004, seed=3):
    rng = np.random.default_rng(seed)
    index = pd.bdate_range(end=pd.Timestamp.now().normalize() - pd.Timedelta(days=3), periods=rows)
    close = 40 * np.exp(np.cumsum(np.full(rows, slope) + rng.normal(0, 0.002, rows)))
    return pd.DataFrame({
        "Open": close, "High": close * 1.01, "Low": close * 0.99,
        "Close": close, "Volume": np.full(rows, 100000),
    }, index=index)


@pytest.fixture
def offline(tmp_path, monkeypatch):
    data = tmp_path / "offline"
    (data / "histories").mkdir(parents=True)
    chosen = tmp_path / "actions_choisies.json"
    monkeypatch.setattr(bp, "OFFLINE_DATA_DIR", data)
    monkeypatch.setattr(bp, "OFFLINE_METADATA", {"HAUSSE.PA": {"fundamentals": {"longName": "Hausse SA"}}})
    monkeypatch.setattr(bp, "CHOSEN_STOCKS_FILE", chosen)
    return data, chosen


def test_load_chosen_stocks_reads_tickers_and_dedupes(tmp_path, monkeypatch):
    path = tmp_path / "actions_choisies.json"
    path.write_text(json.dumps({"_commentaire": "x", "tickers": ["stmpa.pa", "AI.PA", "STMPA.PA", "", {"ticker": "MC.PA"}]}), encoding="utf-8")
    monkeypatch.setattr(bp, "CHOSEN_STOCKS_FILE", path)
    assert bp.load_chosen_stocks() == ["STMPA.PA", "AI.PA", "MC.PA"]


def test_evaluate_chosen_stocks_counts_up_and_down(offline):
    data, chosen = offline
    chosen.write_text(json.dumps({"tickers": ["HAUSSE.PA", "BAISSE.PA", "ABSENT.PA"]}), encoding="utf-8")
    make_history(40, 0.004).to_csv(data / "histories" / "HAUSSE.PA.csv.gz", compression="gzip")
    make_history(40, -0.004).to_csv(data / "histories" / "BAISSE.PA.csv.gz", compression="gzip")
    payload = bp.evaluate_chosen_stocks()
    stats = payload["stats"]
    assert stats["total"] == 3
    assert stats["indisponibles"] == 1
    assert stats["jour"]["hausse"] == 1
    assert stats["jour"]["baisse"] == 1
    assert stats["tendance"]["hausse"] == 1
    assert stats["tendance"]["baisse"] == 1
    by_ticker = {a["ticker"]: a for a in payload["actions"]}
    assert by_ticker["HAUSSE.PA"]["nom"] == "Hausse SA"
    assert by_ticker["HAUSSE.PA"]["var_1j_pct"] > 0
    assert by_ticker["BAISSE.PA"]["var_1j_pct"] < 0
    assert by_ticker["ABSENT.PA"]["erreur"] == "historique indisponible"
    assert stats["variation_moyenne_jour_pct"] is not None


def test_fetch_chosen_stocks_downloads_into_chosen_folder(tmp_path, monkeypatch):
    chosen = tmp_path / "actions_choisies.json"
    chosen.write_text(json.dumps({"tickers": ["HAUSSE.PA", "ECHEC.PA"]}), encoding="utf-8")
    monkeypatch.setattr(bp, "CHOSEN_STOCKS_FILE", chosen)
    monkeypatch.setattr(bp, "wait_for_yahoo_request", lambda label="": None)

    class FakeTicker:
        def __init__(self, ticker):
            self.ticker = ticker

        def history(self, **kwargs):
            if self.ticker == "ECHEC.PA":
                raise RuntimeError("indisponible")
            return make_history(30, 0.004)

    monkeypatch.setattr(bp.yf, "Ticker", FakeTicker)
    out = tmp_path / "pipeline_data"
    summary = bp.fetch_chosen_stocks(out)
    assert summary["requested"] == 2
    assert summary["available"] == ["HAUSSE.PA"]
    assert summary["missing"] == ["ECHEC.PA"]
    assert (out / "chosen" / "HAUSSE.PA.csv.gz").is_file()
    assert (out / "chosen" / "manifest.json").is_file()


def test_evaluate_reads_chosen_folder_when_ticker_is_not_in_histories(offline):
    data, chosen = offline
    (data / "chosen").mkdir()
    chosen.write_text(json.dumps({"tickers": ["CHOISI.PA"]}), encoding="utf-8")
    make_history(40, -0.004).to_csv(data / "chosen" / "CHOISI.PA.csv.gz", compression="gzip")
    payload = bp.evaluate_chosen_stocks()
    assert payload["stats"]["indisponibles"] == 0
    assert payload["actions"][0]["mois"] == "baisse"


def test_write_chosen_stocks_stats_creates_the_output_file(offline, monkeypatch):
    data, chosen = offline
    chosen.write_text(json.dumps({"tickers": ["HAUSSE.PA"]}), encoding="utf-8")
    make_history(40, 0.004).to_csv(data / "histories" / "HAUSSE.PA.csv.gz", compression="gzip")
    out = data / "actions_choisies_stats.json"
    monkeypatch.setattr(bp, "CHOSEN_STOCKS_STATS_FILE", out)
    monkeypatch.setattr(bp, "DRY_RUN", False)
    monkeypatch.setattr(bp, "github_write", lambda name, payload, message: out.write_text(json.dumps(payload), encoding="utf-8") or True)
    bp.write_chosen_stocks_stats()
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["source"] == "actions_choisies.json"
    assert saved["stats"]["total"] == 1
    assert saved["actions"][0]["ticker"] == "HAUSSE.PA"
