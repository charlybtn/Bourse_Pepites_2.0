# -*- coding: utf-8 -*-
"""Tests des corrections du 2026-12-24 issues du rapport DeepSeek : shards divergents, lecture différée, fusion de schémas."""
from __future__ import annotations

import base64
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

import agents_bourse as bp  # noqa: E402
import merge_universe  # noqa: E402
import persist_history  # noqa: E402
import suivi  # noqa: E402


class _RemoteResp:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload


def _write_shard(shards_dir, shard, generation_id, candidates):
    payload = {
        "version": 1,
        "generation_id": generation_id,
        "created_at": "2026-12-24T10:00:00+01:00",
        "updated_at": "2026-12-24T10:00:00+01:00",
        "shard": shard,
        "total_shards": 2,
        "bands": [[1.0, 2.0]],
        "discovery_status": "complete",
        "collection_complete": True,
        "candidates": list(candidates),
        "symbols": {
            ticker: {"isin": "", "rank": [0, 1000.0, 1e8], "isin_source": "test", "incomplete": False, "incomplete_reasons": [], "name": ticker.replace(".", " ")}
            for ticker in candidates
        },
        "incomplete_symbols": {},
        "diagnostics": {},
        "band_report": {"completed": [[1.0, 2.0]], "incomplete": [], "quotes": {}},
        "trash_updates": [],
        "isin_updates": [],
        "isin_lookup_updates": [],
    }
    (shards_dir / f"universe_shard_{shard}.json").write_text(json.dumps(payload), encoding="utf-8")


def test_merge_universe_keeps_divergent_generation_shards_and_marks_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(bp, "CACHE_FILE", tmp_path / "cache.sqlite3")
    bp.cache_connection().close()
    shards_dir = tmp_path / "shards"
    shards_dir.mkdir()
    out_dir = tmp_path / "out"
    _write_shard(shards_dir, 0, "GEN-A", ["AAA.PA"])
    _write_shard(shards_dir, 1, "GEN-B", ["BBB.PA"])
    result = merge_universe.merge(shards_dir, out_dir, expected_shards=2)
    assert result["ok"]
    universe = json.loads((out_dir / "universe.json").read_text(encoding="utf-8"))
    assert set(universe["candidates"]) == {"AAA.PA", "BBB.PA"}
    assert universe["discovery_status"] == "incomplete"
    assert universe["generation_conflict"] is True
    assert sorted(universe["generation_ids"]) == ["GEN-A", "GEN-B"]
    assert len(universe["divergent_shards"]) == 1
    assert result["manifest"]["discovery_status"] == "incomplete"
    assert result["manifest"]["generation_conflict"] is True


def test_deferred_read_uses_remote_when_local_file_is_missing(tmp_path, monkeypatch):
    suivi_file = tmp_path / "suivi.json"
    monkeypatch.setattr(suivi, "DATA_FILE", suivi_file)
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_WRITE_DEFER", "1")
    remote = {
        "alertes": [{"ticker": "OLD.PA", "date_alerte": "2026-12-20T10:00:00+01:00", "statut": "achat"}],
        "maj": "2026-12-20T10:00:00+01:00",
    }
    resp = _RemoteResp({"sha": "abc", "content": base64.b64encode(json.dumps(remote).encode()).decode()})
    remote_reads = []
    monkeypatch.setattr(suivi.requests, "get", lambda *a, **k: remote_reads.append(1) or resp)
    monkeypatch.setattr(suivi.requests, "put", lambda *a, **k: pytest.fail("écriture GitHub interdite en différé"))
    assert not suivi_file.exists()
    suivi.enregistrer_alerte({"ticker": "NEW.PA", "date_alerte": "2026-12-24T10:00:00+01:00", "prix_alerte": 10.0})
    assert len(remote_reads) == 1
    saved = json.loads(suivi_file.read_text(encoding="utf-8"))
    assert {a["ticker"] for a in saved["alertes"]} == {"OLD.PA", "NEW.PA"}


def test_merge_missing_rows_warns_on_divergent_schema(tmp_path, capsys):
    base = tmp_path / "base.sqlite3"
    other = tmp_path / "other.sqlite3"
    conn = sqlite3.connect(base)
    conn.execute("CREATE TABLE histories(ticker TEXT PRIMARY KEY, fetched_at REAL, payload BLOB)")
    conn.execute("INSERT INTO histories VALUES('AAA.PA', 1.0, x'00')")
    conn.commit()
    conn.close()
    conn = sqlite3.connect(other)
    conn.execute("CREATE TABLE histories(ticker TEXT PRIMARY KEY, fetched_at REAL, payload BLOB, extra TEXT)")
    conn.execute("INSERT INTO histories VALUES('BBB.PA', 2.0, x'00', 'x')")
    conn.commit()
    conn.close()
    merged = persist_history._merge_missing_rows(base, other)
    assert merged == {}
    err = capsys.readouterr().err
    assert "Fusion partielle" in err
    assert "histories" in err
    assert "extra" in err


def test_probability_tiers_rule_is_pinned_in_source():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "PROBABILITY_SCORE_TIERS" in source
    assert "def derive_probability_min_for_score(" in source
