#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Reset complet de l'univers : poubelle, découverte, files de progression, et fichiers JSON de progression.

Conserve : histories, fundamentals, news, isin_registry (cache précieux).

Options :
  --delete-state-files : supprime aussi etat_scan_progression_shard*.json (local + GitHub) et memoire_rejets_24h.json.
"""
from __future__ import annotations
import argparse, json, logging, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agents_bourse as bp  # noqa: E402

LOG = logging.getLogger("reset_universe")
logging.basicConfig(level="INFO", format="%(asctime)s [%(levelname)s] %(message)s")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--delete-state-files", action="store_true",
                        help="Supprime aussi les etat_scan_progression_shard*.json et memoire_rejets_24h.json (local + GitHub)")
    args = parser.parse_args()

    result = bp.reset_universe_all(delete_state_files=args.delete_state_files)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())