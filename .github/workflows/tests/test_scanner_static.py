import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_scanner_parses():
    ast.parse((ROOT / "agents_bourse.py").read_text(encoding="utf-8"))


def test_manifest_keeps_both_pwa_icons():
    import json
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    paths = {item["src"] for item in manifest["icons"]}
    assert {"icon-192.png", "icon-512.png"} <= paths


def test_fundamental_cache_is_not_recursive():
    tree = ast.parse((ROOT / "agents_bourse.py").read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "get_fundamental_info")
    assert not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "get_fundamental_info" for n in ast.walk(fn))


def test_tax_rate_defaults_to_18_6_percent():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'TAUX_PRELEVEMENTS", 0.186' in source


def test_second_run_has_offline_data_mode():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "--offline-data-dir" in source
    assert "Mode strictement offline" in source


def test_news_sentiment_changes_bootstrap_drift():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "news_daily_drift" in source
    assert 'news_score=news["score"]' in source


def test_early_liquidity_prefilter_uses_numeric_thresholds():
    import sys
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    assert bp.CFG.prefilter_daily_value == 5000
    assert bp.CFG.min_daily_value == 5000
    assert not hasattr(bp.CFG, "min_market_cap")
    assert not hasattr(bp.CFG, "pea_filter")
    assert bp.CFG.max_spread_pct == 2.0
    assert bp.CFG.min_active_volume_ratio == 0.90
    assert bp.CFG.price_min == 1.0
    assert bp.CFG.price_max == 250.0


def test_dashboard_displays_collection_and_scan_dates():
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    assert "DATA.collecte_maj" in source
    assert "Dernier scan :" in source


def test_collection_timestamp_is_saved_even_without_alerts():
    source = (ROOT / "suivi.py").read_text(encoding="utf-8")
    assert 'data["collecte_maj"]' in source


def test_collector_checkpoints_and_uses_small_bounded_batches():
    source = (ROOT / "collect_market_data.py").read_text(encoding="utf-8")
    assert "batch_size = max(1, min(bp.CFG.batch_size, 50))" in source
    assert "export_cumulative_cache(output" in source
    assert "incomplete_symbols=incomplete_symbols" in source
    assert "history_volume_coverage" in source
    assert "bp.save_scan_progress(" in source
    assert "list(dict.fromkeys(failed))" in source
    assert "metadata_path.write_text" in source


def test_screener_applies_configured_universe_filters():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'quote_type_value != "EQUITY"' not in source
    assert 'currency_value != "EUR"' in source
    assert "market_cap < CFG.min_market_cap" not in source
    assert "spread > CFG.max_spread_pct" in source
    assert 'diagnostics["duplicate_isin"]' in source
    assert "history_volume_coverage" in source
    assert 'incomplete_reasons.append("type_inconnu")' in source
    assert 'incomplete_reasons.append("capitalisation_inconnue")' in source
    assert "pea_eligible" not in source
    assert "FILTRE_PEA" not in source


def test_currency_is_mandatory_eur():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'trash_updates[symbol] = ("devise_inconnue", "")' in source
    assert 'trash_updates[symbol] = ("devise_non_eur", "")' in source
    assert '"devise_inconnue": 7 * 86400' in source
    assert '"devise_non_eur": 7 * 86400' in source


def test_yfinance_is_pinned_to_a_known_compatible_minor_line():
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "yfinance==0.2.66" in requirements


def test_requirements_contains_pyarrow_and_curl_cffi():
    requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "pyarrow" in requirements
    assert "curl_cffi" in requirements


def test_exchange_query_values_are_valid_for_pinned_yfinance():
    import sys
    import pytest
    pytest.importorskip("yfinance")
    sys.path.insert(0, str(ROOT))
    from agents_bourse import EXCHANGES, EquityQuery
    EquityQuery("is-in", ["exchange", *EXCHANGES])
    assert {"FRA", "PAR", "AMS", "MIL", "LSE"} <= set(EXCHANGES)


def test_exchanges_list_restricted_to_primary_markets():
    import sys
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    assert len(bp.EXCHANGES) == 13
    for removed in ("BER", "DUS", "HAM", "MUN", "STU", "TAL", "AQS", "IOB", "LIT", "RIS"):
        assert removed not in bp.EXCHANGES, f"{removed} devrait être retiré"


def test_discovery_bands_cover_full_price_range():
    import sys
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    assert len(bp.DISCOVERY_BANDS) == 12
    assert bp.DISCOVERY_BANDS[0][0] == 1.0
    assert bp.DISCOVERY_BANDS[-1][1] == 250.0
    for i in range(len(bp.DISCOVERY_BANDS) - 1):
        assert bp.DISCOVERY_BANDS[i][1] == bp.DISCOVERY_BANDS[i + 1][0], f"Discontinuité entre {bp.DISCOVERY_BANDS[i]} et {bp.DISCOVERY_BANDS[i + 1]}"


def test_discovery_bands_for_shard_returns_exact_band():
    import sys
    import pytest
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    assert bp.discovery_bands_for_shard(0, 12) == [(1.0, 2.0)]
    assert bp.discovery_bands_for_shard(11, 12) == [(120.0, 250.0)]
    legacy = bp.discovery_bands_for_shard(0, 1)
    assert len(legacy) >= 1
    with pytest.raises(ValueError):
        bp.discovery_bands_for_shard(12, 12)
    with pytest.raises(ValueError):
        bp.discovery_bands_for_shard(0, 6)


def test_discover_universe_shard_functions_exist():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "def discover_universe_shard(" in source
    assert "def build_universe_shard_payload(" in source
    assert "def discovery_bands_for_shard(" in source
    assert "def _current_generation_id(" in source
    assert "def reset_universe_all(" in source
    assert "def github_delete(" in source


def test_screener_persist_false_returns_updates_in_globals():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "SCREENER_LAST_TRASH_UPDATES" in source
    assert "SCREENER_LAST_ISIN_UPDATES" in source
    assert "SCREENER_LAST_ISIN_LOOKUP_UPDATES" in source
    assert "def screener(bands=None, persist=True):" in source


def test_merge_universe_script_exists():
    assert (ROOT / "merge_universe.py").is_file()


def test_reset_universe_script_exists():
    assert (ROOT / "reset_universe.py").is_file()


def test_collector_advances_cursor_without_recounting_previous_batches():
    source = (ROOT / "collect_market_data.py").read_text(encoding="utf-8")
    assert "new_processed_in_batch = len(batch)" in source
    assert "new_processed_total += new_processed_in_batch" in source
    assert "cursor + new_processed_total" in source


def test_collector_has_parallel_discovery_writer():
    source = (ROOT / "collect_market_data.py").read_text(encoding="utf-8")
    assert "def _write_shard_discovery(" in source
    assert "universe_shard_{args.shard}.json" in source
    assert "universe_manifest_shard_{args.shard}.json" in source


def test_memory_workflow_is_manual_and_not_github_scheduled():
    source = (ROOT / ".github/workflows/bourse-pepites-memoire.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in source
    assert 'schedule:' not in source
    assert "timeout-minutes: 185" in source
    assert "--max-runtime 170" in source
    assert "matrix:" in source
    assert "shard: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]" in source
    assert "SHARD:" in source


def test_workflow_has_reset_all_input_and_job():
    source = (ROOT / ".github/workflows/bourse-pepites-memoire.yml").read_text(encoding="utf-8")
    assert "reset_all:" in source
    assert "inputs.reset_all == true" in source
    assert "reset-universe:" in source
    assert "python reset_universe.py --delete-state-files" in source


def test_workflow_discover_universe_is_matrix_12():
    source = (ROOT / ".github/workflows/bourse-pepites-memoire.yml").read_text(encoding="utf-8")
    assert source.count("shard: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]") == 2
    assert "--shard ${{ matrix.shard }} --total-shards 12" in source
    assert "UNIVERSE_GENERATION_ID: ${{ github.run_id }}" in source


def _bloc_python_conflit_suivi():
    source = (ROOT / ".github/workflows/bourse-pepites.yml").read_text(encoding="utf-8")
    etape = source.split("- name: Sauvegarder les fichiers de suivi", 1)[1]
    for bloc in etape.split("python - <<'PY'\n")[1:]:
        code = bloc.split("\n          PY\n", 1)[0]
        if "_stage(" in code:
            return "\n".join(
                ligne[10:] if ligne.startswith(" " * 10) else ligne
                for ligne in code.splitlines()
            )
    raise AssertionError("bloc python de resolution du conflit suivi.json introuvable")


def _git(cwd, *args):
    import subprocess
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _preparer_conflit_suivi(tmp_path, alertes_origine, alertes_scan):
    import json
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    base = {"alertes": [{"ticker": "GIL.DE"}], "maj": "2027-01-01T21:10:00+01:00", "collecte_maj": "2027-01-01T21:05:00+01:00"}
    (repo / "suivi.json").write_text(json.dumps(base, ensure_ascii=False, indent=1), encoding="utf-8")
    _git(repo, "add", "suivi.json")
    _git(repo, "commit", "-qm", "base")
    base_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()
    # Run 1 sur main : collecte_maj change (et eventuellement les alertes).
    run1 = dict(base, collecte_maj="2027-01-01T23:14:00+01:00")
    if alertes_origine is not None:
        run1["alertes"] = alertes_origine
    (repo / "suivi.json").write_text(json.dumps(run1, ensure_ascii=False, indent=1), encoding="utf-8")
    _git(repo, "commit", "-qam", "run 1")
    # Run 2 : branche depuis le commit du run 1 (sans le commit collecte_maj), maj change.
    _git(repo, "checkout", "-q", "-b", "scan", base_sha)
    run2 = dict(base, alertes=alertes_scan, maj="2027-01-01T23:20:00+01:00")
    (repo / "suivi.json").write_text(json.dumps(run2, ensure_ascii=False, indent=1), encoding="utf-8")
    _git(repo, "commit", "-qam", "scan")
    conflit = __import__("subprocess").run(["git", "rebase", "main"], cwd=repo, capture_output=True, text=True)
    assert conflit.returncode != 0, "le test doit provoquer un conflit de rebase"
    return repo


def test_save_step_resolves_suivi_rebase_conflict(tmp_path):
    import json
    import subprocess
    repo = _preparer_conflit_suivi(tmp_path, None, [{"ticker": "GIL.DE"}])
    script = tmp_path / "resolution.py"
    script.write_text(_bloc_python_conflit_suivi(), encoding="utf-8")
    resultat = subprocess.run([__import__("sys").executable, str(script)], cwd=repo, capture_output=True, text=True)
    assert resultat.returncode == 0, resultat.stderr
    fusion = json.loads((repo / "suivi.json").read_text(encoding="utf-8"))
    assert fusion["maj"] == "2027-01-01T23:20:00+01:00"
    assert fusion["collecte_maj"] == "2027-01-01T23:14:00+01:00"
    assert fusion["alertes"] == [{"ticker": "GIL.DE"}]
    _git(repo, "add", "suivi.json")
    _git(repo, "-c", "core.editor=true", "rebase", "--continue")
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""
    # Le commit du scan reste au-dessus de main, avec les deux horodatages.
    assert _git(repo, "rev-list", "--count", "main..HEAD").stdout.strip() == "1"
    assert _git(repo, "rev-parse", "HEAD~1").stdout.strip() == _git(repo, "rev-parse", "main").stdout.strip()


def test_save_step_keeps_new_scan_alert_and_collection_timestamp(tmp_path):
    import json
    import subprocess
    nouvelle = {"ticker": "GDS.PA", "prix_entree": 12.34, "date": "2027-01-01T23:20:00+01:00"}
    repo = _preparer_conflit_suivi(tmp_path, None, [{"ticker": "GIL.DE"}, nouvelle])
    script = tmp_path / "resolution.py"
    script.write_text(_bloc_python_conflit_suivi(), encoding="utf-8")
    resultat = subprocess.run([__import__("sys").executable, str(script)], cwd=repo, capture_output=True, text=True)
    assert resultat.returncode == 0, resultat.stderr
    assert "version du scan + collecte_maj du run 1" in resultat.stdout
    fusion = json.loads((repo / "suivi.json").read_text(encoding="utf-8"))
    assert fusion["maj"] == "2027-01-01T23:20:00+01:00"
    assert fusion["collecte_maj"] == "2027-01-01T23:14:00+01:00"
    assert fusion["alertes"] == [{"ticker": "GIL.DE"}, nouvelle]
    _git(repo, "add", "suivi.json")
    _git(repo, "-c", "core.editor=true", "rebase", "--continue")
    assert _git(repo, "status", "--porcelain").stdout.strip() == ""
    # Le commit pousse garde la nouvelle alerte du scan et le collecte_maj du run 1.
    pousse = json.loads(_git(repo, "show", "HEAD:suivi.json").stdout)
    assert pousse["alertes"] == [{"ticker": "GIL.DE"}, nouvelle]
    assert pousse["collecte_maj"] == "2027-01-01T23:14:00+01:00"


def test_save_step_refuses_conflict_beyond_timestamps(tmp_path):
    import subprocess
    repo = _preparer_conflit_suivi(
        tmp_path,
        [{"ticker": "GIL.DE"}, {"ticker": "RUN1.PA"}],
        [{"ticker": "GIL.DE"}, {"ticker": "GDS.PA"}],
    )
    script = tmp_path / "resolution.py"
    script.write_text(_bloc_python_conflit_suivi(), encoding="utf-8")
    resultat = subprocess.run([__import__("sys").executable, str(script)], cwd=repo, capture_output=True, text=True)
    assert resultat.returncode != 0
    assert "resolution manuelle requise" in resultat.stdout
    assert "<<<<<<<" in (repo / "suivi.json").read_text(encoding="utf-8")
    _git(repo, "rebase", "--abort")


def test_workflow_has_merge_universe_job_and_collect_depends_on_it():
    source = (ROOT / ".github/workflows/bourse-pepites-memoire.yml").read_text(encoding="utf-8")
    assert "merge-universe:" in source
    assert "python merge_universe.py merge --shards-dir universe_data_shards --output-dir universe_data --expected 12" in source
    assert "needs: merge-universe" in source


def test_workflow_uses_updated_action_versions():
    for wf_name in ("bourse-pepites-memoire.yml", "bourse-pepites.yml"):
        source = (ROOT / ".github/workflows" / wf_name).read_text(encoding="utf-8")
        assert "actions/checkout@v5" in source, f"{wf_name} n'utilise pas checkout@v5"
        assert "actions/setup-python@v6" in source, f"{wf_name} n'utilise pas setup-python@v6"
        assert "actions/download-artifact@v5" in source, f"{wf_name} n'utilise pas download-artifact@v5"
    # upload-artifact n'est utilisé que par le workflow mémoire (le run 2 télécharge seulement)
    memoire = (ROOT / ".github/workflows" / "bourse-pepites-memoire.yml").read_text(encoding="utf-8")
    assert "actions/upload-artifact@v5" in memoire, "bourse-pepites-memoire.yml n'utilise pas upload-artifact@v5"


def test_scanner_workflow_uses_github_script_v8():
    source = (ROOT / ".github/workflows/bourse-pepites.yml").read_text(encoding="utf-8")
    assert "actions/github-script@v8" in source


def test_scanner_is_manual_and_uses_a_recent_memory_artifact():
    source = (ROOT / ".github/workflows/bourse-pepites.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in source
    assert "workflow_run:" in source
    assert 'workflows: ["Bourse Pepites Memoire"]' in source
    assert "listWorkflowRuns" in source


def test_collector_has_persistent_retry_but_no_review_queue():
    """Règle du 2026-12-20 : la reprise persistante (table SQLite history_retry) remplace la règle du 2026-12-18.
    L'ancienne file JSON a_reessayer et la file de vérification restent supprimées."""
    collector = (ROOT / "collect_market_data.py").read_text(encoding="utf-8")
    assert "bp.load_rejection_memory()" not in collector
    assert "verify_review_tickers" not in collector
    assert "retry_is_due" not in collector
    assert "retry_register" not in collector
    assert '"review_queue_disabled": True' in collector
    assert '"retry_queue_disabled": False' in collector
    assert "retry_failed_histories" in collector


def test_scanner_accepts_partial_memory_when_histories_exist():
    workflow = (ROOT / ".github/workflows/bourse-pepites.yml").read_text(encoding="utf-8")
    assert 'manifest.get("collection_complete") is not True' in workflow


def test_news_cache_table_exists_in_shared_sqlite_schema():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS news" in source


def test_empty_fundamentals_are_cached():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    fn = source.split("def get_fundamental_info", 1)[1].split("# ---", 1)[0]
    assert "if not info:" not in fn
    assert "json.dumps(info" in fn


def test_dashboard_tax_assumption_matches_scanner():
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    assert "REG.prelPct ?? 18.6" in source
    assert "17.2" not in source


def test_followup_persists_stop_and_checks_it():
    source = (ROOT / "suivi.py").read_text(encoding="utf-8")
    assert '"prix_stop": alerte.get("prix_stop")' in source
    assert 'statut="stop_atteint"' in source


def test_yahoo_circuit_breaker_is_persistent_and_three_hours():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "def is_yahoo_rate_limit_error" in source
    assert "def open_yahoo_circuit" in source
    assert "YAHOO_COOLDOWN_HOURS = 3" in source


def test_history_download_uses_config_threads_and_no_max_workers():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'TAILLE_LOT_TELECHARGEMENT", 25' in source
    assert "threads=CFG.yahoo_max_workers" in source
    assert "max_workers=" not in source


def test_atr_logic_is_not_filtered_by_new_universe_rules():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'stop_atr: float = env_float("STOP_ATR_MULTIPLIER", 2.0, 0.1)' in source
    assert 'target = max(CFG.target_min_pct, ind["atr_pct"] * 3)' in source
    assert 'stop = max(0.8, ind["atr_pct"] * CFG.stop_atr)' in source


def test_screener_uses_differentiated_trash_ttl():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS trash_memory" in source
    assert "TRASH_TTL_BY_REASON" in source
    assert '"default": 30 * 86400' in source
    assert "REJECTION_TTL_HOURS = 30 * 24" in source


def test_volatile_trash_reasons_have_shorter_ttl():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    for reason in ("prix_hors_plage", "spread_trop_eleve", "liquidite_sous_seuil", "devise_inconnue", "devise_non_eur"):
        assert f'"{reason}": 7 * 86400' in source, f"TTL 7j manquant pour {reason}"
    assert '"capitalisation_sous_seuil"' not in source
    assert '"instrument_non_action":' not in source


def test_collection_cache_preserves_membership_and_review_queue():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS universe_membership" in source
    assert "curseur_secondaire" in source


def test_history_archive_is_permanent_and_incremental():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'period="2y"' in source
    assert 'HISTORY_REFRESH_HOURS = env_float("HISTORY_REFRESH_HOURS", 3.0' in source


def test_memory_workflow_exposes_one_time_universe_reset():
    workflow = (ROOT / ".github/workflows/bourse-pepites-memoire.yml").read_text(encoding="utf-8")
    assert "reset_universe:" in workflow
    assert "--reset-universe" in workflow


def test_yahoo_calls_share_a_minimum_interval():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'YAHOO_INTERVALLE_MIN_SECONDES", "2.0"' in source


def test_isin_is_validated_and_missing_data_is_not_trashed():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'extra_sources._valid_isin(isin)' in source
    assert 'incomplete_reasons.append("type_inconnu")' in source
    assert 'SCREENER_REVIEW_SYMBOLS = sorted(review_symbols)' in source


def test_free_external_sources_are_optional_and_rate_limited():
    source = (ROOT / "market_data_sources.py").read_text(encoding="utf-8")
    assert "fetch_gdelt_news" in source
    assert "GDELT_MIN_INTERVAL = 5.2" in source


def test_history_database_has_permanent_branch_restore_and_save():
    source = (ROOT / "persist_history.py").read_text(encoding="utf-8")
    assert 'BRANCH = f"history-store-{SHARD}" if SHARD else "history-store"' in source
    assert 'def restore()' in source
    assert 'def save()' in source


def test_scanner_run_two_never_updates_followup_from_yahoo():
    suivi = (ROOT / "suivi.py").read_text(encoding="utf-8")
    assert "allow_yahoo: bool = False" in suivi


def test_dashboard_uses_theme_aware_price_and_dynamic_target_curve():
    source = (ROOT / "index.html").read_text(encoding="utf-8")
    assert 'stroke="var(--txt)" stroke-width="1.6"' in source
    assert 'trajectoryColor = reachable ? "var(--ok)" : "var(--ko)"' in source
    assert "Number(a.p_win)" in source
    assert "probability >= 0.5" in source
    assert "requiredDaily" not in source
    assert "targetPoints" in source


def test_scan_workflow_runtime_matches_job_timeout():
    source = (ROOT / ".github/workflows/bourse-pepites.yml").read_text(encoding="utf-8")
    assert "--max-runtime 300" in source
    assert 'DUREE_MAX_MINUTES: "300"' in source


def test_rejection_ttl_is_thirty_days():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "REJECTION_TTL_HOURS = 30 * 24" in source


def test_purge_expired_rejections_exists():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "def _purge_expired_rejections()" in source


def test_safe_symbol_consistency():
    import sys
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    import collect_market_data as collector
    import suivi
    for case in ["ABC^D", "A=B/C", "NORMAL.PA"]:
        assert bp._safe_symbol(case) == collector.safe_symbol(case) == suivi._safe_symbol(case)


def test_status_file_is_defined():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'STATUS_FILE = ROOT / "derniere_execution.json"' in source


def test_no_etat_scan_progression_in_run2_git_add():
    source = (ROOT / ".github/workflows/bourse-pepites.yml").read_text(encoding="utf-8")
    assert "git add suivi.json memoire_alertes.json memoire_rejets_24h.json derniere_execution.json actions_choisies_stats.json" in source
    assert "etat_scan_progression.json" not in source.split("git add", 1)[1].split("\n", 1)[0]


def test_split_detection_exists():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "def _detect_split" in source
    assert "history_split_redownload" in source


def test_history_staleness_check_exists():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "def _history_is_stale" in source
    assert "HISTORY_MAX_AGE_DAYS" in source
    assert '"history_stale"' in source


def test_news_regex_uses_word_boundaries():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "def _term_in_text" in source
    assert 're.search(rf"(?<!\\w){re.escape(term)}(?!\\w)"' in source


def test_rejection_memory_does_not_skip_scoring():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'if ticker.upper() in rejection_memory:' not in source


def test_detect_split_uses_same_date():
    import sys
    import pandas as pd
    import pytest
    pytest.importorskip("yfinance")
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    idx = pd.date_range("2024-01-01", periods=10, freq="B")
    cached = pd.DataFrame({"Close": [100.0] * 10}, index=idx)
    same_no_split = pd.DataFrame({"Close": [100.0] * 10}, index=idx)
    assert not bp._detect_split(cached, same_no_split)
    same_split = pd.DataFrame({"Close": [50.0] * 10}, index=idx)
    assert bp._detect_split(cached, same_split)


def test_split_replacement_clears_old_history():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "def replace_cached_history" in source
    assert "DELETE FROM histories WHERE ticker" in source
    assert "history_split_redownload" in source


def test_sort_index_is_stable():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert 'sort_index(kind="mergesort")' in source


def test_load_scan_universe_restarts_cleanly():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "Univers prioritaire terminé : nouveau cycle" in source
    assert "file de vérification non vide" not in source


def test_no_retry_or_review_queue_rule_enforced():
    bp_source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    collector = (ROOT / "collect_market_data.py").read_text(encoding="utf-8")
    assert 'state["a_reessayer"] = []' in bp_source
    assert 'state["a_verifier"] = []' in bp_source
    assert "def verify_review_tickers" not in collector
    assert "verify_review_tickers" not in collector


def test_dedupe_by_name_handles_unknown_isin():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "def _normalize_name(" in source
    assert "duplicates_name" in source
    assert "duplicate_name" in source


def test_download_uses_multi_level_index_false_on_split():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "multi_level_index=False" in source


def test_suivi_records_pwin_and_plow():
    source = (ROOT / "suivi.py").read_text(encoding="utf-8")
    assert '"p_win": alerte.get("p_win")' in source
    assert '"p_low": alerte.get("p_low")' in source


def test_spread_unknown_is_not_promoted():
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert "spread_unknown_promoted" not in source
    assert "spread_inconnu" not in source
    assert "spread is None" in source


def test_screener_bands_filter_cfg_bounds(monkeypatch):
    import sys
    from dataclasses import replace
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    monkeypatch.setattr(bp, "CFG", replace(bp.CFG, price_min=30.0, price_max=100.0))
    bands = bp.screener_bands()
    assert bands == [(30, 60), (60, 120)], bands


def test_screener_bands_default_unchanged(monkeypatch):
    import sys
    from dataclasses import replace
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    monkeypatch.setattr(bp, "CFG", replace(bp.CFG, price_min=1.0, price_max=250.0))
    bands = bp.screener_bands()
    assert len(bands) == 6
    assert bands[0][0] == 1.0 and bands[-1][1] == 250.0


def test_github_write_writes_local_copy_on_success(monkeypatch, tmp_path):
    import json as _json
    import sys
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp

    monkeypatch.setattr(bp, "ROOT", tmp_path)
    monkeypatch.setattr(bp, "DRY_RUN", False)
    monkeypatch.setenv("GITHUB_TOKEN", "fake")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")

    class FakeResponse:
        status_code = 200
        text = ""

        def json(self):
            return {"content": {"sha": "abc"}}

    monkeypatch.setattr(bp.requests, "put", lambda *a, **k: FakeResponse())
    monkeypatch.setattr(bp, "github_read", lambda name: ({"old": True}, "abc"))

    ok = bp.github_write("test.json", {"new": True}, "test")
    assert ok is True
    written = tmp_path / "test.json"
    assert written.exists()
    assert _json.loads(written.read_text(encoding="utf-8")) == {"new": True}


def test_probability_tiers_follow_score():
    import sys
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    assert bp.probability_tier_min(0) == 0.60
    assert bp.probability_tier_min(40) == 0.60
    assert bp.probability_tier_min(54) == 0.60
    assert bp.probability_tier_min(55) == 0.59
    assert bp.probability_tier_min(69) == 0.59
    assert bp.probability_tier_min(70) == 0.57
    assert bp.probability_tier_min(84) == 0.57
    assert bp.probability_tier_min(85) == 0.56
    assert bp.probability_tier_min(99) == 0.56
    assert bp.probability_tier_min(100) == 0.55
    assert bp.probability_tier_min(150) == 0.55


def test_probability_tier_never_goes_below_break_even():
    import sys
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    # Cible 10 %, stop 4 % : le seuil de rentabilité est sous les paliers.
    assert round(bp.derive_probability_min_for_score(10.0, 4.0, 40), 4) == 0.60
    assert round(bp.derive_probability_min_for_score(10.0, 4.0, 70), 4) == 0.57
    assert round(bp.derive_probability_min_for_score(10.0, 4.0, 85), 4) == 0.56
    assert round(bp.derive_probability_min_for_score(10.0, 4.0, 100), 4) == 0.55
    # Cible 5 %, stop 5 % : le seuil de rentabilité reste au-dessus du palier 55 %.
    stressed = (5.0 + 0.7) / (5.0 * (1 - 0.186) + 5.0) + 0.05
    assert round(bp.derive_probability_min_for_score(5.0, 5.0, 100), 4) == round(min(0.75, stressed), 4)


def test_probability_tiers_keep_lower_bound_and_net_gain():
    import sys
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    source = (ROOT / "agents_bourse.py").read_text(encoding="utf-8")
    assert bp.CFG.lower_bound_min == 0.40
    assert bp.CFG.min_net_gain_pct == 10.0
    assert "MIN_NET_GAIN_EUR" not in source
    assert "top_alerts = alerts[:1]" in source
    assert "derive_probability_min_for_score(target_pct, stop_pct, tech_score)" in source


def test_github_delete_calls_api(monkeypatch):
    import sys
    sys.path.insert(0, str(ROOT))
    import agents_bourse as bp
    monkeypatch.setattr(bp, "DRY_RUN", False)
    monkeypatch.setattr(bp, "github_enabled", lambda: True)
    monkeypatch.setattr(bp, "github_headers", lambda: {"Authorization": "Bearer x"})
    monkeypatch.setattr(bp, "github_read", lambda name: (None, "sha123"))
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    calls = []

    def fake_delete(url, headers, json, timeout):
        calls.append((url, json))
        class R:
            status_code = 200
        return R()

    monkeypatch.setattr(bp.requests, "delete", fake_delete)
    ok = bp.github_delete("test.json", "test message")
    assert ok is True
    assert len(calls) == 1
    assert "test.json" in calls[0][0]
    assert calls[0][1]["sha"] == "sha123"