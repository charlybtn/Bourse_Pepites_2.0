# -*- coding: utf-8 -*-
"""Sources publiques complémentaires, appelées uniquement si Yahoo est incomplet.

Yahoo Finance reste la source prioritaire. Les sources externes sont consultées
à la demande, avec cache et temporisation. Elles ne remplacent jamais une donnée
dont l'identité (ticker/place/devise) n'est pas vérifiable.
"""
from __future__ import annotations

import logging
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests

LOG = logging.getLogger("market_data_sources")
AANDELENPAGINA_SEARCH_URL = "https://api.aandelenpagina.nl/api/v1/search"
AANDELENPAGINA_MIN_INTERVAL = 0.62  # limite publiée : 100 requêtes/minute/IP
GDELT_MIN_INTERVAL = 5.2
_last_reference_call = 0.0
_last_gdelt_call = 0.0

# Référentiel public Twelve Data (liste d'instruments, utilisée sans clé). Source complémentaire :
# elle ne remplace jamais Yahoo. Elle est abandonnée pour le run après des refus répétés (clé exigée, quota).
TWELVEDATA_STOCKS_URL = "https://api.twelvedata.com/stocks"
TWELVEDATA_MIN_INTERVAL = float(os.environ.get("TWELVEDATA_INTERVALLE_SECONDES", "8") or 8)
TWELVEDATA_MAX_FAILURES = 3
TWELVEDATA_MAX_CALLS_PER_RUN = int(os.environ.get("TWELVEDATA_MAX_PAR_RUN", "200") or 200)
TWELVEDATA_ENABLED = os.environ.get("TWELVEDATA_REFERENTIEL", "1").strip().lower() not in {"0", "false", "non", "off"}
YAHOO_SUFFIX_TO_MIC = {
    "PA": "XPAR", "AS": "XAMS", "BR": "XBRU", "LS": "XLIS", "MI": "XMIL", "MC": "XMAD",
    "L": "XLON", "HE": "XHEL", "VI": "XWBO", "IR": "XDUB", "AT": "ASEX", "F": "XFRA", "DE": "XETR",
}
_last_twelvedata_call = 0.0
_twelvedata_failures = 0
_twelvedata_calls = 0


def _norm(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _valid_isin(value: str) -> bool:
    value = str(value or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", value):
        return False
    expanded = "".join(str(ord(c) - 55) if c.isalpha() else c for c in value)
    total = 0
    double = False
    for char in reversed(expanded):
        digit = int(char)
        if double:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
        double = not double
    return total % 10 == 0


def resolve_isin(ticker: str, exchange: str = "", company_name: str = "") -> tuple[str | None, str]:
    """Recherche ISIN publique sans clé; ne valide que les correspondances non ambiguës."""
    global _last_reference_call
    exchange_aliases = {
        "PAR": "XPAR", "PA": "XPAR", "LSE": "XLON", "L": "XLON",
        "AMS": "XAMS", "AS": "XAMS", "BRU": "XBRU", "BR": "XBRU",
        "FRA": "XFRA", "GER": "XFRA", "DE": "XFRA", "MIL": "XMIL",
        "MI": "XMIL", "MCE": "XMAD", "MC": "XMAD", "LIS": "XLIS",
        "LS": "XLIS", "HEL": "XHEL", "HE": "XHEL", "VIE": "XWBO",
        "VI": "XWBO", "ISE": "XDUB", "IR": "XDUB",
        "EURONEXTPARIS": "XPAR", "EURONEXTAMSTERDAM": "XAMS",
        "EURONEXTBRUSSELS": "XBRU", "EURONEXTLISBON": "XLIS",
        "LONDONSTOCKEXCHANGE": "XLON", "FRANKFURT": "XFRA",
        "XETRA": "XFRA", "BORSAITALIANA": "XMIL", "BOLSADEMADRID": "XMAD",
        "HELSINKI": "XHEL", "VIENNA": "XWBO", "DUBLIN": "XDUB",
    }
    wanted_ticker = _norm(ticker.rsplit(".", 1)[0])
    wanted_exchange = _norm(exchange_aliases.get(str(exchange).upper(), exchange))
    wanted_name = _norm(company_name)

    def query_api(query: str) -> list[dict] | None:
        global _last_reference_call
        delay = AANDELENPAGINA_MIN_INTERVAL - (time.monotonic() - _last_reference_call)
        if delay > 0:
            time.sleep(delay)
        _last_reference_call = time.monotonic()
        response = requests.get(
            AANDELENPAGINA_SEARCH_URL,
            params={"q": query, "limit": 10},
            timeout=(8, 20),
            headers={"User-Agent": "Bourse-Pepites/1.0 (personal research)"},
        )
        if response.status_code == 429:
            LOG.warning("Aandelenpagina a limité la recherche ISIN; reprise au prochain cycle.")
            return None
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, list):
            return [x for x in payload if isinstance(x, dict)]
        if isinstance(payload, dict):
            for key in ("results", "data", "matches", "items"):
                value = payload.get(key)
                if isinstance(value, list):
                    return [x for x in value if isinstance(x, dict)]
        return []

    queries = [ticker]
    if company_name and _norm(company_name) != wanted_ticker:
        queries.append(company_name)
    ambiguous_seen = False
    confirmed_missing_seen = False
    for query in queries:
        try:
            rows = query_api(query)
            if rows is None:
                return None, "unknown"
        except Exception as exc:
            LOG.warning("Recherche ISIN Aandelenpagina indisponible pour %s (%s)", ticker, type(exc).__name__)
            return None, "unknown"
        matches = []
        explicit_missing = False
        for row in rows:
            row_ticker = _norm(row.get("ticker") or row.get("symbol") or "")
            row_name = _norm(row.get("name") or row.get("company_name") or "")
            row_venue = _norm(
                row.get("venue") or row.get("trading_venue_mic") or row.get("exchange") or ""
            )
            ticker_match = row_ticker == wanted_ticker or (
                "." in str(ticker) and row_ticker == _norm(ticker)
            )
            name_match = bool(wanted_name and row_name and wanted_name == row_name)
            if not (ticker_match or name_match):
                continue
            if wanted_exchange and row_venue and row_venue != wanted_exchange:
                continue
            if wanted_name and row_name and not name_match and not ticker_match:
                continue
            key = str(row.get("key") or row.get("isin") or "").strip().upper()
            if _valid_isin(key):
                matches.append(key)
            elif _valid_isin(str(row.get("isin") or "").strip().upper()):
                matches.append(str(row["isin"]).strip().upper())
            elif "isin" in row and "key" in row and not str(row.get("isin") or "").strip() and not str(row.get("key") or "").strip():
                explicit_missing = True
        unique = sorted(set(matches))
        if len(unique) == 1:
            return unique[0], "aandelenpagina"
        if len(unique) > 1:
            ambiguous_seen = True
        if explicit_missing:
            confirmed_missing_seen = True
    if ambiguous_seen:
        return None, "ambiguous"
    if confirmed_missing_seen:
        return None, "confirmed_missing"
    return None, "unknown"


def reset_twelvedata_state() -> None:
    """Réinitialise le compteur de refus et le quota du run (utilisé au démarrage et par les tests)."""
    global _twelvedata_failures, _twelvedata_calls, _last_twelvedata_call
    _twelvedata_failures = 0
    _twelvedata_calls = 0
    _last_twelvedata_call = 0.0


def resolve_isin_twelvedata(ticker: str, company_name: str = "") -> tuple[str | None, str]:
    """Cherche l'ISIN dans le référentiel public Twelve Data (symbole + place), sans clé.

    N'accepte qu'une correspondance unique : même symbole, même place si elle est connue, devise EUR si elle est
    indiquée, ISIN au format valide. Retourne (isin, statut) ; statut parmi twelvedata_reference, ambiguous,
    unknown, unavailable (source abandonnée pour ce run) ou quota_run.
    """
    global _last_twelvedata_call, _twelvedata_failures, _twelvedata_calls
    if not TWELVEDATA_ENABLED or _twelvedata_failures >= TWELVEDATA_MAX_FAILURES:
        return None, "unavailable"
    if _twelvedata_calls >= TWELVEDATA_MAX_CALLS_PER_RUN:
        return None, "quota_run"
    base, _, suffix = str(ticker).upper().rpartition(".")
    if not base:
        base, suffix = str(ticker).upper(), ""
    wanted_symbol = _norm(base)
    wanted_mic = YAHOO_SUFFIX_TO_MIC.get(suffix, "")
    params = {"symbol": base}
    if wanted_mic:
        params["mic_code"] = wanted_mic
    delay = TWELVEDATA_MIN_INTERVAL - (time.monotonic() - _last_twelvedata_call)
    if delay > 0:
        time.sleep(delay)
    _last_twelvedata_call = time.monotonic()
    _twelvedata_calls += 1
    try:
        response = requests.get(TWELVEDATA_STOCKS_URL, params=params, timeout=(8, 20), headers={"User-Agent": "Bourse-Pepites/1.0 (personal research)"})
    except requests.RequestException as exc:
        _twelvedata_failures += 1
        LOG.warning("Référentiel Twelve Data indisponible pour %s (%s)", ticker, type(exc).__name__)
        return None, "unknown"
    if response.status_code in (401, 403):
        _twelvedata_failures = TWELVEDATA_MAX_FAILURES
        LOG.warning("Référentiel Twelve Data refusé (HTTP %s) : source abandonnée pour ce run.", response.status_code)
        return None, "unavailable"
    if response.status_code == 429:
        _twelvedata_failures += 1
        LOG.warning("Référentiel Twelve Data : limite atteinte.")
        return None, "unknown"
    if response.status_code != 200:
        _twelvedata_failures += 1
        return None, "unknown"
    try:
        payload = response.json()
    except ValueError:
        _twelvedata_failures += 1
        return None, "unknown"
    if isinstance(payload, dict) and str(payload.get("status") or "").lower() == "error":
        code = payload.get("code")
        if code in (401, 403):
            _twelvedata_failures = TWELVEDATA_MAX_FAILURES
        else:
            _twelvedata_failures += 1
        return None, "unknown"
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return None, "unknown"
    _twelvedata_failures = 0
    matches = []
    for row in rows:
        if not isinstance(row, dict) or _norm(row.get("symbol") or "") != wanted_symbol:
            continue
        row_mic = str(row.get("mic_code") or "").strip().upper()
        if wanted_mic and row_mic and row_mic != wanted_mic:
            continue
        currency = str(row.get("currency") or "").strip().upper()
        if currency and currency != "EUR":
            continue
        isin = str(row.get("isin") or "").strip().upper()
        if _valid_isin(isin):
            matches.append(isin)
    unique = sorted(set(matches))
    if len(unique) == 1:
        return unique[0], "twelvedata_reference"
    if len(unique) > 1:
        return None, "ambiguous"
    return None, "unknown"


def fetch_gdelt_news(ticker: str, company_name: str = "", max_records: int = 10) -> list[dict]:
    """Complément d'actualités GDELT DOC 2.0 (sans clé, fenêtre glissante de 3 mois)."""
    global _last_gdelt_call
    terms = [f'"{company_name.strip()}"' if company_name.strip() else "", ticker.strip()]
    terms = [t for t in terms if t]
    if not terms:
        return []
    query = "(" + " OR ".join(terms) + ")"
    delay = GDELT_MIN_INTERVAL - (time.monotonic() - _last_gdelt_call)
    if delay > 0:
        time.sleep(delay)
    _last_gdelt_call = time.monotonic()
    url = "https://api.gdeltproject.org/api/v2/doc/doc"
    try:
        response = requests.get(url, params={
            "query": query, "mode": "ArtList", "format": "json",
            "maxrecords": max(1, min(25, int(max_records))), "sort": "HybridRel",
            "timespan": "3m",
        }, timeout=(10, 25), headers={"User-Agent": "Bourse-Pepites/1.0"})
        if response.status_code == 429:
            LOG.warning("GDELT a limité les requêtes; aucune nouvelle tentative immédiate.")
            return []
        response.raise_for_status()
        payload = response.json()
        articles = payload.get("articles", []) if isinstance(payload, dict) else []
        out = []
        for article in articles:
            title = str(article.get("title") or "").strip()
            url_value = str(article.get("url") or "").strip()
            if not title or not url_value:
                continue
            seen = str(article.get("seendate") or "")
            try:
                published = datetime.strptime(seen, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                published = time.time()
            out.append({
                "title": title, "summary": "",
                "providerPublishTime": published,
                "publisher": str(article.get("domain") or "GDELT"),
                "url": url_value, "source": "GDELT",
                "attribution": "Data: The GDELT Project (https://www.gdeltproject.org/)",
            })
        return out
    except Exception as exc:
        LOG.warning("Complément GDELT indisponible pour %s (%s)", ticker, type(exc).__name__)
        return []




def fetch_aandelenpagina_profile(isin: str) -> dict:
    """Récupère un profil d'entreprise complémentaire, uniquement si Yahoo est incomplet."""
    global _last_reference_call
    if not _valid_isin(isin):
        return {}
    delay = AANDELENPAGINA_MIN_INTERVAL - (time.monotonic() - _last_reference_call)
    if delay > 0:
        time.sleep(delay)
    _last_reference_call = time.monotonic()
    url = f"https://api.aandelenpagina.nl/api/v1/instruments/{quote(isin)}/profile"
    try:
        response = requests.get(
            url, timeout=(8, 20),
            headers={"User-Agent": "Bourse-Pepites/1.0 (personal research)"},
        )
        if response.status_code == 429:
            LOG.warning("Aandelenpagina a limité le profil de %s.", isin)
            return {}
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            return {}
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        data = dict(data)
        data["_source"] = "aandelenpagina.nl"
        if payload.get("sources") and not data.get("sources"):
            data["sources"] = payload["sources"]
        if payload.get("source_url") and not data.get("source_url"):
            data["source_url"] = payload["source_url"]
        return data
    except Exception as exc:
        LOG.warning("Profil Aandelenpagina indisponible pour %s (%s)", isin, type(exc).__name__)
        return {}
