# -*- coding: utf-8 -*-
"""Sources publiques complémentaires, appelées uniquement si Yahoo est incomplet.

Yahoo Finance reste la source prioritaire. Les sources externes sont consultées
à la demande, avec cache et temporisation. Elles ne remplacent jamais une donnée
dont l'identité (ticker/place/devise) n'est pas vérifiable.
"""
from __future__ import annotations

import csv
import io
import logging
import math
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


# Équivalences de places : un même titre peut être coté sur plusieurs systèmes d'une
# même place (Xetra XETR, Francfort XFRA/XETA, Milan MTAA/XMIL...). On compare un
# groupe de place, jamais le libellé brut. Décision 2026-12-29.
VENUE_ALIASES = {
    "XPAR": "XPAR", "PAR": "XPAR", "FP": "XPAR", "PARIS": "XPAR", "EURONEXTPARIS": "XPAR",
    "XAMS": "XAMS", "AMS": "XAMS", "AS": "XAMS", "AMSTERDAM": "XAMS", "EURONEXTAMSTERDAM": "XAMS",
    "XBRU": "XBRU", "BRU": "XBRU", "BR": "XBRU", "BRUSSELS": "XBRU", "EURONEXTBRUSSELS": "XBRU",
    "XLIS": "XLIS", "LIS": "XLIS", "LS": "XLIS", "LISBON": "XLIS", "EURONEXTLISBON": "XLIS",
    "XMIL": "XMIL", "MIL": "XMIL", "MI": "XMIL", "MTAA": "XMIL", "IM": "XMIL",
    "MILAN": "XMIL", "BORSAITALIANA": "XMIL",
    "XMAD": "XMAD", "MCE": "XMAD", "MC": "XMAD", "SM": "XMAD", "MADRID": "XMAD", "BOLSADEMADRID": "XMAD",
    "XLON": "XLON", "LSE": "XLON", "L": "XLON", "LN": "XLON", "LONDON": "XLON", "LONDONSTOCKEXCHANGE": "XLON",
    "XHEL": "XHEL", "HEL": "XHEL", "HE": "XHEL", "FH": "XHEL", "HELSINKI": "XHEL",
    "XWBO": "XWBO", "WBAH": "XWBO", "VIE": "XWBO", "VI": "XWBO", "AV": "XWBO", "VIENNA": "XWBO",
    "XDUB": "XDUB", "ISE": "XDUB", "IR": "XDUB", "ID": "XDUB", "DUBLIN": "XDUB",
    "XFRA": "XFRA", "XETR": "XFRA", "XETA": "XFRA", "XETRA": "XFRA", "FRA": "XFRA",
    "GER": "XFRA", "DE": "XFRA", "F": "XFRA", "FRANKFURT": "XFRA",
    "ASEX": "ASEX", "AT": "ASEX", "ATH": "ASEX", "XATH": "ASEX", "ATHEX": "ASEX", "ATHENS": "ASEX",
}


def _venue_key(value) -> str:
    key = _norm(value)
    return VENUE_ALIASES.get(key, key)


def resolve_isin(ticker: str, exchange: str = "", company_name: str = "") -> tuple[str | None, str]:
    """Recherche ISIN publique sans clé; ne valide que les correspondances non ambiguës."""
    global _last_reference_call
    wanted_ticker = _norm(ticker.rsplit(".", 1)[0])
    wanted_exchange = _venue_key(exchange)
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

    queries = [base_ticker for base_ticker in [ticker, ticker.rsplit(".", 1)[0] if "." in ticker else ""] if base_ticker]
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
            row_venue = _venue_key(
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
            # Une correspondance par le nom seul exige une place confirmée.
            venue_confirmed = bool(row_venue and wanted_exchange and row_venue == wanted_exchange)
            if name_match and not ticker_match and not venue_confirmed:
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

# --- Euronext Live (source complémentaire d'historique et de découverte, sans clé) ---
# Source officielle Euronext : liste des actions des marchés réglementés + historique quotidien
# OHLCV ajusté (2 ans maximum). Elle complète Yahoo quand l'historique manque ou est trop court,
# et permet de découvrir des titres absents du screener Yahoo. Les 13 places verrouillées ne
# changent pas : seuls les marchés réglementés Euronext (Paris, Amsterdam, Bruxelles, Lisbonne,
# Milan, Dublin) sont lus. Aucune donnée Yahoo valide n'est remplacée.
EURONEXT_STOCKS_LIST_URL = "https://live.euronext.com/en/pd_es/data/stocks/download"
EURONEXT_HISTORY_URL = "https://live.euronext.com/en/ajax/AwlHistoricalPrice/getFullDownloadAjax"
EURONEXT_MARKETS = {
    "Euronext Paris": ("XPAR", "PA"),
    "Euronext Amsterdam": ("XAMS", "AS"),
    "Euronext Brussels": ("XBRU", "BR"),
    "Euronext Brussels, Paris": ("XBRU", "BR"),
    "Euronext Lisbon": ("XLIS", "LS"),
    "Euronext Milan": ("XMIL", "MI"),
    "Euronext Dublin": ("XDUB", "IR"),
}
EURONEXT_MIC_TO_SUFFIX = {mic: suffix for mic, suffix in EURONEXT_MARKETS.values()}
EURONEXT_MIN_INTERVAL = float(os.environ.get("EURONEXT_INTERVALLE_SECONDES", "1.0") or 1.0)
EURONEXT_MAX_CALLS_PER_RUN = int(os.environ.get("EURONEXT_MAX_PAR_RUN", "300") or 300)
EURONEXT_MAX_FAILURES = 5
EURONEXT_MAX_DAYS = 731
EURONEXT_UA = "Mozilla/5.0 (compatible; Bourse-Pepites/1.0; personal research)"
_last_euronext_call = 0.0
_euronext_failures = 0
_euronext_calls = 0
_euronext_instruments_cache = {"fetched_at": 0.0, "rows": []}


def reset_euronext_state() -> None:
    """Réinitialise le compteur d'appels, les échecs et le cache de la liste (début de run)."""
    global _last_euronext_call, _euronext_failures, _euronext_calls
    _last_euronext_call = 0.0
    _euronext_failures = 0
    _euronext_calls = 0
    _euronext_instruments_cache.update({"fetched_at": 0.0, "rows": []})


def _euronext_wait() -> None:
    global _last_euronext_call, _euronext_calls
    delay = EURONEXT_MIN_INTERVAL - (time.monotonic() - _last_euronext_call)
    if delay > 0:
        time.sleep(delay)
    _last_euronext_call = time.monotonic()
    _euronext_calls += 1


def _euronext_float(value):
    try:
        text = str(value).strip().replace(",", "")
        if not text:
            return None
        parsed = float(text)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def fetch_euronext_instruments(force: bool = False) -> list[dict]:
    """Liste officielle des actions Euronext (marchés réglementés, devise EUR uniquement).
    Retourne des dicts : isin, name, symbol, mic, suffix, ticker (format Yahoo), market, currency,
    price (dernier cours), turnover (valeur échangée en EUR sur la dernière séance)."""
    global _euronext_failures
    now_ts = time.time()
    cached_rows = _euronext_instruments_cache.get("rows") or []
    if not force and cached_rows and now_ts - float(_euronext_instruments_cache.get("fetched_at") or 0) < 3600:
        return list(cached_rows)
    if _euronext_failures >= EURONEXT_MAX_FAILURES:
        return []
    _euronext_wait()
    try:
        response = requests.get(
            EURONEXT_STOCKS_LIST_URL,
            params={"fe_date_format": "d/m/Y", "fe_decimal_separator": ".", "fe_type": "csv", "initialLetter": "", "mics": "dm_all_stock"},
            timeout=(10, 40),
            headers={"User-Agent": EURONEXT_UA},
        )
        response.raise_for_status()
    except Exception as exc:
        _euronext_failures += 1
        LOG.warning("Liste des actions Euronext indisponible (%s)", type(exc).__name__)
        return []
    _euronext_failures = 0
    text = response.content.decode("utf-8-sig", errors="replace")
    rows = []
    for raw in csv.DictReader(io.StringIO(text), delimiter=";"):
        isin = str(raw.get("ISIN") or "").strip().upper()
        if not _valid_isin(isin):
            continue
        market = str(raw.get("Market") or "").strip()
        if market not in EURONEXT_MARKETS:
            continue
        if str(raw.get("Currency") or "").strip().upper() != "EUR":
            continue
        symbol = re.sub(r"[^A-Za-z0-9]", "", str(raw.get("Symbol") or "")).upper()
        if not symbol:
            continue
        mic, suffix = EURONEXT_MARKETS[market]
        rows.append({
            "isin": isin,
            "name": str(raw.get("Name") or "").strip(),
            "symbol": symbol,
            "mic": mic,
            "suffix": suffix,
            "ticker": f"{symbol}.{suffix}",
            "market": market,
            "currency": "EUR",
            "price": _euronext_float(raw.get("last Price")) or _euronext_float(raw.get("Closing Price")),
            "turnover": _euronext_float(raw.get("Turnover")),
        })
    unique = {}
    for row in rows:
        unique.setdefault(row["isin"], row)
    result = list(unique.values())
    _euronext_instruments_cache.update({"fetched_at": now_ts, "rows": result})
    LOG.info("Euronext : %d actions EUR sur les marchés réglementés (%d places)", len(result), len({r["mic"] for r in result}))
    return list(result)


def fetch_euronext_history(isin: str, mic: str, start_date: str, end_date: str) -> list[dict]:
    """Historique quotidien OHLCV ajusté d'un produit Euronext (source officielle, sans clé).
    start_date et end_date au format AAAA-MM-JJ ; fenêtre de 731 jours maximum.
    Retourne une liste de dicts triés par date : date, open, high, low, close, volume."""
    global _euronext_failures
    isin = str(isin or "").strip().upper()
    mic = str(mic or "").strip().upper()
    if not _valid_isin(isin) or mic not in EURONEXT_MIC_TO_SUFFIX:
        return []
    if _euronext_failures >= EURONEXT_MAX_FAILURES or _euronext_calls >= EURONEXT_MAX_CALLS_PER_RUN:
        return []
    try:
        start = datetime.strptime(str(start_date), "%Y-%m-%d").date()
        end = datetime.strptime(str(end_date), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return []
    if end <= start or (end - start).days > EURONEXT_MAX_DAYS:
        return []
    product = f"{isin}-{mic}"
    _euronext_wait()
    try:
        response = requests.get(
            f"{EURONEXT_HISTORY_URL}/{product}",
            params={"format": "csv", "decimal_separator": ".", "date_form": "d/m/Y", "adjusted": "Y", "startdate": start.isoformat(), "enddate": end.isoformat()},
            timeout=(10, 40),
            headers={"User-Agent": EURONEXT_UA, "Accept": "text/csv,*/*", "Referer": f"https://live.euronext.com/en/popout-page/getHistoricalPrice/{product}"},
        )
        if response.status_code == 404:
            # Aucun historique publié pour ce produit : ce n'est pas une panne de la source.
            return []
        if response.status_code != 200:
            _euronext_failures += 1
            return []
        text = response.content.decode("utf-8-sig", errors="replace")
    except Exception as exc:
        _euronext_failures += 1
        LOG.warning("Historique Euronext indisponible pour %s (%s)", product, type(exc).__name__)
        return []
    lines = text.splitlines()
    if len(lines) < 5 or not lines[0].strip().strip('"').startswith("Historical Data"):
        _euronext_failures += 1
        return []
    declared_isin = lines[2].strip().strip('"').upper()
    if declared_isin != isin:
        _euronext_failures += 1
        LOG.warning("Historique Euronext %s : ISIN déclaré différent (%s)", product, declared_isin[:20])
        return []
    out = []
    for row in csv.DictReader(io.StringIO("\n".join(lines[3:])), delimiter=";"):
        try:
            day = datetime.strptime(str(row.get("Date") or "").strip(), "%d/%m/%Y").date()
            values = [float(str(row.get(key) or "").replace(",", ".")) for key in ("Open", "High", "Low", "Close", "Number of Shares")]
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(v) for v in values):
            continue
        open_price, high_price, low_price, close_price, volume = values
        if min(open_price, high_price, low_price, close_price) <= 0 or volume < 0:
            continue
        out.append({"date": day.isoformat(), "open": open_price, "high": high_price, "low": low_price, "close": close_price, "volume": volume})
    _euronext_failures = 0
    return sorted(out, key=lambda r: r["date"])

# --- Compléments d'identité (sans clé) : ISIN Euronext officiel, nom OpenFIGI ---

def resolve_isin_euronext(ticker: str) -> tuple[str | None, str]:
    """Cherche l'ISIN dans la liste officielle des actions Euronext (sans clé).

    Correspondance stricte : même symbole et même place (MIC Euronext). Retourne (isin, statut).
    """
    raw = str(ticker or "").upper()
    base, _, suffix = raw.rpartition(".")
    if not base:
        base, suffix = raw, ""
    wanted_symbol = _norm(base)
    wanted_mic = YAHOO_SUFFIX_TO_MIC.get(suffix, "")
    if not wanted_symbol or wanted_mic not in EURONEXT_MIC_TO_SUFFIX:
        return None, "unknown"
    try:
        rows = fetch_euronext_instruments()
    except Exception as exc:
        LOG.warning("Liste Euronext indisponible pour l'ISIN de %s (%s)", ticker, type(exc).__name__)
        return None, "unknown"
    matches = sorted({
        str(row.get("isin") or "").strip().upper()
        for row in rows
        if str(row.get("symbol") or "").upper() == wanted_symbol
        and str(row.get("mic") or "").upper() == wanted_mic
        and _valid_isin(row.get("isin"))
    })
    if len(matches) == 1:
        return matches[0], "euronext"
    if len(matches) > 1:
        return None, "ambiguous"
    return None, "unknown"


OPENFIGI_MAPPING_URL = "https://api.openfigi.com/v3/mapping"
OPENFIGI_MIN_INTERVAL = float(os.environ.get("OPENFIGI_INTERVALLE_SECONDES", "2.5") or 2.5)
OPENFIGI_MAX_FAILURES = 3
OPENFIGI_MAX_CALLS_PER_RUN = int(os.environ.get("OPENFIGI_MAX_PAR_RUN", "40") or 40)
OPENFIGI_ENABLED = os.environ.get("OPENFIGI_NOM", "1").strip().lower() not in {"0", "false", "non", "off"}
OPENFIGI_EXCHANGE_CODES = {
    "PA": "FP", "AS": "NA", "BR": "BB", "LS": "PL", "MI": "IM", "MC": "SM",
    "L": "LN", "HE": "FH", "VI": "AV", "IR": "ID", "DE": "GR", "F": "GR",
}
_last_openfigi_call = 0.0
_openfigi_failures = 0
_openfigi_calls = 0


def reset_openfigi_state() -> None:
    """Réinitialise le compteur d'appels et les échecs OpenFIGI (début de run)."""
    global _last_openfigi_call, _openfigi_failures, _openfigi_calls
    _last_openfigi_call = 0.0
    _openfigi_failures = 0
    _openfigi_calls = 0


def resolve_company_name_figi(ticker: str) -> tuple[str | None, str]:
    """Recherche le nom de la société dans le référentiel public OpenFIGI (gratuit, sans clé).

    Utilisé uniquement quand les données de collecte n'ont pas de nom (longName/shortName).
    N'accepte qu'un nom unique pour le symbole et la place. Retourne (nom, statut) ;
    statut parmi openfigi, ambiguous, unknown, unavailable (source abandonnée) ou quota_run.
    """
    global _last_openfigi_call, _openfigi_failures, _openfigi_calls
    if not OPENFIGI_ENABLED or _openfigi_failures >= OPENFIGI_MAX_FAILURES:
        return None, "unavailable"
    if _openfigi_calls >= OPENFIGI_MAX_CALLS_PER_RUN:
        return None, "quota_run"
    raw = str(ticker or "").upper()
    base, _, suffix = raw.rpartition(".")
    if not base:
        base, suffix = raw, ""
    base = re.sub(r"[^A-Z0-9]", "", base)
    if not base:
        return None, "unknown"
    query = {"idType": "TICKER", "idValue": base, "marketSecDes": "Equity"}
    exch = OPENFIGI_EXCHANGE_CODES.get(suffix, "")
    if exch:
        query["exchCode"] = exch
    delay = OPENFIGI_MIN_INTERVAL - (time.monotonic() - _last_openfigi_call)
    if delay > 0:
        time.sleep(delay)
    _last_openfigi_call = time.monotonic()
    _openfigi_calls += 1
    try:
        response = requests.post(
            OPENFIGI_MAPPING_URL,
            json=[query],
            timeout=(8, 20),
            headers={"User-Agent": "Bourse-Pepites/1.0 (personal research)", "Content-Type": "application/json"},
        )
    except requests.RequestException as exc:
        _openfigi_failures += 1
        LOG.warning("OpenFIGI indisponible pour %s (%s)", ticker, type(exc).__name__)
        return None, "unknown"
    if response.status_code in (401, 403):
        _openfigi_failures = OPENFIGI_MAX_FAILURES
        LOG.warning("OpenFIGI refusé (HTTP %s) : source abandonnée pour ce run.", response.status_code)
        return None, "unavailable"
    if response.status_code == 429 or response.status_code != 200:
        _openfigi_failures += 1
        LOG.warning("OpenFIGI : réponse HTTP %s pour %s.", response.status_code, ticker)
        return None, "unknown"
    try:
        payload = response.json()
    except ValueError:
        _openfigi_failures += 1
        return None, "unknown"
    _openfigi_failures = 0
    rows = []
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        data = payload[0].get("data")
        if isinstance(data, list):
            rows = [row for row in data if isinstance(row, dict)]
    names = sorted({
        str(row.get("name") or "").strip()
        for row in rows
        if str(row.get("marketSector") or "Equity") in ("Equity", "")
        and str(row.get("name") or "").strip()
    })
    if len(names) == 1:
        return names[0], "openfigi"
    if len(names) > 1:
        return None, "ambiguous"
    return None, "unknown"
