# -*- coding: utf-8 -*-
"""Suivi des alertes affichées dans le tableau de bord Pépites."""
from __future__ import annotations

import base64
import json
import logging
import os
import pickle
import re
import sqlite3
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import pandas as pd

PARIS = ZoneInfo("Europe/Paris")
ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "suivi.json"
BUDGET = float(os.getenv("BUDGET_PAR_TRADE", "250"))
HORIZON = int(os.getenv("HORIZON", "30"))
HISTORIQUE_CONTEXTE_SEANCES = 20
LOG = logging.getLogger("suivi")


def _now():
    return datetime.now(PARIS)


def _write_deferred():
    return os.getenv("GITHUB_WRITE_DEFER", "0").strip().lower() in {"1", "true", "oui", "yes", "on"}


def _lire_local():
    """Lit suivi.json local. Retourne (données ou None, fichier corrompu ?)."""
    if not DATA_FILE.exists():
        return None, False
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("alertes"), list):
            return data, False
        raise ValueError("structure invalide")
    except Exception:
        backup = DATA_FILE.with_name(DATA_FILE.name + ".corrompu")
        try:
            DATA_FILE.replace(backup)
            LOG.error("suivi.json local illisible : copie conservée dans %s", backup.name)
        except OSError:
            LOG.error("suivi.json local illisible et copie impossible")
        return None, True


def _read():
    local_data, corrupt = _lire_local()
    data = local_data if local_data is not None else {"alertes": [], "maj": _now().isoformat()}

    sha = None
    if _write_deferred() and local_data is not None:
        # En écriture différée, le fichier local fait foi : relire GitHub écraserait
        # les ajouts faits plus tôt dans le même run. S'il est absent (ou corrompu),
        # la lecture distante reste autorisée (le mode différé ne bloque que l'écriture).
        return data, sha
    token = os.getenv("GITHUB_TOKEN")
    repo = os.getenv("GITHUB_REPOSITORY")
    if token and repo:
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        url = f"https://api.github.com/repos/{repo}/contents/suivi.json"
        try:
            r = requests.get(url, headers=headers, timeout=10)
            if r.status_code == 200:
                j = r.json()
                sha = j.get("sha")
                remote_content = base64.b64decode(j["content"]).decode("utf-8")
                remote_data = json.loads(remote_content)
                if isinstance(remote_data, dict) and isinstance(remote_data.get("alertes"), list):
                    data = remote_data
        except Exception:
            if corrupt:
                LOG.error("suivi.json distant illisible après fichier local corrompu : relecture impossible")
            pass
    if corrupt and not data.get("alertes"):
        LOG.warning("suivi.json repart des données distantes ou vides après corruption locale")
    return data, sha


def _write(data, sha, message):
    payload = json.dumps(data, ensure_ascii=False, indent=1)
    try:
        tmp = DATA_FILE.with_name(DATA_FILE.name + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, DATA_FILE)
    except OSError as exc:
        LOG.error("Écriture locale de suivi.json impossible : %s", type(exc).__name__)
        return False
    # Règle 2.0 : en écriture différée, suivi.json est commité par l'étape Git du workflow scan.
    if _write_deferred():
        return True
    token = os.getenv("GITHUB_TOKEN")
    repo = os.getenv("GITHUB_REPOSITORY")
    if not token or not repo:
        return True
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    url = f"https://api.github.com/repos/{repo}/contents/suivi.json"
    content_b64 = base64.b64encode(DATA_FILE.read_bytes()).decode("utf-8")
    payload = {"message": message, "content": content_b64, "branch": os.getenv("GITHUB_REF_NAME", "main")}
    if sha:
        payload["sha"] = sha
    try:
        response = requests.put(url, headers=headers, json=payload, timeout=20)
        if response.status_code not in (200, 201):
            LOG.error(
                "Écriture GitHub de suivi.json refusée : HTTP %s — %s",
                response.status_code, response.text[:300],
            )
            return False
        return True
    except requests.RequestException as exc:
        LOG.error("Écriture GitHub de suivi.json impossible : %s", type(exc).__name__)
        return False


def enregistrer_alerte(alerte):
    data, sha = _read()
    ticker = alerte.get("ticker")
    if not ticker:
        return

    prix_actuel = alerte.get("prix_actuel", alerte.get("prix_alerte", 0))
    quantite = int(BUDGET // prix_actuel) if prix_actuel > 0 else 0

    nouvelle = {
        "ticker": ticker,
        "nom": alerte.get("nom", ticker),
        "isin": alerte.get("isin", "Inconnu"),
        "date_alerte": alerte.get("date_alerte", _now().isoformat()),
        "prix_alerte": prix_actuel,
        "prix_cible": alerte.get("prix_cible", prix_actuel * 1.2),
        "prix_stop": alerte.get("prix_stop"),
        "quantite": quantite,
        "horizon": alerte.get("horizon", HORIZON),
        "strategie": alerte.get("strategie", "explosif"),
        "prix_achat_max": alerte.get("prix_achat_max", prix_actuel * 1.01),
        "duree_estimee_seances": alerte.get("duree_estimee_seances", 15),
        "prix_actuel": prix_actuel,
        "seances": 0,
        "statut": "achat",
        "historique": [],
        "p_win": alerte.get("p_win"),
        "p_low": alerte.get("p_low"),
    }

    cle = (ticker, nouvelle["date_alerte"])
    existantes = [
        a for a in data.get("alertes", [])
        if (a.get("ticker"), a.get("date_alerte")) != cle
    ]
    existantes.insert(0, nouvelle)
    data["alertes"] = existantes
    data["maj"] = _now().isoformat()
    if not _write(data, sha, f"Suivi : ajout alerte {ticker}"):
        LOG.error("Alerte %s non enregistrée dans suivi.json", ticker)


def enregistrer_collecte(timestamp=None):
    data, sha = _read()
    data["collecte_maj"] = timestamp or _now().isoformat()
    _write(data, sha, "Suivi : horodatage de la collecte marché")


def _safe_symbol(symbol):
    return re.sub(r"[^A-Za-z0-9._=^+-]", "_", symbol)


def _history_for_ticker(ticker, offline_data_dir, cache_db):
    if offline_data_dir is not None:
        for subdir in ("histories", "chosen"):
            path = offline_data_dir / subdir / f"{_safe_symbol(ticker)}.csv.gz"
            if not path.is_file():
                continue
            try:
                return pd.read_csv(path, index_col=0, parse_dates=True, compression="gzip")
            except Exception:
                continue
        return None
    if cache_db is not None and cache_db.exists():
        try:
            conn = sqlite3.connect(cache_db, timeout=20)
            try:
                row = conn.execute("SELECT payload FROM histories WHERE ticker=?", (ticker,)).fetchone()
            finally:
                conn.close()
            return pickle.loads(row[0]) if row else None
        except Exception:
            return None
    return None


def _alerte_datetime(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=PARIS)
    return moment.astimezone(PARIS)


def _seance_apres_alerte(date_str, alerte_dt):
    """Vrai si la séance est postérieure à l'heure d'alerte (clôture Paris 17:30)."""
    if alerte_dt is None:
        return True
    jour_alerte = alerte_dt.date().isoformat()
    jour_seance = str(date_str)[:10]
    if jour_seance > jour_alerte:
        return True
    if jour_seance < jour_alerte:
        return False
    return alerte_dt.time() < dtime(17, 30)


def actualiser_suivi(
    offline_data_dir: Path | None = None,
    cache_db: Path | None = None,
    allow_yahoo: bool = False,
):
    data, sha = _read()
    alertes = data.get("alertes", [])
    if not alertes:
        return
    tickers = list(dict.fromkeys(
        str(a.get("ticker", "")) for a in alertes
        if a.get("statut") in {"achat", "en_cours"} and a.get("ticker")
    ))
    changed = False

    for alert in alertes:
        if alert.get("statut") not in {"achat", "en_cours"}:
            continue
        ticker = str(alert.get("ticker", ""))
        frame = _history_for_ticker(ticker, offline_data_dir, cache_db)
        if frame is None and allow_yahoo:
            try:
                import yfinance as yf
                raw = yf.Ticker(ticker).history(period="5d", interval="1d", auto_adjust=True)
                frame = raw if raw is not None and not raw.empty else None
            except Exception:
                frame = None
        if frame is None or frame.empty or "Close" not in frame.columns:
            continue
        close_series = frame["Close"].dropna().tail(HISTORIQUE_CONTEXTE_SEANCES + 5)
        if close_series.empty:
            continue
        close_rows = []
        for dt, val in close_series.items():
            date_value = pd.Timestamp(dt)
            close_rows.append((date_value.date().isoformat(), round(float(val), 3)))

        alert_day = str(alert.get("date_alerte", ""))[:10]
        session_rows = alert.setdefault("historique", [])
        if alert_day:
            contexte = [row for row in session_rows if str(row[0]) < alert_day]
            apres = [row for row in session_rows if str(row[0]) >= alert_day]
            known_context = {row[0] for row in contexte}
            for date_str, val in close_rows:
                if date_str < alert_day and date_str not in known_context:
                    contexte.append([date_str, val])
                    known_context.add(date_str)
            contexte.sort(key=lambda x: x[0])
            session_rows[:] = contexte[-HISTORIQUE_CONTEXTE_SEANCES:] + apres
        else:
            session_rows.sort(key=lambda x: x[0])
        known_dates = {row[0] for row in session_rows}
        for date_str, val in close_rows:
            if alert_day and date_str < alert_day:
                continue
            if date_str not in known_dates:
                session_rows.append([date_str, val])
                known_dates.add(date_str)
        seances = int(alert.get("seances", 0))
        if session_rows:
            session_rows.sort(key=lambda x: x[0])
            alert["prix_actuel"] = session_rows[-1][1]
            alerte_dt = _alerte_datetime(alert.get("date_alerte"))
            seances = sum(1 for row in session_rows if _seance_apres_alerte(row[0], alerte_dt))
            alert["seances"] = seances

        current_price = float(alert["prix_actuel"])
        target = float(alert.get("prix_cible", current_price * 1.2))
        close_date = session_rows[-1][0] if session_rows else _now().date().isoformat()
        stop = alert.get("prix_stop")
        if stop is not None and current_price <= float(stop):
            alert.update(statut="stop_atteint", prix_cloture=current_price, date_cloture=close_date)
        elif current_price >= target:
            alert.update(statut="objectif_atteint", prix_cloture=current_price, date_cloture=close_date)
        elif seances >= int(alert.get("horizon", HORIZON)):
            alert.update(statut="delai_depasse", prix_cloture=current_price, date_cloture=close_date)
        changed = True

    if changed:
        data["maj"] = _now().isoformat()
        if not _write(data, sha, "Suivi : mise à jour des cours depuis mémoire locale"):
            LOG.error("Mise à jour de suivi.json non enregistrée")