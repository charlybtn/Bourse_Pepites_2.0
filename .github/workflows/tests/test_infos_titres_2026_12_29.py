# -*- coding: utf-8 -*-
"""Tests du 2026-12-29 (2) : nom, ISIN et description des titres dans les alertes.

Cas réel : alerte de chute GIL.DE (DMG MORI AG) envoyée avec le ticker comme nom,
sans ISIN et sans description. Les données de collecte existaient mais n'étaient pas
transmises ; l'ISIN existait sur Aandelenpagina mais la place XETA ne correspondait
pas à XFRA.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import agents_bourse as bp  # noqa: E402
import collect_market_data as collect  # noqa: E402
import market_data_sources as sources  # noqa: E402

GIL_ISIN = "DE0005878003"


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        if self._payload is None:
            raise ValueError("pas de JSON")
        return self._payload


def make_history(rows=260, volume=1000):
    index = pd.bdate_range(end=pd.Timestamp.now().normalize() - pd.Timedelta(days=3), periods=rows)
    close = np.linspace(10, 12, rows)
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99, "Close": close,
                         "Volume": [volume] * rows}, index=index)


# ---------------------------------------------------------------- Aandelenpagina : places équivalentes

def test_gil_de_isin_is_found_on_aandelenpagina_with_german_venue(monkeypatch):
    sources._last_reference_call = 0.0

    def fake_get(url, params, timeout, headers):
        query = str(params.get("q") or "")
        if query == "GIL":
            return FakeResponse(200, [
                {"ticker": "GIL", "name": "DMG MORI AG", "venue": "XETA", "key": GIL_ISIN},
                {"ticker": "GIL", "name": "Gildan Activewear Inc.", "venue": "XNYS", "key": "US.GIL"},
            ])
        return FakeResponse(200, [])

    monkeypatch.setattr(sources.requests, "get", fake_get)
    assert sources._valid_isin(GIL_ISIN)
    assert sources.resolve_isin("GIL.DE", exchange="DE", company_name="DMG MORI AG") == (GIL_ISIN, "aandelenpagina")


def test_gil_de_does_not_match_a_us_listing_with_the_same_ticker(monkeypatch):
    sources._last_reference_call = 0.0
    rows = [{"ticker": "GIL", "name": "Gildan Activewear Inc.", "venue": "XNYS", "key": "US.GIL"}]
    monkeypatch.setattr(sources.requests, "get", lambda *a, **k: FakeResponse(200, rows))
    assert sources.resolve_isin("GIL.DE", exchange="DE") == (None, "unknown")


def test_italian_and_austrian_venues_are_matched_with_their_mic(monkeypatch):
    def fake_get(url, params, timeout, headers):
        query = str(params.get("q") or "")
        if query == "ENI":
            return FakeResponse(200, [{"ticker": "ENI", "name": "ENI", "venue": "MTAA", "key": "IT0003132476"}])
        if query == "OMV":
            return FakeResponse(200, [{"ticker": "OMV", "name": "OMV AG", "venue": "WBAH", "key": "AT0000743059"}])
        return FakeResponse(200, [])

    monkeypatch.setattr(sources.requests, "get", fake_get)
    assert sources.resolve_isin("ENI.MI", exchange="MI")[0] == "IT0003132476"
    assert sources.resolve_isin("OMV.VI", exchange="VI")[0] == "AT0000743059"


# ---------------------------------------------------------------- ISIN : liste officielle Euronext

def test_euronext_official_list_gives_isin_by_symbol_and_mic(monkeypatch):
    rows = [
        {"isin": "NL0000235190", "name": "AIRBUS SE", "symbol": "AIR", "mic": "XPAR", "suffix": "PA"},
        {"isin": "FR0000120073", "name": "AIR LIQUIDE", "symbol": "AI", "mic": "XPAR", "suffix": "PA"},
    ]
    monkeypatch.setattr(sources, "fetch_euronext_instruments", lambda force=False: rows)
    assert sources.resolve_isin_euronext("AIR.PA") == ("NL0000235190", "euronext")
    assert sources.resolve_isin_euronext("AIR.F") == (None, "unknown")
    assert sources.resolve_isin_euronext("ZZZ.PA") == (None, "unknown")


# ---------------------------------------------------------------- Nom : OpenFIGI (sans clé)

def test_openfigi_gives_company_name(monkeypatch):
    sources.reset_openfigi_state()
    monkeypatch.setattr(sources, "OPENFIGI_MIN_INTERVAL", 0.0)
    seen = {}

    def fake_post(url, json, timeout, headers):
        seen.update(json[0])
        return FakeResponse(200, [{"data": [
            {"name": "DMG MORI AG", "ticker": "GIL", "exchCode": "GR", "marketSector": "Equity"},
        ]}])

    monkeypatch.setattr(sources.requests, "post", fake_post)
    assert sources.resolve_company_name_figi("GIL.DE") == ("DMG MORI AG", "openfigi")
    assert seen["idType"] == "TICKER" and seen["idValue"] == "GIL" and seen["exchCode"] == "GR"


def test_openfigi_absent_returns_unknown(monkeypatch):
    sources.reset_openfigi_state()
    monkeypatch.setattr(sources, "OPENFIGI_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(sources.requests, "post", lambda *a, **k: FakeResponse(200, [{}]))
    assert sources.resolve_company_name_figi("GIL.DE") == (None, "unknown")


# ---------------------------------------------------------------- Export : identité des fiches anciennes

def test_export_keeps_identity_of_older_fundamentals(tmp_path, monkeypatch):
    cache_file = tmp_path / "cache.sqlite3"
    monkeypatch.setattr(bp, "CACHE_FILE", cache_file)
    conn = bp.cache_connection()
    try:
        bp.save_cached_history(conn, "GIL.DE", make_history())
        conn.execute("INSERT INTO universe_membership(ticker,tier,reason,updated_at) VALUES(?,?,?,?)",
                     ("GIL.DE", "primary", "", time.time()))
        old = time.time() - 10 * 86400  # plus vieux que le cache court de 3 h
        payload = json.dumps({
            "longName": "DMG MORI AKTIENGESELLSCHAFT",
            "shortName": "DMG MORI AG I",
            "longBusinessSummary": "DMG MORI fabrique des machines-outils.",
            "sector": "Industrials",
            "industry": "Specialty Industrial Machinery",
            "isin": None,
        })
        conn.execute("INSERT INTO fundamentals(ticker,fetched_at,payload) VALUES(?,?,?)", ("GIL.DE", old, payload))
        conn.commit()
    finally:
        conn.close()
    bp._save_isin_many({"GIL.DE": (GIL_ISIN, "aandelenpagina")})
    out = tmp_path / "out"
    out.mkdir()
    collect.export_cumulative_cache(out, incomplete_symbols={})
    metadata = json.loads((out / "metadata.json").read_text(encoding="utf-8"))
    entry = metadata["GIL.DE"]
    assert entry["fundamentals"]["longName"] == "DMG MORI AKTIENGESELLSCHAFT"
    assert entry["fundamentals"]["longBusinessSummary"] == "DMG MORI fabrique des machines-outils."
    assert entry["fundamentals"]["isin"] == GIL_ISIN
    assert entry["isin_missing"] is False


# ---------------------------------------------------------------- Alerte : lit les infos de collecte

def test_drop_alert_uses_metadata_name_isin_and_description(monkeypatch, tmp_path):
    monkeypatch.setattr(bp, "CACHE_FILE", tmp_path / "cache.sqlite3")
    monkeypatch.setattr(bp, "OFFLINE_DATA_DIR", tmp_path)
    drop = {"window_sessions": 17, "start_date": "2026-12-01", "end_date": "2026-12-28",
            "start_price": 47.7, "end_price": 22.6, "change_pct": -52.6, "high_price": 47.7,
            "from_high_pct": -52.6}
    alert = dict(drop, ticker="GIL.DE", name="DMG MORI AKTIENGESELLSCHAFT", isin=GIL_ISIN,
                 price=22.6, atr_pct=3.0, rsi=25.0, target_pct=22.63, stop_pct=26.6,
                 exit_price=27.71, max_entry=22.83, p_win=0.60, p_low=0.58,
                 summary="DMG MORI fabrique des machines-outils.", weak_history=False,
                 country="Germany", sector="Industrials", industry="Specialty Industrial Machinery",
                 city="Bielefeld", website="https://www.dmgmori.com",
                 history_sessions=260, last_date="2026-12-28")
    text = bp.format_drop_alerts([alert])
    assert "Chute : DMG MORI AKTIENGESELLSCHAFT (DE0005878003)" in text
    assert ("Présentation : DMG MORI AKTIENGESELLSCHAFT est une société allemande du secteur de l'industrie "
            "(machines industrielles spécialisées). Siège : Bielefeld. Site : dmgmori.com.") in text
    assert "Description" not in text
    assert "Information manquante" not in text
    assert "Présentation non disponible" not in text


def test_company_presentation_is_in_french_without_english_description():
    # Règle 2026-12-30 : la description anglaise est remplacée par une présentation en français.
    assert bp.company_presentation({"name": "Ramsay Générale de Santé SA", "country": "France",
                                    "sector": "Healthcare", "industry": "Medical Care Facilities",
                                    "city": "Saint-Ouen-sur-Seine", "website": "https://www.ramsaysante.fr"}) == (
        "Ramsay Générale de Santé SA est une société française du secteur de la santé "
        "(cliniques et établissements de soins). Siège : Saint-Ouen-sur-Seine. Site : ramsaysante.fr."
    )
    assert bp.company_presentation({"ticker": "X.PA"}) == "Présentation non disponible."
    # Un ETP sans secteur ni pays ne montre aucun texte anglais.
    assert bp.company_presentation({"ticker": "3NVD.AS", "name": "Leverage Shares 3x NVIDIA ETP Securities",
                                    "summary": "Leverage Shares 3x NVIDIA ETP Securities seeks daily investment results"}) == "Présentation non disponible."
    for alert in ({"name": "Test SA", "country": "Germany", "sector": "Technology"},
                  {"name": "Banque SA", "country": "Italy", "sector": "Financial Services", "industry": "Banks - Regional"}):
        text = bp.company_presentation(alert)
        assert " est une société " in text
        assert "secteur" in text
    pepite = {"name": "Alpha SA", "isin": "FR0000000001", "ticker": "AAA.PA", "price": 10.0,
              "max_entry": 10.1, "exit_price": 11.5, "stop_pct": 8.0, "net_gain": 25.0,
              "net_pct": 10.0, "score": 70, "p_win": 0.65, "news_score": 0.0, "news_articles": 0,
              "summary": "Alpha makes things.", "country": "France", "sector": "Industrials",
              "industry": "Steel", "city": "Lyon", "website": "alpha.fr"}
    msg = bp.format_alerts([pepite])
    assert "Présentation : Alpha SA est une société française du secteur de l'industrie (acier). Siège : Lyon. Site : alpha.fr." in msg
    assert "Description" not in msg


def test_drop_scan_reads_collection_metadata_and_registry_for_identity():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'drop_info = get_fundamental_info(d["ticker"])' in source
    assert 'd["isin"] = resolve_isin_chain(d["ticker"], d["name"], drop_info)[0] or ""' in source
    assert 'd["name"] = drop_info.get("longName") or drop_info.get("shortName") or d["ticker"]' in source
    assert 'd["summary"] = drop_info.get("longBusinessSummary") or ""' in source
    assert 'd["country"] = drop_info.get("country") or ""' in source
    assert 'figi_name, _figi_status = extra_sources.resolve_company_name_figi(symbol)' in (ROOT / "collect_market_data.py").read_text(encoding="utf-8")
