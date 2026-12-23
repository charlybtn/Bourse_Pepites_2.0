# Règles strictes du dépôt (AGENTS.md)

## 1. Architecture réelle et verrouillée

Pipeline en deux exécutions GitHub Actions + tableau de bord PWA statique :

- `collect_market_data.py` : **Run 1 (collecte + découverte shard)**. En mode `--discover-only --shard N --total-shards 12`, exécute `discover_universe_shard(N, 12)` sur une bande de prix unique (pas d'écriture SQLite ; tout est sérialisé dans `universe_shard_N.json`). En mode collecte, consomme `universe.json` (`--universe-file`), filtre les tickers par shard (hash MD5), collecte historiques (`2y` initial, deltas incrémentaux), fondamentaux, actualités, exporte `pipeline_data/`. Ne contient plus `verify_review_tickers`. Exporte le flag `incomplete` par titre dans `metadata.json`.
- `merge_universe.py` : **Fusion des 12 shards de découverte** (nouveau, 2026-12-19). Lit `universe_shard_0..11.json`, vérifie l'unicité de `generation_id`, applique `trash_updates`/`isin_updates`/`isin_lookup_updates` en SQLite, déduplique (ISIN + nom normalisé), somme les diagnostics, écrit `universe.json` + `universe_manifest.json`. Statut `complete` uniquement si les 12 shards sont présents et complets.
- `reset_universe.py` : **Reset complet de l'univers** (nouveau, 2026-12-19). Appelle `bp.reset_universe_all(delete_state_files=True)`. Efface `trash_memory`, `universe_membership`, `isin_lookup_cache`, `discovery_state` et supprime les `etat_scan_progression_shard0..11.json` + `memoire_rejets_24h.json` (local + GitHub via API DELETE). Conserve `histories`, `fundamentals`, `news`, `isin_registry`.
- `market_data_sources.py` : **Sources publiques complémentaires** (`resolve_isin`, `resolve_isin_twelvedata`, `fetch_aandelenpagina_profile`, `fetch_gdelt_news`, `_valid_isin`, et depuis le 2026-12-22 `fetch_euronext_instruments`, `fetch_euronext_history`, `reset_euronext_state`). Appelées uniquement en secours quand Yahoo est incomplet. Euronext Live : liste officielle des actions des marchés réglementés + historique quotidien CSV sans clé (6 places Euronext).
- `merge_shards.py` : **Fusion des shards de collecte** (`merge`, `verify`). Additionne les compteurs, provenance shard, dédup ISIN, manifest final.
- `persist_history.py` : **Stockage permanent SQLite** (`restore`, `save`) sur branches `history-store-0..11` + `history-store-discovery`.
- `agents_bourse.py` : **Moteur principal & Run 2 (scanner)**. Contient : `Config`, schéma SQLite, temporisation/coupe-circuit Yahoo, `screener(bands=None, persist=True)` (persist=False en découverte parallèle), `discover_universe()` (mono), `discover_universe_shard()` (parallèle), `discovery_bands_for_shard()`, `DISCOVERY_BANDS`, `_dedupe_by_isin()`, `download_histories()`, indicateurs/scores, Monte-Carlo, Telegram, télémétrie, mode offline, `reset_universe_all()`, `github_delete()`, `_safe_symbol()`.
- `suivi.py` et `suivi.json` : **Suivi des positions** (`enregistrer_alerte`, `enregistrer_collecte`, `actualiser_suivi`). En Run 2, `actualiser_suivi` fonctionne exclusivement hors ligne (`allow_yahoo=False`).
- `index.html`, `manifest.json`, `icon-192.png`, `icon-512.png`, `.gitignore` : tableau de bord PWA & configuration Git.
- Workflows & tests :
  - `.github/workflows/bourse-pepites-memoire.yml` : Run 1. Jobs : `tests` (bloquants) → `reset-universe` (conditionnel `inputs.reset_all == true`) → `discover-universe` (matrix 12 shards, une bande de prix par shard, `--max-runtime 60`, timeout 90 min) → `merge-universe` → `collect` (matrix 12 shards, `--universe-file`) → `merge`. `timeout-minutes: 185` sur collect, `--max-runtime 170`.
  - `.github/workflows/bourse-pepites.yml` : Run 2, `workflow_run` (sauf annulé) ou `workflow_dispatch`, strictement hors ligne (`--max-runtime 300`), commit/push des JSON de suivi.
  - `.github/workflows/test-telegram.yml` : test manuel (`workflow_dispatch`) d'envoi Telegram avec les secrets `TELEGRAM_BOT_TOKEN` et `TELEGRAM_CHAT_ID`.
  - `.github/workflows/tests/test_scanner_static.py` : tests statiques. `.github/workflows/tests/test_pipeline_robustness.py` : tests fonctionnels.

## 2. Fonctions, paramètres et seuils verrouillés

- **Univers & préfiltrage** : prix [1 € ; 250 €], valeur quotidienne min 5 000 €, spread max 2 %, régularité volume 90 % sur 60 séances, ISIN facultatif (déduplication ISIN + nom normalisé). Depuis le 2026-12-22 : plus de filtre capitalisation, plus de filtre type non action, spread inconnu accepté sans flag `incomplete`, plus de filtre PEA.
- **Devise obligatoire EUR** : devise absente (`devise_inconnue`) ou non-EUR (`devise_non_eur`) → trash TTL 7 jours. Une devise inconnue n'est jamais acceptée en `incomplete`.
- **Places principales uniquement (13)** : `PAR, AMS, BRU, LIS, MIL, MCE, LSE, HEL, VIE, ISE, ATH, FRA, GER`. Retrait des secondaires allemandes (`BER, DUS, HAM, MUN, STU`) et MTF (`TAL, AQS, IOB, LIT, RIS`).
- **Découverte parallèle (12 shards)** : `DISCOVERY_BANDS` = 12 bandes contiguës couvrant [1, 250] €. `discovery_bands_for_shard(shard, total_shards)` retourne la bande exacte. Chaque shard écrit `universe_shard_N.json`. `merge_universe.py` fusionne les 12.
- **Mémoire poubelle** : `TRASH_TTL_BY_REASON` :
  - 7 jours : `prix_hors_plage`, `spread_trop_eleve`, `liquidite_sous_seuil`, `devise_inconnue`, `devise_non_eur`
  - 30 jours : `regularite_volume_sous_seuil`, `default`
  - Les anciennes entrées `capitalisation_sous_seuil`, `instrument_non_action` et `not_pea` sont supprimées de `trash_memory` par `_active_trash_tickers`.
- **Mémoire rejets** : `REJECTION_TTL_HOURS = 30 * 24`, purgée au début de chaque scan. `memoire_rejets_24h.json` = nom historique (TTL 30 j).
- **Historique** : `2y` initial, delta incrémental ~5 séances, rafraîchissement 3h, fenêtre 740 jours.
- **Cache TTL** : 48h fondamentaux/actualités. Cache parquet 3h.
- **Temporisation Yahoo** : 2s minimum, lots de 25 tickers, `YAHOO_MAX_WORKERS=2`.
- **Retry** : `retry_register` et `retry_is_due` (ancienne file JSON) existent pour compatibilité mais ne sont plus utilisés. Depuis le 2026-12-20, la reprise des historiques en échec passe par la table SQLite `history_retry` (`history_retry_record`, `history_retry_due`, `history_retry_clear`, délai `retry_delay_hours`) et par le second passage `retry_failed_histories` du collecteur.
- **Univers** : génération réutilisée 30 jours après complétion ; génération incomplète reprend aux tranches non terminées.
- **Coupe-circuit Yahoo** : 3h, persistant (`yahoo_cooldown.json`).
- **ATR** : `STOP_ATR_MULTIPLIER = 2.0`, cible `max(target_min_pct, atr_pct * 3)`, stop `max(0.8, atr_pct * stop_atr)`. Ne jamais modifier.
- **Monte-Carlo** : 5000 simulations, blocs de 5, horizon 30, historique 500 séances, dérive sentiment ±0.0008.
- **Score technique (2026-12-23)** : `SCORE_MIN` défaut 40 (au lieu de 50) ; critère volume du jour / moyenne 20 séances `VOLUME_RATIO_MIN` défaut 1,0 (au lieu de 1,5). Le critère `cours au-dessus de la MM200` (20 points) est conservé. Les autres critères et leurs points ne changent pas.
- **Barrières** : `MIN_WIN_PROBABILITY` (env `MIN_WIN_PROBABILITY`, défaut 0.60), `TAUX_BORNE_BASSE_MIN = 0.40`, `MIN_NET_GAIN_EUR` (env `MIN_NET_GAIN_EUR`, défaut 40.0).
- **Paliers de probabilité par score (2026-12-23)** : `PROBABILITY_SCORE_TIERS` = score 55 → 0,59 ; 70 → 0,57 ; 85 → 0,56 ; 100 → 0,55. En dessous de 55 (dont le minimum 40), le seuil reste 0,60. `derive_probability_min_for_score(target_pct, stop_pct, score)` applique le palier sans jamais descendre sous le seuil de rentabilité (`p_break_even + 0,05`, plafonné à 0,75). `TAUX_BORNE_BASSE_MIN` (0,40) et `MIN_NET_GAIN_EUR` (40 €) ne changent pas. Le palier utilise le score technique, déjà calculé avant la simulation.
- **Fiscalité/frais** : prélèvements 18,6 %, courtage 0,35 %/transaction.
- **Alertes** : `top_alerts = alerts[:2]`, anti-spam 30 jours.
- **Actions GitHub** : `checkout@v5`, `setup-python@v6`, `upload-artifact@v5`, `download-artifact@v5`, `github-script@v8`, `cache@v4` (à passer à v5 dès disponibilité).

## 2 bis. Règles métier de référence (source unique)

- L'ISIN n'est pas obligatoire à l'entrée. Déduplication ISIN + nom normalisé (≥ 4 caractères, sans fusionner deux ISIN différents).
- **Règle 2026-12-20 (ISIN)** : pour tout historique transmis, `resolve_isin_chain` cherche l'ISIN dans l'ordre : fiche Yahoo, registre local, yfinance, Aandelenpagina, référentiel public Twelve Data (sources sans clé uniquement). Un titre dont l'ISIN reste introuvable n'est **jamais exclu** : il reste dans le run avec `isin_missing=true` dans `metadata.json` et l'alerte affiche « ⚠️ Information manquante : ISIN ».
- **Devise obligatoire EUR** : absente ou non-EUR → trash TTL 7j.
- **Règle 2026-12-18** : aucune file `a_verifier` ni `a_reessayer`. Données inconnues (prix, liquidité, capitalisation, type) → acceptées avec flag `incomplete=True` + `incomplete_reasons`. Propager au run 2 via `metadata.json`.
- Seuls les rejets confirmés vont en `trash_memory`.
- **Règle 2026-12-21 (historique faible)** : un historique de `HISTORIQUE_FAIBLE_MIN_SEANCES` (160 par défaut) à 209 séances n'est plus rejeté. Il est exporté, analysé par le scanner, et l'alerte affiche « ⚠️ Attention historique faible ». La moyenne mobile 200 jours étant indisponible, `trend` vaut False (prudence). En dessous du plancher, le titre reste exclu (la simulation exige 150 rendements). Constantes : `HISTORY_FULL_SESSIONS`=210, `HISTORY_WEAK_MIN_SESSIONS`. Ne jamais remettre un seuil 210 en dur pour rejeter un historique.
- **Règle 2026-12-20 (reprise)** : un titre dont l'historique échoue est repris titre par titre dans un second passage du même run (`REPRISE_MAX_MINUTES`=30, `REPRISE_MAX_TITRES`=400), puis suivi dans la table `history_retry` (délai 6 h, 12 h, 24 h... plafonné à 72 h, `REPRISE_TENTATIVES_MAX`=8). Les titres sous le plancher d'historique (voir règle 2026-12-21) ne sont pas repris dans le même run. Les raisons d'échec sont comptées dans `history_failure_reasons` du manifest.
- **Choix A assumé** : `MIN_NET_GAIN_EUR=40.0` et `MIN_WIN_PROBABILITY=0.60` conservés. `near_misses` publiés dans `derniere_execution.json`.
- **Règle 2026-12-23 (paliers de probabilité)** : décision explicite de l'utilisateur. Un bon score technique abaisse le seuil de probabilité selon `PROBABILITY_SCORE_TIERS` (55 → 59 %, 70 → 57 %, 85 → 56 %, 100 → 55 %), avec un plancher à 55 %. Le seuil de rentabilité reste prioritaire : si `p_break_even + 5 points` est plus haut que le palier, c'est lui qui s'applique. La borne basse statistique (0,40) et le gain net minimal (40 €) sont inchangés. `near_misses` affiche le seuil effectif `p_min`.
- **Règle découverte 2026-12-19** : 12 shards parallèles, un par bande de prix. `discover_universe_shard` n'écrit pas en SQLite. `merge_universe.py` applique les mises à jour et fusionne.
- **Découverte — 2e requête sans intradayprice (2026-12-22)** : `_list_band` interroge aussi Yahoo avec le filtre `eodprice` puis filtre localement le prix dans la bande (`_list_band_eod`). Cela rattrape les titres dont `intradayprice` est absent. Compteurs `eodprice_received` et `eodprice_added` dans `SCREENER_DIAGNOSTICS`.
- **Découverte — reprise des bandes en échec (2026-12-22)** : chaque bande terminée est enregistrée dans `discovery_state` (`save_discovery_band_cache`, clé `band:<low>-<high>`, âge maximum `DECOUVERTE_BANDE_CACHE_JOURS` = 7 jours). `merge_universe.py` remplit une bande incomplète ou un shard manquant avec ce dernier résultat complet (`load_discovery_band_cache`) ; champs `recovered_bands` et `recovered_symbols` dans `universe.json` et le manifest. Le cache est vidé par `reset_universe_all`.
- **Source d'historique Euronext (2026-12-22)** : avec `EURONEXT_HISTORIQUE=1` (job `collect`), `euronext_history_frame` complète un historique Yahoo absent ou sous le plancher (marchés réglementés Euronext uniquement : Paris, Amsterdam, Bruxelles, Lisbonne, Milan, Dublin). Une donnée Yahoo valide n'est jamais remplacée. Les titres en quarantaine couverts par Euronext sont retentés une fois (raison `historique_tres_court` retirée par `history_quarantine_release`), puis requarantainés avec la raison `historique_tres_court_euronext_verifie`. Compteurs `history_euronext_*` dans le manifest.
- **Découverte complémentaire Euronext (2026-12-22)** : avec `EURONEXT_DECOUVERTE=1` (job `merge-universe`), `_add_euronext_discovery` ajoute les actions Euronext absentes du screener Yahoo, avec les mêmes seuils (EUR, prix 1–250 €, liquidité 5 000 €), en `incomplete` (capitalisation inconnue). Les titres de la poubelle active ne sont pas réajoutés. Leur ISIN est enregistré dans `isin_registry` (source `euronext`). Compteurs `euronext_*` dans `diagnostics` et le manifest.
- **Filtres supprimés (2026-12-22)** : capitalisation < 20 M€ (`CAPITALISATION_MIN_EUR`, `Config.min_market_cap`, raison `capitalisation_sous_seuil`), type non action (raison `instrument_non_action`), spread inconnu promu en `incomplete` (`spread_inconnu`, compteur `spread_unknown_promoted`), filtre PEA (`FILTRE_PEA`, `Config.pea_filter`, `PEA_COUNTRIES`, `pea_eligible`, raison `not_pea`). Rien ne les remplace. La capitalisation inconnue et le type inconnu restent des flags `incomplete` informatifs (aucun rejet). Les diagnostics `rejected_market_cap`, `rejected_type`, `spread_unknown_promoted` et les clés manifest `screener_rejected_type`, `screener_spread_unknown_promoted` sont supprimés.

## 3. Interdictions absolues

- Ne jamais modifier la structure des dossiers ou renommer un fichier.
- Ne jamais changer les noms ou signatures des fonctions et classes existantes.
- Ne jamais réintroduire d'appels réseau Yahoo dans le Run 2.
- Ne jamais ajouter de bloc `schedule:` dans les workflows GitHub Actions.
- Ne jamais ajouter de dépendance dans `requirements.txt` sans demande explicite.
- Ne jamais réintroduire de file `a_verifier` ni de file JSON `a_reessayer` (la reprise passe par la table SQLite `history_retry`).
- Ne jamais modifier `MIN_NET_GAIN_EUR` (40.0) ni `MIN_WIN_PROBABILITY` (0.60) sans décision explicite. Les paliers par score (`PROBABILITY_SCORE_TIERS`) sont une règle validée le 2026-12-23.
- Ne jamais réintroduire les places secondaires allemandes ni les MTF dans `EXCHANGES`.
- Ne jamais faire écrire les shards de découverte dans SQLite (`persist=False` strict).
- Ne jamais passer `reset_universe_all` sans `delete_state_files=True` dans le job `reset-universe`.

## 4. Conventions techniques

- Python 3.12, `yfinance==0.2.66`, `pandas`, `numpy`, `requests`, `pytest`, `curl_cffi`.
- JSON atomique, SQLite WAL.
- Vérification après modification : `pytest -q .github/workflows/tests`.

## 5. Règles 2.0 (dépôt Pépites 2.0, 2026-12-21)

- **Progression sans commit par lot** : en collecte répartie (état portant `universe_generation_id`), `save_scan_progress` n'écrit plus sur GitHub. Elle écrit le fichier local et la clé `progress:<fichier>` de la table `discovery_state`, et n'est appelée qu'en fin de shard. `PROGRESSION_GITHUB_SYNC=1` rétablit l'envoi GitHub. Ne pas réintroduire d'appel à `save_scan_progress` dans la boucle des lots de `collect_market_data.py`.
- **Reprise du curseur de shard** : à la reprise, `load_shard_universe` relit la clé `progress:<fichier>` de `discovery_state` quand le fichier local est absent. Sans cette relecture, chaque run repart du curseur 0.
- **Ordre de collecte (2026-12-23)** : à la création de l'état d'un shard, `_sort_candidates_by_history_age` place les titres sans historique en tête, puis les historiques les plus anciens. L'ordre est figé dans l'état persisté, donc le curseur reste valable d'un run à l'autre.
- **Cache Actions** : ne jamais remettre `cache_bourse.sqlite3` dans `actions/cache` (restauration ou sauvegarde). La base SQLite est persistée uniquement par `persist_history.py` sur `history-store-*`. Le cache Actions ne contient que `yahoo_cooldown.json`, `.yfinance_tz_cache/` et `.yfinance_parquet_cache/`.
- **Cache pip** : `actions/setup-python@v6` doit garder `cache: pip` et `cache-dependency-path: requirements.txt` dans tous les jobs qui installent les dépendances.
- **Timeout découverte** : `discover-universe` a `timeout-minutes: 90` pour rester au-dessus de `--max-runtime 60`.
- **Télémétrie d'audit** : `write_telemetry` publie un bloc `audit` (funnel et gain net potentiel avant filtres). Ce bloc est informatif ; il ne modifie aucun seuil.
- **Quarantaine historique court** : un titre dont l'historique est sous le plancher (`historique_tres_court*`) est inscrit dans la table SQLite `history_quarantine` du shard (`history_quarantine_record`, `history_quarantine_active`, durée `HISTORIQUE_COURT_QUARANTAINE_JOURS` = 30 j). La collecte l'ignore tant que l'échéance n'est pas atteinte, et il n'entre pas dans `history_retry`. La table est fusionnée par `persist_history.py` et vidée par `reset_universe_all`.
- **Actions choisies (2026-12-23)** : `actions_choisies.json` contient la liste `tickers` choisie par l'utilisateur (format Yahoo, ex. `STMPA.PA`). Dans le job `merge` du run 1, `fetch_chosen_stocks` télécharge l'historique 2 ans de chaque titre choisi dans `pipeline_data/chosen/` (copie depuis `histories/` si le titre y est déjà). À chaque run 2, `load_chosen_stocks`, `evaluate_chosen_stocks` et `write_chosen_stocks_stats` lisent ces historiques hors ligne (`histories/` puis `chosen/`) et écrivent `actions_choisies_stats.json` (cours, date, variations 1/5/20/60 séances, MM20, MM50, RSI14, direction jour/semaine/mois et tendance hausse/baisse/neutre, plus les compteurs et variations moyennes). Un titre sans historique est marqué `historique indisponible`. Le fichier de statistiques est commité par l'étape Git du workflow scan. Les titres choisis ne sont pas ajoutés à l'univers : cette évaluation est informative et ne touche ni les seuils ni le funnel. Une position du suivi dont le titre n'est pas dans l'univers lit son historique dans `pipeline_data/chosen/` ; elle garde jusqu'à 20 séances de contexte avant la date d'alerte pour alimenter le graphique du site, et le compteur `seances` ne compte que les séances depuis cette date.
- **Tableau de bord unique (2026-12-22)** : un seul site, `https://charlybtn.github.io/Bourse_Pepites/` (dépôt `Bourse_Pepites`). Son `index.html` lit `suivi.json` et `derniere_execution.json` des dépôts `Bourse_Pepites_2.0` et `Bourse_Pepites`, fusionne les alertes (doublon même ticker et même jour retiré, priorité à Pépites 2.0) et garde l'horodatage le plus récent. Le site Pages de `Bourse_Pepites_2.0` est désactivé. Ne pas le réactiver.
- **Écritures GitHub différées en scan** : avec `GITHUB_WRITE_DEFER=1` (job `scan` uniquement), `github_write` et `suivi._write` écrivent seulement en local. `suivi._read` lit aussi seulement le fichier local dans ce mode : une relecture GitHub écraserait les ajouts du même run. Le commit unique est fait par l'étape Git « Sauvegarder les fichiers de suivi ». Ne pas retirer `GITHUB_WRITE_DEFER` sans rétablir un autre regroupement.