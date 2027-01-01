Guide complet du dépôt Bourse Pépites

Ce guide décrit les éléments présents dans le dépôt Bourse Pépites 2.0 (`charlybtn/Bourse_Pepites_2.0`, branche main) et explique leur rôle. Les fichiers de données évoluent à chaque exécution ; les exemples de contenu décrivent leur fonction, pas des valeurs permanentes.

> ⚠️ **Documentation de référence** : en cas de désaccord entre ce guide et
> `AGENTS.md` (section 2 bis) ou les workflows YAML, **faire foi** :
> `AGENTS.md` §2 bis pour les règles métier, les YAML pour les timeouts et
> les valeurs d'environnement, `agents_bourse.py` `Config` pour les seuils.

1. Vue d'ensemble
Le projet est organisé autour de deux workflows. Le run 1 découvre et préfiltre les titres, récupère les historiques et données complémentaires, actualise la mémoire SQLite et publie un artefact. Le run 2 consomme cet artefact hors ligne, analyse les titres et produit les alertes et données de suivi. Le run 2 ne doit effectuer aucun appel Yahoo ni autre appel réseau de données de marché.

La base SQLite permanente est conservée sur les branches history-store-0 à history-store-11 (une par shard) et history-store-discovery (découverte). Le cache GitHub Actions et l'artefact pipeline_data/ sont des mécanismes temporaires ou complémentaires ; ils ne remplacent pas cette sauvegarde permanente.

2. Déclenchement et enchaînement
Le run 1 est déclenché par Cronjob.org avec `workflow_dispatch`, ou manuellement. Aucun déclencheur `schedule` GitHub Actions n'est utilisé (décision de l'utilisateur du 2026-12-25).

Le run 1 peut durer jusqu'à 170 minutes par shard ; le job GitHub dispose de 185 minutes (cf. `timeout-minutes: 185` dans `bourse-pepites-memoire.yml`).

Le job `discover-universe` a un timeout de 90 minutes et un `--max-runtime` de 60 minutes (marge de 30 min pour installation Python + restauration SQLite).

À la fin du run 1, le workflow du run 2 est déclenché automatiquement par workflow_run, même si la collecte est partielle, à condition qu'un artefact exploitable existe.

Le run 2 utilise le contenu de l'artefact et possède une limite de calcul de 300 minutes. Le job GitHub dispose de 330 minutes (marge technique de 30 min).

3. Paramètres fonctionnels à préserver

Paramètre | Valeur | Source de vérité
---|---|---
Prix minimum | 1 € | `agents_bourse.Config.price_min`
Prix maximum | 250 € | `agents_bourse.Config.price_max`
Valeur quotidienne minimale | 5 000 € | `agents_bourse.Config.min_daily_value`
Spread maximal | 2 % (inconnu accepté tel quel) | `agents_bourse.Config.max_spread_pct`
Régularité du volume | 90 % sur 60 séances | `agents_bourse.Config.min_active_volume_ratio`
Volume du jour / moyenne 20 séances | 1,0 | `agents_bourse.Config.min_volume_ratio` (`VOLUME_RATIO_MIN`)
Score technique minimal | 40 points sur 100 | `agents_bourse.Config.score_min` (`SCORE_MIN`)
Historique initial | 2 ans | `download_histories` (`period="2y"`)
Recouvrement incrémental | ~5 séances | `download_histories` (delta depuis `idx_last - 8d`)
Mémoire poubelle (raisons stables) | 30 jours | `TRASH_TTL_BY_REASON["default"]`
Mémoire poubelle (raisons volatiles) | 7 jours | `TRASH_TTL_BY_REASON` (prix, spread, liquidité)
TTL fondamentaux/actualités | 48 heures | `agents_bourse.CACHE_TTL_HOURS`
Rafraîchissement cible | 3 heures | `agents_bourse.HISTORY_REFRESH_HOURS`
Pause minimale Yahoo | 2 secondes | `YAHOO_INTERVALLE_MIN_SECONDES` (YAML workflows)
Simulations Monte-Carlo | 5 000 | `Config.simulations`
Quota vérifications `a_verifier` | sans objet (file supprimée le 2026-12-18) | variable retirée des workflows
Lots de téléchargement | 25 tickers | `TAILLE_LOT_TELECHARGEMENT` (YAML)
Taux de prélèvements | 18,6 % | `Config.tax_rate`
Courtage modélisé | 0,35 % / transaction | `Config.commission_rate`
`MIN_WIN_PROBABILITY` | 0,60 | barrière de base
Paliers de probabilité par score | 55 → 0,59 ; 70 → 0,57 ; 85 → 0,56 ; 100 → 0,55 | `agents_bourse.PROBABILITY_SCORE_TIERS` (plancher 55 %)
`TAUX_BORNE_BASSE_MIN` | 0,40 | barrière en dur
`MIN_NET_GAIN_PCT` | 10 % du montant investi | `Config.min_net_gain_pct` (`MIN_NET_GAIN_PCT`) |
Mise par titre | 250 € | `Config.budget` (`BUDGET_PAR_TRADE`) |
Dossier d'exclusion | alertes encore ouvertes sur le site | `suivi.json` + `memoire_alertes.json` |

L'ISIN est facultatif : un titre est retenu même sans ISIN. En cas d'ISIN absent ou inconnu, les sources complémentaires restent consultées ; la déduplication par ISIN ne s'applique que lorsque l'ISIN est connu. Les critères du funnel final et les règles ATR ne doivent pas être assouplis, sauf la règle validée du 2026-12-23 : les paliers de probabilité selon le score technique. Le seuil de rentabilité reste toujours prioritaire.

4. Description détaillée de chaque élément de l'archive

.github/
Répertoire de configuration GitHub. Il contient les workflows exécutés par GitHub Actions et leurs tests.

.github/workflows/
Répertoire des workflows YAML. Il décrit les déclencheurs, permissions, environnements, dépendances, commandes, durées maximales et sauvegardes.

.github/workflows/bourse-pepites-memoire.yml
Workflow du run 1. Il enchaîne six jobs : tests bloquants, reset-universe (conditionnel), discover-universe (découverte en 12 shards, une bande de prix par shard), merge-universe (fusion des 12 shards de découverte), collect (12 shards en parallèle, chacun consommant l'artefact d'univers), merge (fusion des 12 artefacts). Il récupère le dépôt, restaure le cache Actions et la base permanente, installe Python et les dépendances, exécute les tests, lance collect_market_data.py, sauvegarde SQLite puis publie l'artefact bourse-pepites-market-data.

.github/workflows/bourse-pepites.yml
Workflow du run 2. Il récupère l'artefact du run mémoire source (workflow_run ou workflow_dispatch avec memory_run_id optionnel), vérifie le manifeste et les historiques, installe les dépendances et exécute agents_bourse.py en mode hors ligne. Il sauvegarde ensuite les fichiers de suivi. Le scanner est limité à 300 minutes ; le job a 330 minutes.

.github/workflows/tests/
Répertoire des tests automatisés du dépôt. Les tests contrôlent des invariants de configuration et certains comportements attendus. Les tests statiques ne remplacent pas les tests réseau réels ni une exécution complète sur GitHub Actions.

.github/workflows/tests/test_scanner_static.py
Suite de tests statiques. Elle couvre notamment les seuils de préfiltrage, la validation ISIN, la mémoire poubelle (TTL différencié), les historiques incrémentaux, le mode hors ligne, les workflows, la sauvegarde permanente et le graphique. Elle inclut désormais des tests pour le filtrage des bandes par CFG et la copie locale de github_write.

.github/workflows/tests/test_pipeline_robustness.py
Suite de tests fonctionnels : règles de décision, découverte et reprise, mémoire permanente, fusion, scanner hors ligne.

NOTES_CORRECTIONS.md
Mémo des décisions de configuration et de déploiement : seuils, sources de données, historique, stockage permanent, cadence et précautions de mise en service. Il sert de référence synthétique aux prochaines modifications.

RAPPORT_CORRECTIONS.md
Historique des corrections réalisées (13 décembre 2026). Marqué comme historique : peut contenir des valeurs obsolètes, voir le bandeau en tête du fichier.

README.md
Documentation d'entrée du dépôt. Elle présente l'objectif du screener, les deux workflows, les paramètres, les sources, le stockage, le tableau de bord, les limites et les étapes de première mise en service.

GUIDE_COMPLET_DEPOT.md
Le présent document. Il décrit le rôle de chaque élément de l'archive, l'organisation des données et les relations entre les composants.

agents_bourse.py
Moteur central du scanner. Il contient la configuration, les connexions SQLite, les historiques, les caches, la mémoire poubelle (avec TTL différencié par raison via TRASH_TTL_BY_REASON), les registres ISIN, le préfiltrage (screener_bands filtré contre CFG), les indicateurs, les calculs fondamentaux et techniques, les simulations Monte-Carlo, le scoring, les règles de sélection, les alertes et le mode hors ligne du run 2. C'est le fichier qui porte le plus de logique métier. Les seuils finaux et les règles ATR doivent y rester inchangés.

collect_market_data.py
Collecteur du run 1. Il charge l'univers et les files de reprise, télécharge ou met à jour les historiques, récupère les actualités, enrichit les métadonnées, enregistre les données dans SQLite et crée pipeline_data/ avec les historiques, les métadonnées et le manifeste. La purge du cache parquet est faite une seule fois au démarrage.

merge_shards.py
Fusion des 12 artefacts de shards. Additionne les compteurs, conserve la provenance du shard, déduplique par ISIN, écrit le manifest final. Lit dynamiquement HISTORY_REFRESH_HOURS depuis agents_bourse. Retourne un code 2 dès qu'un écart de comptage est détecté entre un manifest et ses fichiers, même si des shards manquent (arrêt au merge plutôt qu'au run 2).

persist_history.py
Outil de sauvegarde permanente de la base SQLite. La commande restore restaure le dernier snapshot de la branche du shard (history-store-<N>) ou history-store-discovery. La commande save effectue les contrôles (intégrité SQLite, checkpoint WAL vérifié et absence de fichier -wal restant), prépare la compression et publie le snapshot.

market_data_sources.py
Sources complémentaires. Le module interroge le référentiel public Twelve Data (`resolve_isin_twelvedata`, sans clé, abandonné pour le run en cas de refus) et Aandelenpagina pour rechercher des ISIN ou des informations descriptives et utilise GDELT DOC 2.0 comme source secondaire d'actualités. Il valide les ISIN et tente de vérifier la correspondance ticker/place.

suivi.py
Moteur de suivi des positions. Il met à jour les cours de suivi à partir des données locales/offline dans le workflow run 2, calcule l'évolution des positions et enregistre les résultats dans suivi.json. Le run 2 doit conserver l'option interdisant les appels Yahoo (allow_yahoo=False).

derniere_execution.json
État de télémétrie de la dernière exécution : date, durée, nombre de candidats, historiques, titres analysés, alertes, motifs de rejet et paramètres de diagnostic. Depuis la version 2.0, un bloc `audit` contient les compteurs du funnel et les statistiques du gain net potentiel avant filtres.

etat_scan_progression_shard0.json à etat_scan_progression_shard11.json
Un fichier par shard (et non un fichier unique). État de l'univers et de la progression pour ce shard : candidats, curseurs, diagnostics du screener. Depuis la version 2.0, les shards de collecte ne publient plus ce fichier sur GitHub : il reste local au runner et la progression est aussi rangée dans la table `discovery_state` de la base du shard, persistée sur `history-store-N`. Le fichier n'est plus versionné dans le dépôt.

.gitignore
Fichier de règles d'exclusion Git. Exclut cache_bourse.sqlite3 (et ses -wal/-shm), yahoo_cooldown.json, pipeline_data/, __pycache__/, .pytest_cache/, *.pyc.

icon-192.png et icon-512.png
Icônes PWA.

index.html
Interface web du tableau de bord. Lit suivi.json, affiche les alertes et les positions, calcule les gains/pertes estimés et permet de modifier les informations de suivi. Au chargement, elle lit aussi memoire_alertes.json et fusionne les actions distantes sans écraser un choix local. Les choix (vente, « Je ne l'ai pas prise », restauration) sont synchronisés dans memoire_alertes.json du dépôt Bourse_Pepites_2.0 via l'API GitHub quand un jeton GitHub est saisi dans le champ prévu ; le jeton reste seulement dans le navigateur du téléphone. Le graphique présente le cours réel en blanc et une trajectoire vers l'objectif. La couleur de la trajectoire est calculée à partir de p_win (vert à partir de 50 %, rouge en dessous). Quand p_win est vide, la trajectoire n'est pas dessinée et la légende indique « trajectoire non calculée ». Ce seuil est uniquement un indicateur visuel et ne modifie pas le funnel de sélection. Les boutons utilisent des attributs data-action (pas de onclick inline) et les saisies sont validées.

manifest.json
Manifeste PWA : nom, nom court, description, page de démarrage, mode d'affichage, couleurs et icônes.

memoire_alertes.json
Actions utilisateur du dossier d'exclusion des alertes, écrites par le tableau de bord et lues par le scan. Clé : ticker|date_alerte ; statut vendue ou non_prise. Le dossier lui-même suit les alertes encore ouvertes de suivi.json ; il n'y a plus de délai fixe de 30 jours.

memoire_poubelle/
Répertoire documentaire. La quarantaine active n'est pas un ensemble de fichiers ici : elle est stockée dans la table SQLite trash_memory.

memoire_poubelle/README.md
Explique le fonctionnement de la quarantaine des rejets déterministes des premiers préfiltres.

memoire_rejets_24h.json
⚠️ **Nom historique** : le TTL réel est de 30 jours (`REJECTION_TTL_HOURS = 30 * 24`), pas 24 h. Mémoire de rejets du **scanner final** (différent de trash_memory qui concerne les préfiltres). Ne pas renommer sans coordination avec les workflows et tests.

requirements.txt
Dépendances Python : yfinance==0.2.66, pandas, numpy, requests, pytest, curl_cffi, pyarrow, pyyaml.

suivi.json
Données lues par le tableau de bord. Contient les alertes et positions suivies, plus les dates de mise à jour. Le compteur seances ne compte que les séances postérieures à l'heure d'alerte (clôture Paris 17:30). Un fichier local corrompu est conservé en suivi.json.corrompu avant restauration depuis GitHub.

actions_choisies.json
Liste informative des titres choisis par l'utilisateur (format Yahoo, champ tickers). Lue par fetch_chosen_stocks au job merge du run 1 ; ne modifie ni les seuils ni le funnel.

actions_choisies_stats.json
Statistiques hors ligne des titres choisis, produit par le run 2 : cours, date, variations 1/5/20/60 séances, MM20, MM50, RSI14, direction et tendance, plus les compteurs et variations moyennes. Commité par l'étape Git du workflow scan.

5. Données générées à l'exécution qui ne sont pas des fichiers source de l'archive

cache_bourse.sqlite3
Base de données locale créée ou restaurée pendant le run 1. Contient historiques, fondamentaux, actualités, appartenance à l'univers, ISIN et mémoire poubelle. Sauvegardée sur history-store-<N>.

pipeline_data/
Répertoire d'export généré par le run 1. Contient histories/, metadata.json et manifest.json. L'artefact bourse-pepites-market-data est transmis au run 2 et possède une rétention temporaire de sept jours.

yahoo_cooldown.json
État temporaire du coupe-circuit Yahoo. Conservé dans le cache Actions.

6. Chaîne de traitement des données
Le workflow mémoire restaure SQLite depuis history-store-<N> (collecte) ou history-store-discovery (découverte).
Le job discover-universe (12 shards, une bande de prix chacun) découvre l'univers ; merge-universe fusionne les shards et publie universe.json.
Les 12 shards chargent universe.json, filtrent par shard, et collectent séquentiellement.
Le screener applique les préfiltres : prix, valeur échangée, devise, spread et déduplication. Plus de filtre de capitalisation ni de type non action depuis le 2026-12-22. Les valeurs inconnues (liquidité, capitalisation, type) sont promues avec le flag `incomplete`, pas mises dans trash_memory. Un spread inconnu est accepté tel quel, sans flag `incomplete`.
Les rejets déterministes sont conservés avec un TTL différencié dans trash_memory (7 jours volatil, 30 jours stable).
Les titres retenus obtiennent un historique initial de deux ans, puis des mises à jour incrémentales avec recouvrement.
Le collecteur exporte les historiques prioritaires et leur manifeste.
La base SQLite est sauvegardée sur history-store-<N> ou history-store-discovery.
Le job merge fusionne les 12 artefacts en un seul bourse-pepites-market-data.
Le run 2 récupère l'artefact, analyse les historiques hors ligne et applique le funnel existant, sans modifier les règles ATR.
Le tableau de bord lit suivi.json et affiche les résultats. Il n'affiche que les titres envoyés sur Telegram (alertes enregistrées dans suivi.json) ; les chutes détectées mais non envoyées n'apparaissent pas.

7. Corrections techniques intégrées dans cette version
- Découverte unique de l'univers (jobs discover-universe en 12 bandes de prix puis merge-universe ; les shards de collecte ne lancent jamais le screener).
- Les shards consomment l'artefact d'univers et ne lancent jamais le screener ; artefact absent = échec sans découverte de secours.
- Il n'existe plus de file a_verifier ni de file JSON a_reessayer (règle du 2026-12-18) : les données inconnues sont acceptées avec le flag `incomplete`.
- Depuis le 2026-12-21, un historique de 160 à 209 séances est accepté avec l'avertissement « ⚠️ Attention historique faible » ; sous 160 séances, le titre reste exclu.
- Depuis le 2026-12-20, les historiques en échec sont repris titre par titre dans un second passage, puis suivis dans la table SQLite `history_retry` (voir README, règle 2026-12-20).
- L'ISIN est cherché dans plusieurs sources sans clé (Yahoo, yfinance, Aandelenpagina, référentiel Twelve Data). Un titre sans ISIN reste dans le run avec un avertissement ⚠️.
- Un spread inconnu est accepté sans flag `incomplete` ; un spread connu supérieur à 2 % est rejeté.
- Une page Yahoo répétée entraîne une subdivision de la tranche de prix ; si la tranche devient trop étroite sans pagination complète, l'univers est signalé incomplet.
- Les réponses GDELT vides ou en erreur sont mises en cache via le cache d'actualités SQLite.
- Le scanner run 2 utilise une limite de 300 minutes.
- La trajectoire du tableau de bord se base sur la probabilité Monte-Carlo et le cours réel est toujours blanc.
- Le fichier Git ignore est nommé .gitignore.
- TTL poubelle différencié par raison (7 jours volatil, 30 jours stable).
- screener_bands() filtré contre CFG.price_min/max (économie de quota Yahoo).
- github_write fait une copie locale systématique après succès API (cohérence git add Run 2).
- merge_shards : history_refresh_hours dynamique + retour 2 sur mismatch.

8. Vérifications et limites
Les contrôles exécutés sur cette version : compilation des scripts Python, lecture des deux workflows YAML et tests automatisés (pytest -q .github/workflows/tests). Le nombre exact de tests réussis est à relever dans la sortie pytest du jour ; il évolue à chaque ajout. Cela ne prouve pas à lui seul que Yahoo, GDELT, Aandelenpagina ou GitHub Actions fonctionneront sans incident lors de la prochaine exécution réelle. Une validation en conditions réelles reste nécessaire.

Lancement et paramètres réellement présents dans les workflows

Run 1 (workflow_dispatch par Cronjob.org ou manuel, entrées reset_universe et reset_all) :
- tests bloquants (job tests, timeout 15 min, pytest -q .github/workflows/tests)
- reset-universe (conditionnel `reset_all`, timeout 60 min) : vide les tables d'univers de la base de découverte et des 12 bases de shards, sauvegarde avec FORCE_SNAPSHOT_SAVE=1 (uniquement dans ce job)
- discover-universe (matrix 12 shards, --max-runtime 60, timeout 90 min, SHARD=discovery, --discover-only)
- merge-universe (fusion des 12 shards, sauvegarde de la base de découverte uniquement si la fusion réussit)
- collect (12 shards, --max-runtime 170, timeout 185 min, YAHOO_INTERVALLE_MIN_SECONDES=2, YAHOO_MAX_WORKERS=2, TAILLE_LOT_TELECHARGEMENT=25, --universe-file universe_data/universe.json)
- merge (merge_shards.py merge --shards-root shards --out pipeline_data --expected 12, puis verify)

Run 2 (workflow_run ou workflow_dispatch, entrée facultative memory_run_id pour choisir le run mémoire source ; sans valeur, le dernier run mémoire terminé est utilisé et affiché dans les logs) :
- --offline-data-dir pipeline_data --max-runtime 300, timeout 330 min
- aucun appel Yahoo (testé par test_offline_scanner_makes_no_yahoo_requests)