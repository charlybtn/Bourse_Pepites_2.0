#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations
import argparse, base64, hashlib, json, logging, math, pickle, sqlite3, os, subprocess, sys, threading, time, re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests
import yfinance as yf
from yfinance import EquityQuery
import market_data_sources as extra_sources

_YF_TZ_CACHE_DIR = Path(__file__).resolve().parent / ".yfinance_tz_cache"
_YF_TZ_CACHE_DIR.mkdir(parents=True, exist_ok=True)
try:
    yf.set_tz_cache_location(str(_YF_TZ_CACHE_DIR))
except Exception:
    pass

PARQUET_CACHE_DIR = Path(__file__).resolve().parent / ".yfinance_parquet_cache"
PARQUET_CACHE_DIR.mkdir(parents=True, exist_ok=True)
try:
    PARQUET_CACHE_TTL_HOURS = max(1, int(os.getenv("PARQUET_CACHE_TTL_HOURS", "3")))
except ValueError:
    PARQUET_CACHE_TTL_HOURS = 3

ROOT = Path(__file__).resolve().parent
PARIS = ZoneInfo("Europe/Paris")
LOG = logging.getLogger("agents_bourse")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(), format="%(asctime)s [%(levelname)s] %(message)s", handlers=[logging.StreamHandler(sys.stdout)])

MEMORY_FILE = ROOT / "memoire_alertes.json"
STATE_FILE = ROOT / f"etat_scan_progression_shard{os.getenv('SHARD', '0')}.json"
STATUS_FILE = ROOT / "derniere_execution.json"
CHOSEN_STOCKS_FILE = ROOT / "actions_choisies.json"
CHOSEN_STOCKS_STATS_FILE = ROOT / "actions_choisies_stats.json"
CACHE_FILE = ROOT / "cache_bourse.sqlite3"
try:
    CACHE_TTL_HOURS = max(1, min(48, int(os.getenv("CACHE_TTL_HEURES", "48"))))
except ValueError:
    CACHE_TTL_HOURS = 48

STATS: dict[str, int] = {}
DEADLINE: float | None = None
DRY_RUN = False
YAHOO_CIRCUIT_OPEN = False
YAHOO_COOLDOWN_FILE = ROOT / "yahoo_cooldown.json"
YAHOO_COOLDOWN_HOURS = 3
try:
    YAHOO_MIN_INTERVAL_SECONDS = max(0.0, float(os.getenv("YAHOO_INTERVALLE_MIN_SECONDES", "2.0")))
except ValueError:
    YAHOO_MIN_INTERVAL_SECONDS = 2.0
_YAHOO_LAST_REQUEST_MONOTONIC = 0.0
_YAHOO_REQUEST_LOCK = threading.Lock()
SCREENER_DIAGNOSTICS: dict[str, int] = {}
SCREENER_REVIEW_SYMBOLS: list[str] = []
SCREENER_SECONDARY_SYMBOLS: list[str] = []
SCREENER_SECONDARY_REASONS: dict[str, list[str]] = {}
SCREENER_INCOMPLETE = False
SCREENER_LAST_SYMBOLS: dict[str, dict] = {}
SCREENER_REVIEW_REASONS: dict[str, str] = {}
SCREENER_BAND_REPORT: dict = {"completed": [], "incomplete": [], "quotes": {}}
SCREENER_BAND_EXTRA: dict[str, int] = {"eod_received": 0, "eod_added": 0}
SCREENER_LAST_TRASH_UPDATES: list = []
SCREENER_LAST_ISIN_UPDATES: list = []
SCREENER_LAST_ISIN_LOOKUP_UPDATES: list = []
UNIVERSE_TTL_DAYS = 30
SIM_SEED = 7
OFFLINE_DATA_DIR: Path | None = None
OFFLINE_METADATA: dict[str, Any] = {}

def env_float(name, default, minimum=None):
    try:
        value = float(os.getenv(name, default))
        if not math.isfinite(value) or (minimum is not None and value < minimum):
            raise ValueError
        return value
    except (TypeError, ValueError):
        LOG.warning("Variable %s invalide : valeur par défaut %s utilisée", name, default)
        return default

def env_int(name, default, minimum=1):
    try:
        value = int(os.getenv(name, default))
        if value < minimum:
            raise ValueError
        return value
    except (TypeError, ValueError):
        LOG.warning("Variable %s invalide : valeur par défaut %s utilisée", name, default)
        return default

def env_bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "oui", "on"}

def now():
    return datetime.now(PARIS)

def count(key, amount=1):
    STATS[key] = STATS.get(key, 0) + amount

def wait_for_yahoo_request(label="appel Yahoo"):
    global _YAHOO_LAST_REQUEST_MONOTONIC
    with _YAHOO_REQUEST_LOCK:
        current = time.monotonic()
        remaining = YAHOO_MIN_INTERVAL_SECONDS - (current - _YAHOO_LAST_REQUEST_MONOTONIC)
        if remaining > 0:
            LOG.debug("Temporisation Yahoo %.1f s avant %s", remaining, label)
            time.sleep(remaining)
        _YAHOO_LAST_REQUEST_MONOTONIC = time.monotonic()
        count("yahoo_requests")
        if remaining > 0:
            count("yahoo_pauses")
            STATS["yahoo_wait_seconds"] = round(STATS.get("yahoo_wait_seconds", 0) + remaining, 2)

def is_yahoo_rate_limit_error(exc):
    status = getattr(getattr(exc, "response", None), "status_code", None)
    text = str(exc).lower()
    return status in {401, 403, 429} or any(marker in text for marker in ("too many requests", "rate limit", "ratelimit", "http 429", "http 401", "http 403", "crumb", "unauthorized"))

def open_yahoo_circuit(reason="refus Yahoo"):
    global YAHOO_CIRCUIT_OPEN
    YAHOO_CIRCUIT_OPEN = True
    payload = {"opened_at": now().isoformat(), "cooldown_until": (now() + timedelta(hours=YAHOO_COOLDOWN_HOURS)).isoformat(), "reason": str(reason)[:200]}
    try:
        atomic_json(YAHOO_COOLDOWN_FILE, payload)
    except Exception as exc:
        LOG.warning("Impossible de persister le coupe-circuit Yahoo (%s)", type(exc).__name__)
    LOG.error("Coupe-circuit Yahoo ouvert pour environ %d h : %s", YAHOO_COOLDOWN_HOURS, reason)

def yahoo_circuit_is_open():
    global YAHOO_CIRCUIT_OPEN
    if YAHOO_CIRCUIT_OPEN:
        return True
    try:
        data = json.loads(YAHOO_COOLDOWN_FILE.read_text(encoding="utf-8"))
        until = datetime.fromisoformat(data.get("cooldown_until", ""))
        if until.tzinfo is None:
            until = until.replace(tzinfo=PARIS)
        if now() < until:
            YAHOO_CIRCUIT_OPEN = True
            LOG.warning("Yahoo en pause jusqu'au %s (%s)", until.isoformat(), data.get("reason", "refus précédent"))
            return True
        YAHOO_COOLDOWN_FILE.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return False

def cache_connection():
    conn = sqlite3.connect(CACHE_FILE, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS histories (ticker TEXT PRIMARY KEY, fetched_at REAL NOT NULL, payload BLOB NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS fundamentals (ticker TEXT PRIMARY KEY, fetched_at REAL NOT NULL, payload TEXT NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS news (ticker TEXT PRIMARY KEY, fetched_at REAL NOT NULL, payload TEXT NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS universe_membership (ticker TEXT PRIMARY KEY, tier TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS trash_memory (ticker TEXT PRIMARY KEY, rejected_at REAL NOT NULL, expires_at REAL NOT NULL, reason TEXT NOT NULL, isin TEXT NOT NULL DEFAULT '')")
    conn.execute("CREATE TABLE IF NOT EXISTS isin_registry (ticker TEXT PRIMARY KEY, isin TEXT NOT NULL, source TEXT NOT NULL, verified_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS discovery_state (key TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS isin_lookup_cache (ticker TEXT NOT NULL, exchange TEXT NOT NULL, isin TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, expires_at REAL NOT NULL, PRIMARY KEY(ticker, exchange))")
    conn.execute("CREATE TABLE IF NOT EXISTS history_retry (ticker TEXT PRIMARY KEY, attempts INTEGER NOT NULL, next_retry_at REAL NOT NULL, last_reason TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS history_quarantine (ticker TEXT PRIMARY KEY, reason TEXT NOT NULL DEFAULT '', next_check_at REAL NOT NULL, updated_at REAL NOT NULL)")
    return conn

# --- Historiques faibles (règle du 2026-12-21) : un historique de 160 à 209 séances n'est plus rejeté.
# Il est transmis au scanner avec un avertissement. En dessous du plancher, la simulation (150 rendements minimum,
# plus une marge pour la séance partielle) n'est pas fiable : le titre reste exclu.
HISTORY_FULL_SESSIONS = 210
HISTORY_WEAK_MIN_SESSIONS = env_int("HISTORIQUE_FAIBLE_MIN_SEANCES", 160, 60)

# --- Paliers de probabilité selon le score technique (règle du 2026-12-23) ---
# Un score élevé abaisse le seuil de probabilité, sans jamais passer sous le
# seuil de rentabilité (frais + prélèvements + 5 points) ni sous 55 %.
PROBABILITY_SCORE_TIERS = ((100, 0.55), (85, 0.56), (70, 0.57), (55, 0.59))

def history_shortage_reason(sessions):
    """Raison d'échec d'un historique sous le plancher, avec tranche de longueur (diagnostic)."""
    if sessions <= 0:
        return "absent_reponse_yahoo"
    if sessions < 60:
        return "historique_tres_court_moins_60"
    return "historique_tres_court_60_a_plancher"

def is_very_short_reason(reason):
    return str(reason).startswith("historique_tres_court")

# --- Quarantaine des historiques courts (règle 2.0, 2026-12-22) ---
# Un titre dont l'historique est sous le plancher (moins de 160 séances) est écarté de la collecte
# pendant HISTORY_SHORT_QUARANTINE_DAYS jours. Sans cela, les mêmes titres (souvent 1 séance,
# produits structurés) sont redemandés à Yahoo à chaque cycle, soit environ 9 000 requêtes inutiles.
HISTORY_SHORT_QUARANTINE_DAYS = env_int("HISTORIQUE_COURT_QUARANTAINE_JOURS", 30, 1)

def history_quarantine_record(tickers, reason="historique_tres_court", current=None):
    """Écarte temporairement des titres de la collecte et retire leur reprise en attente."""
    symbols = sorted({str(t).upper() for t in (tickers or []) if t})
    if not symbols:
        return 0
    now_ts = current if current is not None else time.time()
    until = now_ts + HISTORY_SHORT_QUARANTINE_DAYS * 86400
    conn = cache_connection()
    try:
        conn.executemany("INSERT INTO history_quarantine(ticker,reason,next_check_at,updated_at) VALUES(?,?,?,?) ON CONFLICT(ticker) DO UPDATE SET reason=excluded.reason, next_check_at=excluded.next_check_at, updated_at=excluded.updated_at", [(t, str(reason)[:120], until, now_ts) for t in symbols])
        conn.executemany("DELETE FROM history_retry WHERE ticker=?", [(t,) for t in symbols])
        conn.commit()
    finally:
        conn.close()
    return len(symbols)

def history_quarantine_active(current=None):
    """Titres encore écartés (échéance non atteinte). Purge les entrées expirées."""
    now_ts = current if current is not None else time.time()
    conn = cache_connection()
    try:
        conn.execute("DELETE FROM history_quarantine WHERE next_check_at <= ?", (now_ts,))
        conn.commit()
        return {str(row[0]).upper() for row in conn.execute("SELECT ticker FROM history_quarantine WHERE next_check_at > ?", (now_ts,))}
    finally:
        conn.close()

def history_quarantine_release(tickers, only_reason=None):
    """Retire des titres de la quarantaine pour qu'ils soient retentés (ex. nouvelle source Euronext).
    Si only_reason est fourni, seules les entrées portant exactement cette raison sont retirées."""
    symbols = sorted({str(t).upper() for t in (tickers or []) if t})
    if not symbols:
        return 0
    conn = cache_connection()
    removed = 0
    try:
        for ticker in symbols:
            if only_reason is None:
                cursor = conn.execute("DELETE FROM history_quarantine WHERE ticker=?", (ticker,))
            else:
                cursor = conn.execute("DELETE FROM history_quarantine WHERE ticker=? AND reason=?", (ticker, str(only_reason)))
            removed += max(0, cursor.rowcount)
        conn.commit()
    finally:
        conn.close()
    return removed

# --- Reprise persistante des historiques en échec (règle du 2026-12-20, remplace la règle du 2026-12-18) ---
HISTORY_RETRY_MAX_ATTEMPTS = env_int("REPRISE_TENTATIVES_MAX", 8, 1)
HISTORY_RETRY_NO_COUNT = {"arret_circuit_ou_delai"}   # arrêt technique : ne compte pas comme tentative
HISTORY_RETRY_SKIP = {"increment_vide"}               # un historique en cache reste valable : rien à reprendre
HISTORY_FAILURES = {}

def reset_history_failures():
    HISTORY_FAILURES.clear()

def note_history_failure(ticker, reason):
    if ticker:
        HISTORY_FAILURES[str(ticker).upper()] = str(reason)

def history_failure_summary():
    summary = {}
    for reason in HISTORY_FAILURES.values():
        summary[reason] = summary.get(reason, 0) + 1
    return dict(sorted(summary.items()))

def history_retry_record(failures, current=None):
    """Enregistre les échecs {ticker: raison} avec un délai exponentiel (6 h, 12 h, 24 h... plafonné à 72 h)."""
    entries = {t: r for t, r in (failures or {}).items() if r not in HISTORY_RETRY_SKIP}
    if not entries:
        return 0
    now_ts = current if current is not None else time.time()
    conn = cache_connection()
    try:
        for ticker, reason in entries.items():
            ticker = ticker.upper()
            row = conn.execute("SELECT attempts FROM history_retry WHERE ticker=?", (ticker,)).fetchone()
            attempts = int(row[0]) if row else 0
            if reason not in HISTORY_RETRY_NO_COUNT:
                attempts += 1
                due = now_ts + retry_delay_hours(attempts) * 3600
            else:
                due = now_ts
            conn.execute("INSERT INTO history_retry(ticker,attempts,next_retry_at,last_reason,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(ticker) DO UPDATE SET attempts=excluded.attempts, next_retry_at=excluded.next_retry_at, last_reason=excluded.last_reason, updated_at=excluded.updated_at", (ticker, attempts, due, str(reason)[:120], now_ts))
        conn.commit()
    finally:
        conn.close()
    return len(entries)

def history_retry_clear(tickers):
    tickers = [str(t).upper() for t in (tickers or [])]
    if not tickers:
        return
    conn = cache_connection()
    try:
        conn.executemany("DELETE FROM history_retry WHERE ticker=?", [(t,) for t in tickers])
        conn.commit()
    finally:
        conn.close()

def history_retry_due(limit=400, current=None):
    """Titres à reprendre : échéance atteinte et moins de REPRISE_TENTATIVES_MAX tentatives, les moins essayés d'abord."""
    now_ts = current if current is not None else time.time()
    conn = cache_connection()
    try:
        rows = conn.execute("SELECT ticker FROM history_retry WHERE next_retry_at <= ? AND attempts < ? ORDER BY attempts ASC, next_retry_at ASC LIMIT ?", (now_ts, HISTORY_RETRY_MAX_ATTEMPTS, int(limit))).fetchall()
        return [str(row[0]) for row in rows]
    finally:
        conn.close()

def history_retry_pending_count():
    conn = cache_connection()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM history_retry WHERE attempts < ?", (HISTORY_RETRY_MAX_ATTEMPTS,)).fetchone()[0])
    finally:
        conn.close()

HISTORY_REFRESH_HOURS = env_float("HISTORY_REFRESH_HOURS", 3.0, 0.25)
HISTORY_MAX_AGE_DAYS = env_int("HISTORY_MAX_AGE_DAYS", 14, 1)

def _parquet_cache_key(tickers, period, start):
    key_src = "|".join(sorted(tickers)) + f"|{period}|{start}"
    return hashlib.md5(key_src.encode()).hexdigest() + ".parquet"

def _purge_parquet_cache():
    try:
        cutoff = time.time() - PARQUET_CACHE_TTL_HOURS * 3600
        for path in PARQUET_CACHE_DIR.glob("*.parquet"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                continue
    except Exception:
        pass

def _load_parquet_cache(tickers, period, start):
    key = _parquet_cache_key(tickers, period, start)
    path = PARQUET_CACHE_DIR / key
    if not path.exists():
        return None
    if time.time() - path.stat().st_mtime > PARQUET_CACHE_TTL_HOURS * 3600:
        return None
    try:
        return pd.read_parquet(path)
    except Exception:
        return None

def _save_parquet_cache(tickers, period, start, raw):
    try:
        key = _parquet_cache_key(tickers, period, start)
        path = PARQUET_CACHE_DIR / key
        raw.to_parquet(path)
    except Exception as exc:
        LOG.debug("Cache parquet non ecrit (%s)", type(exc).__name__)

def trim_history_window(frame):
    if frame is None or frame.empty:
        return frame
    cutoff = pd.Timestamp.now(tz=None) - pd.Timedelta(days=740)
    if getattr(frame.index, "tz", None) is not None:
        cutoff = cutoff.tz_localize(frame.index.tz)
    return frame.loc[frame.index >= cutoff]

def load_cached_history(conn, ticker):
    row = conn.execute("SELECT payload FROM histories WHERE ticker = ?", (ticker,)).fetchone()
    if not row:
        return None
    try:
        frame = pickle.loads(row[0])
        cleaned = trim_history_window(clean_history(frame))
        return cleaned if len(cleaned) >= HISTORY_WEAK_MIN_SESSIONS else None
    except Exception:
        return None

def save_cached_history(conn, ticker, frame):
    try:
        old = load_cached_history(conn, ticker)
        if old is not None:
            frame = pd.concat([old, frame]).sort_index(kind="mergesort")
            frame = frame[~frame.index.duplicated(keep="last")]
        frame = trim_history_window(frame)
        payload = sqlite3.Binary(pickle.dumps(frame, protocol=pickle.HIGHEST_PROTOCOL))
        conn.execute("INSERT INTO histories(ticker, fetched_at, payload) VALUES(?, ?, ?) ON CONFLICT(ticker) DO UPDATE SET fetched_at=excluded.fetched_at, payload=excluded.payload", (ticker, time.time(), payload))
    except Exception:
        LOG.exception("Fusion de l'historique en cache impossible pour %s", ticker)
        raise

def replace_cached_history(conn, ticker, frame):
    try:
        conn.execute("DELETE FROM histories WHERE ticker = ?", (ticker,))
        frame = trim_history_window(frame)
        payload = sqlite3.Binary(pickle.dumps(frame, protocol=pickle.HIGHEST_PROTOCOL))
        conn.execute("INSERT INTO histories(ticker, fetched_at, payload) VALUES(?, ?, ?) ON CONFLICT(ticker) DO UPDATE SET fetched_at=excluded.fetched_at, payload=excluded.payload", (ticker, time.time(), payload))
    except Exception:
        LOG.exception("Remplacement de l'historique en cache impossible pour %s", ticker)
        raise

# TTL différencié par raison de rejet
TRASH_TTL_BY_REASON = {
    "prix_hors_plage": 7 * 86400,
    "spread_trop_eleve": 7 * 86400,
    "liquidite_sous_seuil": 7 * 86400,
    "devise_inconnue": 7 * 86400,
    "devise_non_eur": 7 * 86400,
    "instrument_non_action_ou_devise_non_eur": 30 * 86400,
    "regularite_volume_sous_seuil": 30 * 86400,
    "default": 30 * 86400,
}

def _trash_ttl_seconds(reason):
    reason = str(reason or "").strip().lower()
    return TRASH_TTL_BY_REASON.get(reason, TRASH_TTL_BY_REASON["default"])

def _record_trash_many(entries):
    if not entries:
        return
    conn = cache_connection()
    now_ts = time.time()
    rows = []
    for ticker, (reason, isin) in entries.items():
        ttl = _trash_ttl_seconds(reason)
        rows.append((ticker.upper(), now_ts, now_ts + ttl, reason[:160], isin))
    try:
        conn.executemany("INSERT INTO trash_memory(ticker,rejected_at,expires_at,reason,isin) VALUES(?,?,?,?,?) ON CONFLICT(ticker) DO UPDATE SET rejected_at=excluded.rejected_at, expires_at=excluded.expires_at, reason=excluded.reason, isin=excluded.isin", rows)
        conn.commit()
    finally:
        conn.close()

def _record_trash(ticker, reason, isin=""):
    _record_trash_many({ticker.upper(): (reason, isin)})

def _active_trash_tickers():
    conn = cache_connection()
    try:
        now_ts = time.time()
        conn.execute("DELETE FROM trash_memory WHERE expires_at <= ?", (now_ts,))
        # Filtres supprimés le 2026-12-22 (capitalisation, type non action, PEA) : les anciens rejets sont libérés.
        conn.execute("DELETE FROM trash_memory WHERE reason IN ('capitalisation_sous_seuil', 'instrument_non_action', 'not_pea')")
        conn.commit()
        return {str(row[0]).upper() for row in conn.execute("SELECT ticker FROM trash_memory WHERE expires_at > ?", (now_ts,))}
    finally:
        conn.close()

def _load_isin_memory():
    conn = cache_connection()
    now_ts = time.time()
    try:
        registry = {str(ticker).upper(): (str(isin), str(source)) for ticker, isin, source in conn.execute("SELECT ticker, isin, source FROM isin_registry WHERE verified_at >= ?", (now_ts - 30 * 86400,)).fetchall()}
        lookup = {(str(ticker).upper(), str(exchange).upper()): (str(isin or ""), str(status)) for ticker, exchange, isin, status in conn.execute("SELECT ticker, exchange, isin, status FROM isin_lookup_cache WHERE expires_at > ?", (now_ts,)).fetchall()}
        conn.execute("DELETE FROM isin_lookup_cache WHERE expires_at <= ?", (now_ts,))
        conn.commit()
        return registry, lookup
    finally:
        conn.close()

def _save_isin_many(entries):
    if not entries:
        return
    conn = cache_connection()
    try:
        conn.executemany("INSERT INTO isin_registry(ticker,isin,source,verified_at) VALUES(?,?,?,?) ON CONFLICT(ticker) DO UPDATE SET isin=excluded.isin, source=excluded.source, verified_at=excluded.verified_at", [(ticker.upper(), isin.upper(), source, time.time()) for ticker, (isin, source) in entries.items()])
        conn.commit()
    finally:
        conn.close()

def _save_isin_lookup_many(entries):
    if not entries:
        return
    conn = cache_connection()
    now_ts = time.time()
    try:
        conn.executemany("INSERT INTO isin_lookup_cache(ticker,exchange,isin,status,expires_at) VALUES(?,?,?,?,?) ON CONFLICT(ticker,exchange) DO UPDATE SET isin=excluded.isin, status=excluded.status, expires_at=excluded.expires_at", [(ticker.upper(), exchange.upper(), isin, status, now_ts + ttl) for (ticker, exchange), (isin, status, ttl) in entries.items()])
        conn.commit()
    finally:
        conn.close()

def get_cached_isin(ticker):
    conn = cache_connection()
    try:
        row = conn.execute("SELECT isin FROM isin_registry WHERE ticker=?", (ticker.upper(),)).fetchone()
        return str(row[0]) if row else ""
    finally:
        conn.close()

def get_cached_isin_source(ticker):
    conn = cache_connection()
    try:
        row = conn.execute("SELECT source FROM isin_registry WHERE ticker=?", (ticker.upper(),)).fetchone()
        return str(row[0]) if row else ""
    finally:
        conn.close()

ISIN_CHAIN_NOT_FOUND_TTL = 24 * 3600
ISIN_CHAIN_KEY = "CHAIN"

def _isin_chain_negative_cached(ticker):
    conn = cache_connection()
    try:
        row = conn.execute("SELECT status FROM isin_lookup_cache WHERE ticker=? AND exchange=? AND expires_at > ?", (ticker, ISIN_CHAIN_KEY, time.time())).fetchone()
        return bool(row and row[0] == "chain_not_found")
    finally:
        conn.close()

def resolve_isin_chain(ticker, name="", info=None):
    """Recherche l'ISIN avec plusieurs sources publiques sans clé, dans cet ordre :
    fiche Yahoo -> registre local -> yfinance (Ticker.isin) -> Aandelenpagina -> référentiel Twelve Data.
    Retourne (isin, source) ou ("", "introuvable"). Un titre sans ISIN n'est jamais exclu : il est signalé par un ⚠️.
    """
    ticker = str(ticker or "").upper()
    if not ticker:
        return "", "introuvable"
    from_info = str((info or {}).get("isin") or "").strip().upper()
    if extra_sources._valid_isin(from_info):
        return from_info, "yahoo_info"
    cached = get_cached_isin(ticker)
    if extra_sources._valid_isin(cached):
        return cached.upper(), get_cached_isin_source(ticker) or "registre"
    if OFFLINE_DATA_DIR is not None or _isin_chain_negative_cached(ticker):
        return "", "introuvable"
    exchange = ticker.rsplit(".", 1)[1] if "." in ticker else ""
    found, source = "", ""
    if not yahoo_circuit_is_open() and not (DEADLINE and time.monotonic() >= DEADLINE):
        try:
            wait_for_yahoo_request(f"ISIN {ticker}")
            candidate = str(yf.Ticker(ticker).isin or "").strip().upper()
            if extra_sources._valid_isin(candidate):
                found, source = candidate, "yfinance"
        except Exception as exc:
            LOG.debug("ISIN yfinance indisponible %s : %s", ticker, type(exc).__name__)
    if not found:
        try:
            candidate, _status = extra_sources.resolve_isin(ticker, exchange, name)
            if candidate and extra_sources._valid_isin(candidate):
                found, source = candidate.upper(), "aandelenpagina"
        except Exception as exc:
            LOG.debug("ISIN Aandelenpagina indisponible %s : %s", ticker, type(exc).__name__)
    if not found:
        try:
            candidate, _status = extra_sources.resolve_isin_euronext(ticker)
            if candidate and extra_sources._valid_isin(candidate):
                found, source = candidate.upper(), "euronext"
        except Exception as exc:
            LOG.debug("ISIN Euronext indisponible %s : %s", ticker, type(exc).__name__)
    if not found:
        try:
            candidate, _status = extra_sources.resolve_isin_twelvedata(ticker, name)
            if candidate and extra_sources._valid_isin(candidate):
                found, source = candidate.upper(), "twelvedata_reference"
        except Exception as exc:
            LOG.debug("ISIN Twelve Data indisponible %s : %s", ticker, type(exc).__name__)
    if found:
        _save_isin_many({ticker: (found, source)})
        count(f"isin_trouve_{source}")
        return found, source
    _save_isin_lookup_many({(ticker, ISIN_CHAIN_KEY): ("", "chain_not_found", ISIN_CHAIN_NOT_FOUND_TTL)})
    count("isin_introuvable")
    return "", "introuvable"

def _save_fundamental_cache(ticker, info):
    conn = cache_connection()
    try:
        payload = json.dumps(info, ensure_ascii=False, default=str)
        conn.execute("INSERT INTO fundamentals(ticker, fetched_at, payload) VALUES(?, ?, ?) ON CONFLICT(ticker) DO UPDATE SET fetched_at=excluded.fetched_at, payload=excluded.payload", (ticker, time.time(), payload))
        conn.commit()
    except (TypeError, ValueError, sqlite3.Error) as exc:
        LOG.debug("Cache fondamentaux KO %s : %s", ticker, type(exc).__name__)
    finally:
        conn.close()

def _download_fundamental_info(ticker):
    wait_for_yahoo_request(f"fondamentaux {ticker}")
    tk = yf.Ticker(ticker)
    raw = tk.info
    info = dict(raw) if isinstance(raw, dict) else {}
    if not info.get("isin"):
        try:
            wait_for_yahoo_request(f"ISIN {ticker}")
            isin = str(tk.isin or "").strip().upper()
        except Exception as exc:
            LOG.debug("ISIN indisponible %s : %s", ticker, type(exc).__name__)
            isin = ""
        if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin):
            info["isin"] = isin
    return info

def get_fundamental_info(ticker):
    if OFFLINE_DATA_DIR is not None:
        item = OFFLINE_METADATA.get(ticker, {})
        return dict(item.get("fundamentals", {}))
    conn = cache_connection()
    try:
        row = conn.execute("SELECT fetched_at, payload FROM fundamentals WHERE ticker = ?", (ticker,)).fetchone()
        if row and time.time() - float(row[0]) <= CACHE_TTL_HOURS * 3600:
            try:
                count("fundamental_cache_hits")
                return json.loads(row[1])
            except (TypeError, json.JSONDecodeError):
                pass
        info = _download_fundamental_info(ticker)
        try:
            payload = json.dumps(info, ensure_ascii=False, default=str)
            conn.execute("INSERT INTO fundamentals(ticker, fetched_at, payload) VALUES(?, ?, ?) ON CONFLICT(ticker) DO UPDATE SET fetched_at=excluded.fetched_at, payload=excluded.payload", (ticker, time.time(), payload))
            conn.commit()
        except (TypeError, ValueError, sqlite3.Error) as exc:
            LOG.debug("Cache fondamentaux KO %s : %s", ticker, type(exc).__name__)
        return info
    finally:
        conn.close()

@dataclass(frozen=True)
class Config:
    price_min: float = env_float("PRIX_MIN", 1.0, 0)
    price_max: float = env_float("PRIX_MAX", 250.0, 0)
    budget: float = env_float("BUDGET_PAR_TRADE", 250.0, 1)
    horizon: int = env_int("HORIZON_SEANCES", 30, 2)
    score_min: int = env_int("SCORE_MIN", 40, 0)
    min_daily_value: float = env_float("VALEUR_JOUR_MIN", 5000, 0)
    prefilter_daily_value: float = env_float("PRE_FILTRE_VALEUR_JOUR_MIN", 5000, 0)
    max_spread_pct: float = env_float("SPREAD_MAX_PCT", 2.0, 0)
    min_active_volume_ratio: float = env_float("SEANCES_AVEC_VOLUME_MIN", 0.90, 0)
    min_volume_ratio: float = env_float("VOLUME_RATIO_MIN", 1.0, 0)
    simulations: int = env_int("NB_TRAJECTOIRES", 5000, 500)
    block_size: int = env_int("SIM_BLOC", 5, 1)
    history_days: int = env_int("SIM_HISTORIQUE_SEANCES", 500, 100)
    probability_min: float = env_float("TAUX_SIMULATION_MIN", 0.0, 0)
    lower_bound_min: float = env_float("TAUX_BORNE_BASSE_MIN", 0.40, 0)
    stop_atr: float = env_float("STOP_ATR_MULTIPLIER", 2.0, 0.1)
    target_pct: float = env_float("CIBLE_MAX_PCT", 0.0, 0)
    target_min_pct: float = env_float("CIBLE_MIN_PCT", 5.0, 0)
    tickers_per_run: int = env_int("TICKERS_PAR_RUN", 100000, 1)
    batch_size: int = min(500, env_int("TAILLE_LOT_TELECHARGEMENT", 25, 10))
    runtime_minutes: int = env_int("DUREE_MAX_MINUTES", 170, 1)
    safety_seconds: int = env_int("MARGE_SECURITE_SECONDES", 90, 0)
    screener_workers: int = 1
    yahoo_max_workers: int = env_int("YAHOO_MAX_WORKERS", 2, 1)
    fundamental_local: bool = env_bool("FONDAMENTAL_LOCAL", True)
    commission_rate: float = env_float("FRAIS_POURCENT", 0.35, 0) / 100
    tax_rate: float = env_float("TAUX_PRELEVEMENTS", 0.186, 0)
    min_net_gain_pct: float = env_float("MIN_NET_GAIN_PCT", 10.0, 0)
    min_win_probability: float = env_float("MIN_WIN_PROBABILITY", 0.60, 0)
    drop_window_sessions: int = env_int("CHUTE_FENETRE_SEANCES", 30, 2)
    drop_min_pct: float = env_float("CHUTE_MIN_PCT", 50.0, 0)
    drop_horizon_sessions: int = env_int("CHUTE_HORIZON_SEANCES", 252, 20)
    drop_win_probability: float = env_float("CHUTE_PROBABILITE_CIBLE", 0.60, 0.01)

CFG = Config()
if CFG.price_min >= CFG.price_max:
    raise ValueError("PRIX_MIN doit être inférieur à PRIX_MAX")

# Places principales uniquement
EXCHANGES = ["PAR", "AMS", "BRU", "LIS", "MIL", "MCE", "LSE", "HEL", "VIE", "ISE", "ATH", "FRA", "GER"]

# 12 bandes pour la découverte parallèle (12 shards).
# Couvrent [1, 250] contiguës. Chaque shard traite exactement une bande.
# Bornes [low, high] inclusives — un ticker à 2.00 € peut apparaître dans les
# bandes 0 et 1 ; la fusion par ISIN/nom dans merge_universe.py déduplique.
DISCOVERY_BANDS = [
    (1.0, 2.0), (2.0, 3.0), (3.0, 5.0),
    (5.0, 8.0), (8.0, 12.0), (12.0, 18.0),
    (18.0, 25.0), (25.0, 35.0), (35.0, 50.0),
    (50.0, 75.0), (75.0, 120.0), (120.0, 250.0),
]

def atomic_json(path, data):
    if DRY_RUN:
        LOG.info("[DRY-RUN] écriture locale ignorée : %s", path.name)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

def github_enabled():
    return bool(os.getenv("GITHUB_TOKEN") and os.getenv("GITHUB_REPOSITORY"))

def github_write_deferred():
    """Règle 2.0 : en mode différé, les écritures GitHub sont locales et regroupées en un seul commit."""
    return os.getenv("GITHUB_WRITE_DEFER", "0").strip().lower() in {"1", "true", "oui", "yes", "on"}

def github_headers():
    token = os.getenv("GITHUB_TOKEN", "")
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

def github_read(name):
    if not github_enabled():
        path = ROOT / name
        if not path.exists():
            return None, None
        try:
            return json.loads(path.read_text(encoding="utf-8")), None
        except (OSError, json.JSONDecodeError):
            return None, None
    repo = os.environ["GITHUB_REPOSITORY"]
    url = f"https://api.github.com/repos/{repo}/contents/{name}"
    try:
        response = requests.get(url, headers=github_headers(), timeout=20)
    except requests.RequestException as exc:
        LOG.warning("GitHub read KO (%s) : %s", name, type(exc).__name__)
        return None, None
    if response.status_code == 404:
        return None, None
    if response.status_code != 200:
        LOG.warning("GitHub read %s : HTTP %s", name, response.status_code)
        return None, None
    payload = response.json()
    content = payload.get("content")
    if not content:
        return None, payload.get("sha")
    try:
        return json.loads(base64.b64decode(content).decode("utf-8")), payload.get("sha")
    except (ValueError, json.JSONDecodeError) as exc:
        LOG.warning("GitHub read décodage KO (%s) : %s", name, type(exc).__name__)
        return None, payload.get("sha")

def github_write(name, data, message, sha=None):
    if DRY_RUN:
        LOG.info("[DRY-RUN] écriture GitHub ignorée : %s", name)
        return True
    if not github_enabled() or github_write_deferred():
        atomic_json(ROOT / name, data)
        if github_enabled():
            LOG.info("Écriture GitHub différée (commit groupé en fin de scan) : %s", name)
        return True
    repo = os.environ["GITHUB_REPOSITORY"]
    url = f"https://api.github.com/repos/{repo}/contents/{name}"
    for attempt in range(5):
        if not sha:
            _, sha = github_read(name)
        payload = {"message": message, "content": base64.b64encode(json.dumps(data, ensure_ascii=False, indent=2).encode()).decode()}
        if sha:
            payload["sha"] = sha
        try:
            response = requests.put(url, headers=github_headers(), json=payload, timeout=20)
        except requests.RequestException as exc:
            LOG.warning("GitHub write KO (%s) essai %d : %s", name, attempt, type(exc).__name__)
            time.sleep(1 + attempt)
            continue
        if response.status_code in (200, 201):
            atomic_json(ROOT / name, data)
            return True
        if response.status_code in (409, 422) and attempt < 4:
            time.sleep(1 + attempt)
            sha = None
            continue
        LOG.error("GitHub write %s : HTTP %s — %s", name, response.status_code, response.text[:200])
        break
    atomic_json(ROOT / name, data)
    return False

def _github_file_state(name):
    """Interroge l'API contents : ('present', sha) | ('absent', None) | ('error', None)."""
    repo = os.environ["GITHUB_REPOSITORY"]
    url = f"https://api.github.com/repos/{repo}/contents/{name}"
    try:
        response = requests.get(url, headers=github_headers(), timeout=20)
    except requests.RequestException as exc:
        LOG.warning("GitHub état KO (%s) : %s", name, type(exc).__name__)
        return "error", None
    if response.status_code == 404:
        return "absent", None
    if response.status_code != 200:
        LOG.warning("GitHub état %s : HTTP %s", name, response.status_code)
        return "error", None
    try:
        sha = response.json().get("sha")
    except ValueError:
        return "error", None
    return ("present", sha) if sha else ("error", None)

def github_delete(name, message):
    """Supprime un fichier du dépôt via l'API GitHub.
    Retourne True si supprimé ou confirmé absent (404). Retourne False si l'état est
    indéterminé (erreur réseau, HTTP != 200/404) : une erreur n'est jamais présentée comme une suppression."""
    if DRY_RUN:
        LOG.info("[DRY-RUN] suppression GitHub ignorée : %s", name)
        return True
    if not github_enabled():
        try:
            (ROOT / name).unlink(missing_ok=True)
            return True
        except OSError:
            return False
    repo = os.environ["GITHUB_REPOSITORY"]
    url = f"https://api.github.com/repos/{repo}/contents/{name}"
    try:
        _, sha = github_read(name)
    except Exception:
        sha = None
    if not sha:
        state, sha = _github_file_state(name)
        if state == "absent":
            return True
        if state == "error":
            LOG.error("Suppression de %s non vérifiable (API GitHub indisponible ou refus) : fichier conservé.", name)
            return False
    try:
        response = requests.delete(url, headers=github_headers(), json={"message": message, "sha": sha}, timeout=20)
    except requests.RequestException:
        return False
    if response.status_code not in (200, 204):
        LOG.error("Suppression de %s refusée : HTTP %s", name, response.status_code)
        return False
    return True

def load_memory():
    data, _ = github_read(MEMORY_FILE.name)
    return data if isinstance(data, dict) else {}

def save_memory(memory):
    cleaned = {ticker: action for ticker, action in memory.items() if isinstance(action, dict)}
    try:
        github_write(MEMORY_FILE.name, cleaned, "Bourse : mise à jour mémoire alertes")
    except Exception as exc:
        LOG.warning("save_memory fallback local (%s)", type(exc).__name__)
        atomic_json(MEMORY_FILE, cleaned)

CLOSED_ALERT_STATUSES = {"objectif_atteint", "cible_atteinte", "stop_atteint", "delai_depasse", "vendue", "non_prise"}

def exclusion_tickers_from_data(suivi_data, actions):
    """Titres du dossier d'exclusion : alertes de suivi.json encore ouvertes sur le site."""
    alertes = suivi_data.get("alertes", []) if isinstance(suivi_data, dict) else []
    actions = actions if isinstance(actions, dict) else {}
    excluded = set()
    for alert in alertes:
        if not isinstance(alert, dict):
            continue
        ticker = str(alert.get("ticker") or "").upper()
        if not ticker:
            continue
        key = f"{alert.get('ticker')}|{alert.get('date_alerte')}"
        action = actions.get(key)
        if isinstance(action, dict) and str(action.get("statut") or "") in {"vendue", "non_prise"}:
            continue
        if str(alert.get("statut") or "") in CLOSED_ALERT_STATUSES:
            continue
        excluded.add(ticker)
    return excluded

class ExclusionFolderError(RuntimeError):
    """Le dossier d'exclusion ne peut pas être lu de façon fiable."""


def load_exclusion_tickers():
    """Dossier d'exclusion des alertes ouvertes. Une lecture GitHub en échec lève
    ExclusionFolderError : le scan n'envoie alors aucune alerte (échec fermé)."""
    suivi_data, _ = github_read("suivi.json")
    if not isinstance(suivi_data, dict):
        if github_enabled():
            state, _sha = _github_file_state("suivi.json")
            if state == "error":
                raise ExclusionFolderError("Dossier d'exclusion illisible : suivi.json indisponible sur GitHub")
            suivi_data = {}
        else:
            path = ROOT / "suivi.json"
            if path.exists():
                raise ExclusionFolderError("Dossier d'exclusion illisible : suivi.json local corrompu")
            suivi_data = {}
    return exclusion_tickers_from_data(suivi_data, load_memory())

# Nom historique : TTL réel = 30 jours (REJECTION_TTL_HOURS), pas 24h.
REJECTION_FILE = ROOT / "memoire_rejets_24h.json"
REJECTION_TTL_HOURS = 30 * 24

def load_rejection_memory():
    raw, _ = github_read(REJECTION_FILE.name)
    if not isinstance(raw, dict):
        try:
            raw = json.loads(REJECTION_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = {}
    entries = raw.get("tickers", {}) if isinstance(raw, dict) else {}
    if not isinstance(entries, dict):
        return {}
    current = now()
    valid = {}
    for ticker, item in entries.items():
        if not isinstance(item, dict):
            continue
        try:
            expiry = datetime.fromisoformat(item["expires_at"])
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=PARIS)
            if expiry > current:
                valid[str(ticker).upper()] = {"rejected_at": str(item.get("rejected_at", "")), "expires_at": expiry.isoformat(), "reason": str(item.get("reason", "rejected"))}
        except (KeyError, TypeError, ValueError):
            continue
    return valid

def _purge_expired_rejections():
    if DRY_RUN:
        return 0
    raw, _ = github_read(REJECTION_FILE.name)
    if not isinstance(raw, dict):
        return 0
    entries = raw.get("tickers", {})
    if not isinstance(entries, dict):
        return 0
    current = now()
    cleaned = {}
    removed = 0
    for ticker, item in entries.items():
        if not isinstance(item, dict):
            removed += 1
            continue
        try:
            expiry = datetime.fromisoformat(item["expires_at"])
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=PARIS)
            if expiry > current:
                cleaned[str(ticker).upper()] = item
            else:
                removed += 1
        except (KeyError, TypeError, ValueError):
            removed += 1
    if removed == 0:
        return 0
    payload = {"version": 1, "ttl_hours": REJECTION_TTL_HOURS, "updated_at": current.isoformat(), "tickers": cleaned}
    try:
        github_write(REJECTION_FILE.name, payload, f"Bourse : purge {removed} rejets expirés")
        LOG.info("Purge memoire_rejets : %d entrées expirées supprimées", removed)
    except Exception as exc:
        LOG.warning("Purge des rejets non publiée (%s)", type(exc).__name__)
    return removed

def save_rejection_memory(entries):
    current = now()
    cleaned = {}
    for ticker, item in entries.items():
        try:
            expiry = datetime.fromisoformat(item["expires_at"])
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=PARIS)
            if expiry > current:
                cleaned[str(ticker).upper()] = item
        except (KeyError, TypeError, ValueError):
            continue
    payload = {"version": 1, "ttl_hours": REJECTION_TTL_HOURS, "updated_at": current.isoformat(), "tickers": cleaned}
    try:
        github_write(REJECTION_FILE.name, payload, "Bourse : mémoire des rejets")
    except Exception as exc:
        LOG.warning("Mémoire des rejets non publiée (%s)", type(exc).__name__)
        atomic_json(REJECTION_FILE, payload)

def remember_rejection(entries, ticker, reason):
    rejected_at = now()
    entries[ticker.upper()] = {"rejected_at": rejected_at.isoformat(), "expires_at": (rejected_at + timedelta(hours=REJECTION_TTL_HOURS)).isoformat(), "reason": reason}

def send_telegram(text, subject=None):
    if DRY_RUN:
        LOG.info("[DRY-RUN] Telegram non envoyé (%d caractères)", len(text))
        return True
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        LOG.warning("Telegram non configuré : alerte non envoyée")
        return False
    message = f"📈 {subject}\n\n{text}" if subject else text
    LIMIT = 3900
    parts = []
    current = ""
    for line in message.splitlines(keepends=True):
        while len(line) > LIMIT:
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:LIMIT])
            line = line[LIMIT:]
        if len(current) + len(line) > LIMIT and current:
            parts.append(current)
            current = ""
        current += line
    if current:
        parts.append(current)
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    ok = True
    for part in parts:
        for attempt in range(2):
            try:
                response = requests.post(url, json={"chat_id": chat, "text": part, "disable_web_page_preview": True}, timeout=20)
                body = response.json()
                if response.status_code == 429 and attempt == 0:
                    wait = int(body.get("parameters", {}).get("retry_after", 5))
                    time.sleep(min(30, wait))
                    continue
                if response.status_code != 200 or not body.get("ok"):
                    LOG.error("Telegram erreur %s : %s", response.status_code, response.text[:200])
                    ok = False
                break
            except (requests.RequestException, ValueError) as exc:
                LOG.warning("Telegram indisponible (%s)", type(exc).__name__)
                ok = False
                break
    return ok

def fee(amount):
    return max(0.0, amount) * CFG.commission_rate

def quantity_for(price):
    if not math.isfinite(price) or price <= 0:
        return 0
    return max(0, int(CFG.budget // price))

def net_gain(entry, target, quantity):
    invested = entry * quantity
    sold = target * quantity
    cost = invested + fee(invested)
    gross = sold - fee(sold) - cost
    net = gross * (1 - CFG.tax_rate) if gross > 0 else gross
    return net, (net / cost * 100) if cost else 0.0

def wilson_lower(successes, trials, z=1.645):
    if trials <= 0:
        return 0.0
    p = successes / trials
    den = 1 + z * z / trials
    return (p + z * z / (2 * trials) - z * math.sqrt(p * (1 - p) / trials + z * z / (4 * trials * trials))) / den

def derive_probability_min(target_pct, stop_pct):
    if CFG.probability_min > 0:
        return max(CFG.min_win_probability, CFG.probability_min)
    round_fees_pct = CFG.commission_rate * 2 * 100
    denom = target_pct * (1 - CFG.tax_rate) + stop_pct
    if denom <= 0:
        return CFG.min_win_probability
    p_break_even = (stop_pct + round_fees_pct) / denom
    return min(0.75, max(CFG.min_win_probability, p_break_even + 0.05))

def probability_tier_min(score):
    """Seuil de probabilité minimal selon le score technique (40 -> 0,60 ; 100 -> 0,55)."""
    for score_min, p_min in PROBABILITY_SCORE_TIERS:
        if score >= score_min:
            return p_min
    return CFG.min_win_probability

def derive_probability_min_for_score(target_pct, stop_pct, score):
    """Seuil de probabilité effectif : palier du score, sans passer sous le seuil de rentabilité."""
    if CFG.probability_min > 0:
        return max(CFG.min_win_probability, CFG.probability_min)
    round_fees_pct = CFG.commission_rate * 2 * 100
    denom = target_pct * (1 - CFG.tax_rate) + stop_pct
    tier_min = probability_tier_min(score)
    if denom <= 0:
        return tier_min
    p_break_even = (stop_pct + round_fees_pct) / denom
    return min(0.75, max(tier_min, p_break_even + 0.05))

def clean_history(frame, drop_partial_last=True):
    if frame is None or frame.empty:
        return pd.DataFrame()
    h = frame.copy()
    if isinstance(h.columns, pd.MultiIndex):
        h.columns = h.columns.get_level_values(0)
    required = {"Open", "High", "Low", "Close", "Volume"}
    if not required.issubset(h.columns):
        return pd.DataFrame()
    h = h[list(required)].apply(pd.to_numeric, errors="coerce")
    h = h.replace([np.inf, -np.inf], np.nan).dropna(subset=["Open", "High", "Low", "Close"])
    h = h[(h["Close"] > 0) & (h["High"] > 0) & (h["Low"] > 0)]
    h = h[~h.index.duplicated(keep="last")].sort_index(kind="mergesort")
    if drop_partial_last and not h.empty:
        try:
            last_idx = pd.Timestamp(h.index[-1])
            if last_idx.tzinfo is not None:
                last_idx = last_idx.tz_localize(None)
            today = pd.Timestamp.now().normalize()
            if last_idx.normalize() == today and len(h) > 1:
                h = h.iloc[:-1]
        except Exception:
            pass
    return h

def _detect_split(cached_frame, delta):
    if cached_frame is None or delta is None or cached_frame.empty or delta.empty:
        return False
    try:
        common = cached_frame.index.intersection(delta.index)
        if len(common) == 0:
            return False
        ref_date = common[-1]
        old_px = float(cached_frame.loc[ref_date, "Close"])
        new_px = float(delta.loc[ref_date, "Close"])
        if old_px <= 0 or new_px <= 0:
            return False
        ratio = old_px / new_px
        return ratio > 1.7 or ratio < 0.6
    except Exception:
        return False

def _history_is_stale(frame, max_age_days=None):
    if max_age_days is None:
        max_age_days = HISTORY_MAX_AGE_DAYS
    if frame is None or frame.empty:
        return True
    try:
        last_idx = pd.Timestamp(frame.index[-1])
        if last_idx.tzinfo is not None:
            last_idx = last_idx.tz_localize(None)
        age = pd.Timestamp.now() - last_idx
        return age.days > max_age_days
    except Exception:
        return False

def indicators(h):
    h = clean_history(h, drop_partial_last=True)
    if len(h) < HISTORY_WEAK_MIN_SESSIONS:
        return None
    close, high, low, volume = h.Close, h.High, h.Low, h.Volume.fillna(0)
    delta = close.diff()
    gains = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    losses = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gains / losses.replace(0, np.nan)
    rsi = (100 - 100 / (1 + rs)).fillna(50)
    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    signal = macd.ewm(span=9, adjust=False).mean()
    hist = macd - signal
    tr = pd.concat([high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    avg_volume = volume.rolling(20).mean()
    avg_value = (close * volume).rolling(20).mean()
    resistance = high.shift(1).rolling(20).max()
    vol_ratio = volume / avg_volume.replace(0, np.nan)
    last = -1
    price = float(close.iloc[last])
    atr_value = float(atr.iloc[last])
    if not all(map(math.isfinite, [price, atr_value])) or price <= 0:
        return None
    return {"price": price, "rsi": float(rsi.iloc[last]), "atr": atr_value, "atr_pct": atr_value / price * 100, "volume_ratio": float(vol_ratio.iloc[last]) if pd.notna(vol_ratio.iloc[last]) else 0.0, "daily_value": float(avg_value.iloc[last]) if pd.notna(avg_value.iloc[last]) else 0.0, "pullback_pct": float((price / close.rolling(20).max().iloc[last] - 1) * 100), "return_5d_pct": float((price / close.iloc[-6] - 1) * 100), "return_20d_pct": float((price / close.iloc[-21] - 1) * 100), "trend": bool(price > float(close.rolling(200).mean().iloc[last])), "macd_rising": bool(hist.iloc[-1] > hist.iloc[-2] > hist.iloc[-3]), "breakout": bool(price > float(resistance.iloc[last])) if pd.notna(resistance.iloc[last]) else False, "last_date": str(h.index[-1].date()), "history_sessions": int(len(h)), "weak_history": bool(len(h) < HISTORY_FULL_SESSIONS)}

def detect_drop(h, window=None, min_pct=None):
    """Détecte une chute de prix récente : dernière clôture contre le plus haut close
    des `window` séances précédentes (au plus 30 séances par défaut).

    Retourne un dict (dates, prix, baisse en %, plus haut de la fenêtre) si la baisse
    atteint au moins min_pct depuis ce plus haut, sinon None.
    """
    window = CFG.drop_window_sessions if window is None else int(window)
    min_pct = CFG.drop_min_pct if min_pct is None else float(min_pct)
    h = clean_history(h, drop_partial_last=True)
    if h.empty or len(h) < window + 1:
        return None
    close = h["Close"]
    end_price = float(close.iloc[-1])
    if not math.isfinite(end_price) or end_price <= 0:
        return None
    previous = close.iloc[-(window + 1):-1]
    high_price = float(previous.max())
    if not math.isfinite(high_price) or high_price <= 0:
        return None
    change_pct = (end_price / high_price - 1) * 100
    if change_pct > -abs(min_pct) + 1e-9:
        return None
    start_pos = int(np.asarray(previous, dtype=float).argmax())
    start_index = len(close) - (window + 1) + start_pos
    start_price = float(close.iloc[start_index])
    window_closes = close.iloc[start_index:]
    low_price = float(window_closes.min())
    return {
        "window_sessions": int(len(close) - 1 - start_index),
        "start_date": str(pd.Timestamp(h.index[start_index]).date()),
        "end_date": str(pd.Timestamp(h.index[-1]).date()),
        "start_price": start_price,
        "end_price": end_price,
        "change_pct": change_pct,
        "high_price": high_price,
        "low_price": low_price,
        "from_high_pct": (end_price / high_price - 1) * 100 if high_price > 0 else 0.0,
    }

def resolve_targets(ind):
    if CFG.target_pct > 0:
        target = CFG.target_pct
    else:
        target = max(CFG.target_min_pct, ind["atr_pct"] * 3)
    stop = max(0.8, ind["atr_pct"] * CFG.stop_atr)
    return target, stop

def technical_score(ind):
    points, reasons = 0, []
    checks = [(ind["trend"], 20, "cours au-dessus de la MM200"), (ind["macd_rising"], 15, "MACD en amélioration"), (35 <= ind["rsi"] <= 68, 15, "RSI constructif"), (ind["volume_ratio"] >= CFG.min_volume_ratio, 15, "volume >= moyenne"), (ind["breakout"], 15, "cassure 20 séances"), (-12 <= ind["pullback_pct"] <= -1, 10, "repli contrôlé"), (ind["daily_value"] >= CFG.min_daily_value, 10, "liquidité OK")]
    for condition, score, label in checks:
        if condition:
            points += score
            reasons.append(label)
    return points, reasons

def fundamental_score(info):
    def number(*keys):
        for key in keys:
            value = info.get(key)
            try:
                parsed = float(value)
                if math.isfinite(parsed):
                    return parsed
            except (TypeError, ValueError):
                continue
        return None
    shares_change = number("sharesOutstandingChangePct", "sharesOutstandingYoYChange")
    if shares_change is not None and abs(shares_change) > 1:
        shares_change = shares_change / 100.0
    if shares_change is None:
        current_shares = number("sharesOutstanding")
        prior_shares = number("sharesOutstandingPreviousYear", "sharesOutstandingPriorYear")
        if current_shares is not None and prior_shares and prior_shares > 0:
            shares_change = (current_shares / prior_shares) - 1.0
    tests = [(None if number("returnOnEquity") is None else number("returnOnEquity") > 0, 15, "ROE positif"), (None if number("profitMargins") is None else number("profitMargins") > 0, 15, "marge bénéficiaire positive"), (None if number("debtToEquity") is None else number("debtToEquity") < 150, 10, "endettement contenu"), (None if number("revenueGrowth") is None else number("revenueGrowth") > 0, 15, "croissance CA"), (None if number("freeCashflow") is None else number("freeCashflow") > 0, 10, "FCF positif"), (None if number("earningsGrowth", "earningsQuarterlyGrowth") is None else number("earningsGrowth", "earningsQuarterlyGrowth") > 0, 15, "croissance des bénéfices (proxy Yahoo)"), (None if number("netDebtToEbitda") is None else number("netDebtToEbitda") < 3, 10, "dette nette / EBITDA maîtrisée"), (None if number("operatingMargins") is None else number("operatingMargins") > 0.05, 5, "marge opérationnelle supérieure à 5 %"), (None if shares_change is None else shares_change <= 0.050001, 5, "dilution annuelle limitée")]
    available = [test for test in tests if test[0] is not None]
    if len(available) < 2:
        return None, ["données fondamentales insuffisantes"]
    earned = sum(points for passed, points, _ in available if passed)
    possible = sum(points for _, points, _ in available)
    score = round(100 * earned / possible) if possible else 0
    reasons = [label for passed, _, label in available if passed]
    return int(score), reasons

def combine_score(tech, fund):
    if fund is None:
        return min(tech, 60)
    return int(0.7 * tech + 0.3 * fund)

POSITIVE_NEWS = {"upgrade", "upgraded", "raises guidance", "record revenue", "record profit", "beats estimates", "beat estimates", "contract win", "new contract", "approval", "approved", "partnership", "acquisition", "buyback", "dividend increase", "hausse", "relèvement", "relève", "contrat", "gagne", "approbation", "bénéfice record", "résultats supérieurs", "croissance", "partenariat"}
NEGATIVE_NEWS = {"downgrade", "downgraded", "cuts guidance", "misses estimates", "missed estimates", "profit warning", "warning", "investigation", "lawsuit", "fine", "recall", "bankruptcy", "default", "debt restructuring", "dilution", "layoffs", "baisse", "abaissement", "avertissement", "enquête", "amende", "rappel", "faillite", "défaut", "perte", "retrait", "licenciement"}

def _term_in_text(term, text):
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text) is not None

def news_sentiment(articles):
    now_ts = time.time()
    weighted = total = 0.0
    used = 0
    seen = set()
    for article in articles or []:
        title = str(article.get("title") or "").strip()
        if not title:
            continue
        key = re.sub(r"\W+", " ", title.lower()).strip()
        if not key or key in seen:
            continue
        seen.add(key)
        text = (title + " " + str(article.get("summary") or "")).lower()
        pos = sum(1 for term in POSITIVE_NEWS if _term_in_text(term, text))
        neg = sum(1 for term in NEGATIVE_NEWS if _term_in_text(term, text))
        raw = (pos - neg) / max(1, pos + neg)
        if raw == 0:
            continue
        try:
            published = float(article.get("providerPublishTime") or article.get("published_at") or now_ts)
        except (TypeError, ValueError):
            published = now_ts
        age_days = max(0.0, (now_ts - published) / 86400.0)
        freshness = math.exp(-age_days / 7.0)
        importance = max(0.5, min(2.0, float(article.get("importance", 1.0) or 1.0)))
        weight = freshness * importance
        weighted += raw * weight
        total += weight
        used += 1
    score = weighted / total if total else 0.0
    return {"score": float(max(-1.0, min(1.0, score))), "articles": float(used)}

def bootstrap_probability(h, target_pct, stop_pct, seed=SIM_SEED, news_score=0.0):
    h = clean_history(h).tail(CFG.history_days + 1)
    if len(h) < 150 or target_pct <= 0 or stop_pct <= 0:
        return None
    returns = np.log(h.Close / h.Close.shift(1)).dropna().to_numpy(dtype=float)
    n = len(returns)
    if n < 150:
        return None
    rng = np.random.default_rng(seed)
    bs = CFG.block_size
    n_blocks = math.ceil(CFG.horizon / bs)
    starts = rng.integers(0, max(1, n - bs + 1), size=(CFG.simulations, n_blocks))
    sampled = returns[starts[:, :, None] + np.arange(bs)[None, None, :]]
    paths = sampled.reshape(CFG.simulations, -1)[:, :CFG.horizon]
    news_daily_drift = max(-0.0008, min(0.0008, float(news_score) * 0.0008))
    if news_daily_drift:
        paths = paths + news_daily_drift
    cumulative = np.cumsum(paths, axis=1)
    target_level = math.log1p(target_pct / 100)
    stop_level = math.log1p(-min(stop_pct, 99.9) / 100)
    hit_target = cumulative >= target_level
    hit_stop = cumulative <= stop_level
    first_target = np.where(hit_target.any(axis=1), hit_target.argmax(axis=1), CFG.horizon + 1)
    first_stop = np.where(hit_stop.any(axis=1), hit_stop.argmax(axis=1), CFG.horizon + 1)
    wins = int(np.count_nonzero(first_target < first_stop))
    trials = CFG.simulations
    return {"p_win": wins / trials, "p_low": wilson_lower(wins, trials), "trials": trials, "wins": wins}

def drop_net_target_pct(price):
    """Hausse nécessaire pour un gain net de CFG.min_net_gain_pct après frais et prélèvements.

    Le gain net est calculé depuis le prix d'achat maximal (cours × 1,01), le plus
    défavorable, comme pour le funnel pépite : frais de courtage 0,35 % par transaction
    et prélèvements de CFG.tax_rate (18,6 %). Par défaut : environ +14,2 % du cours.
    """
    if not math.isfinite(price) or price <= 0 or CFG.tax_rate >= 1:
        return max(0.1, CFG.target_min_pct)
    required = CFG.min_net_gain_pct / 100.0 + 1e-6
    sell_over_entry = (1 + CFG.commission_rate) * (1 + required / (1 - CFG.tax_rate)) / (1 - CFG.commission_rate)
    target_pct = (sell_over_entry * 1.01 - 1) * 100
    return max(0.1, CFG.target_min_pct, target_pct)

def chute_probability(h, stop_pct, target_prob=None, horizon=None, seed=SIM_SEED, news_score=0.0):
    """Chance d'atteindre la cible de gain net sur un an après une chute (probabilité réelle).

    Les rendements des 500 dernières séances sont recentrés (moyenne nulle) : la chute
    passée n'est pas prolongée. Comme pour le funnel pépite, la cible est fixe : la
    hausse nécessaire pour gagner `MIN_NET_GAIN_PCT` (10 % par défaut) net après frais
    de courtage et prélèvements, depuis le prix d'achat maximal (cours × 1,01).
    La probabilité retournée est la part réelle des simulations qui atteignent cette
    cible avant le stop en `horizon` séances (252 par défaut). `target_prob` reste le
    seuil de référence (0,60 par défaut) : la cible n'est plus calibrée sur ce seuil.
    """
    target_prob = CFG.drop_win_probability if target_prob is None else float(target_prob)
    target_prob = min(0.99, max(0.01, target_prob))
    horizon = CFG.drop_horizon_sessions if horizon is None else int(horizon)
    h = clean_history(h).tail(CFG.history_days + 1)
    if len(h) < 150 or stop_pct <= 0 or horizon < 2:
        return None
    returns = np.log(h.Close / h.Close.shift(1)).dropna().to_numpy(dtype=float)
    if len(returns) < 150:
        return None
    target_pct = drop_net_target_pct(float(h.Close.iloc[-1]))
    returns = returns - returns.mean()
    news_daily_drift = max(-0.0008, min(0.0008, float(news_score) * 0.0008))
    if news_daily_drift:
        returns = returns + news_daily_drift
    rng = np.random.default_rng(seed)
    bs = CFG.block_size
    n = len(returns)
    n_blocks = math.ceil(horizon / bs)
    starts = rng.integers(0, max(1, n - bs + 1), size=(CFG.simulations, n_blocks))
    sampled = returns[starts[:, :, None] + np.arange(bs)[None, None, :]]
    paths = sampled.reshape(CFG.simulations, -1)[:, :horizon]
    cumulative = np.cumsum(paths, axis=1)
    target_level = math.log1p(max(0.0, target_pct) / 100)
    stop_level = math.log1p(-min(stop_pct, 99.9) / 100)
    hit_target = cumulative >= target_level
    hit_stop = cumulative <= stop_level
    first_target = np.where(hit_target.any(axis=1), hit_target.argmax(axis=1), horizon + 1)
    first_stop = np.where(hit_stop.any(axis=1), hit_stop.argmax(axis=1), horizon + 1)
    wins = int(np.count_nonzero(first_target < first_stop))
    trials = CFG.simulations
    p_win = wins / trials
    return {"target_pct": float(target_pct), "p_win": float(p_win), "p_low": wilson_lower(wins, trials),
            "trials": trials, "wins": wins, "horizon": horizon, "target_prob": target_prob}

# Durées d'affichage de la chance de réussite d'une alerte de chute (règle 2026-12-30).
CHUTE_HORIZONS = (("1 mois", 21), ("6 mois", 126), ("1 an", 252))

def chute_probability_horizons(h, stop_pct, horizons=None, seed=SIM_SEED, news_score=0.0):
    """Chance d'atteindre la cible sur 1 mois, 6 mois et 1 an (mêmes règles que chute_probability).

    Un seul tirage Monte-Carlo sur la plus longue durée, avec la cible fixe (gain net de
    MIN_NET_GAIN_PCT après frais et prélèvements), le même stop et les rendements des 500
    dernières séances recentrés. Pour chaque durée, p_win est la part des simulations qui
    atteignent la cible avant le stop dans cette durée ; la probabilité ne baisse jamais
    quand la durée augmente. Retourne {durée en séances: {p_win, p_low, wins, trials,
    target_pct, horizon}} ou None si l'historique est trop court."""
    pairs = []
    for label, days in (CHUTE_HORIZONS if horizons is None else horizons):
        days = int(days)
        if days >= 2:
            pairs.append((label, days))
    if not pairs:
        return None
    h = clean_history(h).tail(CFG.history_days + 1)
    if len(h) < 150 or stop_pct <= 0:
        return None
    returns = np.log(h.Close / h.Close.shift(1)).dropna().to_numpy(dtype=float)
    if len(returns) < 150:
        return None
    target_pct = drop_net_target_pct(float(h.Close.iloc[-1]))
    returns = returns - returns.mean()
    news_daily_drift = max(-0.0008, min(0.0008, float(news_score) * 0.0008))
    if news_daily_drift:
        returns = returns + news_daily_drift
    rng = np.random.default_rng(seed)
    bs = CFG.block_size
    n = len(returns)
    max_horizon = max(days for _, days in pairs)
    n_blocks = math.ceil(max_horizon / bs)
    starts = rng.integers(0, max(1, n - bs + 1), size=(CFG.simulations, n_blocks))
    sampled = returns[starts[:, :, None] + np.arange(bs)[None, None, :]]
    paths = sampled.reshape(CFG.simulations, -1)[:, :max_horizon]
    cumulative = np.cumsum(paths, axis=1)
    target_level = math.log1p(max(0.0, target_pct) / 100)
    stop_level = math.log1p(-min(stop_pct, 99.9) / 100)
    hit_target = cumulative >= target_level
    hit_stop = cumulative <= stop_level
    first_target = np.where(hit_target.any(axis=1), hit_target.argmax(axis=1), max_horizon + 1)
    first_stop = np.where(hit_stop.any(axis=1), hit_stop.argmax(axis=1), max_horizon + 1)
    trials = CFG.simulations
    result = {}
    for _label, days in pairs:
        wins = int(np.count_nonzero((first_target < first_stop) & (first_target < days)))
        result[days] = {"target_pct": float(target_pct), "p_win": wins / trials,
                        "p_low": wilson_lower(wins, trials), "trials": trials,
                        "wins": wins, "horizon": days}
    return result

def _list_band_eod(low, high):
    """Deuxième requête sur la bande, sans le filtre intradayprice : filtre sur eodprice puis tri local.
    Rattrape les titres dont Yahoo n'expose pas intradayprice (le filtre intradayprice les exclut)."""
    if yahoo_circuit_is_open():
        return []
    query = EquityQuery("and", [EquityQuery("is-in", ["exchange", *EXCHANGES]), EquityQuery("gte", ["eodprice", low]), EquityQuery("lte", ["eodprice", high])])
    offset = 0
    quotes_acc = []
    seen_pages = set()
    while True:
        if DEADLINE and time.monotonic() > DEADLINE:
            LOG.warning("Screener eodprice %s-%s € : deadline atteinte", low, high)
            break
        try:
            wait_for_yahoo_request(f"screener eodprice {low}-{high} €, offset {offset}")
            data = yf.screen(query, size=250, offset=offset, sortField="intradaymarketcap", sortAsc=False)
            quotes = data.get("quotes", []) or []
        except Exception as exc:
            LOG.warning("Yahoo screener eodprice (%s-%s €, offset %d) : %s", low, high, offset, type(exc).__name__)
            if is_yahoo_rate_limit_error(exc):
                open_yahoo_circuit(f"screener eodprice: {type(exc).__name__}: {exc}")
            break
        if not quotes:
            break
        fingerprint = tuple(sorted(str(q.get("symbol") or "") for q in quotes if q.get("symbol")))
        if fingerprint and fingerprint in seen_pages:
            break
        if fingerprint:
            seen_pages.add(fingerprint)
        quotes_acc.extend(quotes)
        if len(quotes) < 250:
            break
        offset += 250
    kept = []
    for quote in quotes_acc:
        price = None
        for key in ("regularMarketPrice", "intradayprice", "eodprice"):
            try:
                candidate = float(quote.get(key))
                if math.isfinite(candidate) and candidate > 0:
                    price = candidate
                    break
            except (TypeError, ValueError):
                continue
        if price is not None and not (low <= price <= high):
            continue
        kept.append(quote)
    SCREENER_BAND_EXTRA["eod_received"] = SCREENER_BAND_EXTRA.get("eod_received", 0) + len(quotes_acc)
    SCREENER_BAND_EXTRA["eod_added"] = SCREENER_BAND_EXTRA.get("eod_added", 0) + len(kept)
    LOG.info("Screener eodprice %s-%s € : %d résultats reçus, %d retenus après filtre local", low, high, len(quotes_acc), len(kept))
    return kept

def _list_band(low, high, _depth=0):
    global SCREENER_INCOMPLETE
    if yahoo_circuit_is_open():
        return []
    query = EquityQuery("and", [EquityQuery("is-in", ["exchange", *EXCHANGES]), EquityQuery("gte", ["intradayprice", low]), EquityQuery("lte", ["intradayprice", high])])
    offset = 0
    quotes_acc = []
    seen_pages = set()
    while True:
        if DEADLINE and time.monotonic() > DEADLINE:
            LOG.warning("Screener %s-%s € : deadline atteinte", low, high)
            break
        try:
            wait_for_yahoo_request(f"screener {low}-{high} €, offset {offset}")
            data = yf.screen(query, size=250, offset=offset, sortField="intradaymarketcap", sortAsc=False)
            quotes = data.get("quotes", []) or []
        except Exception as exc:
            SCREENER_INCOMPLETE = True
            LOG.warning("Yahoo screener (%s-%s €, offset %d) : %s", low, high, offset, type(exc).__name__)
            if is_yahoo_rate_limit_error(exc):
                open_yahoo_circuit(f"screener: {type(exc).__name__}: {exc}")
            break
        if not quotes:
            break
        fingerprint = tuple(sorted(str(q.get("symbol") or "") for q in quotes if q.get("symbol")))
        if fingerprint and fingerprint in seen_pages:
            if _depth < 12 and high - low > 0.02:
                middle = (low + high) / 2
                LOG.warning("Page Yahoo répétée pour %s-%s € : subdivision en deux tranches", low, high)
                return _list_band(low, middle, _depth + 1) + _list_band(middle, high, _depth + 1)
            SCREENER_INCOMPLETE = True
            LOG.error("Univers Yahoo incomplet : pagination répétée dans la tranche minimale %s-%s €", low, high)
            break
        if fingerprint:
            seen_pages.add(fingerprint)
        quotes_acc.extend(quotes)
        if len(quotes) < 250:
            break
        offset += 250
    LOG.info("Screener %s-%s € : %d résultats reçus", low, high, len(quotes_acc))
    try:
        extra_quotes = _list_band_eod(low, high)
    except Exception as exc:
        LOG.warning("Screener eodprice %s-%s € ignoré (%s)", low, high, type(exc).__name__)
        extra_quotes = []
    known_symbols = {str(q.get("symbol") or "").upper() for q in quotes_acc if q.get("symbol")}
    added_eod = 0
    for quote in extra_quotes:
        symbol = str(quote.get("symbol") or "").upper()
        if not symbol or symbol in known_symbols:
            continue
        known_symbols.add(symbol)
        quotes_acc.append(quote)
        added_eod += 1
    if added_eod:
        LOG.info("Screener %s-%s € : %d titre(s) ajouté(s) par la requête eodprice", low, high, added_eod)
    return quotes_acc

def _quote_daily_value_eur(quote):
    price = None
    for key in ("regularMarketPrice", "currentPrice", "intradayprice", "regularMarketPreviousClose"):
        try:
            candidate = float(quote.get(key))
            if math.isfinite(candidate) and candidate > 0:
                price = candidate
                break
        except (TypeError, ValueError):
            continue
    volume = None
    for key in ("averageDailyVolume3Month", "averageDailyVolume10Day", "averageVolume", "regularMarketVolume", "volume"):
        try:
            candidate = float(quote.get(key))
            if math.isfinite(candidate) and candidate >= 0:
                volume = candidate
                break
        except (TypeError, ValueError):
            continue
    if price is None or volume is None:
        return None
    return price * volume

def _quote_spread_pct(quote):
    try:
        bid, ask = float(quote.get("bid")), float(quote.get("ask"))
        if not (math.isfinite(bid) and math.isfinite(ask) and bid > 0 and ask >= bid):
            return None
        midpoint = (bid + ask) / 2
        return ((ask - bid) / midpoint) * 100 if midpoint else None
    except (TypeError, ValueError):
        return None

def _isin_for_quote(quote, symbol, isin_registry, lookup_cache):
    isin = str(quote.get("isin") or "").strip().upper()
    if extra_sources._valid_isin(isin):
        return isin, "yahoo_screener"
    cached = isin_registry.get(symbol.upper())
    if cached and extra_sources._valid_isin(cached[0]):
        return cached[0], cached[1]
    exchange = str(quote.get("exchange") or quote.get("exchangeCode") or "")
    cache_key = (symbol.upper(), exchange.upper())
    cached_lookup = lookup_cache.get(cache_key)
    if cached_lookup:
        cached_isin, status = cached_lookup
        return (cached_isin or None), f"referentiel_{status}"
    name = str(quote.get("longName") or quote.get("shortName") or quote.get("name") or "")
    candidate, status = extra_sources.resolve_isin(symbol, exchange, name)
    return candidate, f"referentiel_{status}"

def screener_bands():
    raw = [(CFG.price_min, 5), (5, 15), (15, 30), (30, 60), (60, 120), (120, CFG.price_max)]
    return [(a, b) for a, b in raw if a < b and b > CFG.price_min and a < CFG.price_max]

def discovery_bands_for_shard(shard, total_shards):
    """Retourne les bandes de prix à traiter par le shard N (mode parallèle).
    Si shard ou total_shards est None, retourne les bandes historiques (mode mono)."""
    if shard is None or total_shards is None or total_shards <= 1:
        return screener_bands()
    if total_shards != len(DISCOVERY_BANDS):
        raise ValueError(f"total_shards={total_shards} incompatible avec {len(DISCOVERY_BANDS)} bandes prédéfinies")
    if not (0 <= shard < total_shards):
        raise ValueError(f"shard={shard} hors bornes [0, {total_shards})")
    return [DISCOVERY_BANDS[shard]]

def _normalize_name(name):
    return re.sub(r"[^A-Z0-9]", "", str(name or "").upper())

def _dedupe_by_isin(symbols, diagnostics=None):
    """Déduplication par ISIN quand connu, puis par nom normalisé (≥ 4 caractères)
    si au moins un des deux n'a pas d'ISIN, ou si les ISIN sont identiques."""
    by_isin = {}
    by_name = {}
    kept = []
    duplicates_isin = 0
    duplicates_name = 0
    ordered = sorted(symbols.items(), key=lambda kv: tuple(kv[1].get("rank") or (0, 0.0, 0.0)), reverse=True)
    for symbol, data in ordered:
        isin = str(data.get("isin") or "")
        norm = _normalize_name(data.get("name") or "")
        is_dup = False
        if isin and isin in by_isin:
            duplicates_isin += 1
            is_dup = True
        elif norm and len(norm) >= 4 and norm in by_name:
            existing = by_name[norm]
            existing_isin = str(existing.get("isin") or "")
            if not isin or not existing_isin or isin == existing_isin:
                duplicates_name += 1
                is_dup = True
        if is_dup:
            continue
        kept.append(symbol)
        if isin:
            by_isin[isin] = data
        if norm and len(norm) >= 4:
            by_name.setdefault(norm, data)
    if diagnostics is not None:
        diagnostics["duplicate_isin"] = duplicates_isin
        diagnostics["duplicate_name"] = duplicates_name
    return kept

def retry_delay_hours(attempts):
    return min(72, 6 * 2 ** max(0, int(attempts) - 1))

def retry_is_due(info, current=None):
    if not isinstance(info, dict) or not info.get("next_retry"):
        return True
    try:
        due = datetime.fromisoformat(str(info["next_retry"]))
    except ValueError:
        return True
    if due.tzinfo is None:
        due = due.replace(tzinfo=PARIS)
    return due <= (current or now())

def retry_register(retry_map, symbol, reason, current=None):
    current = current or now()
    attempts = int((retry_map.get(symbol) or {}).get("attempts", 0)) + 1
    retry_map[symbol] = {"attempts": attempts, "last_attempt": current.isoformat(), "last_error": reason, "next_retry": (current + timedelta(hours=retry_delay_hours(attempts))).isoformat(), "status": "history_unavailable_retry"}
    return attempts

def screener(bands=None, persist=True):
    """
    Screener.
    - Devise absente ou non-EUR : trash (devise_inconnue / devise_non_eur, TTL 7j)
    - Prix, liquidité, spread explicitement hors seuils : trash
    - Type absent : incomplete (type_inconnu)
    - Prix, liquidité, capitalisation inconnus : incomplete
    - Spread inconnu : accepté tel quel, sans flag incomplete (filtre supprimé le 2026-12-22)
    - Capitalisation et type non action : plus de filtre (supprimés le 2026-12-22)

    Paramètre `persist` :
    - True (défaut, mode mono / collect) : écrit trash/isin/isin_lookup dans SQLite.
    - False (mode découverte parallèle) : stocke les updates dans les globals
      SCREENER_LAST_*_UPDATES pour sérialisation dans universe_shard_N.json.
    """
    global SCREENER_DIAGNOSTICS, SCREENER_REVIEW_SYMBOLS, SCREENER_SECONDARY_SYMBOLS, SCREENER_SECONDARY_REASONS, SCREENER_INCOMPLETE, SCREENER_LAST_SYMBOLS, SCREENER_REVIEW_REASONS, SCREENER_BAND_REPORT
    global SCREENER_LAST_TRASH_UPDATES, SCREENER_LAST_ISIN_UPDATES, SCREENER_LAST_ISIN_LOOKUP_UPDATES
    SCREENER_INCOMPLETE = False
    SCREENER_BAND_EXTRA["eod_received"] = 0
    SCREENER_BAND_EXTRA["eod_added"] = 0
    symbols = {}
    review_symbols = set()
    review_reasons = {}
    band_report = {"completed": [], "incomplete": [], "quotes": {}}
    overall_incomplete = False
    trash = _active_trash_tickers()
    isin_registry, isin_lookup_cache = _load_isin_memory()
    trash_updates = {}
    isin_updates = {}
    isin_lookup_updates = {}
    diagnostics = {"received": 0, "trash_skipped": 0, "rejected_price": 0, "rejected_liquidity": 0, "unknown_liquidity": 0, "unknown_market_cap": 0, "rejected_spread": 0, "unknown_spread": 0, "rejected_currency_unknown": 0, "rejected_currency": 0, "unknown_type": 0, "missing_isin": 0, "confirmed_missing_isin": 0, "unknown_isin": 0, "duplicate_isin": 0, "duplicate_name": 0, "liquidity_unknown_promoted": 0, "incomplete_accepted": 0, "eodprice_received": 0, "eodprice_added": 0}
    selected_bands = [tuple(b) for b in bands] if bands is not None else screener_bands()
    for band_position, (low, high) in enumerate(selected_bands):
        if yahoo_circuit_is_open() or (DEADLINE and time.monotonic() >= DEADLINE):
            band_report["incomplete"].extend([list(b) for b in selected_bands[band_position:]])
            overall_incomplete = True
            break
        SCREENER_INCOMPLETE = False
        received_before = diagnostics["received"]
        for quote in _list_band(low, high):
            if DEADLINE and time.monotonic() >= DEADLINE:
                SCREENER_INCOMPLETE = True
                break
            diagnostics["received"] += 1
            symbol = str(quote.get("symbol") or "").upper()
            if not symbol:
                continue
            if symbol in trash:
                diagnostics["trash_skipped"] += 1
                continue
            incomplete_reasons = []
            quote_type_value = str(quote.get("quoteType") or "").upper()
            currency_value = str(quote.get("currency") or "").upper()
            if not currency_value:
                diagnostics["rejected_currency_unknown"] += 1
                trash_updates[symbol] = ("devise_inconnue", "")
                continue
            if currency_value != "EUR":
                diagnostics["rejected_currency"] += 1
                trash_updates[symbol] = ("devise_non_eur", "")
                continue
            if not quote_type_value:
                incomplete_reasons.append("type_inconnu")
                diagnostics["unknown_type"] = diagnostics.get("unknown_type", 0) + 1
            try:
                price = float(quote.get("regularMarketPrice") or quote.get("intradayprice"))
            except (TypeError, ValueError):
                price = None
            if price is not None and math.isfinite(price):
                if not (CFG.price_min <= price <= CFG.price_max):
                    diagnostics["rejected_price"] += 1
                    trash_updates[symbol] = ("prix_hors_plage", "")
                    continue
            else:
                incomplete_reasons.append("prix_inconnu")
                diagnostics["unknown_liquidity"] += 1
                price = None
            daily_value = _quote_daily_value_eur(quote) if price is not None else None
            if daily_value is not None and math.isfinite(daily_value):
                if daily_value < CFG.prefilter_daily_value:
                    diagnostics["rejected_liquidity"] += 1
                    trash_updates[symbol] = ("liquidite_sous_seuil", "")
                    continue
            else:
                if "prix_inconnu" not in incomplete_reasons:
                    incomplete_reasons.append("liquidite_inconnue")
                diagnostics["unknown_liquidity"] += 1
                diagnostics["liquidity_unknown_promoted"] += 1
                daily_value = None
            try:
                market_cap = float(quote.get("marketCap"))
            except (TypeError, ValueError):
                market_cap = None
            if market_cap is None or not math.isfinite(market_cap):
                incomplete_reasons.append("capitalisation_inconnue")
                diagnostics["unknown_market_cap"] += 1
                market_cap = None
            spread = _quote_spread_pct(quote)
            if spread is not None and math.isfinite(spread):
                if spread > CFG.max_spread_pct:
                    diagnostics["rejected_spread"] += 1
                    trash_updates[symbol] = ("spread_trop_eleve", "")
                    continue
            else:
                if spread is None:
                    diagnostics["unknown_spread"] += 1
                spread = None
            isin, isin_source = _isin_for_quote(quote, symbol, isin_registry, isin_lookup_cache)
            exchange_key = str(quote.get("exchange") or quote.get("exchangeCode") or "").strip().upper()
            if not isin:
                diagnostics["missing_isin"] += 1
                if isin_source == "referentiel_confirmed_missing":
                    diagnostics["confirmed_missing_isin"] += 1
                    isin_lookup_updates[(symbol, exchange_key)] = ("", "confirmed_missing", 30 * 86400)
                else:
                    diagnostics["unknown_isin"] += 1
                    status = isin_source.replace("referentiel_", "")
                    isin_lookup_updates[(symbol, exchange_key)] = ("", status, 6 * 3600)
            else:
                isin_updates[symbol] = (isin, isin_source)
            rank = (
                1 if quote.get("isPrimaryListing") is True else 0,
                daily_value if daily_value is not None else 0.0,
                market_cap if market_cap is not None else 0.0,
            )
            if incomplete_reasons:
                diagnostics["incomplete_accepted"] += 1
            symbol_name = str(quote.get("longName") or quote.get("shortName") or quote.get("name") or "").strip()
            symbols[symbol] = {
                "isin": isin,
                "rank": rank,
                "isin_source": isin_source,
                "incomplete": bool(incomplete_reasons),
                "incomplete_reasons": incomplete_reasons,
                "name": symbol_name,
            }
        band_ok = not SCREENER_INCOMPLETE and not yahoo_circuit_is_open() and not (DEADLINE and time.monotonic() >= DEADLINE)
        band_report["quotes"][f"{low}-{high}"] = diagnostics["received"] - received_before
        if band_ok:
            band_report["completed"].append([low, high])
        else:
            band_report["incomplete"].append([low, high])
            overall_incomplete = True
    SCREENER_INCOMPLETE = overall_incomplete
    diagnostics["eodprice_received"] = int(SCREENER_BAND_EXTRA.get("eod_received", 0))
    diagnostics["eodprice_added"] = int(SCREENER_BAND_EXTRA.get("eod_added", 0))
    SCREENER_LAST_SYMBOLS = {symbol: dict(data) for symbol, data in symbols.items()}
    SCREENER_REVIEW_REASONS = dict(review_reasons)
    SCREENER_BAND_REPORT = band_report
    if persist:
        _record_trash_many(trash_updates)
        _save_isin_many(isin_updates)
        _save_isin_lookup_many(isin_lookup_updates)
    else:
        now_ts = time.time()
        SCREENER_LAST_TRASH_UPDATES = [
            [ticker.upper(), reason[:160], isin, now_ts, now_ts + _trash_ttl_seconds(reason)]
            for ticker, (reason, isin) in trash_updates.items()
        ]
        SCREENER_LAST_ISIN_UPDATES = [
            [ticker.upper(), isin.upper(), source, time.time()]
            for ticker, (isin, source) in isin_updates.items()
        ]
        SCREENER_LAST_ISIN_LOOKUP_UPDATES = [
            [ticker.upper(), exchange.upper(), isin, status, time.time() + ttl]
            for (ticker, exchange), (isin, status, ttl) in isin_lookup_updates.items()
        ]
    if yahoo_circuit_is_open() or (DEADLINE and time.monotonic() >= DEADLINE):
        SCREENER_INCOMPLETE = True
    if SCREENER_INCOMPLETE:
        LOG.warning("Screener incomplet : conservation de l'univers partiel (%d titres retenus)", len(symbols))
    kept = _dedupe_by_isin(symbols, diagnostics)
    SCREENER_DIAGNOSTICS = diagnostics
    SCREENER_REVIEW_SYMBOLS = sorted(review_symbols)
    SCREENER_SECONDARY_SYMBOLS = []
    SCREENER_SECONDARY_REASONS = {}
    LOG.info("Screener : %d titres retenus (dont %d incomplets acceptés) | poubelle ignorée=%d | devise inconnue=%d, devise non EUR=%d | liquidité < %.0f €=%d | spread > %.1f%%=%d | liquidité inconnue (promue)=%d | doublons ISIN=%d, doublons nom=%d", len(kept), diagnostics["incomplete_accepted"], diagnostics["trash_skipped"], diagnostics["rejected_currency_unknown"], diagnostics["rejected_currency"], CFG.prefilter_daily_value, diagnostics["rejected_liquidity"], CFG.max_spread_pct, diagnostics["rejected_spread"], diagnostics["liquidity_unknown_promoted"], diagnostics["duplicate_isin"], diagnostics["duplicate_name"])
    return sorted(set(kept))
# --- Cache des bandes de découverte (règle 2026-12-22) ---
# Chaque bande terminée est enregistrée dans la table discovery_state de la base de découverte.
# Si une bande échoue au run suivant (coupe-circuit Yahoo, délai, shard manquant), merge_universe
# la complète avec le dernier résultat complet de la bande (âge maximum DECOUVERTE_BANDE_CACHE_JOURS).
DISCOVERY_BAND_CACHE_DAYS = env_int("DECOUVERTE_BANDE_CACHE_JOURS", 7, 1)
DISCOVERY_BAND_CACHE_PREFIX = "band:"

def discovery_band_cache_key(low, high):
    return f"{DISCOVERY_BAND_CACHE_PREFIX}{float(low):g}-{float(high):g}"

def save_discovery_band_cache(low, high, symbols, incomplete_symbols=None, current=None):
    """Enregistre le dernier résultat complet d'une bande de prix (aucun appel réseau)."""
    if not symbols:
        return False
    now_ts = current if current is not None else time.time()
    payload = {"saved_at": now_ts, "band": [float(low), float(high)], "symbols": symbols, "incomplete_symbols": dict(incomplete_symbols or {})}
    conn = cache_connection()
    try:
        conn.execute("INSERT INTO discovery_state(key,payload,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at", (discovery_band_cache_key(low, high), json.dumps(payload, ensure_ascii=False, default=str), now_ts))
        conn.execute("DELETE FROM discovery_state WHERE key LIKE ? AND updated_at <= ?", (DISCOVERY_BAND_CACHE_PREFIX + "%", now_ts - DISCOVERY_BAND_CACHE_DAYS * 86400))
        conn.commit()
        return True
    except sqlite3.Error as exc:
        LOG.warning("Cache de bande non enregistré (%s) : %s", discovery_band_cache_key(low, high), exc)
        return False
    finally:
        conn.close()

def load_discovery_band_cache(low, high, current=None):
    """Dernier résultat complet d'une bande, ou None si absent ou trop ancien."""
    now_ts = current if current is not None else time.time()
    conn = cache_connection()
    try:
        row = conn.execute("SELECT payload FROM discovery_state WHERE key=?", (discovery_band_cache_key(low, high),)).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if not row:
        return None
    try:
        payload = json.loads(row[0])
        if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), dict):
            return None
        saved_at = float(payload.get("saved_at") or 0)
        if saved_at <= 0 or now_ts - saved_at > DISCOVERY_BAND_CACHE_DAYS * 86400:
            return None
        return payload
    except (TypeError, ValueError, json.JSONDecodeError):
        return None

def _load_discovery_state():
    conn = cache_connection()
    try:
        row = conn.execute("SELECT payload FROM discovery_state WHERE key='universe'").fetchone()
        return json.loads(row[0]) if row else None
    except (sqlite3.Error, TypeError, ValueError):
        return None
    finally:
        conn.close()

def _save_discovery_state(state):
    conn = cache_connection()
    try:
        conn.execute("INSERT INTO discovery_state(key,payload,updated_at) VALUES('universe',?,?) ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at", (json.dumps(state, ensure_ascii=False, default=str), time.time()))
        conn.commit()
    finally:
        conn.close()

def _normalise_symbol_record(data):
    return {
        "isin": str((data or {}).get("isin") or ""),
        "rank": tuple((data or {}).get("rank") or (0, 0.0, 0.0)),
        "isin_source": str((data or {}).get("isin_source") or ""),
        "incomplete": bool((data or {}).get("incomplete", False)),
        "incomplete_reasons": list((data or {}).get("incomplete_reasons") or []),
        "name": str((data or {}).get("name") or ""),
    }

def _current_generation_id():
    return os.getenv("UNIVERSE_GENERATION_ID") or os.getenv("GITHUB_RUN_ID") or now().strftime("%Y%m%dT%H%M%S")

def discover_universe(force_reset=False):
    """Découverte mono-shard (legacy, utilisée si total_shards <= 1 ou tests)."""
    current = now()
    state = None if force_reset else _load_discovery_state()
    bands = [list(b) for b in screener_bands()]
    if isinstance(state, dict) and state.get("discovery_status") == "complete" and state.get("generation_id"):
        try:
            created = datetime.fromisoformat(state.get("completed_at") or state["created_at"])
            if created.tzinfo is None:
                created = created.replace(tzinfo=PARIS)
            if timedelta(0) <= current - created < timedelta(days=UNIVERSE_TTL_DAYS):
                LOG.info("Génération d'univers %s complète et encore valide : réutilisation sans appel Yahoo", state["generation_id"])
                state["reused"] = True
                return state
        except (KeyError, TypeError, ValueError):
            pass
        state = None
    if isinstance(state, dict) and state.get("discovery_status") == "incomplete" and state.get("generation_id"):
        generation = state
        generation["resume_count"] = int(generation.get("resume_count", 0)) + 1
        LOG.warning("Reprise de la génération incomplète %s (reprise n°%d) : tranches terminées conservées", generation["generation_id"], generation["resume_count"])
    else:
        generation = {"version": 1, "generation_id": f"{current.strftime('%Y%m%dT%H%M%S')}-{os.urandom(3).hex()}", "created_at": current.isoformat(), "started_ts": time.time(), "completed_bands": [], "symbols": {}, "review": {}, "diagnostics": {}, "resume_count": 0, "incomplete_symbols": {}}
    generation["reused"] = False
    done = {tuple(b) for b in generation.get("completed_bands", [])}
    remaining = [tuple(b) for b in bands if tuple(b) not in done]
    symbols = {sym: _normalise_symbol_record(d) for sym, d in (generation.get("symbols") or {}).items()}
    review = dict(generation.get("review") or {})
    diagnostics = dict(generation.get("diagnostics") or {})
    report = {"completed": [], "incomplete": [list(b) for b in remaining], "quotes": {}}
    if remaining and not yahoo_circuit_is_open():
        screener(bands=remaining, persist=True)
        report = dict(SCREENER_BAND_REPORT)
        for sym, d in SCREENER_LAST_SYMBOLS.items():
            symbols[sym] = _normalise_symbol_record(d)
        review.update(SCREENER_REVIEW_REASONS)
        for key, value in (SCREENER_DIAGNOSTICS or {}).items():
            if isinstance(value, (int, float)):
                diagnostics[key] = diagnostics.get(key, 0) + value
    elif remaining:
        LOG.error("Découverte non lancée : coupe-circuit Yahoo actif")
    for sym in list(review):
        if sym in symbols:
            del review[sym]
    completed = sorted(done | {tuple(b) for b in report.get("completed", [])})
    complete = len(completed) == len(bands)
    kept = _dedupe_by_isin(symbols, diagnostics)
    incomplete_symbols = {
        sym: list(symbols[sym].get("incomplete_reasons") or [])
        for sym in kept
        if symbols[sym].get("incomplete")
    }
    symbols_meta = {
        sym: {
            "isin": symbols[sym]["isin"],
            "rank": list(symbols[sym]["rank"]),
            "isin_source": symbols[sym]["isin_source"],
            "incomplete": bool(symbols[sym].get("incomplete", False)),
            "incomplete_reasons": list(symbols[sym].get("incomplete_reasons") or []),
            "name": symbols[sym].get("name", ""),
        }
        for sym in symbols
    }
    quotes = report.get("quotes", {})
    last_partial = [b for b in report.get("incomplete", [])][:1]
    generation.update({
        "discovery_status": "complete" if complete else "incomplete",
        "collection_complete": complete,
        "completed_at": (generation.get("completed_at") or current.isoformat()) if complete else None,
        "total_bands": len(bands),
        "completed_bands": [list(b) for b in completed],
        "incomplete_bands": [b for b in bands if tuple(b) not in set(completed)],
        "last_band": (report.get("completed") or [generation.get("last_band")])[-1],
        "partial_band": last_partial[0] if last_partial else None,
        "partial_band_quotes": {k: v for k, v in quotes.items() if k in {f"{b[0]}-{b[1]}" for b in report.get("incomplete", [])}},
        "last_offset_confirmed": (int(quotes.get(f"{last_partial[0][0]}-{last_partial[0][1]}", 0)) // 250) * 250 if last_partial else 0,
        "pages_received": int(generation.get("pages_received", 0)) + sum(-(-int(v) // 250) for v in quotes.values()),
        "resume_strategy": "tranche_entiere_dedupliquee_par_symbole",
        "updated_at": current.isoformat(),
        "diagnostics": diagnostics,
        "candidates": sorted(set(kept)),
        "review": review,
        "symbols": {} if complete else symbols_meta,
        "incomplete_symbols": incomplete_symbols,
    })
    _save_discovery_state(generation)
    LOG.info("Découverte mono %s : statut=%s, %d/%d tranches, %d titres retenus (dont %d incomplets)", generation["generation_id"], generation["discovery_status"], len(completed), len(bands), len(generation["candidates"]), len(incomplete_symbols))
    return generation

def discover_universe_shard(shard, total_shards, force_reset=False):
    """Découverte parallèle : un shard traite exactement une bande de prix.
    N'écrit pas dans SQLite (persist=False) : les mises à jour trash/isin/isin_lookup
    sont sérialisées dans universe_shard_N.json et appliquées par merge_universe.py."""
    if total_shards is None or total_shards <= 1:
        return discover_universe(force_reset=force_reset)
    bands = discovery_bands_for_shard(shard, total_shards)
    current = now()
    generation_id = _current_generation_id()
    SCREENER_LAST_TRASH_UPDATES.clear()
    SCREENER_LAST_ISIN_UPDATES.clear()
    SCREENER_LAST_ISIN_LOOKUP_UPDATES.clear()
    kept = screener(bands=bands, persist=False)
    symbols_meta = {sym: _normalise_symbol_record(d) for sym, d in SCREENER_LAST_SYMBOLS.items()}
    incomplete_symbols = {
        sym: list(symbols_meta[sym].get("incomplete_reasons") or [])
        for sym in kept
        if symbols_meta.get(sym, {}).get("incomplete")
    }
    state = {
        "version": 1,
        "generation_id": generation_id,
        "created_at": current.isoformat(),
        "updated_at": current.isoformat(),
        "shard": int(shard),
        "total_shards": int(total_shards),
        "bands": [list(b) for b in bands],
        "discovery_status": "incomplete" if SCREENER_INCOMPLETE else "complete",
        "collection_complete": not SCREENER_INCOMPLETE,
        "candidates": sorted(set(kept)),
        "symbols": symbols_meta,
        "incomplete_symbols": incomplete_symbols,
        "diagnostics": dict(SCREENER_DIAGNOSTICS),
        "band_report": dict(SCREENER_BAND_REPORT),
        "trash_updates": list(SCREENER_LAST_TRASH_UPDATES),
        "isin_updates": list(SCREENER_LAST_ISIN_UPDATES),
        "isin_lookup_updates": list(SCREENER_LAST_ISIN_LOOKUP_UPDATES),
    }
    LOG.info("Découverte shard %d/%d : %d titres retenus (dont %d incomplets) | bandes=%s | statut=%s", shard, total_shards, len(state["candidates"]), len(incomplete_symbols), state["bands"], state["discovery_status"])
    return state

def build_universe_payload(state):
    started_ts = float(state.get("started_ts", 0) or 0)
    conn = cache_connection()
    try:
        trash = [list(r) for r in conn.execute("SELECT ticker, reason, isin, rejected_at, expires_at FROM trash_memory WHERE rejected_at >= ?", (started_ts,)).fetchall()]
        isin = [list(r) for r in conn.execute("SELECT ticker, isin, source, verified_at FROM isin_registry WHERE verified_at >= ?", (started_ts,)).fetchall()]
        lookup = [list(r) for r in conn.execute("SELECT ticker, exchange, isin, status, expires_at FROM isin_lookup_cache WHERE expires_at > ?", (time.time(),)).fetchall()]
    finally:
        conn.close()
    review = state.get("review") or {}
    incomplete_symbols = state.get("incomplete_symbols") or {}
    return {
        "version": 1,
        "generation_id": state["generation_id"],
        "created_at": state["created_at"],
        "updated_at": state.get("updated_at"),
        "discovery_status": state.get("discovery_status", "incomplete"),
        "collection_complete": bool(state.get("collection_complete")),
        "reused": bool(state.get("reused")),
        "resume_count": int(state.get("resume_count", 0)),
        "total_bands": state.get("total_bands"),
        "completed_bands": state.get("completed_bands", []),
        "incomplete_bands": state.get("incomplete_bands", []),
        "last_band": state.get("last_band"),
        "partial_band": state.get("partial_band"),
        "last_offset_confirmed": state.get("last_offset_confirmed", 0),
        "pages_received": state.get("pages_received", 0),
        "diagnostics": state.get("diagnostics", {}),
        "candidates": list(state.get("candidates", [])),
        "review": sorted(review),
        "review_reasons": dict(review),
        "incomplete_symbols": dict(incomplete_symbols),
        "memory": {"trash": trash, "isin": isin, "isin_lookup": lookup},
    }

def build_universe_shard_payload(state):
    return {
        "version": 1,
        "generation_id": state["generation_id"],
        "created_at": state["created_at"],
        "updated_at": state.get("updated_at"),
        "shard": state.get("shard"),
        "total_shards": state.get("total_shards"),
        "bands": state.get("bands", []),
        "discovery_status": state.get("discovery_status", "incomplete"),
        "collection_complete": bool(state.get("collection_complete")),
        "candidates": list(state.get("candidates", [])),
        "symbols": state.get("symbols", {}),
        "incomplete_symbols": state.get("incomplete_symbols", {}),
        "diagnostics": state.get("diagnostics", {}),
        "band_report": state.get("band_report", {}),
        "trash_updates": state.get("trash_updates", []),
        "isin_updates": state.get("isin_updates", []),
        "isin_lookup_updates": state.get("isin_lookup_updates", []),
    }

def read_universe_file(path):
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Artefact d'univers illisible ({type(exc).__name__})") from exc
    if not isinstance(payload, dict) or not str(payload.get("generation_id") or "").strip():
        raise ValueError("Artefact d'univers invalide : generation_id absent")
    if payload.get("discovery_status") not in {"complete", "incomplete"}:
        raise ValueError("Artefact d'univers invalide : discovery_status inconnu")
    if not isinstance(payload.get("candidates"), list):
        raise ValueError("Artefact d'univers invalide : liste candidates absente")
    if not payload["candidates"]:
        raise ValueError("Artefact d'univers vide")
    return payload

def import_discovery_memory(memory):
    memory = memory or {}
    conn = cache_connection()
    try:
        conn.executemany("INSERT INTO trash_memory(ticker,rejected_at,expires_at,reason,isin) VALUES(?,?,?,?,?) ON CONFLICT(ticker) DO UPDATE SET rejected_at=excluded.rejected_at, expires_at=excluded.expires_at, reason=excluded.reason, isin=excluded.isin WHERE excluded.rejected_at >= trash_memory.rejected_at", [(str(r[0]).upper(), float(r[3]), float(r[4]), str(r[1]), str(r[2] or "")) for r in memory.get("trash", [])])
        conn.executemany("INSERT INTO isin_registry(ticker,isin,source,verified_at) VALUES(?,?,?,?) ON CONFLICT(ticker) DO UPDATE SET isin=excluded.isin, source=excluded.source, verified_at=excluded.verified_at WHERE excluded.verified_at >= isin_registry.verified_at", [(str(r[0]).upper(), str(r[1]), str(r[2]), float(r[3])) for r in memory.get("isin", [])])
        conn.executemany("INSERT INTO isin_lookup_cache(ticker,exchange,isin,status,expires_at) VALUES(?,?,?,?,?) ON CONFLICT(ticker,exchange) DO UPDATE SET isin=excluded.isin, status=excluded.status, expires_at=excluded.expires_at WHERE excluded.expires_at >= isin_lookup_cache.expires_at", [(str(r[0]).upper(), str(r[1]), str(r[2] or ""), str(r[3]), float(r[4])) for r in memory.get("isin_lookup", [])])
        conn.commit()
    finally:
        conn.close()

def _sort_candidates_by_history_age(symbols):
    """Trie les titres : sans historique d'abord, puis historique le plus ancien."""
    fetched = {}
    try:
        conn = cache_connection()
        try:
            for ticker, fetched_at in conn.execute("SELECT ticker, fetched_at FROM histories").fetchall():
                fetched[str(ticker).upper()] = float(fetched_at or 0)
        finally:
            conn.close()
    except (sqlite3.Error, TypeError, ValueError):
        return sorted(symbols)
    return sorted(symbols, key=lambda s: (0, 0.0) if str(s).upper() not in fetched else (1, fetched[str(s).upper()]))

def load_shard_universe(universe, shard, total_shards):
    """État d'un shard à partir de la génération commune. Ne lance jamais le screener."""
    generation = str(universe["generation_id"])
    mine_candidates = _shard_filter(list(dict.fromkeys(str(x).upper() for x in universe.get("candidates", []))), shard, total_shards)
    mine_candidates_set = set(mine_candidates)
    universe_incomplete = universe.get("incomplete_symbols") or {}
    mine_incomplete = {
        sym.upper(): list(reasons)
        for sym, reasons in universe_incomplete.items()
        if sym.upper() in mine_candidates_set
    }
    state = None
    try:
        state, _ = github_read(STATE_FILE.name)
    except Exception as exc:
        LOG.warning("État distant indisponible (%s)", type(exc).__name__)
    if not isinstance(state, dict) and STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = None
    if not isinstance(state, dict):
        # Règle 2.0 : la progression d'un shard est aussi rangée dans la table discovery_state
        # (clé progress:<fichier>), persistée sur history-store-N. Le fichier local du runner
        # n'est pas versionné : sans cette relecture, chaque run repart du curseur 0.
        try:
            conn = cache_connection()
            try:
                row = conn.execute(
                    "SELECT payload FROM discovery_state WHERE key=?",
                    (f"progress:{STATE_FILE.name}",),
                ).fetchone()
            finally:
                conn.close()
            if row:
                candidate = json.loads(row[0])
                if isinstance(candidate, dict):
                    state = candidate
        except (sqlite3.Error, TypeError, ValueError):
            pass
    reuse = isinstance(state, dict) and state.get("universe_generation_id") == generation and isinstance(state.get("candidats"), list)
    if not (reuse and state.get("memoire_decouverte") == generation):
        import_discovery_memory(universe.get("memory"))
    if reuse:
        trash = _active_trash_tickers()
        known = set(state.get("candidats", [])) | set(state.get("a_verifier", [])) | set(state.get("a_reessayer", [])) | set(state.get("candidats_secondaires", []))
        new_candidates = [s for s in mine_candidates if s not in known and s not in trash]
        state["candidats"] = list(state["candidats"]) + new_candidates
        state["a_verifier"] = []
        state["a_reessayer"] = []
        state["incomplete_symbols"] = {**state.get("incomplete_symbols", {}), **mine_incomplete}
        LOG.info("Génération %s reprise : %d nouveaux titres prioritaires, %d incomplets", generation, len(new_candidates), len(mine_incomplete))
        cursor = max(0, int(state.get("curseur", 0)))
        if cursor >= len(state["candidats"]):
            state["curseur"] = 0
            state["curseur_secondaire"] = 0
            state["a_reessayer_secondaire"] = []
            cursor = 0
    else:
        state = {
            "version": 6,
            "cree_le": now().isoformat(),
            "curseur": 0,
            "candidats": _sort_candidates_by_history_age(mine_candidates),
            "a_reessayer": [],
            "a_verifier": [],
            "candidats_secondaires": [],
            "raisons_secondaires": {},
            "curseur_secondaire": 0,
            "a_reessayer_secondaire": [],
            "screener_diagnostics": universe.get("diagnostics", {}),
            "raisons_verification": {},
            "incomplete_symbols": mine_incomplete,
        }
        cursor = 0
        LOG.info("Nouvelle génération %s : %d titres prioritaires (dont %d incomplets), shard %d/%d", generation, len(mine_candidates), len(mine_incomplete), shard, total_shards)
    state["universe_generation_id"] = generation
    state["universe_discovery_status"] = universe.get("discovery_status")
    state["memoire_decouverte"] = generation
    tickers = list(dict.fromkeys(list(state["candidats"])))
    return tickers, cursor, state

def history_volume_coverage(history, lookback=60):
    cleaned = clean_history(history)
    if len(cleaned) < lookback:
        return 0.0
    volumes = pd.to_numeric(cleaned["Volume"].tail(lookback), errors="coerce").fillna(0)
    return float((volumes > 0).mean())

def load_scan_universe(force_reset=False):
    state = None
    if not force_reset:
        try:
            state, _ = github_read(STATE_FILE.name)
        except Exception as exc:
            LOG.warning("État distant indisponible (%s)", type(exc).__name__)
        if not isinstance(state, dict) and STATE_FILE.exists():
            try:
                state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                state = None
    if isinstance(state, dict) and isinstance(state.get("candidats"), list):
        try:
            created = datetime.fromisoformat(state["cree_le"])
            if created.tzinfo is None:
                created = created.replace(tzinfo=PARIS)
            age = now() - created
            cursor = max(0, int(state.get("curseur", 0)))
            candidates = [str(x).upper() for x in state["candidats"]]
            if timedelta(0) <= age < timedelta(days=30) and candidates:
                if cursor >= len(candidates):
                    LOG.info("Univers prioritaire terminé : nouveau cycle")
                    cursor = 0
                    state["curseur"] = 0
                remaining = candidates[cursor:]
                LOG.info("Reprise univers : %d nouveaux ; %d/%d déjà parcourus", len(remaining), cursor, len(candidates))
                return remaining, cursor, state
        except (KeyError, TypeError, ValueError):
            pass
    if yahoo_circuit_is_open():
        LOG.error("Univers non renouvelé : coupe-circuit Yahoo encore actif")
        return [], 0, {}
    candidates = screener()
    if not candidates:
        return [], 0, {}
    incomplete_symbols = {
        sym: list(SCREENER_LAST_SYMBOLS[sym].get("incomplete_reasons") or [])
        for sym in candidates
        if SCREENER_LAST_SYMBOLS.get(sym, {}).get("incomplete")
    }
    state = {
        "version": 6,
        "cree_le": now().isoformat(),
        "curseur": 0,
        "candidats": candidates,
        "a_reessayer": [],
        "a_verifier": [],
        "candidats_secondaires": [],
        "raisons_secondaires": {},
        "curseur_secondaire": 0,
        "a_reessayer_secondaire": [],
        "screener_diagnostics": SCREENER_DIAGNOSTICS,
        "incomplete_symbols": incomplete_symbols,
    }
    LOG.info("Nouvel univers : %d titres prioritaires (dont %d incomplets)", len(candidates), len(incomplete_symbols))
    return candidates, 0, state

def save_scan_progress(state, cursor, retry_tickers=None, *, secondary_cursor=None, secondary_retry_tickers=None, review_attempts=None):
    if not state:
        return
    state["curseur"] = max(0, cursor)
    state["a_reessayer"] = []
    state["a_verifier"] = []
    state.pop("curseur_local", None)
    if secondary_cursor is not None:
        state["curseur_secondaire"] = max(0, secondary_cursor)
    state["a_reessayer_secondaire"] = []
    state["mis_a_jour"] = now().isoformat()
    # Règle 2.0 : en collecte répartie (univers généré par run), la progression n'est plus
    # committée dans main. Elle reste dans le fichier local du runner et dans la table
    # discovery_state de la base du shard, déjà persistée sur history-store-N.
    # PROGRESSION_GITHUB_SYNC=1 rétablit l'ancien comportement si besoin.
    sharded_generation = bool(state.get("universe_generation_id"))
    if sharded_generation and os.getenv("PROGRESSION_GITHUB_SYNC", "0").strip() != "1":
        try:
            conn = cache_connection()
            try:
                conn.execute(
                    "INSERT INTO discovery_state(key,payload,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, updated_at=excluded.updated_at",
                    (f"progress:{STATE_FILE.name}", json.dumps(state, ensure_ascii=False, default=str), time.time()),
                )
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error as exc:
            LOG.warning("Progression locale SQLite non enregistrée (%s)", type(exc).__name__)
        atomic_json(STATE_FILE, state)
        return
    try:
        github_write(STATE_FILE.name, state, "Bourse : progression du scan")
    except Exception as exc:
        LOG.warning("Progression non publiée (%s)", type(exc).__name__)
        atomic_json(STATE_FILE, state)

# --- Source d'historique complémentaire Euronext Live (règle 2026-12-22) ---
# Activée par EURONEXT_HISTORIQUE=1 dans le workflow de collecte. Elle sert uniquement quand
# l'historique Yahoo est absent ou sous le plancher, et pour les titres découverts hors Yahoo.
# Une donnée Yahoo valide n'est jamais remplacée. Aucune dépendance nouvelle.
EURONEXT_HISTORY_ENABLED = env_bool("EURONEXT_HISTORIQUE", False)
EURONEXT_HISTORY_MAX_PER_RUN = env_int("EURONEXT_HISTORIQUE_MAX_PAR_RUN", 150, 0)
_EURONEXT_INDEX = {"ts": 0.0, "by_ticker": {}, "by_isin": {}}

def euronext_index(force=False):
    """Table ticker Yahoo -> (ISIN, MIC) et ISIN -> MIC, construite depuis la liste officielle Euronext."""
    now_ts = time.time()
    if not force and _EURONEXT_INDEX.get("ts") and now_ts - float(_EURONEXT_INDEX["ts"]) < 3600:
        return _EURONEXT_INDEX
    try:
        instruments = extra_sources.fetch_euronext_instruments(force=force)
    except Exception as exc:
        LOG.warning("Liste Euronext indisponible (%s)", type(exc).__name__)
        instruments = []
    by_ticker, by_isin = {}, {}
    for inst in instruments:
        ticker = str(inst.get("ticker") or "").upper()
        isin = str(inst.get("isin") or "").upper()
        mic = str(inst.get("mic") or "").upper()
        if not (ticker and isin and mic):
            continue
        by_ticker[ticker] = (isin, mic)
        by_isin[isin] = mic
    _EURONEXT_INDEX.update({"ts": now_ts, "by_ticker": by_ticker, "by_isin": by_isin})
    return _EURONEXT_INDEX

def euronext_ticker_info(ticker):
    """Retourne (ISIN, MIC) pour un ticker présent sur un marché réglementé Euronext, sinon None."""
    ticker = str(ticker or "").upper()
    index = euronext_index()
    info = index["by_ticker"].get(ticker)
    if info:
        return info
    cached_isin = get_cached_isin(ticker)
    if cached_isin:
        mic = index["by_isin"].get(cached_isin.upper())
        if mic:
            return cached_isin.upper(), mic
    return None

def euronext_history_frame(ticker):
    """Historique quotidien Euronext (2 ans maximum) pour un ticker, ou None si indisponible ou trop court."""
    if not EURONEXT_HISTORY_ENABLED:
        return None
    if STATS.get("history_euronext_attempts", 0) >= EURONEXT_HISTORY_MAX_PER_RUN:
        count("history_euronext_quota")
        return None
    info = euronext_ticker_info(ticker)
    if not info:
        return None
    isin, mic = info
    count("history_euronext_attempts")
    end = now().date()
    start = end - timedelta(days=728)
    try:
        rows = extra_sources.fetch_euronext_history(isin, mic, start.isoformat(), end.isoformat())
    except Exception as exc:
        LOG.debug("Historique Euronext indisponible pour %s (%s)", ticker, type(exc).__name__)
        rows = []
    if not rows:
        count("history_euronext_empty")
        return None
    frame = pd.DataFrame(rows)
    frame["date"] = pd.to_datetime(frame["date"])
    frame = frame.set_index("date").rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close", "volume": "Volume"})
    frame = clean_history(frame)
    if len(frame) < HISTORY_WEAK_MIN_SESSIONS:
        count("history_euronext_too_short")
        return None
    count("history_euronext_fallback")
    return frame

def download_histories(tickers):
    global YAHOO_CIRCUIT_OPEN
    result = {}
    missing = []
    attempted = 0
    conn = cache_connection()
    try:
        initial = []
        incremental = []
        cached_frames = {}
        for ticker in tickers:
            row = conn.execute("SELECT fetched_at, payload FROM histories WHERE ticker = ?", (ticker,)).fetchone()
            if row:
                try:
                    frame = clean_history(pickle.loads(row[1]))
                    if len(frame) >= HISTORY_WEAK_MIN_SESSIONS:
                        cached_frames[ticker] = frame
                        if time.time() - float(row[0]) < HISTORY_REFRESH_HOURS * 3600:
                            result[ticker] = frame
                            count("history_cache_hits")
                        else:
                            incremental.append(ticker)
                        continue
                except Exception:
                    LOG.warning("Cache historique corrompu pour %s; téléchargement initial", ticker)
            initial.append(ticker)
        attempted = len(result)
        if not initial and not incremental:
            return result, missing, attempted
        if yahoo_circuit_is_open():
            missing.extend(initial + incremental)
            for t in initial + incremental:
                note_history_failure(t, "arret_circuit_ou_delai")
            return result, missing, attempted
        groups = [(initial, "initial"), (incremental, "incremental")]
        max_retries = 3
        for group_tickers, mode in groups:
            batches = [group_tickers[i:i + CFG.batch_size] for i in range(0, len(group_tickers), CFG.batch_size)]
            for batch_index, batch in enumerate(batches):
                if (DEADLINE and time.monotonic() >= DEADLINE) or yahoo_circuit_is_open():
                    missing.extend(batch)
                    missing.extend(t for later in batches[batch_index + 1:] for t in later)
                    for t in list(batch) + [x for later in batches[batch_index + 1:] for x in later]:
                        note_history_failure(t, "arret_circuit_ou_delai")
                    break
                raw = None
                last_error_type = "inconnu"
                for attempt in range(max_retries):
                    if attempt > 0:
                        wait_time = 5 * (2 ** (attempt - 1))
                        LOG.info("Retry historique %s lot %d/%d dans %ds (tentative %d/%d)", mode, batch_index + 1, len(batches), wait_time, attempt + 1, max_retries)
                        time.sleep(wait_time)
                    try:
                        wait_for_yahoo_request(f"historiques {mode} lot {batch_index + 1}/{len(batches)}")
                        period_or_start = "2y" if mode == "initial" else None
                        start_date = None
                        if mode == "incremental":
                            starts = []
                            for t in batch:
                                if t in cached_frames and len(cached_frames[t]):
                                    idx_last = pd.Timestamp(cached_frames[t].index[-1])
                                    if idx_last.tzinfo is not None:
                                        idx_last = idx_last.tz_localize(None)
                                    starts.append(idx_last)
                            if starts:
                                start_date = (min(starts) - pd.Timedelta(days=8)).date().isoformat()
                            else:
                                period_or_start = "1mo"
                        cached_raw = _load_parquet_cache(batch, period_or_start, start_date)
                        if cached_raw is not None:
                            raw = cached_raw
                            count("parquet_cache_hits")
                        else:
                            if mode == "initial" or period_or_start == "1mo":
                                raw = yf.download(batch, period=period_or_start, interval="1d", auto_adjust=True, group_by="ticker", threads=CFG.yahoo_max_workers, progress=False)
                            else:
                                raw = yf.download(batch, start=start_date, interval="1d", auto_adjust=True, group_by="ticker", threads=CFG.yahoo_max_workers, progress=False)
                            if raw is not None and not raw.empty:
                                _save_parquet_cache(batch, period_or_start, start_date, raw)
                        if raw is not None and not raw.empty:
                            break
                        last_error_type = "réponse vide"
                        LOG.warning("Réponse historique vide %s lot %d/%d (tentative %d/%d)", mode, batch_index + 1, len(batches), attempt + 1, max_retries)
                    except Exception as exc:
                        last_error_type = type(exc).__name__
                        if is_yahoo_rate_limit_error(exc):
                            LOG.exception("Échec Yahoo historique %s lot %d/%d (rate limit)", mode, batch_index + 1, len(batches))
                            open_yahoo_circuit(f"historiques: {last_error_type}: {exc}")
                            break
                        LOG.warning("Échec Yahoo historique %s lot %d/%d (tentative %d/%d) : %s", mode, batch_index + 1, len(batches), attempt + 1, max_retries, last_error_type)
                if raw is None or raw.empty:
                    LOG.warning("Historiques %s lot %d/%d définitivement échoués après %d tentatives (%s)", mode, batch_index + 1, len(batches), max_retries, last_error_type)
                    missing.extend(batch)
                    for t in batch:
                        note_history_failure(t, "lot_vide_ou_erreur")
                    continue
                attempted += len(batch)
                for ticker in batch:
                    try:
                        if isinstance(raw.columns, pd.MultiIndex):
                            if ticker not in raw.columns.get_level_values(0):
                                part = pd.DataFrame()
                            else:
                                part = raw[ticker]
                        else:
                            part = raw
                        delta = clean_history(part)
                        if delta.empty and ticker in cached_frames:
                            result[ticker] = cached_frames[ticker]
                            missing.append(ticker)
                            note_history_failure(ticker, "increment_vide")
                            count("history_incremental_empty")
                            continue
                        if ticker in cached_frames and _detect_split(cached_frames[ticker], delta):
                            LOG.warning("%s : split détecté, re-téléchargement complet", ticker)
                            try:
                                wait_for_yahoo_request(f"historiques split {ticker}")
                                raw_full = yf.download(ticker, period="2y", interval="1d", auto_adjust=True, threads=CFG.yahoo_max_workers, progress=False, multi_level_index=False)
                                if raw_full is not None and not raw_full.empty:
                                    full = clean_history(raw_full)
                                    if len(full) >= HISTORY_WEAK_MIN_SESSIONS:
                                        result[ticker] = full
                                        replace_cached_history(conn, ticker, full)
                                        cached_frames[ticker] = full
                                        count("history_split_redownload")
                                        continue
                            except Exception:
                                LOG.exception("%s : re-téléchargement complet après split impossible", ticker)
                            missing.append(ticker)
                            note_history_failure(ticker, "split_echec")
                            continue
                        if ticker in cached_frames:
                            merged = pd.concat([cached_frames[ticker], delta]).sort_index(kind="mergesort")
                            merged = merged[~merged.index.duplicated(keep="last")]
                        else:
                            merged = delta
                        merged = clean_history(merged)
                        if len(merged) >= HISTORY_WEAK_MIN_SESSIONS:
                            result[ticker] = merged
                            save_cached_history(conn, ticker, merged)
                            cached_frames[ticker] = merged
                            if len(merged) < HISTORY_FULL_SESSIONS:
                                count("history_weak_accepted")
                            count("history_incremental_updates" if mode == "incremental" else "history_initial_downloads")
                        else:
                            LOG.warning("%s : historique insuffisant (%d séances)", ticker, len(merged))
                            missing.append(ticker)
                            note_history_failure(ticker, history_shortage_reason(len(merged)))
                    except Exception:
                        LOG.exception("%s : erreur de lecture/fusion historique", ticker)
                        missing.append(ticker)
                        note_history_failure(ticker, "erreur_lecture")
                conn.commit()
                LOG.info("Lot %s %d/%d : %d historiques valides", mode, batch_index + 1, len(batches), len(result))
        if EURONEXT_HISTORY_ENABLED and missing:
            fallback_tried = []
            for ticker in list(dict.fromkeys(missing)):
                if ticker in result:
                    continue
                reason = HISTORY_FAILURES.get(str(ticker).upper(), "")
                if not (reason in {"absent_reponse_yahoo", "lot_vide_ou_erreur"} or is_very_short_reason(reason)):
                    continue
                if DEADLINE and time.monotonic() >= DEADLINE:
                    break
                frame = euronext_history_frame(ticker)
                fallback_tried.append(ticker)
                if frame is None:
                    continue
                try:
                    replace_cached_history(conn, ticker, frame)
                    conn.commit()
                except Exception:
                    LOG.debug("Cache Euronext non enregistré pour %s", ticker)
                result[ticker] = frame
                HISTORY_FAILURES.pop(str(ticker).upper(), None)
                count("history_euronext_recovered")
            if fallback_tried:
                missing = [t for t in missing if t not in result]
                LOG.info("Source Euronext : %d titre(s) testé(s), %d historique(s) récupéré(s)", len(fallback_tried), sum(1 for t in fallback_tried if t in result))
    finally:
        conn.close()
    if missing:
        count("missing_histories", len(missing))
    return result, list(dict.fromkeys(missing)), attempted

def download_single_history(ticker):
    """Reprise titre par titre (chemin Yahoo différent du téléchargement par lot).
    Retourne (historique, "ok") ou (None, raison). Le titre reste soumis au plancher d'historique faible."""
    ticker = str(ticker).upper()
    if yahoo_circuit_is_open() or (DEADLINE and time.monotonic() >= DEADLINE):
        return None, "arret_circuit_ou_delai"
    try:
        wait_for_yahoo_request(f"historique individuel {ticker}")
        raw = yf.Ticker(ticker).history(period="2y", interval="1d", auto_adjust=True)
    except Exception as exc:
        if is_yahoo_rate_limit_error(exc):
            open_yahoo_circuit(f"historique individuel {ticker}: {type(exc).__name__}: {exc}")
            return None, "arret_circuit_ou_delai"
        LOG.warning("Reprise individuelle %s en échec : %s", ticker, type(exc).__name__)
        fallback = euronext_history_frame(ticker)
        if fallback is not None:
            conn = cache_connection()
            try:
                replace_cached_history(conn, ticker, fallback)
                conn.commit()
            finally:
                conn.close()
            count("history_individual_recovered")
            count("history_euronext_recovered")
            return fallback, "ok"
        return None, "lot_vide_ou_erreur"
    frame = clean_history(raw)
    if len(frame) < HISTORY_WEAK_MIN_SESSIONS:
        fallback = euronext_history_frame(ticker)
        if fallback is not None:
            conn = cache_connection()
            try:
                replace_cached_history(conn, ticker, fallback)
                conn.commit()
            finally:
                conn.close()
            count("history_individual_recovered")
            count("history_euronext_recovered")
            return fallback, "ok"
        return None, history_shortage_reason(len(frame))
    conn = cache_connection()
    try:
        replace_cached_history(conn, ticker, frame)
        conn.commit()
    finally:
        conn.close()
    count("history_individual_recovered")
    return frame, "ok"

def get_short_description(summary):
    if not summary or not isinstance(summary, str):
        return "Description non disponible."
    sentences = re.split(r'(?<=[.!?])\s+', summary.strip())
    return " ".join(sentences[:3])

# Présentation des entreprises en français (règle 2026-12-30) : les descriptions
# longBusinessSummary des fiches de collecte sont en anglais et ne sont plus affichées.
# La présentation est construite hors ligne avec les champs structurés de la fiche
# (pays, secteur, activité, siège, site), traduits par les tables ci-dessous.
PAYS_FR = {
    "France": "française", "Germany": "allemande", "Italy": "italienne", "Finland": "finlandaise",
    "United States": "américaine", "Spain": "espagnole", "Greece": "grecque", "Belgium": "belge",
    "Netherlands": "néerlandaise", "United Kingdom": "britannique", "Austria": "autrichienne",
    "Portugal": "portugaise", "Canada": "canadienne", "Switzerland": "suisse",
    "Luxembourg": "luxembourgeoise", "Ireland": "irlandaise", "China": "chinoise",
    "Denmark": "danoise", "Japan": "japonaise", "Sweden": "suédoise", "Australia": "australienne",
    "Norway": "norvégienne", "Brazil": "brésilienne", "Cyprus": "chypriote", "Poland": "polonaise",
    "Hong Kong": "hongkongaise", "South Africa": "sud-africaine", "Lithuania": "lituanienne",
    "Zambia": "zambienne", "South Korea": "sud-coréenne", "Czech Republic": "tchèque",
    "Monaco": "monégasque", "Guernsey": "de Guernesey", "Bulgaria": "bulgare",
    "Singapore": "singapourienne", "Gabon": "gabonaise", "India": "indienne",
    "Mexico": "mexicaine", "Turkey": "turque", "Hungary": "hongroise", "Romania": "roumaine",
    "Estonia": "estonienne", "Latvia": "lettone", "Croatia": "croate", "Slovenia": "slovène",
    "Taiwan": "taïwanaise", "Israel": "israélienne", "Iceland": "islandaise",
    "New Zealand": "néo-zélandaise", "Argentina": "argentine", "Chile": "chilienne",
    "Colombia": "colombienne", "Peru": "péruvienne", "Morocco": "marocaine", "Egypt": "égyptienne",
    "Nigeria": "nigériane", "Kenya": "kényane", "Saudi Arabia": "saoudienne",
    "United Arab Emirates": "émirienne", "Qatar": "qatarie", "Kuwait": "koweïtienne",
    "Ukraine": "ukrainienne", "Russia": "russe", "Serbia": "serbe", "Malta": "maltaise",
    "Jersey": "de Jersey", "Bermuda": "des Bermudes", "Cayman Islands": "des îles Caïmans",
    "Panama": "panaméenne", "Thailand": "thaïlandaise", "Malaysia": "malaisienne",
    "Indonesia": "indonésienne", "Philippines": "philippine", "Vietnam": "vietnamienne",
}

SECTEUR_FR = {
    "Technology": "de la technologie",
    "Healthcare": "de la santé",
    "Financial Services": "des services financiers",
    "Financials": "de la finance",
    "Consumer Cyclical": "de la consommation cyclique",
    "Consumer Discretionary": "de la consommation discrétionnaire",
    "Consumer Defensive": "de la consommation de base",
    "Industrials": "de l'industrie",
    "Energy": "de l'énergie",
    "Utilities": "des services publics",
    "Real Estate": "de l'immobilier",
    "Basic Materials": "des matières premières",
    "Communication Services": "de la communication",
}

ACTIVITE_FR = {
    "Advertising Agencies": "agences de publicité",
    "Aerospace & Defense": "aéronautique et défense",
    "Agricultural Inputs": "intrants agricoles",
    "Airlines": "compagnies aériennes",
    "Airports & Air Services": "aéroports et services aériens",
    "Aluminum": "aluminium",
    "Apparel Manufacturing": "fabrication de vêtements",
    "Apparel Retail": "vente de vêtements",
    "Asset Management": "gestion d'actifs",
    "Auto & Truck Dealerships": "concessionnaires automobiles",
    "Auto Manufacturers": "constructeurs automobiles",
    "Auto Parts": "équipementiers automobiles",
    "Banks - Diversified": "banques diversifiées",
    "Banks - Regional": "banques régionales",
    "Beverages - Brewers": "brasseries",
    "Beverages - Non-Alcoholic": "boissons sans alcool",
    "Beverages - Wineries & Distilleries": "vins et spiritueux",
    "Biotechnology": "biotechnologie",
    "Broadcasting": "audiovisuel",
    "Building Materials": "matériaux de construction",
    "Building Products & Equipment": "produits et équipements de construction",
    "Business Equipment & Supplies": "équipements et fournitures de bureau",
    "Capital Markets": "marchés de capitaux",
    "Chemicals": "chimie",
    "Communication Equipment": "équipements de télécommunication",
    "Computer Hardware": "matériel informatique",
    "Confectioners": "confiserie",
    "Conglomerates": "conglomérats",
    "Consulting Services": "conseil",
    "Consumer Electronics": "électronique grand public",
    "Copper": "cuivre",
    "Credit Services": "services de crédit",
    "Department Stores": "grands magasins",
    "Diagnostics & Research": "diagnostic et recherche",
    "Discount Stores": "magasins discount",
    "Drug Manufacturers - General": "laboratoires pharmaceutiques",
    "Drug Manufacturers - Specialty & Generic": "médicaments spécialisés et génériques",
    "Education & Training Services": "formation et enseignement",
    "Electrical Equipment & Parts": "équipements et composants électriques",
    "Electronic Components": "composants électroniques",
    "Electronic Gaming & Multimedia": "jeux vidéo et multimédia",
    "Electronics & Computer Distribution": "distribution d'électronique et d'informatique",
    "Engineering & Construction": "ingénierie et construction",
    "Entertainment": "divertissement",
    "Farm & Heavy Construction Machinery": "machines agricoles et de chantier",
    "Farm Products": "produits agricoles",
    "Financial Conglomerates": "conglomérats financiers",
    "Financial Data & Stock Exchanges": "données financières et bourses",
    "Food Distribution": "distribution alimentaire",
    "Footwear & Accessories": "chaussures et accessoires",
    "Furnishings, Fixtures & Appliances": "ameublement et électroménager",
    "Gambling": "paris et jeux d'argent",
    "Gold": "or",
    "Grocery Stores": "grande distribution alimentaire",
    "Health Information Services": "services d'information de santé",
    "Healthcare Plans": "assurance santé",
    "Home Improvement Retail": "bricolage et aménagement de la maison",
    "Household & Personal Products": "produits ménagers et d'hygiène",
    "Industrial Distribution": "distribution industrielle",
    "Information Technology Services": "services informatiques",
    "Infrastructure Operations": "exploitation d'infrastructures",
    "Insurance - Diversified": "assurance",
    "Insurance - Life": "assurance vie",
    "Insurance - Property & Casualty": "assurance dommages",
    "Insurance - Reinsurance": "réassurance",
    "Integrated Freight & Logistics": "transport et logistique",
    "Internet Content & Information": "contenus et services en ligne",
    "Internet Retail": "vente en ligne",
    "Leisure": "loisirs",
    "Lodging": "hôtellerie",
    "Lumber & Wood Production": "bois et scierie",
    "Luxury Goods": "produits de luxe",
    "Marine Shipping": "transport maritime",
    "Medical Care Facilities": "cliniques et établissements de soins",
    "Medical Devices": "dispositifs médicaux",
    "Medical Distribution": "distribution médicale",
    "Medical Instruments & Supplies": "instruments et fournitures médicales",
    "Metal Fabrication": "fabrication métallique",
    "Mortgage Finance": "crédit immobilier",
    "Oil & Gas Drilling": "forage pétrolier",
    "Oil & Gas E&P": "exploration et production pétrolières",
    "Oil & Gas Equipment & Services": "équipements et services pétroliers",
    "Oil & Gas Integrated": "pétrole et gaz intégrés",
    "Oil & Gas Midstream": "transport et stockage pétroliers",
    "Oil & Gas Refining & Marketing": "raffinage et distribution de carburants",
    "Other Industrial Metals & Mining": "métaux industriels et mines",
    "Other Precious Metals & Mining": "métaux précieux et mines",
    "Packaged Foods": "alimentation emballée",
    "Packaging & Containers": "emballage",
    "Paper & Paper Products": "papier",
    "Personal Services": "services aux personnes",
    "Pharmaceutical Retailers": "pharmacies",
    "Pollution & Treatment Controls": "traitement de la pollution",
    "Publishing": "édition",
    "REIT - Diversified": "immobilier coté (SIIC) diversifié",
    "REIT - Healthcare Facilities": "immobilier coté (SIIC) de santé",
    "REIT - Hotel & Motel": "immobilier coté (SIIC) hôtelier",
    "REIT - Industrial": "immobilier coté (SIIC) industriel",
    "REIT - Mortgage": "immobilier coté (SIIC) hypothécaire",
    "REIT - Office": "immobilier coté (SIIC) de bureaux",
    "REIT - Residential": "immobilier coté (SIIC) résidentiel",
    "REIT - Retail": "immobilier coté (SIIC) commercial",
    "Railroads": "transport ferroviaire",
    "Real Estate - Development": "promotion immobilière",
    "Real Estate - Diversified": "immobilier diversifié",
    "Real Estate Services": "services immobiliers",
    "Recreational Vehicles": "véhicules de loisirs",
    "Rental & Leasing Services": "location",
    "Residential Construction": "construction de logements",
    "Resorts & Casinos": "centres de vacances et casinos",
    "Restaurants": "restauration",
    "Scientific & Technical Instruments": "instruments scientifiques et techniques",
    "Security & Protection Services": "sécurité",
    "Semiconductor Equipment & Materials": "équipements et matériaux pour semi-conducteurs",
    "Semiconductors": "semi-conducteurs",
    "Silver": "argent",
    "Software - Application": "logiciels",
    "Software - Infrastructure": "logiciels d'infrastructure",
    "Solar": "solaire",
    "Specialty Business Services": "services aux entreprises",
    "Specialty Chemicals": "chimie de spécialité",
    "Specialty Industrial Machinery": "machines industrielles spécialisées",
    "Specialty Retail": "commerce spécialisé",
    "Staffing & Employment Services": "intérim et ressources humaines",
    "Steel": "acier",
    "Telecom Services": "télécoms",
    "Textile Manufacturing": "textile",
    "Thermal Coal": "charbon",
    "Tobacco": "tabac",
    "Tools & Accessories": "outillage",
    "Travel Services": "voyages",
    "Uranium": "uranium",
    "Utilities - Diversified": "services publics diversifiés",
    "Utilities - Independent Power Producers": "producteurs d'électricité indépendants",
    "Utilities - Regulated Electric": "électricité",
    "Utilities - Regulated Gas": "gaz",
    "Utilities - Regulated Water": "eau",
    "Utilities - Renewable": "énergies renouvelables",
    "Waste Management": "gestion des déchets",
}

# Filtre « entreprise seulement » des alertes (règle 2026-12-30, cas 3NVD.AS) :
# les produits à effet de levier et les trackers (ETP, ETC, ETN, ETF, warrants, etc.)
# ne sont pas des entreprises et ne doivent jamais être alertés, ni en pépite ni en
# chute. Yahoo classe ces produits en quoteType EQUITY : la détection repose donc
# aussi sur le nom.
PRODUIT_NON_ENTREPRISE_RE = re.compile(
    r"\b(?:ETP|ETC|ETN|ETF|UCITS|WARRANT|LEVERAGED|OPEN\s+END)\b"
    r"|LEVERAGE\s+SHARES|INCOME\s*SHARES|21SHARES|XTRACKERS|\bISHARES\b|VANECK"
    r"|COINSHARES|BITWISE|WISDOMTREE|DDA\s+PHYSICAL|NXTASSETS"
    r"|\b\d+(?:[.,]\d+)?\s?X\s+(?:LONG|SHORT|DAILY|LEVERAGED)\b"
    r"|\bX\s+(?:LONG|SHORT)\b|\bDAILY\s+(?:LEVERAGED|SHORT|LONG)\b",
    re.IGNORECASE,
)
TYPES_NON_ENTREPRISE = {
    "ETF", "MUTUALFUND", "MONEYMARKET", "INDEX", "CURRENCY", "CRYPTOCURRENCY",
    "FUTURE", "OPTION", "WARRANT", "ETP", "ETC", "ETN", "STRUCTURED",
}

# Champs de la fiche qui identifient une entreprise (nom, activité, siège, site...).
# Une fiche vide, absente ou réduite à des champs techniques (symbole, devise, type)
# ne permet pas de vérifier qu'il s'agit d'une entreprise : elle est refusée.
CHAMPS_IDENTITE_ENTREPRISE = (
    "longName", "shortName", "sector", "industry", "longBusinessSummary",
    "country", "city", "state", "address1", "website",
)

def is_company_security(info):
    """Vrai si la fiche de collecte décrit une entreprise (et non un produit à effet
    de levier, un tracker ou un autre produit coté). Retourne Faux si le type est un
    produit, si le nom contient un mot-clé de produit (ETP, ETF, 3x, Leverage
    Shares...) ou si la fiche est vide, absente ou sans aucun champ d'identité
    d'entreprise (cas 21ON.DE, ETP sans fiche Yahoo). Aucun appel réseau."""
    if not isinstance(info, dict) or not info:
        return False
    quote_type = str(info.get("quoteType") or "").strip().upper()
    if quote_type and (quote_type != "EQUITY" or quote_type in TYPES_NON_ENTREPRISE):
        return False
    type_disp = str(info.get("typeDisp") or "").strip().upper()
    if type_disp in TYPES_NON_ENTREPRISE:
        return False
    name = " ".join(str(info.get(k) or "") for k in ("longName", "shortName")).strip()
    if name and PRODUIT_NON_ENTREPRISE_RE.search(name):
        return False
    if not any(str(info.get(k) or "").strip() for k in CHAMPS_IDENTITE_ENTREPRISE):
        return False
    return True

def company_presentation(alert):
    """Présentation courte en français de l'entreprise d'un titre alerté.
    Construite avec la fiche de collecte (pays, secteur, activité, siège, site).
    Retourne "Présentation non disponible." si aucun champ n'est renseigné."""
    name = str(alert.get("name") or alert.get("ticker") or "").strip()
    country = PAYS_FR.get(str(alert.get("country") or "").strip(), "")
    sector = SECTEUR_FR.get(str(alert.get("sector") or "").strip(), "")
    activity = ACTIVITE_FR.get(str(alert.get("industry") or "").strip(), "")
    city = str(alert.get("city") or "").strip()
    website = str(alert.get("website") or "").strip()
    website = re.sub(r"^https?://(?:www\.)?", "", website).split("/", 1)[0].strip()
    if not (country or sector or activity or city or website):
        return "Présentation non disponible."
    head = "société"
    if country and sector:
        head = f"société {country} du secteur {sector}"
    elif country:
        head = f"société {country}"
    elif sector:
        head = f"société du secteur {sector}"
    if name:
        first = f"{name} est une {head}"
    else:
        first = head[0].upper() + head[1:]
    if activity:
        first += f" ({activity})"
    sentences = [first + "."]
    if city:
        sentences.append(f"Siège : {city}.")
    if website:
        sentences.append(f"Site : {website}.")
    return " ".join(sentences)

# Analyse d'une alerte de chute (règle 2026-12-30) : pourquoi le titre a baissé et
# pourquoi il pourrait remonter, uniquement avec les données hors ligne (cours, RSI,
# actualités, fiche fondamentale, avis d'analystes de la fiche). Aucun gain promis :
# les points faibles sont affichés dans la ligne « Risques ».
ANALYSTE_AVIS = {
    "strong_buy": "achat fort",
    "buy": "achat",
    "hold": "conserver",
    "underperform": "vente",
    "sell": "vente forte",
}

def _analysis_number(info, *keys):
    if not isinstance(info, dict):
        return None
    for key in keys:
        try:
            parsed = float(info.get(key))
        except (TypeError, ValueError):
            continue
        if math.isfinite(parsed):
            return parsed
    return None

def _analysis_percent(value):
    if value is None:
        return ""
    return f"{value * 100:.1f}%"

def _analysis_money(value):
    if value is None:
        return ""
    sign = "-" if value < 0 else ""
    amount = abs(value)
    if amount >= 1e9:
        return f"{sign}{amount / 1e9:.2f} Md€"
    if amount >= 1e6:
        return f"{sign}{amount / 1e6:.1f} M€"
    return f"{sign}{amount:.0f} €"

def company_analysis(alert):
    """Analyse courte et prudente en français pour une alerte de chute.

    Explique la baisse avec les faits mesurés (ampleur, durée, RSI, actualités) et
    liste les arguments qui pourraient soutenir un rebond (trésorerie, marge
    opérationnelle, croissance, avis d'analystes) puis les risques. Construite
    strictement hors ligne avec l'alerte et sa fiche fondamentale. Ne promet
    aucun gain."""
    fund = alert.get("fundamentals") if isinstance(alert.get("fundamentals"), dict) else {}
    lines = []
    cause = []
    change = _analysis_number(alert, "change_pct")
    if change is not None:
        part = f"le cours a perdu {abs(change):.1f}%"
        window = _analysis_number(alert, "window_sessions")
        if window:
            part += f" en {int(window)} séances"
        start = _analysis_number(alert, "start_price")
        end = _analysis_number(alert, "end_price")
        if start is not None and end is not None:
            part += f" (de {start:.2f} € à {end:.2f} €)"
        cause.append(part)
    rsi = _analysis_number(alert, "rsi")
    if rsi is not None and rsi <= 35:
        cause.append(f"RSI à {rsi:.0f}, en zone de survente : la baisse a été rapide")
    news_articles = int(_analysis_number(alert, "news_articles") or 0)
    news_score = _analysis_number(alert, "news_score") or 0.0
    if news_articles > 0 and news_score < -0.10:
        cause.append(f"actualités défavorables ({news_articles} article(s), score {news_score:+.2f})")
    elif news_articles == 0:
        cause.append("la cause exacte n'est pas dans les données hors ligne (aucune actualité récente disponible)")
    else:
        cause.append("les actualités récentes ne donnent pas de cause claire")
    if cause:
        lines.append("Pourquoi la baisse : " + " ; ".join(cause) + ".")
    margins = _analysis_number(fund, "profitMargins")
    operating = _analysis_number(fund, "operatingMargins")
    roe = _analysis_number(fund, "returnOnEquity")
    debt = _analysis_number(fund, "debtToEquity")
    cash = _analysis_number(fund, "freeCashflow")
    revenue_growth = _analysis_number(fund, "revenueGrowth")
    earnings_growth = _analysis_number(fund, "earningsGrowth", "earningsQuarterlyGrowth")
    current_ratio = _analysis_number(fund, "currentRatio")
    price = _analysis_number(alert, "price")
    target_mean = _analysis_number(fund, "targetMeanPrice")
    analysts = int(_analysis_number(fund, "numberOfAnalystOpinions") or 0)
    strengths = []
    if cash is not None and cash > 0:
        strengths.append(f"trésorerie disponible positive ({_analysis_money(cash)})")
    if operating is not None and operating > 0:
        strengths.append(f"marge opérationnelle positive ({_analysis_percent(operating)})")
    if margins is not None and margins > 0:
        strengths.append(f"entreprise bénéficiaire (marge nette {_analysis_percent(margins)})")
    if revenue_growth is not None and revenue_growth > 0:
        strengths.append(f"chiffre d'affaires en hausse ({_analysis_percent(revenue_growth)})")
    if earnings_growth is not None and earnings_growth > 0:
        strengths.append(f"bénéfices en hausse ({_analysis_percent(earnings_growth)})")
    if roe is not None and roe > 0:
        strengths.append(f"rentabilité des capitaux positive ({_analysis_percent(roe)})")
    if debt is not None and debt < 150:
        strengths.append(f"endettement contenu (dette / capitaux propres {debt:.0f}%)")
    if rsi is not None and rsi <= 35:
        strengths.append(f"RSI bas ({rsi:.0f}) : le titre est très vendu, un rebond technique est possible")
    if price and target_mean is not None and analysts >= 1 and target_mean > price:
        strengths.append(f"objectif moyen des analystes à {target_mean:.2f} € ({analysts} avis), soit {(target_mean / price - 1) * 100:+.1f}% par rapport au cours")
    advice = ANALYSTE_AVIS.get(str(fund.get("recommendationKey") or "").strip().lower(), "")
    if advice:
        count_text = f" ({analysts} analyste(s))" if analysts else ""
        strengths.append(f"avis moyen des analystes : {advice}{count_text}")
    if strengths:
        lines.append("Pourquoi ça pourrait remonter : " + " ; ".join(strengths) + ".")
    elif fund:
        lines.append("Pourquoi ça pourrait remonter : aucun point fort net dans les données financières disponibles.")
    else:
        lines.append("Pourquoi ça pourrait remonter : données financières indisponibles hors ligne, seul le comportement du cours est mesuré.")
    risks = []
    if margins is not None and margins < 0:
        risks.append(f"marge nette négative ({_analysis_percent(margins)})")
    if roe is not None and roe < 0:
        risks.append(f"rentabilité des capitaux négative ({_analysis_percent(roe)})")
    if revenue_growth is not None and revenue_growth < 0:
        risks.append(f"chiffre d'affaires en baisse ({_analysis_percent(revenue_growth)})")
    if earnings_growth is not None and earnings_growth < 0:
        risks.append(f"bénéfices en baisse ({_analysis_percent(earnings_growth)})")
    if cash is not None and cash < 0:
        risks.append(f"trésorerie disponible négative ({_analysis_money(cash)})")
    if debt is not None and debt >= 150:
        risks.append(f"endettement élevé (dette / capitaux propres {debt:.0f}%)")
    if current_ratio is not None and current_ratio < 1:
        risks.append(f"liquidité comptable tendue (ratio courant {current_ratio:.2f})")
    if price and target_mean is not None and target_mean < price:
        risks.append(f"objectif moyen des analystes sous le cours ({target_mean:.2f} €)")
    if news_articles > 0 and news_score < -0.10:
        risks.append("actualités défavorables")
    if alert.get("trend") is False and not alert.get("weak_history"):
        risks.append("cours sous sa moyenne mobile 200 jours (tendance de fond baissière)")
    if not fund:
        risks.append("données financières incomplètes")
    risks.append("la baisse peut continuer : le stop limite la perte, il ne l'empêche pas")
    lines.append("Risques : " + " ; ".join(risks) + ". Un avis n'est pas une garantie de gain.")
    return "\n".join(lines)

def format_alerts(alerts):
    lines = []
    for a in alerts:
        name_isin = f"Pépite : {a['name']}"
        if a['isin']:
            name_isin += f" ({a['isin']})"
        lines.append(name_isin)
        if not a['isin']:
            lines.append("⚠️ Information manquante : ISIN introuvable après toutes les recherches")
        if a.get("weak_history"):
            lines.append(f"⚠️ Attention historique faible : {int(a.get('history_sessions', 0))} séances (moins de {HISTORY_FULL_SESSIONS}). Moyenne mobile 200 jours indisponible, indicateurs et probabilité moins fiables")
        lines.append(f"Ticker : {a['ticker']} | Date du cours : {a.get('last_date', now().strftime('%Y-%m-%d'))}")
        lines.append(f"Prix d'entrée : {a['price']:.2f} € | Prix max d'entrée : {a['max_entry']:.2f} € | Sortie à : {a['exit_price']:.2f} €")
        stop_price = a['price'] * (1 - a['stop_pct'] / 100)
        stop_loss_eur = a['price'] * quantity_for(a['price']) * (a['stop_pct'] / 100)
        lines.append(f"Stop : {stop_price:.2f} € (-{a['stop_pct']:.1f}%) | Perte max ~{stop_loss_eur:.2f} €")
        lines.append(f"Gain après taxe/impôt : {a['net_gain']:.2f} € ({a['net_pct']:.1f}%)")
        lines.append(f"Score : {a['score']}/100 | Chance d'atteindre la cible : {a['p_win']*100:.1f}%")
        news_score = float(a.get("news_score", 0.0))
        news_label = "favorable" if news_score > 0.10 else ("défavorable" if news_score < -0.10 else "neutre")
        lines.append(f"Actualités : {news_label} ({a.get('news_articles', 0)} article(s), score {news_score:+.2f})")
        lines.append(f"Présentation : {company_presentation(a)}")
        lines.append("")
    return "\n".join(lines).strip()

def format_drop_alerts(alerts):
    lines = []
    for a in alerts:
        name_isin = f"Chute : {a['name']}"
        if a.get('isin'):
            name_isin += f" ({a['isin']})"
        lines.append(name_isin)
        if not a.get('isin'):
            lines.append("⚠️ Information manquante : ISIN introuvable après toutes les recherches")
        if a.get("weak_history"):
            lines.append(f"⚠️ Attention historique faible : {int(a.get('history_sessions', 0))} séances (moins de {HISTORY_FULL_SESSIONS}). Indicateurs et probabilité moins fiables")
        lines.append(f"Ticker : {a['ticker']} | Date du cours : {a.get('last_date', now().strftime('%Y-%m-%d'))}")
        lines.append(f"Baisse : {a['change_pct']:.1f}% en {a['window_sessions']} séances (du {a['start_date']} au {a['end_date']})")
        lines.append(f"Cours : {a['start_price']:.2f} € le {a['start_date']} → {a['end_price']:.2f} € le {a['end_date']} | Plus haut de la fenêtre : {a['high_price']:.2f} € ({a['from_high_pct']:.1f}% depuis ce plus haut)")
        if a.get('exit_price') is not None:
            stop_price = a['price'] * (1 - a['stop_pct'] / 100)
            lines.append(f"Prix d'entrée : {a['price']:.2f} € | Prix max d'entrée : {a['max_entry']:.2f} € | Sortie à : {a['exit_price']:.2f} € | Stop : {stop_price:.2f} € (-{a['stop_pct']:.1f}%)")
        if a.get('net_gain') is not None:
            lines.append(f"Gain après taxe/impôt : {a['net_gain']:.2f} € ({a['net_pct']:.1f}%)")
        horizons = a.get('p_win_horizons')
        horizon_parts = []
        if isinstance(horizons, dict):
            for label, days in CHUTE_HORIZONS:
                item = horizons.get(days) or horizons.get(str(days))
                if isinstance(item, dict) and item.get('p_win') is not None:
                    horizon_parts.append(f"{label} : {item['p_win'] * 100:.1f}%")
        if horizon_parts:
            lines.append("Chance d'atteindre la cible (indicatif) : " + " | ".join(horizon_parts))
        elif a.get('p_win') is not None:
            lines.append(f"Chance d'atteindre la cible sur 1 an ({CFG.drop_horizon_sessions} séances, indicatif) : {a['p_win'] * 100:.1f}%")
        lines.append(f"RSI : {a.get('rsi', 0):.0f}")
        lines.append(f"Présentation : {company_presentation(a)}")
        analysis = company_analysis(a)
        if analysis:
            lines.extend(analysis.split("\n"))
        lines.append("")
    return "\n".join(lines).strip()

def write_telemetry(n_candidates, n_histories, n_scored, n_alerts, alerts, t0, errors, near_misses=None, incomplete_processed=0, audit=None):
    payload = {
        "run_at": now().isoformat(),
        "heure_paris": now().isoformat(),
        "duration_s": round(time.time() - t0, 2),
        "n_candidates": n_candidates,
        "n_histories": n_histories,
        "historiques_recus": n_histories,
        "n_scored": n_scored,
        "n_alerts": n_alerts,
        "n_incomplete_processed": int(incomplete_processed),
        "stats": dict(STATS),
        "audit": audit or {},
        "errors": errors,
        "alerts": [{"ticker": a["ticker"], "score": a["score"], "p_win": round(a["p_win"], 4), "p_low": round(a["p_low"], 4)} for a in alerts],
        "near_misses": near_misses or [],
        "config": {
            "tax_rate": CFG.tax_rate,
            "commission_rate": CFG.commission_rate,
            "horizon": CFG.horizon,
            "simulations": CFG.simulations,
            "block_size": CFG.block_size,
            "target_pct": CFG.target_pct,
            "stop_atr": CFG.stop_atr,
            "probability_min": CFG.probability_min,
            "score_min": CFG.score_min,
            "min_volume_ratio": CFG.min_volume_ratio,
            "lower_bound_min": CFG.lower_bound_min,
            "min_net_gain_pct": CFG.min_net_gain_pct,
            "min_win_probability": CFG.min_win_probability,
            "probability_score_tiers": [{"score_min": s, "p_min": p} for s, p in PROBABILITY_SCORE_TIERS],
        },
    }
    try:
        github_write(STATUS_FILE.name, payload, "Bourse : télémétrie exécution")
    except Exception as exc:
        LOG.warning("Télémétrie non publiée (%s)", type(exc).__name__)
        atomic_json(STATUS_FILE, payload)

def load_chosen_stocks():
    path = CHOSEN_STOCKS_FILE
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        LOG.warning("actions_choisies.json illisible : %s", type(exc).__name__)
        return []
    items = raw.get("tickers", []) if isinstance(raw, dict) else raw
    tickers = []
    for item in items or []:
        if isinstance(item, dict):
            item = item.get("ticker", "")
        symbol = str(item or "").strip().upper()
        if symbol and symbol not in tickers:
            tickers.append(symbol)
    return tickers

def _chosen_direction(value_pct, threshold=0.05):
    if value_pct is None or not math.isfinite(value_pct):
        return "inconnu"
    if value_pct > threshold:
        return "hausse"
    if value_pct < -threshold:
        return "baisse"
    return "stable"

def _chosen_trend(price, mm20, mm50):
    if mm20 is None or not math.isfinite(mm20):
        return "inconnu"
    has_50 = mm50 is not None and math.isfinite(mm50)
    if price > mm20:
        if not has_50 or price > mm50:
            return "hausse"
        return "neutre"
    if price < mm20:
        if not has_50 or price < mm50:
            return "baisse"
        return "neutre"
    return "neutre"

def _chosen_rsi(close, period=14):
    if len(close) < period + 1:
        return None
    delta = close.diff()
    gains = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    losses = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gains / losses.replace(0, np.nan)
    rsi = (100 - 100 / (1 + rs)).fillna(50)
    value = float(rsi.iloc[-1])
    return round(value, 1) if math.isfinite(value) else None

def _chosen_frames(tickers):
    frames, missing = {}, []
    if not tickers:
        return frames, missing
    if OFFLINE_DATA_DIR is not None:
        for ticker in tickers:
            name = f"{_safe_symbol(ticker)}.csv.gz"
            for sub in ("histories", "chosen"):
                path = OFFLINE_DATA_DIR / sub / name
                if not path.is_file():
                    continue
                try:
                    frames[ticker] = pd.read_csv(path, index_col=0, parse_dates=True, compression="gzip")
                    break
                except (OSError, ValueError, pd.errors.ParserError):
                    continue
            if ticker not in frames:
                missing.append(ticker)
        return frames, missing
    downloaded, failed, _ = download_histories(tickers)
    frames.update(downloaded or {})
    missing.extend(failed or [])
    for ticker in tickers:
        if ticker not in frames and ticker not in missing:
            missing.append(ticker)
    return frames, missing

def fetch_chosen_stocks(output_dir, period="2y"):
    tickers = load_chosen_stocks()
    base = Path(output_dir)
    dest = base / "chosen"
    dest.mkdir(parents=True, exist_ok=True)
    available, missing = [], []
    for ticker in tickers:
        name = f"{_safe_symbol(ticker)}.csv.gz"
        existing = base / "histories" / name
        target = dest / name
        if existing.is_file():
            try:
                target.write_bytes(existing.read_bytes())
                available.append(ticker)
                continue
            except OSError:
                pass
        frame = None
        try:
            wait_for_yahoo_request(f"actions choisies {ticker}")
            frame = yf.Ticker(ticker).history(period=period, interval="1d", auto_adjust=True)
        except Exception as exc:
            LOG.warning("Action choisie %s : téléchargement impossible (%s)", ticker, type(exc).__name__)
        cleaned = clean_history(frame) if frame is not None and not frame.empty else pd.DataFrame()
        if len(cleaned) < 2:
            missing.append(ticker)
            continue
        try:
            cleaned.to_csv(target, compression="gzip")
            available.append(ticker)
        except OSError as exc:
            LOG.warning("Action choisie %s : écriture impossible (%s)", ticker, type(exc).__name__)
            missing.append(ticker)
    summary = {"updated_at": now().isoformat(), "requested": len(tickers), "available": available, "missing": missing}
    (dest / "manifest.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    LOG.info("Actions choisies : %d/%d historiques disponibles (manquants : %s)", len(available), len(tickers), missing)
    return summary

def evaluate_chosen_stocks():
    tickers = load_chosen_stocks()
    stats = {
        "total": len(tickers),
        "indisponibles": 0,
        "jour": {"hausse": 0, "baisse": 0, "stable": 0},
        "semaine": {"hausse": 0, "baisse": 0, "stable": 0},
        "mois": {"hausse": 0, "baisse": 0, "stable": 0},
        "tendance": {"hausse": 0, "baisse": 0, "neutre": 0},
        "variation_moyenne_jour_pct": None,
        "variation_moyenne_semaine_pct": None,
        "variation_moyenne_mois_pct": None,
    }
    frames, _ = _chosen_frames(tickers)
    actions = []
    for ticker in tickers:
        frame = frames.get(ticker)
        cleaned = clean_history(frame) if frame is not None else pd.DataFrame()
        meta = (OFFLINE_METADATA.get(ticker, {}) or {}) if OFFLINE_DATA_DIR is not None else {}
        fundamentals = meta.get("fundamentals") or {}
        name = fundamentals.get("longName") or fundamentals.get("shortName") or ticker
        if len(cleaned) < 2:
            stats["indisponibles"] += 1
            actions.append({"ticker": ticker, "nom": name, "erreur": "historique indisponible"})
            continue
        close = cleaned["Close"].astype(float)
        price = float(close.iloc[-1])
        variations = {}
        for sessions in (1, 5, 20, 60):
            if len(close) <= sessions:
                variations[sessions] = None
                continue
            past = float(close.iloc[-(sessions + 1)])
            variations[sessions] = round((price / past - 1) * 100, 2) if past > 0 else None
        mm20 = round(float(close.rolling(20).mean().iloc[-1]), 3) if len(close) >= 20 else None
        mm50 = round(float(close.rolling(50).mean().iloc[-1]), 3) if len(close) >= 50 else None
        jour = _chosen_direction(variations[1])
        semaine = _chosen_direction(variations[5])
        mois = _chosen_direction(variations[20])
        tendance = _chosen_trend(price, mm20, mm50)
        for key, label in (("jour", jour), ("semaine", semaine), ("mois", mois), ("tendance", tendance)):
            if label in stats[key]:
                stats[key][label] += 1
        actions.append({
            "ticker": ticker, "nom": name,
            "date": str(cleaned.index[-1].date()),
            "cours": round(price, 3), "seances": int(len(cleaned)),
            "var_1j_pct": variations[1], "var_5j_pct": variations[5],
            "var_20j_pct": variations[20], "var_60j_pct": variations[60],
            "mm20": mm20, "mm50": mm50, "rsi14": _chosen_rsi(close),
            "jour": jour, "semaine": semaine, "mois": mois, "tendance": tendance,
        })
    for key, field in (("jour", "var_1j_pct"), ("semaine", "var_5j_pct"), ("mois", "var_20j_pct")):
        values = [float(a[field]) for a in actions if isinstance(a.get(field), (int, float)) and math.isfinite(float(a[field]))]
        stats[f"variation_moyenne_{key}_pct"] = round(sum(values) / len(values), 2) if values else None
    return {"updated_at": now().isoformat(), "source": CHOSEN_STOCKS_FILE.name, "actions": actions, "stats": stats}

def write_chosen_stocks_stats():
    payload = evaluate_chosen_stocks()
    try:
        github_write(CHOSEN_STOCKS_STATS_FILE.name, payload, "Bourse : statistiques actions choisies")
    except Exception as exc:
        LOG.warning("Statistiques actions choisies non publiées (%s)", type(exc).__name__)
        atomic_json(CHOSEN_STOCKS_STATS_FILE, payload)
    stats = payload["stats"]
    LOG.info("Actions choisies : %d testées, %d indisponibles | jour hausse=%d baisse=%d | tendance hausse=%d baisse=%d", stats["total"], stats["indisponibles"], stats["jour"]["hausse"], stats["jour"]["baisse"], stats["tendance"]["hausse"], stats["tendance"]["baisse"])
    return payload

def launch_gui():
    try:
        import tkinter as tk
        from tkinter import messagebox, scrolledtext
    except ImportError:
        print("tkinter indisponible : lance le scan en CLI avec --run-now.", file=sys.stderr)
        return 1
    class App:
        def __init__(self, root):
            self.root = root
            self.proc = None
            root.title("Scanner Pépites — Lancement manuel")
            root.geometry("900x560")
            root.minsize(700, 400)
            toolbar = tk.Frame(root, padx=10, pady=10)
            toolbar.pack(fill="x")
            self.btn_run = tk.Button(toolbar, text="▶  Lancer le scan", command=self.lancer, bg="#2ecc71", fg="white", font=("Arial", 12, "bold"), padx=20, pady=8)
            self.btn_run.pack(side="left")
            self.btn_dry = tk.Button(toolbar, text="🧪 Dry-run (sans envoi)", command=self.dry_run, font=("Arial", 10), padx=10, pady=8)
            self.btn_dry.pack(side="left", padx=8)
            self.btn_reset = tk.Button(toolbar, text="♻ Reset univers", command=self.reset, font=("Arial", 10), padx=10, pady=8)
            self.btn_reset.pack(side="left", padx=4)
            self.btn_stop = tk.Button(toolbar, text="⏹ Arrêter", command=self.arreter, font=("Arial", 10), padx=10, pady=8, state="disabled")
            self.btn_stop.pack(side="left", padx=4)
            self.status = tk.Label(toolbar, text="Prêt", fg="gray", font=("Arial", 10, "italic"))
            self.status.pack(side="right")
            self.console = scrolledtext.ScrolledText(root, wrap="word", font=("Consolas", 9), bg="#1e1e1e", fg="#e0e0e0")
            self.console.pack(fill="both", expand=True, padx=10, pady=(0, 10))
            self.console.insert("end", "Prêt. Clique sur ▶ pour lancer le scan.\n")
        def _lock_buttons(self, running):
            normal = "disabled" if running else "normal"
            self.btn_run.config(state=normal)
            self.btn_dry.config(state=normal)
            self.btn_reset.config(state=normal)
            self.btn_stop.config(state="normal" if running else "disabled")
        def _append(self, text):
            self.console.insert("end", text)
            self.console.see("end")
        def _run(self, extra_args, label):
            if self.proc is not None:
                return
            self.console.delete("1.0", "end")
            cmd = [sys.executable, "-u", str(Path(__file__).resolve()), *extra_args]
            self._append(f"$ {' '.join(cmd)}\n\n")
            self.status.config(text=f"{label}…", fg="#2980b9")
            self._lock_buttons(True)
            creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            def worker():
                rc = -1
                try:
                    self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, cwd=str(ROOT), creationflags=creationflags)
                    assert self.proc.stdout is not None
                    for line in self.proc.stdout:
                        self.root.after(0, self._append, line)
                    rc = self.proc.wait()
                except Exception as exc:
                    self.root.after(0, self._append, f"\n[ERREUR] {exc}\n")
                finally:
                    self.proc = None
                    self.root.after(0, self._done, rc)
            threading.Thread(target=worker, daemon=True).start()
        def _done(self, rc):
            self._lock_buttons(False)
            if rc == 0:
                self.status.config(text="✓ Terminé", fg="#27ae60")
            else:
                self.status.config(text=f"✗ Erreur (code {rc})", fg="#c0392b")
        def lancer(self):
            self._run(["--run-now"], "Scan en cours")
        def dry_run(self):
            self._run(["--dry-run"], "Dry-run en cours")
        def reset(self):
            if not messagebox.askyesno("Reset univers", "Réinitialiser l'univers (nouveau screener Yahoo) ?\nLe curseur repartira à zéro."):
                return
            self._run(["--reset"], "Reset univers")
        def arreter(self):
            if self.proc is not None:
                self.proc.terminate()
                self.status.config(text="Arrêt demandé…", fg="#e67e22")
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0

def parse_args():
    p = argparse.ArgumentParser(description="Scanner d'actions européennes — Chasseur de Pépites.")
    p.add_argument("--gui", action="store_true", help="Force l'interface graphique (bouton Run).")
    p.add_argument("--run-now", action="store_true", help="Force un nouveau scan immédiat.")
    p.add_argument("--reset", action="store_true", help="Remet le curseur d'univers à zéro (nouveau screener).")
    p.add_argument("--dry-run", action="store_true", help="Aucun envoi Telegram, aucune écriture GitHub.")
    p.add_argument("--limit", type=int, default=None, help="Limite facultative pour les essais manuels.")
    p.add_argument("--seed", type=int, default=SIM_SEED, help="Graine du bootstrap (reproductibilité).")
    p.add_argument("--tickers-file", type=Path, default=None, help="Fichier texte pour forcer l'univers.")
    p.add_argument("--max-runtime", type=int, default=CFG.runtime_minutes, help="Durée max du run en minutes.")
    p.add_argument("--offline-data-dir", type=Path, default=None, help="Données pré-téléchargées par le run mémoire.")
    p.add_argument("--shard", type=int, default=0, help="Index du shard (0 à total-shards-1).")
    p.add_argument("--total-shards", type=int, default=1, help="Nombre total de shards.")
    return p.parse_args()

def _safe_symbol(symbol):
    return re.sub(r"[^A-Za-z0-9._=^+-]", "_", symbol)

def _shard_filter(tickers, shard, total_shards):
    if total_shards <= 1:
        return tickers
    filtered = []
    for t in tickers:
        h = int(hashlib.md5(t.encode()).hexdigest(), 16)
        if h % total_shards == shard:
            filtered.append(t)
    return filtered

def reset_universe_all(delete_state_files=False):
    """Efface la poubelle, la découverte et les files de progression SQLite.
    Conserve histories, fundamentals, news et isin_registry (cache précieux).
    Si delete_state_files=True, supprime aussi les etat_scan_progression_shard*.json
    (local et remote) et memoire_rejets_24h.json (local et remote)."""
    conn = cache_connection()
    cleared = []
    try:
        for table in ("trash_memory", "universe_membership", "isin_lookup_cache", "discovery_state", "history_quarantine", "history_retry"):
            try:
                conn.execute(f"DELETE FROM {table}")
                cleared.append(table)
            except sqlite3.Error:
                pass
        conn.commit()
    finally:
        conn.close()
    deleted_files = []
    if delete_state_files:
        for i in range(12):
            name = f"etat_scan_progression_shard{i}.json"
            try:
                (ROOT / name).unlink(missing_ok=True)
            except OSError:
                pass
            if github_delete(name, f"Bourse : reset univers ({name})"):
                deleted_files.append(name)
        try:
            REJECTION_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        if github_delete(REJECTION_FILE.name, "Bourse : reset univers (memoire_rejets)"):
            deleted_files.append(REJECTION_FILE.name)
    LOG.info("Reset univers : tables vidées=%s | fichiers supprimés=%s", cleared, deleted_files)
    return {"tables_cleared": cleared, "files_deleted": deleted_files}

def run_scan(args):
    global DEADLINE, DRY_RUN, SIM_SEED, STATS, OFFLINE_DATA_DIR, OFFLINE_METADATA
    STATS = {}
    DRY_RUN = bool(args.dry_run)
    SIM_SEED = int(args.seed)
    OFFLINE_DATA_DIR = args.offline_data_dir.resolve() if args.offline_data_dir else None
    OFFLINE_METADATA = {}
    if OFFLINE_DATA_DIR is not None:
        meta_path = OFFLINE_DATA_DIR / "metadata.json"
        if not meta_path.is_file():
            LOG.error("Artefact offline incomplet : metadata.json absent")
            return 2
        OFFLINE_METADATA = json.loads(meta_path.read_text(encoding="utf-8"))
        LOG.info("Mode strictement offline : %d fiches, aucun appel Yahoo autorisé", len(OFFLINE_METADATA))
    DEADLINE = time.monotonic() + args.max_runtime * 60 - CFG.safety_seconds
    t0 = time.time()
    if DRY_RUN:
        LOG.info("DRY-RUN actif : aucun envoi Telegram ni écriture GitHub")
    else:
        _purge_expired_rejections()
    LOG.info("=== Scanner Pépites — démarrage %s | cache max %dh | shard %d/%d | seuils : gain net >= %.1f %%, p_win >= %.2f ===", now().isoformat(), CACHE_TTL_HOURS, args.shard, args.total_shards, CFG.min_net_gain_pct, CFG.min_win_probability)
    errors = {}
    rejection_memory = load_rejection_memory() if not DRY_RUN else {}
    rejected_this_run = {}
    if args.tickers_file:
        try:
            forced = [t.strip().upper() for t in args.tickers_file.read_text(encoding="utf-8").splitlines() if t.strip() and not t.strip().startswith("#")]
            state = {"version": 6, "cree_le": now().isoformat(), "curseur": 0, "candidats": forced, "a_reessayer": [], "a_verifier": [], "incomplete_symbols": {}}
            cursor = 0
            forced = list(dict.fromkeys(forced))
            run_limit = args.limit if args.limit is not None else len(forced)
            tickers = forced[:max(1, run_limit)]
            new_candidate_count = len(tickers)
            LOG.info("Univers forcé : %d/%d tickers (%s)", len(tickers), len(forced), args.tickers_file)
        except OSError as exc:
            LOG.error("Lecture --tickers-file impossible : %s", exc)
            errors["tickers_file"] = 1
            write_telemetry(0, 0, 0, 0, [], t0, errors)
            return 1
    elif OFFLINE_DATA_DIR is not None:
        history_dir = OFFLINE_DATA_DIR / "histories"
        tickers = sorted(p.name[:-7] for p in history_dir.glob("*.csv.gz"))
        state = {"version": 6, "cree_le": now().isoformat(), "curseur": len(tickers), "candidats": tickers, "a_reessayer": [], "a_verifier": [], "incomplete_symbols": {}}
        cursor = 0
        new_candidate_count = len(tickers)
        LOG.info("Univers offline : %d historiques fournis par le run mémoire", len(tickers))
    else:
        _, cursor, state = load_scan_universe(force_reset=args.reset)
        if not state:
            tickers = []
            new_candidate_count = 0
        else:
            candidates = [str(x).upper() for x in state.get("candidats", [])]
            if cursor >= len(candidates):
                cursor = 0
            remaining_candidates = candidates[cursor:]
            remaining_candidates = _shard_filter(remaining_candidates, args.shard, args.total_shards)
            total_available = len(remaining_candidates)
            run_limit = args.limit if args.limit is not None else total_available
            run_limit = max(1, run_limit)
            tickers = remaining_candidates[:run_limit]
            new_candidate_count = len(tickers)
            LOG.info("Analyse demandée : %d titres (aucune reprise), limite de temps %d min", len(tickers), args.max_runtime)
    next_cursor = cursor + new_candidate_count
    if not tickers:
        LOG.warning("Aucun ticker à analyser.")
        write_telemetry(0, 0, 0, 0, [], t0, errors)
        return 1
    scored = []
    analysed_tickers = set()
    total_failed = 0
    attempted_total = 0
    histories_total = 0
    incomplete_processed = 0
    near_misses_candidates = []
    drop_candidates = []
    potential_net_gains = []
    batch_size = max(50, min(CFG.batch_size * CFG.screener_workers, 600))
    total_batches = (len(tickers) + batch_size - 1) // batch_size
    incomplete_map = state.get("incomplete_symbols", {}) if state else {}
    for batch_no, offset in enumerate(range(0, len(tickers), batch_size), start=1):
        if DEADLINE and time.monotonic() >= DEADLINE:
            LOG.warning("Deadline atteinte avant le lot %d/%d", batch_no, total_batches)
            break
        current_batch = tickers[offset:offset + batch_size]
        if OFFLINE_DATA_DIR is not None:
            histories = {}
            failed_tickers = []
            attempted = 0
            for symbol in current_batch:
                file_path = OFFLINE_DATA_DIR / "histories" / f"{_safe_symbol(symbol)}.csv.gz"
                try:
                    frame = pd.read_csv(file_path, index_col=0, parse_dates=True, compression="gzip")
                    cleaned = clean_history(frame)
                    if len(cleaned) >= HISTORY_WEAK_MIN_SESSIONS:
                        histories[symbol] = cleaned
                        attempted += 1
                    else:
                        failed_tickers.append(symbol)
                except (OSError, ValueError, pd.errors.ParserError):
                    failed_tickers.append(symbol)
        else:
            histories, failed_tickers, attempted = download_histories(current_batch)
        attempted_total += attempted
        histories_total += len(histories)
        total_failed += len(failed_tickers)
        LOG.info("Lot %d/%d : %d téléchargements tentés, %d historiques valides, %d échecs (non rejoués)", batch_no, total_batches, attempted, len(histories), len(failed_tickers))
        history_items = list(histories.items())
        for history_index, (ticker, h) in enumerate(history_items):
            if DEADLINE and time.monotonic() >= DEADLINE:
                LOG.warning("Deadline atteinte pendant l'analyse du lot %d/%d", batch_no, total_batches)
                break
            analysed_tickers.add(ticker)
            is_incomplete = False
            if OFFLINE_DATA_DIR is not None:
                meta_item = OFFLINE_METADATA.get(ticker, {}) or {}
                is_incomplete = bool(meta_item.get("incomplete", False))
            else:
                is_incomplete = bool(incomplete_map.get(ticker))
            if is_incomplete:
                incomplete_processed += 1
            if _history_is_stale(h):
                count("history_stale")
                remember_rejection(rejected_this_run, ticker, "history_stale")
                continue
            ind = indicators(h)
            if not ind:
                count("no_indicators")
                remember_rejection(rejected_this_run, ticker, "no_indicators")
                continue
            drop = detect_drop(h)
            if drop:
                count("drop_detected")
                drop_target_pct, drop_stop_pct = resolve_targets(ind)
                drop_news_items = OFFLINE_METADATA.get(ticker, {}).get("news", []) if OFFLINE_DATA_DIR is not None else []
                drop_news = news_sentiment(drop_news_items)
                drop_boot = chute_probability(h, drop_stop_pct, seed=SIM_SEED, news_score=drop_news["score"])
                drop_horizons = chute_probability_horizons(h, drop_stop_pct, seed=SIM_SEED, news_score=drop_news["score"]) if drop_boot else None
                if drop_boot:
                    drop_target_pct = drop_boot["target_pct"]
                drop_exit_price = ind["price"] * (1 + drop_target_pct / 100)
                drop_net, drop_net_pct = net_gain(ind["price"] * 1.01, drop_exit_price, quantity_for(ind["price"]))
                drop_candidates.append({
                    "ticker": ticker,
                    "price": ind["price"],
                    "atr_pct": ind["atr_pct"],
                    "rsi": ind["rsi"],
                    "trend": bool(ind.get("trend", False)),
                    "target_pct": drop_target_pct,
                    "stop_pct": drop_stop_pct,
                    "exit_price": drop_exit_price,
                    "max_entry": ind["price"] * 1.01,
                    "net_gain": drop_net,
                    "net_pct": drop_net_pct,
                    "p_win": drop_boot["p_win"] if drop_boot else None,
                    "p_low": drop_boot["p_low"] if drop_boot else None,
                    "p_win_horizons": drop_horizons,
                    "news_score": drop_news["score"],
                    "news_articles": int(drop_news["articles"]),
                    "last_date": ind.get("last_date", now().strftime("%Y-%m-%d")),
                    "incomplete": is_incomplete,
                    "weak_history": bool(ind.get("weak_history")),
                    "history_sessions": int(ind.get("history_sessions", 0)),
                    **drop,
                })
            # Audit 2.0 : gain net potentiel atteignable avec la cible dérivée de l'ATR, avant tout filtre.
            potential_target_pct, _potential_stop_pct = resolve_targets(ind)
            potential_exit = ind["price"] * (1 + potential_target_pct / 100)
            potential_net, potential_net_pct = net_gain(ind["price"], potential_exit, quantity_for(ind["price"]))
            if math.isfinite(potential_net):
                potential_net_gains.append(float(potential_net))
                if potential_net > 0 and potential_net_pct >= CFG.min_net_gain_pct:
                    count("net_gain_feasible")
            tech_score, tech_reasons = technical_score(ind)
            if tech_score < CFG.score_min:
                count("below_technical_score")
                remember_rejection(rejected_this_run, ticker, "below_technical_score")
                continue
            target_pct, stop_pct = resolve_targets(ind)
            news_items = OFFLINE_METADATA.get(ticker, {}).get("news", []) if OFFLINE_DATA_DIR is not None else []
            news = news_sentiment(news_items)
            boot = bootstrap_probability(h, target_pct, stop_pct, seed=SIM_SEED, news_score=news["score"])
            if not boot:
                count("no_bootstrap")
                remember_rejection(rejected_this_run, ticker, "no_bootstrap")
                continue
            p_min = derive_probability_min_for_score(target_pct, stop_pct, tech_score)
            if boot["p_win"] < p_min or boot["p_low"] < CFG.lower_bound_min:
                count("below_probability_or_lower_bound")
                remember_rejection(rejected_this_run, ticker, "below_probability_or_lower_bound")
                proximity = min(1.0, boot["p_win"] / max(0.01, p_min))
                near_misses_candidates.append({
                    "ticker": ticker,
                    "score": tech_score,
                    "p_win": round(boot["p_win"], 4),
                    "p_min": round(p_min, 4),
                    "p_low": round(boot["p_low"], 4),
                    "net_gain": None,
                    "min_net_gain_pct": CFG.min_net_gain_pct,
                    "proximity": round(proximity, 3),
                    "reason": "probability",
                    "weak_history": bool(ind.get("weak_history")),
                })
                continue
            count("passed_probability")
            fund_score = None
            fund_reasons = []
            info = {}
            if CFG.fundamental_local:
                try:
                    info = get_fundamental_info(ticker)
                    fund_score, fund_reasons = fundamental_score(info)
                except Exception as exc:
                    LOG.debug("Info KO %s : %s", ticker, type(exc).__name__)
                    errors["info_error"] = errors.get("info_error", 0) + 1
            else:
                try:
                    info = get_fundamental_info(ticker)
                except Exception:
                    pass
            combined = combine_score(tech_score, fund_score)
            price = ind["price"]
            max_entry = price * 1.01
            exit_price = price * (1 + target_pct / 100)
            qty = quantity_for(price)
            # Gain net vérifié au prix d'achat maximal (prix courant + 1 %), le plus défavorable.
            net, net_pct = net_gain(max_entry, exit_price, qty)
            if not math.isfinite(net) or net <= 0 or net_pct < CFG.min_net_gain_pct:
                count("below_min_net_gain")
                remember_rejection(rejected_this_run, ticker, "below_min_net_gain")
                proximity = min(1.0, max(0.0, net_pct / CFG.min_net_gain_pct)) if math.isfinite(net_pct) and CFG.min_net_gain_pct > 0 else 0.0
                near_misses_candidates.append({
                    "ticker": ticker,
                    "score": combined,
                    "p_win": round(boot["p_win"], 4),
                    "p_min": round(p_min, 4),
                    "p_low": round(boot["p_low"], 4),
                    "net_gain": round(net, 2) if math.isfinite(net) else None,
                    "net_pct": round(net_pct, 2) if math.isfinite(net_pct) else None,
                    "min_net_gain_pct": CFG.min_net_gain_pct,
                    "proximity": round(proximity, 3),
                    "reason": "net_gain",
                    "weak_history": bool(ind.get("weak_history")),
                })
                continue
            name = info.get("longName") or info.get("shortName") or ticker
            isin = info.get("isin") or ""
            if not extra_sources._valid_isin(isin):
                isin = resolve_isin_chain(ticker, name, info)[0] or ""
            summary = info.get("longBusinessSummary") or ""
            scored.append({
                "ticker": ticker, "name": name, "isin": isin, "summary": summary,
                "country": info.get("country") or "", "sector": info.get("sector") or "",
                "industry": info.get("industry") or "", "city": info.get("city") or "",
                "website": info.get("website") or "",
                "price": price, "max_entry": max_entry, "exit_price": exit_price,
                "net_gain": net, "net_pct": net_pct, "rsi": ind["rsi"],
                "target_pct": target_pct, "stop_pct": stop_pct,
                "tech_score": tech_score, "fund_score": fund_score, "score": combined,
                "p_win": boot["p_win"], "p_low": boot["p_low"], "trials": boot["trials"], "p_min": p_min,
                "news_score": news["score"], "news_articles": int(news["articles"]),
                "reasons": tech_reasons + fund_reasons,
                "last_date": ind.get("last_date", now().strftime("%Y-%m-%d")),
                "incomplete": is_incomplete,
                "isin_missing": not bool(isin),
                "weak_history": bool(ind.get("weak_history")),
                "history_sessions": int(ind.get("history_sessions", 0)),
            })
    if not histories_total and not analysed_tickers:
        LOG.warning("Aucun historique valide analysé sur ce passage.")
    # Priorité à la chance de réussite ; le gain net départage les ex æquo.
    scored.sort(key=lambda c: (c["p_win"], c["net_gain"]), reverse=True)
    near_misses_candidates.sort(key=lambda c: c["proximity"], reverse=True)
    near_misses = near_misses_candidates[:10]
    folder = set()
    if not DRY_RUN:
        try:
            folder = load_exclusion_tickers()
        except ExclusionFolderError as exc:
            LOG.error("%s : aucune alerte envoyée sur ce run", exc)
            errors["exclusion_folder"] = 1
            folder = None
    alerts = []
    if folder is not None:
        for c in scored:
            if c["net_pct"] < CFG.min_net_gain_pct:
                continue
            if c["ticker"].upper() in folder:
                count("spam_filtered")
                continue
            try:
                company_info = get_fundamental_info(c["ticker"])
            except Exception:
                company_info = {}
            if not is_company_security(company_info):
                count("non_company_filtered")
                continue
            alerts.append(c)
    top_alerts = alerts[:1]
    if top_alerts:
        text = format_alerts(top_alerts)
        if not DRY_RUN:
            sent_ok = send_telegram(text, subject=None)
            if sent_ok:
                sent_at = now().isoformat()
                try:
                    from suivi import enregistrer_alerte
                    for c in top_alerts:
                        enregistrer_alerte({
                            "ticker": c["ticker"], "nom": c["name"],
                            "isin": c["isin"] or "Inconnu", "date_alerte": sent_at,
                            "prix_actuel": c["price"], "prix_cible": c["exit_price"],
                            "prix_stop": c["price"] * (1 - c["stop_pct"] / 100),
                            "prix_achat_max": c["max_entry"], "horizon": CFG.horizon,
                            "strategie": "explosif", "duree_estimee_seances": 15,
                            "p_win": c["p_win"], "p_low": c["p_low"],
                        })
                except Exception as exc:
                    LOG.exception("Alerte envoyée mais suivi non enregistré : %s", type(exc).__name__)
            else:
                LOG.error("Envoi Telegram échoué : alertes non mémorisées")
        else:
            LOG.info("[DRY-RUN] %d alerte(s) formatée(s) :\n%s", len(top_alerts), text[:1000])
    else:
        LOG.info("Aucune alerte retenue sur ce run.")
    # Chutes de prix : alerte dédiée, indépendante du score technique (une seule par run).
    # Même exigence que le funnel pépite : chance ≥ 60 % de gagner 10 % net après frais et
    # prélèvements (cible fixe), puis priorité à la chance de réussite, gain net en départage.
    drop_candidates.sort(key=lambda c: c["change_pct"])
    drop_alerts = []
    if folder is not None:
        for c in drop_candidates:
            if c["ticker"].upper() in folder:
                count("drop_spam_filtered")
                continue
            try:
                drop_company_info = get_fundamental_info(c["ticker"])
            except Exception:
                drop_company_info = {}
            if not is_company_security(drop_company_info):
                count("drop_non_company_filtered")
                continue
            if any(c["ticker"] == a["ticker"] for a in top_alerts):
                continue
            if c.get("p_win") is None or c["p_win"] < CFG.drop_win_probability - 1e-9:
                count("drop_below_probability")
                continue
            if c.get("net_pct") is None or not math.isfinite(c["net_pct"]) or c["net_pct"] < CFG.min_net_gain_pct - 1e-9:
                count("drop_below_net_gain")
                continue
            drop_alerts.append(c)
    drop_alerts.sort(key=lambda c: (c["p_win"], c.get("net_gain") or 0.0), reverse=True)
    top_drops = drop_alerts[:1]
    for d in top_drops:
        try:
            drop_info = get_fundamental_info(d["ticker"])
        except Exception:
            drop_info = {}
        d["name"] = drop_info.get("longName") or drop_info.get("shortName") or d["ticker"]
        d["isin"] = drop_info.get("isin") or ""
        if not extra_sources._valid_isin(d["isin"]):
            d["isin"] = resolve_isin_chain(d["ticker"], d["name"], drop_info)[0] or ""
        d["summary"] = drop_info.get("longBusinessSummary") or ""
        d["country"] = drop_info.get("country") or ""
        d["sector"] = drop_info.get("sector") or ""
        d["industry"] = drop_info.get("industry") or ""
        d["city"] = drop_info.get("city") or ""
        d["website"] = drop_info.get("website") or ""
        d["fundamentals"] = drop_info if isinstance(drop_info, dict) else {}
        d["isin_missing"] = not bool(d["isin"])
    if top_drops:
        drop_text = format_drop_alerts(top_drops)
        if not DRY_RUN:
            drop_sent = send_telegram(drop_text, subject=None)
            if drop_sent:
                drop_sent_at = now().isoformat()
                try:
                    from suivi import enregistrer_alerte
                    for d in top_drops:
                        enregistrer_alerte({
                            "ticker": d["ticker"], "nom": d["name"],
                            "isin": d["isin"] or "Inconnu", "date_alerte": drop_sent_at,
                            "prix_actuel": d["price"], "prix_cible": d["exit_price"],
                            "prix_stop": d["price"] * (1 - d["stop_pct"] / 100),
                            "prix_achat_max": d["max_entry"], "horizon": CFG.drop_horizon_sessions,
                            "strategie": "chute", "duree_estimee_seances": CFG.drop_horizon_sessions,
                            "p_win": d["p_win"], "p_low": d["p_low"],
                        })
                except Exception as exc:
                    LOG.exception("Alerte de chute envoyée mais suivi non enregistré : %s", type(exc).__name__)
            else:
                LOG.error("Envoi Telegram de la chute échoué : alerte non mémorisée")
        else:
            LOG.info("[DRY-RUN] %d chute(s) formatée(s) :\n%s", len(top_drops), drop_text[:1000])
    if not DRY_RUN:
        rejection_memory.update(rejected_this_run)
        save_rejection_memory(rejection_memory)
        if OFFLINE_DATA_DIR is None:
            save_scan_progress(state, next_cursor, [])
        try:
            from suivi import actualiser_suivi
            actualiser_suivi(offline_data_dir=OFFLINE_DATA_DIR, allow_yahoo=OFFLINE_DATA_DIR is None)
        except Exception as exc:
            LOG.exception("Actualisation suivi en échec : %s", type(exc).__name__)
        try:
            write_chosen_stocks_stats()
        except Exception as exc:
            LOG.exception("Statistiques actions choisies en échec : %s", type(exc).__name__)
    gains_sorted = sorted(potential_net_gains)
    median_gain = round(gains_sorted[int(round(0.5 * (len(gains_sorted) - 1)))], 2) if gains_sorted else None
    drops_public = []
    for d in drop_candidates[:10]:
        drop_info = OFFLINE_METADATA.get(d["ticker"], {}).get("fundamentals", {}) if OFFLINE_DATA_DIR is not None else {}
        drops_public.append({
            "ticker": d["ticker"],
            "nom": drop_info.get("longName") or drop_info.get("shortName") or d["ticker"],
            "debut": d["start_date"],
            "fin": d["end_date"],
            "prix_debut": round(d["start_price"], 3),
            "prix_fin": round(d["end_price"], 3),
            "baisse_pct": round(d["change_pct"], 2),
            "plus_haut": round(d["high_price"], 3),
            "recul_plus_haut_pct": round(d["from_high_pct"], 2),
        })
    alert_count = len(top_alerts) + len(top_drops)
    audit = {
        "funnel": {key: int(STATS.get(key, 0)) for key in ("history_stale", "no_indicators", "below_technical_score", "no_bootstrap", "below_probability_or_lower_bound", "passed_probability", "below_min_net_gain", "spam_filtered", "non_company_filtered", "drop_detected", "drop_spam_filtered", "drop_non_company_filtered", "drop_below_probability", "drop_below_net_gain")},
        "analysed_with_indicators": len(gains_sorted),
        "potential_net_gain_eur": {
            "min": round(gains_sorted[0], 2) if gains_sorted else None,
            "median": median_gain,
            "max": round(gains_sorted[-1], 2) if gains_sorted else None,
            "at_least_min_net_gain": int(STATS.get("net_gain_feasible", 0)),
            "min_net_gain_pct_required": CFG.min_net_gain_pct,
        },
        "chutes": {
            "fenetre_seances": CFG.drop_window_sessions,
            "baisse_min_pct": CFG.drop_min_pct,
            "horizon_seances": CFG.drop_horizon_sessions,
            "probabilite_cible": CFG.drop_win_probability,
            "gain_net_min_pct": CFG.min_net_gain_pct,
            "detectees": int(STATS.get("drop_detected", 0)),
            "produits_exclus": int(STATS.get("drop_non_company_filtered", 0)),
            "sous_probabilite": int(STATS.get("drop_below_probability", 0)),
            "sous_gain_net": int(STATS.get("drop_below_net_gain", 0)),
            "envoyees": len(top_drops),
            "top": drops_public,
        },
    }
    write_telemetry(attempted_total, histories_total, len(scored), alert_count, top_alerts, t0, errors, near_misses=near_misses, incomplete_processed=incomplete_processed, audit=audit)
    LOG.info("Progression : curseur %s/%s | %d échecs non rejoués | %d incomplets traités | %d near misses", (state.get("curseur", 0) if state else 0), (len(state.get("candidats", [])) if state else 0), total_failed, incomplete_processed, len(near_misses))
    LOG.info("=== Terminé en %.1f s | %d alertes ===", time.time() - t0, alert_count)
    return 0

def main():
    args = parse_args()
    if args.gui or (len(sys.argv) == 1 and not os.getenv("GITHUB_ACTIONS")):
        return launch_gui()
    return run_scan(args)

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        LOG.warning("Interrompu par l'utilisateur")
        sys.exit(130)