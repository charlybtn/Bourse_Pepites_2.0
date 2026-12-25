#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fusion des 12 shards de découverte en un universe.json unique.

Chaque shard de découverte écrit universe_shard_N.json avec :
  - candidates, symbols, incomplete_symbols, diagnostics, band_report
  - trash_updates, isin_updates, isin_lookup_updates (pas d'écriture SQLite côté shard)

Ce script :
  1. Lit les 12 fichiers.
  2. Vérifie l'unicité de generation_id.
  3. Applique les mises à jour trash/isin/isin_lookup dans SQLite (base discovery restaurée au préalable par le workflow).
  4. Fusionne et déduplique candidats + symbols + incomplete_symbols (ISIN puis nom normalisé).
  5. Additionne les compteurs diagnostics.
  6. Écrit universe.json (structure identique à build_universe_payload) et universe_manifest.json.
"""
from __future__ import annotations
import argparse, json, logging, os, re, sqlite3, sys, time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agents_bourse as bp  # noqa: E402

LOG = logging.getLogger("merge_universe")
logging.basicConfig(level="INFO", format="%(asctime)s [%(levelname)s] %(message)s")


def _read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _apply_shard_updates(conn, trash_rows, isin_rows, lookup_rows):
    """Applique les mises à jour SQLite en une seule transaction. En cas d'erreur,
    tout est annulé (rollback) et l'erreur est relancée pour arrêter la fusion."""
    applied = {"trash": 0, "isin": 0, "isin_lookup": 0}
    try:
        if trash_rows:
            cursor = conn.executemany(
                "INSERT INTO trash_memory(ticker,rejected_at,expires_at,reason,isin) VALUES(?,?,?,?,?) "
                "ON CONFLICT(ticker) DO UPDATE SET rejected_at=excluded.rejected_at, "
                "expires_at=excluded.expires_at, reason=excluded.reason, isin=excluded.isin "
                "WHERE excluded.rejected_at >= trash_memory.rejected_at",
                [(str(r[0]).upper(), float(r[3]), float(r[4]), str(r[1])[:160], str(r[2] or "")) for r in trash_rows],
            )
            applied["trash"] = max(0, int(cursor.rowcount or 0))
        if isin_rows:
            cursor = conn.executemany(
                "INSERT INTO isin_registry(ticker,isin,source,verified_at) VALUES(?,?,?,?) "
                "ON CONFLICT(ticker) DO UPDATE SET isin=excluded.isin, source=excluded.source, "
                "verified_at=excluded.verified_at WHERE excluded.verified_at >= isin_registry.verified_at",
                [(str(r[0]).upper(), str(r[1]).upper(), str(r[2]), float(r[3])) for r in isin_rows],
            )
            applied["isin"] = max(0, int(cursor.rowcount or 0))
        if lookup_rows:
            cursor = conn.executemany(
                "INSERT INTO isin_lookup_cache(ticker,exchange,isin,status,expires_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(ticker,exchange) DO UPDATE SET isin=excluded.isin, status=excluded.status, "
                "expires_at=excluded.expires_at WHERE excluded.expires_at >= isin_lookup_cache.expires_at",
                [(str(r[0]).upper(), str(r[1]).upper(), str(r[2] or ""), str(r[3]), float(r[4])) for r in lookup_rows],
            )
            applied["isin_lookup"] = max(0, int(cursor.rowcount or 0))
        conn.commit()
    except (sqlite3.Error, TypeError, ValueError) as exc:
        conn.rollback()
        LOG.error("Application des mises à jour shard en échec, transaction annulée : %s", exc)
        raise
    return applied


def _euronext_discovery_enabled():
    return os.getenv("EURONEXT_DECOUVERTE", "0").strip().lower() in {"1", "true", "oui", "yes", "on"}

def _add_euronext_discovery(merged_symbols, diagnostics):
    """Ajoute à l'univers les actions des marchés réglementés Euronext absentes du screener Yahoo.
    Mêmes seuils que l'entonnoir (EUR, prix, liquidité). Capitalisation inconnue :
    le titre est accepté en incomplete. Activé par EURONEXT_DECOUVERTE=1 dans le workflow."""
    stats = {"received": 0, "added": 0, "skipped_known": 0, "skipped_trash": 0, "rejected_currency": 0, "rejected_price": 0, "rejected_liquidity": 0, "unknown_liquidity": 0}
    if not _euronext_discovery_enabled():
        return stats
    try:
        instruments = bp.extra_sources.fetch_euronext_instruments()
    except Exception as exc:
        LOG.warning("Liste Euronext indisponible pour la découverte (%s)", type(exc).__name__)
        return stats
    try:
        active_trash = bp._active_trash_tickers()
    except Exception:
        active_trash = set()
    cfg = bp.CFG
    known_isins = {str(meta.get("isin") or "").upper() for meta in merged_symbols.values() if str(meta.get("isin") or "").strip()}
    added_rows = []
    for inst in instruments:
        stats["received"] += 1
        ticker = str(inst.get("ticker") or "").upper()
        isin = str(inst.get("isin") or "").upper()
        if not ticker or not isin or ticker in merged_symbols or isin in known_isins:
            stats["skipped_known"] += 1
            continue
        if ticker in active_trash:
            stats["skipped_trash"] += 1
            continue
        if str(inst.get("currency") or "").upper() != "EUR":
            stats["rejected_currency"] += 1
            continue
        price = inst.get("price")
        if price is not None and not (cfg.price_min <= price <= cfg.price_max):
            stats["rejected_price"] += 1
            continue
        turnover = inst.get("turnover")
        if turnover is not None and turnover < cfg.prefilter_daily_value:
            stats["rejected_liquidity"] += 1
            continue
        reasons = []
        if price is None:
            reasons.append("prix_inconnu")
        if turnover is None:
            reasons.append("liquidite_inconnue")
            stats["unknown_liquidity"] += 1
        reasons.append("capitalisation_inconnue")
        merged_symbols[ticker] = {
            "isin": isin,
            "rank": [0, float(turnover or 0.0), 0.0],
            "isin_source": "euronext",
            "incomplete": True,
            "incomplete_reasons": reasons,
            "name": str(inst.get("name") or ""),
            "source": "euronext",
        }
        known_isins.add(isin)
        added_rows.append((ticker, isin))
        stats["added"] += 1
    if added_rows:
        conn = bp.cache_connection()
        try:
            now_ts = time.time()
            conn.executemany(
                "INSERT INTO isin_registry(ticker,isin,source,verified_at) VALUES(?,?,?,?) "
                "ON CONFLICT(ticker) DO UPDATE SET isin=excluded.isin, source=excluded.source, verified_at=excluded.verified_at "
                "WHERE excluded.verified_at >= isin_registry.verified_at",
                [(ticker, isin, "euronext", now_ts) for ticker, isin in added_rows],
            )
            conn.commit()
        except sqlite3.Error as exc:
            LOG.warning("ISIN Euronext non enregistrés : %s", exc)
        finally:
            conn.close()
    diagnostics["euronext_received"] = stats["received"]
    diagnostics["euronext_added"] = stats["added"]
    diagnostics["euronext_skipped_known"] = stats["skipped_known"]
    diagnostics["euronext_skipped_trash"] = stats["skipped_trash"]
    diagnostics["euronext_rejected_price"] = stats["rejected_price"]
    diagnostics["euronext_rejected_liquidity"] = stats["rejected_liquidity"]
    diagnostics["euronext_unknown_liquidity"] = stats["unknown_liquidity"]
    LOG.info("Découverte Euronext : %d actions lues, %d titre(s) ajouté(s) hors Yahoo, %d déjà connus, %d en poubelle, %d rejeté(s) prix, %d rejeté(s) liquidité", stats["received"], stats["added"], stats["skipped_known"], stats["skipped_trash"], stats["rejected_price"], stats["rejected_liquidity"])
    return stats

def merge(shards_dir, output_dir, expected_shards=12):
    shards_dir, output_dir = Path(shards_dir), Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    shard_payloads = []
    missing = []
    for i in range(expected_shards):
        payload = _read_json(shards_dir / f"universe_shard_{i}.json", None)
        if not isinstance(payload, dict) or not payload.get("generation_id"):
            missing.append(i)
            LOG.warning("Shard %d absent ou illisible : %s", i, shards_dir / f"universe_shard_{i}.json")
            continue
        shard_payloads.append((i, payload))

    if not shard_payloads:
        LOG.error("Aucun shard lisible dans %s", shards_dir)
        return {"ok": False, "reason": "aucun_shard", "missing": missing}

    generation_ids = sorted({str(p.get("generation_id")) for _, p in shard_payloads})
    generation_conflict = len(generation_ids) > 1
    divergent_shards = []
    if generation_conflict:
        # Règle 2026-12-24 : aucun shard divergent n'est écarté en silence.
        # Tous les shards sont fusionnés et le statut est forcé à incomplete.
        from collections import Counter
        generation_ids_by_freq = Counter(str(p.get("generation_id")) for _, p in shard_payloads)
        generation_id = generation_ids_by_freq.most_common(1)[0][0]
        divergent_shards = sorted(i for i, p in shard_payloads if str(p.get("generation_id")) != generation_id)
        LOG.warning("Plusieurs generation_id détectés : %s — shards divergents %s conservés, statut forcé à incomplete (génération retenue : %s)", generation_ids, divergent_shards, generation_id)
    else:
        generation_id = generation_ids[0]

    # 1) Application des mises à jour SQLite (trash, isin, isin_lookup)
    all_trash = []
    all_isin = []
    all_lookup = []
    for _, payload in shard_payloads:
        all_trash.extend(payload.get("trash_updates") or [])
        all_isin.extend(payload.get("isin_updates") or [])
        all_lookup.extend(payload.get("isin_lookup_updates") or [])
    conn = bp.cache_connection()
    try:
        applied = _apply_shard_updates(conn, all_trash, all_isin, all_lookup)
    except (sqlite3.Error, TypeError, ValueError) as exc:
        return {"ok": False, "reason": "maj_sqlite_echec", "detail": str(exc), "missing": missing}
    finally:
        conn.close()
    LOG.info("Mises à jour SQLite appliquées : trash=%d, isin=%d, isin_lookup=%d", applied["trash"], applied["isin"], applied["isin_lookup"])

    # 2) Fusion candidats + symbols + incomplete_symbols
    merged_symbols = {}
    for _, payload in shard_payloads:
        for sym, meta in (payload.get("symbols") or {}).items():
            sym_u = str(sym).upper()
            prev = merged_symbols.get(sym_u)
            if prev is None:
                merged_symbols[sym_u] = meta
            else:
                # Garde le meilleur rang
                prev_rank = tuple(prev.get("rank") or (0, 0.0, 0.0))
                new_rank = tuple(meta.get("rank") or (0, 0.0, 0.0))
                if new_rank > prev_rank:
                    merged_symbols[sym_u] = meta

    diagnostics = {}
    for _, payload in shard_payloads:
        for k, v in (payload.get("diagnostics") or {}).items():
            if isinstance(v, (int, float)):
                diagnostics[k] = diagnostics.get(k, 0) + v

    # 2 bis) Reprise des bandes en échec depuis le cache de la base de découverte (règle 2026-12-22).
    recovered_bands = []
    recovered_band_keys = set()
    recovered_symbols = 0
    current_complete_bands = set()
    incomplete_band_pairs = []
    for _, payload in shard_payloads:
        br = payload.get("band_report") or {}
        completed_pairs = {(float(b[0]), float(b[1])) for b in (br.get("completed") or [])}
        for band in payload.get("bands") or []:
            pair = (float(band[0]), float(band[1]))
            if payload.get("collection_complete") and pair in completed_pairs:
                current_complete_bands.add(pair)
            else:
                incomplete_band_pairs.append(pair)
    full_matrix = expected_shards == len(bp.DISCOVERY_BANDS)

    def _recover_band(pair):
        nonlocal recovered_symbols
        key = (round(pair[0], 4), round(pair[1], 4))
        if key in recovered_band_keys:
            return
        cached = bp.load_discovery_band_cache(pair[0], pair[1])
        if not cached:
            return
        added = 0
        for sym, meta in (cached.get("symbols") or {}).items():
            sym_u = str(sym).upper()
            if sym_u in merged_symbols:
                continue
            merged_symbols[sym_u] = meta
            added += 1
        recovered_band_keys.add(key)
        recovered_bands.append([pair[0], pair[1]])
        recovered_symbols += added
        LOG.warning("Bande %s-%s € en échec : %d titre(s) repris du dernier résultat complet (cache de découverte)", pair[0], pair[1], added)

    if full_matrix:
        for shard_index in missing:
            if 0 <= shard_index < len(bp.DISCOVERY_BANDS):
                _recover_band(tuple(bp.DISCOVERY_BANDS[shard_index]))
        for pair in incomplete_band_pairs:
            _recover_band(pair)

    # 2 ter) Découverte complémentaire Euronext (titres absents du screener Yahoo).
    euronext_stats = _add_euronext_discovery(merged_symbols, diagnostics)

    # 3) Déduplication (ISIN puis nom normalisé)
    kept = bp._dedupe_by_isin(merged_symbols, diagnostics)
    kept_set = set(kept)
    final_symbols = {s: merged_symbols[s] for s in kept_set}

    incomplete_symbols = {}
    for s in kept:
        meta = final_symbols.get(s) or {}
        if meta.get("incomplete"):
            incomplete_symbols[s] = list(meta.get("incomplete_reasons") or [])

    candidates = sorted(kept_set)

    # 3 bis) Enregistre le dernier résultat complet de chaque bande (reprise en cas d'échec au run suivant).
    if full_matrix:
        for _, payload in shard_payloads:
            if not payload.get("collection_complete"):
                continue
            completed_pairs = {(float(b[0]), float(b[1])) for b in ((payload.get("band_report") or {}).get("completed") or [])}
            payload_candidates = {str(s).upper() for s in (payload.get("candidates") or [])}
            payload_symbols = payload.get("symbols") or {}
            payload_incomplete = payload.get("incomplete_symbols") or {}
            for band in payload.get("bands") or []:
                pair = (float(band[0]), float(band[1]))
                if pair not in completed_pairs:
                    continue
                band_symbols = {s: meta for s, meta in payload_symbols.items() if str(s).upper() in payload_candidates}
                band_incomplete = {s: reasons for s, reasons in payload_incomplete.items() if str(s).upper() in band_symbols}
                if band_symbols:
                    bp.save_discovery_band_cache(pair[0], pair[1], band_symbols, band_incomplete)

    # 4) Bande report fusionné
    merged_band_report = {"completed": [], "incomplete": [], "quotes": {}}
    for _, payload in shard_payloads:
        br = payload.get("band_report") or {}
        merged_band_report["completed"].extend(br.get("completed") or [])
        merged_band_report["incomplete"].extend(br.get("incomplete") or [])
        merged_band_report["quotes"].update(br.get("quotes") or {})

    # 5) Statut global : complete si chaque bande est complète ce run ou reprise du cache récent
    if full_matrix:
        covered_bands = {(round(float(b[0]), 4), round(float(b[1]), 4)) for b in current_complete_bands} | recovered_band_keys
        all_bands_covered = all((round(float(b[0]), 4), round(float(b[1]), 4)) in covered_bands for b in bp.DISCOVERY_BANDS)
        status = "complete" if all_bands_covered else "incomplete"
    else:
        all_shards_complete = all(p.get("collection_complete") for _, p in shard_payloads)
        status = "complete" if (all_shards_complete and not missing) else "incomplete"
    if generation_conflict:
        status = "incomplete"

    # 6) Reconstruire les "memory" consolidés (pour import dans load_shard_universe)
    memory = {"trash": [], "isin": [], "isin_lookup": []}
    conn = bp.cache_connection()
    try:
        started_ts = 0.0
        memory["trash"] = [list(r) for r in conn.execute("SELECT ticker, reason, isin, rejected_at, expires_at FROM trash_memory").fetchall()]
        memory["isin"] = [list(r) for r in conn.execute("SELECT ticker, isin, source, verified_at FROM isin_registry").fetchall()]
        memory["isin_lookup"] = [list(r) for r in conn.execute("SELECT ticker, exchange, isin, status, expires_at FROM isin_lookup_cache WHERE expires_at > ?", (time.time(),)).fetchall()]
    finally:
        conn.close()

    created_at = min((str(p.get("created_at") or "") for _, p in shard_payloads), default=bp.now().isoformat())
    updated_at = max((str(p.get("updated_at") or "") for _, p in shard_payloads), default=bp.now().isoformat())

    universe_payload = {
        "version": 1,
        "generation_id": generation_id,
        "created_at": created_at,
        "updated_at": updated_at,
        "discovery_status": status,
        "collection_complete": status == "complete",
        "reused": False,
        "resume_count": 0,
        "total_bands": len(shard_payloads),
        "completed_bands": merged_band_report["completed"] + [list(b) for b in recovered_bands],
        "incomplete_bands": merged_band_report["incomplete"],
        "last_band": (merged_band_report["completed"] or [None])[-1],
        "partial_band": None,
        "last_offset_confirmed": 0,
        "pages_received": 0,
        "diagnostics": diagnostics,
        "candidates": candidates,
        "review": [],
        "review_reasons": {},
        "incomplete_symbols": incomplete_symbols,
        "memory": memory,
        "symbols": final_symbols,
        "shards_received": len(shard_payloads),
        "shards_expected": expected_shards,
        "shards_missing": missing,
        "generation_ids": generation_ids,
        "generation_conflict": generation_conflict,
        "divergent_shards": divergent_shards,
        "recovered_bands": recovered_bands,
        "recovered_symbols": recovered_symbols,
        "euronext_discovery": euronext_stats,
    }

    (output_dir / "universe.json").write_text(json.dumps(universe_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        "generation_id": generation_id,
        "created_at": created_at,
        "updated_at": updated_at,
        "discovery_status": status,
        "collection_complete": status == "complete",
        "shards_received": len(shard_payloads),
        "shards_expected": expected_shards,
        "shards_missing": missing,
        "generation_ids": generation_ids,
        "generation_conflict": generation_conflict,
        "divergent_shards": divergent_shards,
        "recovered_bands": recovered_bands,
        "recovered_symbols": recovered_symbols,
        "completed_bands": merged_band_report["completed"] + [list(b) for b in recovered_bands],
        "euronext_discovery": euronext_stats,
        "candidates_count": len(candidates),
        "incomplete_count": len(incomplete_symbols),
        "diagnostics": diagnostics,
        "applied_updates": applied,
        "duplicate_isin": diagnostics.get("duplicate_isin", 0),
        "duplicate_name": diagnostics.get("duplicate_name", 0),
        "trash_rows_in_db": len(memory["trash"]),
        "isin_rows_in_db": len(memory["isin"]),
    }
    (output_dir / "universe_manifest.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    LOG.info("Fusion univers : %d/%d shards reçus, %d candidats (dont %d incomplets), statut=%s, manquants=%s",
             len(shard_payloads), expected_shards, len(candidates), len(incomplete_symbols), status, missing)
    return {"ok": True, "manifest": summary}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("merge")
    m.add_argument("--shards-dir", required=True)
    m.add_argument("--output-dir", required=True)
    m.add_argument("--expected", type=int, default=12)
    args = parser.parse_args()

    if args.command == "merge":
        result = merge(args.shards_dir, args.output_dir, expected_shards=args.expected)
        if not result.get("ok"):
            return 1
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())