# -*- coding: utf-8 -*-
"""Tests du 2026-12-29 : détection des chutes de prix (exemple Stellantis 27/10 -> 17/11/2026)."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import agents_bourse as bp  # noqa: E402

PARIS_CLOSES = [3.713, 4.284, 4.223, 4.141, 4.240, 4.084, 4.159, 3.964, 4.019,
                3.971, 3.834, 3.713, 3.551, 3.513, 3.384, 3.320]
PARIS_DATES = ["2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30", "2026-11-02",
               "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-09",
               "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13", "2026-11-16",
               "2026-11-17"]


def frame(closes, dates=None):
    closes = np.asarray(closes, dtype=float)
    if dates is None:
        index = pd.bdate_range(end=pd.Timestamp.now().normalize() - pd.Timedelta(days=3), periods=len(closes))
    else:
        index = pd.to_datetime(dates)
    return pd.DataFrame({
        "Open": closes,
        "High": closes * 1.01,
        "Low": closes * 0.99,
        "Close": closes,
        "Volume": np.full(len(closes), 100000),
    }, index=index)


def history_with_tail(closes, tail_dates, base=200):
    rng = np.random.default_rng(7)
    head = 5.0 * np.exp(np.cumsum(rng.normal(0.0, 0.004, base)))
    dates = list(pd.bdate_range(end=pd.Timestamp(tail_dates[0]) - pd.Timedelta(days=1), periods=base).strftime("%Y-%m-%d")) + list(tail_dates)
    return frame(list(head) + list(closes), dates)


def test_defaults_are_fifteen_sessions_and_ten_percent():
    assert bp.CFG.drop_window_sessions == 15
    assert bp.CFG.drop_min_pct == 10.0


def test_stellantis_drop_between_27_october_and_17_november_is_detected():
    h = history_with_tail(PARIS_CLOSES, PARIS_DATES)
    drop = bp.detect_drop(h)
    assert drop is not None
    assert drop["window_sessions"] == 15
    assert drop["start_date"] == "2026-10-27"
    assert drop["end_date"] == "2026-11-17"
    assert round(drop["start_price"], 3) == 3.713
    assert round(drop["end_price"], 3) == 3.320
    assert -11.0 < drop["change_pct"] < -10.0
    assert round(drop["high_price"], 3) == 4.284
    assert round(drop["from_high_pct"], 1) == -22.5


def test_rising_or_small_drop_is_not_detected():
    rising = 10 + np.linspace(0, 2, 40)
    assert bp.detect_drop(frame(rising)) is None
    small = list(np.full(20, 10.0)) + [9.5]
    assert bp.detect_drop(frame(small)) is None


def test_short_history_is_ignored():
    assert bp.detect_drop(frame([10.0] * 10)) is None
    assert bp.detect_drop(pd.DataFrame()) is None


def test_threshold_and_window_are_configurable():
    closes = list(np.full(20, 10.0)) + [9.0]
    h = frame(closes)
    assert bp.detect_drop(h, window=10, min_pct=10.0) is not None
    assert bp.detect_drop(h, window=10, min_pct=11.0) is None


def test_drop_alert_message_contains_dates_and_figures():
    h = history_with_tail(PARIS_CLOSES, PARIS_DATES)
    drop = bp.detect_drop(h)
    alert = dict(drop, ticker="STLAP.PA", name="Stellantis N.V.", isin="NL00150001Q9",
                 price=3.32, atr_pct=3.0, rsi=28.0, target_pct=9.0, stop_pct=6.0,
                 exit_price=3.62, max_entry=3.35, p_win=0.55, p_low=0.53,
                 summary="Stellantis est un constructeur automobile.", weak_history=False,
                 history_sessions=260, last_date="2026-11-17")
    text = bp.format_drop_alerts([alert])
    assert "Chute : Stellantis N.V." in text
    assert "2026-10-27" in text and "2026-11-17" in text
    assert "-10.6%" in text
    assert "Plus haut de la fenêtre : 4.28" in text
    assert "55.0%" in text
    without_isin = dict(alert, isin="")
    assert "Information manquante : ISIN" in bp.format_drop_alerts([without_isin])


def test_run_scan_alerts_drops_and_registers_followup():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "drop = detect_drop(h)" in source
    assert "top_drops = drop_alerts[:1]" in source
    assert 'send_telegram(drop_text, subject=None)' in source
    assert '"strategie": "chute"' in source
    assert '"chutes": {' in source
    assert 'write_telemetry(attempted_total, histories_total, len(scored), alert_count, top_alerts' in source


def test_dashboard_displays_detected_drops():
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    assert 'id="chutes"' in source
    assert "Chutes détectées (dernier scan)" in source
    assert "STATUT.audit.chutes" in source
    assert "onclick=" not in source
