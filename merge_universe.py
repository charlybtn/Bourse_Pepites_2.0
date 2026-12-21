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
import argparse, json, logging, re, sqlite3, sys, time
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
    applied = {"trash": 0, "isin": 0, "isin_lookup": 0}
    try:
        if trash_rows:
            conn.executemany(
                "INSERT INTO trash_memory(ticker,rejected_at,expires_at,reason,isin) VALUES(?,?,?,?,?) "
                "ON CONFLICT(ticker) DO UPDATE SET rejected_at=excluded.rejected_at, "
                "expires_at=excluded.expires_at, reason=excluded.reason, isin=excluded.isin "
                "WHERE excluded.rejected_at >= trash_memory.rejected_at",
                [(str(r[0]).upper(), float(r[3]), float(r[4]), str(r[1])[:160], str(r[2] or "")) for r in trash_rows],
            )
            applied["trash"] = len(trash_rows)
        if isin_rows:
            conn.executemany(
                "INSERT INTO isin_registry(ticker,isin,source,verified_at) VALUES(?,?,?,?) "
                "ON CONFLICT(ticker) DO UPDATE SET isin=excluded.isin, source=excluded.source, "
                "verified_at=excluded.verified_at WHERE excluded.verified_at >= isin_registry.verified_at",
                [(str(r[0]).upper(), str(r[1]).upper(), str(r[2]), float(r[3])) for r in isin_rows],
            )
            applied["isin"] = len(isin_rows)
        if lookup_rows:
            conn.executemany(
                "INSERT INTO isin_lookup_cache(ticker,exchange,isin,status,expires_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(ticker,exchange) DO UPDATE SET isin=excluded.isin, status=excluded.status, "
                "expires_at=excluded.expires_at WHERE excluded.expires_at >= isin_lookup_cache.expires_at",
                [(str(r[0]).upper(), str(r[1]).upper(), str(r[2] or ""), str(r[3]), float(r[4])) for r in lookup_rows],
            )
            applied["isin_lookup"] = len(lookup_rows)
        conn.commit()
    except sqlite3.Error as exc:
        LOG.warning("Application des mises à jour shard en échec : %s", exc)
    return applied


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
    if len(generation_ids) > 1:
        LOG.warning("Plusieurs generation_id détectés : %s — on garde le plus fréquent", generation_ids)
        from collections import Counter
        generation_ids_by_freq = Counter(str(p.get("generation_id")) for _, p in shard_payloads)
        dominant_gen = generation_ids_by_freq.most_common(1)[0][0]
        shard_payloads = [(i, p) for i, p in shard_payloads if str(p.get("generation_id")) == dominant_gen]
        generation_id = dominant_gen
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

    # 4) Bande report fusionné
    merged_band_report = {"completed": [], "incomplete": [], "quotes": {}}
    for _, payload in shard_payloads:
        br = payload.get("band_report") or {}
        merged_band_report["completed"].extend(br.get("completed") or [])
        merged_band_report["incomplete"].extend(br.get("incomplete") or [])
        merged_band_report["quotes"].update(br.get("quotes") or {})

    # 5) Statut global : complete si tous les shards sont complete et qu'aucun n'est manquant
    all_shards_complete = all(p.get("collection_complete") for _, p in shard_payloads)
    status = "complete" if (all_shards_complete and not missing) else "incomplete"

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
        "completed_bands": merged_band_report["completed"],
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