# -*- coding: utf-8 -*-
"""Tests du dossier d'exclusion du 2026-12-25 : durée alignée sur les alertes du site."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import agents_bourse as bp  # noqa: E402


def _suivi(alertes):
    return {"alertes": alertes}


def _alert(ticker, statut="achat", date_alerte="2026-12-25T10:00:00+01:00"):
    return {"ticker": ticker, "statut": statut, "date_alerte": date_alerte}


def test_open_alert_is_in_exclusion_folder():
    excluded = bp.exclusion_tickers_from_data(_suivi([_alert("AAA.PA")]), {})
    assert excluded == {"AAA.PA"}


def test_closed_alert_leaves_exclusion_folder():
    assert bp.exclusion_tickers_from_data(_suivi([_alert("AAA.PA", "objectif_atteint")]), {}) == set()
    assert bp.exclusion_tickers_from_data(_suivi([_alert("AAA.PA", "stop_atteint")]), {}) == set()
    assert bp.exclusion_tickers_from_data(_suivi([_alert("AAA.PA", "delai_depasse")]), {}) == set()


def test_website_sold_or_deleted_action_leaves_folder():
    alert = _alert("AAA.PA")
    key = f"{alert['ticker']}|{alert['date_alerte']}"
    assert bp.exclusion_tickers_from_data(_suivi([alert]), {key: {"statut": "vendue"}}) == set()
    assert bp.exclusion_tickers_from_data(_suivi([alert]), {key: {"statut": "non_prise"}}) == set()


def test_other_alert_for_same_ticker_keeps_it_excluded():
    actions = {"AAA.PA|2026-12-24T10:00:00+01:00": {"statut": "vendue"}}
    alerts = [_alert("AAA.PA", date_alerte="2026-12-24T10:00:00+01:00"), _alert("AAA.PA", date_alerte="2026-12-25T10:00:00+01:00")]
    assert bp.exclusion_tickers_from_data(_suivi(alerts), actions) == {"AAA.PA"}


def test_old_memory_stamp_does_not_block_ticker():
    excluded = bp.exclusion_tickers_from_data({}, {"AAA.PA": "2026-12-25T10:00:00+01:00"})
    assert excluded == set()
