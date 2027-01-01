# CHANGELOG — Bourse Pépites

## [2027-01-01] — Conflit `suivi.json` : nouvelle alerte du scan conservée

- **Demande de l'utilisateur** : ajouter un test du cas où le run 2 ajoute une alerte dans `suivi.json` pendant que le run 1 change `collecte_maj`. La résolution doit garder l'alerte du scan et le `collecte_maj` du run 1.
- **Workflow `bourse-pepites.yml`** : la résolution ne compare plus le scan à `origin/main`, mais `origin/main` (stage `:2:`) à l'ancêtre commun (`:1:`) hors `collecte_maj`. Si `origin/main` n'a changé que `collecte_maj`, la version du scan est gardée en entier (nouvelle alerte comprise) avec le `collecte_maj` du run 1. Sinon, ou si l'ancêtre commun manque, le job échoue avec `resolution manuelle requise`.
- **Tests** : `test_save_step_keeps_new_scan_alert_and_collection_timestamp` (rebase réel en conflit, nouvelle alerte + `collecte_maj` du run 1 dans le commit poussé) ; le test de refus utilise maintenant un run 1 qui change aussi une alerte.
- **Inchangé** : scanner, seuils, écritures différées, aucune dépendance.

## [2027-01-01] — Conflit de rebase sur `suivi.json` résolu automatiquement

- **Demande de l'utilisateur** : l'étape « Sauvegarder les fichiers de suivi » ne doit plus échouer quand `origin/main` a changé `collecte_maj` (run 1) pendant que le run 2 change `maj`.
- **Workflow `bourse-pepites.yml`** : si `git pull --rebase` échoue, l'étape vérifie que seul `suivi.json` est en conflit et que la version distante (stage `:2:`) et la version du scan (stage `:3:`) ne diffèrent que par `maj` et `collecte_maj`. Elle garde alors la version du scan et reprend `collecte_maj` de `origin/main`, puis `git add suivi.json` et `GIT_EDITOR=true git rebase --continue` avant le push. Tout autre conflit échoue avec un message explicite (`resolution manuelle requise`).
- **Inchangé** : scanner, seuils, écritures différées, aucune dépendance.
- **Tests et documentation** : `.github/workflows/tests/test_scanner_static.py` (test réel de rebase en conflit), AGENTS.md, NOTES_CORRECTIONS.md.

## [2027-01-01] — Filtre entreprises : une fiche vide est refusée (cas 21ON.DE)

- **Demande de l'utilisateur** : renforcer le filtre « entreprises seulement » pour écarter les produits sans fiche Yahoo, comme l'ETP 21ON.DE, sans changer les seuils.
- **Modification** : `is_company_security(info)` refuse désormais une fiche vide ou absente, et une fiche sans aucun champ d'identité d'entreprise (nom, secteur, activité, description, pays, siège, site). Un produit dont la fiche Yahoo est vide (21ON.DE) ne passe plus dans les funnels chute et pépite. Le filtre reste appliqué au même endroit, avant les seuils.
- **Effet connu** : un titre réel dont la fiche Yahoo est vide est aussi écarté tant que sa fiche reste vide.
- **Inchangé** : tous les seuils des funnels pépite et chute, une alerte par run, tri par `p_win`. Aucun appel réseau, aucune dépendance.
- **Tests et documentation** : `.github/workflows/tests/test_chutes_2026_12_29.py`, AGENTS.md, README.md, NOTES_CORRECTIONS.md.

## [2027-01-01] — Le site n'affiche que les titres envoyés sur Telegram

- **Demande de l'utilisateur** : retirer du site les titres détectés mais non achetés, et n'afficher que les titres envoyés sur Telegram.
- **Site `index.html`** : suppression du bloc « Chutes détectées (dernier scan) » (`#chutes` et son rendu depuis `derniere_execution.json`). Les seules cartes affichées viennent de `suivi.json` ; `enregistrer_alerte` n'ajoute une alerte que si l'envoi Telegram a réussi (`send_telegram`).
- **Inchangé** : scanner, seuils, `audit.chutes` dans `derniere_execution.json`, `suivi.json`. Aucun appel réseau, aucune dépendance.
- **Tests et documentation** : `.github/workflows/tests/test_chutes_2026_12_29.py`, AGENTS.md, README.md, NOTES_CORRECTIONS.md.

## [2027-01-01] — Verrouillage du SHA entre le run 1 et le run 2

- **Demande de l'utilisateur** : le run 2 récupère exactement le commit du run 1 et l'écrit dans ses logs.
- **Workflow `bourse-pepites.yml`** : l'étape `memory_run` passe avant la récupération du dépôt. Elle lit `head_sha` du run mémoire choisi (`getWorkflowRun`), l'exporte, et le job échoue si ce commit est illisible. Le dépôt est récupéré à ce commit (`ref: ${{ steps.memory_run.outputs.head_sha || github.sha }}`). Une étape « Verifier le commit du code analyse » affiche le commit du run 1 et celui du run 2, et échoue s'ils diffèrent.
- **Inchangé** : un seul artifact, run 2 strictement hors ligne, aucune dépendance.
- **Tests et documentation** : `.github/workflows/tests/test_pipeline_robustness.py`, AGENTS.md, README.md, NOTES_CORRECTIONS.md.

## [2027-01-01] — Entreprises seulement aussi pour les pépites ; alertes 3NVD.AS effacées

- **Demande de l'utilisateur** : appliquer le filtre « entreprises seulement » aux pépites comme aux chutes, et effacer 3NVD.AS.
- **Ajout** : dans `run_scan`, la boucle des alertes pépites (`scored`) appelle `is_company_security` après le dossier d'exclusion et avant le tri ; compteur `non_company_filtered`, exposé dans `audit.funnel`.
- **Données** : l'alerte 3NVD.AS est retirée de `suivi.json` (restent GIL.DE et GDS.PA).
- **Inchangé** : tous les seuils du funnel pépite et du funnel chute, une alerte par run, tri par `p_win`. Aucun appel réseau, aucune dépendance.
- **Tests et documentation** : `.github/workflows/tests/test_chutes_2026_12_29.py`, AGENTS.md, README.md, NOTES_CORRECTIONS.md.

## [2026-12-30] — Alertes de chute : entreprises seulement (produits à effet de levier exclus)

- **Demande de l'utilisateur** : exclure de l'alerte de chute les produits à effet de levier comme 3NVD.AS ; seules les entreprises doivent être alertées.
- **Ajout** : `is_company_security(info)` écarte les ETP, ETC, ETN, ETF, UCITS, warrants et produits à effet de levier (`PRODUIT_NON_ENTREPRISE_RE` sur `longName`/`shortName`, `quoteType` et `typeDisp` via `TYPES_NON_ENTREPRISE`). Yahoo classe 3NVD.AS en `quoteType EQUITY` : le nom est donc examiné aussi. Une fiche vide ou absente n'est pas un indice de produit et reste autorisée.
- **Effet** : un produit écarté ne passe plus dans `run_scan` avant les seuils ; compteur `drop_non_company_filtered` (audit `audit.chutes.produits_exclus`).
- **Inchangé** : baisse ≥ 50 % sur 30 séances, chance ≥ 60 % sur 252 séances, gain net ≥ 10 %, une alerte par run, tri par `p_win`, dossier d'exclusion, funnel pépite. Aucun appel réseau, aucune dépendance.
- **Tests et documentation** : `.github/workflows/tests/test_chutes_2026_12_29.py`, AGENTS.md, README.md, NOTES_CORRECTIONS.md.

## [2026-12-30] — Chance de réussite sur 1 mois, 6 mois et 1 an dans l'alerte de chute

- **Demande de l'utilisateur** : donner un pourcentage de réussite sur 1 an, mais aussi sur 1 mois et 6 mois.
- **Ajout** : `CHUTE_HORIZONS` = (« 1 mois », 21), (« 6 mois », 126), (« 1 an », 252) et `chute_probability_horizons(h, stop_pct, seed, news_score)`. Un seul tirage Monte-Carlo sur 252 séances (même cible fixe de 10 % net après frais et prélèvements, même stop, rendements recentrés) ; pour chaque durée, `p_win` est la part des simulations qui atteignent la cible avant le stop dans cette durée. Les probabilités ne baissent jamais avec une durée plus longue, et la valeur à 252 séances est identique au `p_win` de `chute_probability`.
- **Alerte Telegram** : `format_drop_alerts` affiche « Chance d'atteindre la cible (indicatif) : 1 mois : X% | 6 mois : Y% | 1 an : Z% ». L'ancien format à un an reste utilisé si `p_win_horizons` est absent.
- **Données** : `run_scan` transmet `p_win_horizons` dans les candidates de chute.
- **Inchangé** : filtre et tri sur le `p_win` à 252 séances (60 % minimum), seuils, détection, gain net, dossier d'exclusion. Aucun appel réseau, aucune dépendance.
- **Tests et documentation** : `.github/workflows/tests/test_chutes_2026_12_29.py`, AGENTS.md, README.md, NOTES_CORRECTIONS.md.

## [2026-12-30] — Analyse de la baisse dans l'alerte de chute (pourquoi la baisse, pourquoi un rebond, risques)

- **Demande de l'utilisateur** : dans la présentation de l'entreprise, dire pourquoi le titre a autant chuté et pourquoi il pourrait remonter, avec un avis fiable et juste.
- **Ajout** : nouvelle fonction `company_analysis(alert)` et trois lignes en français après « Présentation : … » dans `format_drop_alerts` : « Pourquoi la baisse : … », « Pourquoi ça pourrait remonter : … », « Risques : … ». Texte construit strictement hors ligne avec l'alerte (ampleur, durée, RSI, actualités) et la fiche fondamentale (`profitMargins`, `operatingMargins`, `returnOnEquity`, `debtToEquity`, `freeCashflow`, `revenueGrowth`, `earningsGrowth`, `currentRatio`, `targetMeanPrice`, `numberOfAnalystOpinions`, `recommendationKey`). Aucun appel réseau, aucune dépendance, aucun seuil changé.
- **Justesse** : quand aucune actualité n'est disponible, la ligne dit que la cause exacte n'est pas dans les données hors ligne. Les points faibles (marge nette négative, dette élevée, liquidité tendue, tendance baissière sous la MM200) sont toujours affichés dans « Risques ». Le message finit par « la baisse peut continuer : le stop limite la perte, il ne l'empêche pas. Un avis n'est pas une garantie de gain. ». Aucun gain n'est promis.
- **Données transmises** : `run_scan` ajoute `trend` aux candidates de chute et transmet la fiche fondamentale (`d["fundamentals"] = drop_info`) aux alertes de chute.
- **Limite** : les alertes pépite gardent uniquement la présentation (pas de ligne d'analyse).
- **Tests et documentation** : `.github/workflows/tests/test_chutes_2026_12_29.py`, AGENTS.md, README.md, NOTES_CORRECTIONS.md.

## [2026-12-30] — Présentation en français de l'entreprise dans les alertes

- **Demande de l'utilisateur** : la description anglaise qui suivait le RSI dans l'alerte de chute était inutile. Elle est remplacée par une petite présentation de l'entreprise en français.
- **Correction** : nouvelle fonction `company_presentation(alert)` et ligne « Présentation : … » dans `format_drop_alerts` et `format_alerts`, à la place de « Description : … ». Le texte est construit strictement hors ligne avec les champs de la fiche de collecte : pays, secteur, activité, siège et site, traduits par les tables internes `PAYS_FR`, `SECTEUR_FR`, `ACTIVITE_FR` (aucun appel réseau, aucune dépendance ajoutée). Exemple : « Ramsay Générale de Santé SA est une société française du secteur de la santé (cliniques et établissements de soins). Siège : Saint-Ouen-sur-Seine. Site : ramsaysante.fr. »
- **Données transmises** : `run_scan` ajoute `country`, `sector`, `industry`, `city` et `website` aux alertes pépite et chute (lus dans `metadata.json` hors ligne).
- **Sans informations** (ETP, fiche vide) : « Présentation non disponible. ».
- **Inchangé** : seuils, détection, probabilité, gain net, tri, dossier d'exclusion.
- **Tests et documentation** : `.github/workflows/tests/test_chutes_2026_12_29.py`, `test_infos_titres_2026_12_29.py`, AGENTS.md, README.md, NOTES_CORRECTIONS.md.

## [2026-12-30] — Chance de remontée des chutes : 60 % de chance de gagner 10 % net

- **Cause** : `chute_probability` calibrait la cible par recherche binaire pour que la probabilité tombe juste au-dessus de 60 %. Les alertes affichaient donc toutes « 60.0% » (3000 ou 3001 simulations sur 5000), avec des cibles différentes selon le titre : le seuil n'était pas une probabilité réelle.
- **Correction (règle explicite de l'utilisateur)** : comme le funnel pépite, la cible est maintenant fixe : la hausse nécessaire pour gagner **10 % net** (`MIN_NET_GAIN_PCT`) après frais de courtage (0,35 % par transaction) et prélèvements (18,6 %), depuis le prix d'achat maximal (cours × 1,01), soit environ +14,2 % du cours (`drop_net_target_pct`). `p_win` est la part réelle des simulations qui atteignent cette cible avant le stop sur 252 séances : elle varie selon le titre et le stop. Le titre est écarté si `p_win` < 60 % (`drop_below_probability`) ou si le gain net à la cible est < 10 % (`drop_below_net_gain`).
- **Choix de l'alerte** : une seule alerte de chute par run ; comme pour les pépites, tri par `p_win` décroissant (chance de réussite prioritaire), puis par gain net en euros décroissant en cas d'égalité.
- **Alerte Telegram** : `format_drop_alerts` affiche maintenant « Gain après taxe/impôt : … € (10.0%) » comme le message pépite ; la ligne « Chance d'atteindre la cible sur 1 an (252 séances, indicatif) » montre la probabilité réelle.
- **Télémétrie** : `audit.chutes` ajoute `gain_net_min_pct` et `sous_gain_net` ; le funnel ajoute `drop_below_net_gain`.
- **Inchangé** : seuils de détection (baisse ≥ 50 % sur 30 séances), stop `max(0,8 %, 2 × ATR)`, horizon 252 séances, dossier d'exclusion, alerte unique par run, seuils du funnel pépite (`MIN_NET_GAIN_PCT` 10.0, `MIN_WIN_PROBABILITY` 0.60, paliers, ATR, Monte-Carlo).
- **Documentation et tests** : README.md, AGENTS.md, NOTES_CORRECTIONS.md et `.github/workflows/tests/test_chutes_2026_12_29.py`.

## [2026-12-29] — Informations des titres dans les alertes (GIL.DE)

- **Cause du bug GIL.DE** : la fiche de fondamentaux de GIL.DE (nom DMG MORI AKTIENGESELLSCHAFT, description complète) existait en base mais datait du 23/12, plus vieille que le cache court de 3 h : `export_cumulative_cache` ne la transmettait plus dans `metadata.json`. L'alerte affichait donc le ticker, sans description. Et `resolve_isin` refusait la place `XETA` d'Aandelenpagina car elle était comparée à `XFRA`, donc pas d'ISIN.
- **Corrections** : `export_cumulative_cache` transmet l'identité (nom, ISIN, description, secteur, industrie) des fiches même anciennes pour les titres exportés. `resolve_isin` compare des groupes de places (`VENUE_ALIASES` : XETA/XETR/XFRA, MTAA/XMIL, WBAH/XWBO...) et interroge le ticker avec et sans suffixe. Nouvelle source ISIN : liste officielle Euronext (`resolve_isin_euronext`). Nouveau nom de secours : OpenFIGI (`resolve_company_name_figi`, sans clé, 2,5 s entre appels). Le profil Aandelenpagina remplit aussi le nom et sait lire les descriptions en dict.
- **Alertes** : `run_scan` (pépite et chute) lit l'ISIN via `resolve_isin_chain` (donc aussi le registre local). Google n'est pas utilisable à l'heure de l'alerte : le scan est strictement hors ligne et Google n'a pas d'API gratuite. La recherche se fait à la collecte ; vérifié en réel sur GIL.DE : ISIN `DE0005878003` trouvé par Aandelenpagina, nom confirmé par OpenFIGI, et message Telegram simulé « Chute : DMG MORI AKTIENGESELLSCHAFT (DE0005878003) » avec description et sans avertissement.
- **Tests et documentation** : `.github/workflows/tests/test_infos_titres_2026_12_29.py`, `test_reprise_isin_sources.py` (étape Euronext), README.md, AGENTS.md.

## [2026-12-29] — Détection des chutes de prix

- **Chutes de prix** : nouveau détecteur `detect_drop(h)` indépendant du score technique. Un titre est retenu si sa dernière clôture baisse d'au moins `CHUTE_MIN_PCT` (défaut 50,0 %) depuis le plus haut close des `CHUTE_FENETRE_SEANCES` séances précédentes (défaut 30, maximum). Exemples vérifiés avec les cours réels : Stellantis 27/10/2026 3,713 € → 17/11/2026 3,32 € (−10,6 % en 15 séances, −22,5 % depuis le plus haut à 4,284 €, détecté seulement avec un seuil plus bas) ; GIL.DE (DMG MORI) 47,7 € → 22,6 € (−52,6 % en 19 séances).
- **Chance de remontée sur 1 an** : `chute_probability(h, stop_pct)` simule 5000 trajectoires sur 252 séances avec les rendements des 500 dernières séances recentrés (la chute passée n'est pas prolongée). La cible est la plus forte hausse dont la chance d'être atteinte avant le stop sur 1 an est d'au moins 60 % (`CHUTE_PROBABILITE_CIBLE`). Un titre dont même la cible minimale (5 %) reste sous 60 % est écarté (`drop_below_probability`). Corrige l'ancienne probabilité à 0,0 % (horizon 30 séances, cible ATR inatteignable après une chute).
- **Alerte et suivi** : une seule alerte de chute par run (la plus forte baisse hors dossier d'exclusion, avec probabilité ≥ 60 %), format `format_drop_alerts` (« Chance d'atteindre la cible sur 1 an (252 séances, indicatif) »), enregistrement dans `suivi.json` avec `strategie="chute"` et `horizon` = 252 séances. Les seuils existants du funnel pépite ne changent pas.
- **Télémétrie et tableau de bord** : `derniere_execution.json` reçoit `audit.chutes` (fenêtre, seuil, horizon, probabilité cible, nombre détecté, écartés pour probabilité, 10 plus fortes baisses) ; le tableau de bord affiche le bloc « Chutes détectées (dernier scan) ».
- **Documentation et tests** : README.md, AGENTS.md et `.github/workflows/tests/test_chutes_2026_12_29.py`.

## [2026-12-26] — Corrections de l'audit des runs #104–#106

- **Suivi** : le compteur `seances` ne compte plus la séance du jour de l'alerte quand l'alerte est donnée après la clôture (exemple : alerte le 22/12 à 23:00 → `seances=2` le 24/12). Un `suivi.json` local corrompu est copié en `suivi.json.corrompu` avant relecture distante. Les écritures locales sont atomiques et un échec d'écriture est journalisé.
- **Tableau de bord** : `p_win: null` n'affiche aucune trajectoire (légende « trajectoire non calculée »), au lieu d'une trajectoire rouge. Les actions `memoire_alertes.json` sont lues et fusionnées au chargement sans écraser un choix local. Plus de `onclick` inline (délégation `data-action`, apostrophe échappée). Saisies validées (prix positifs, quantité entière positive).
- **Dossier d'exclusion** : échec fermé. Si `suivi.json` est illisible sur GitHub, le scan n'envoie aucune alerte (`ExclusionFolderError`).
- **Gain net** : vérifié au prix d'achat maximal (`prix × 1,01`), le plus défavorable ; seuils `MIN_NET_GAIN_PCT` et `MIN_WIN_PROBABILITY` inchangés.
- **Découverte et fusion** : `merge_universe._apply_shard_updates` est transactionnel (rollback et fusion en échec) ; les bandes reprises figurent dans `completed_bands`. `merge_shards.py` retourne 2 pour tout écart de comptage, même avec des shards manquants.
- **Persistance** : `persist_history.save` contrôle le résultat du checkpoint WAL et refuse la sauvegarde si le fichier `-wal` reste présent.
- **Collecte** : une limite Yahoo sur les fondamentaux met les fondamentaux en pause pour le run sans arrêter la collecte des historiques. Un 404 Euronext n'est plus compté comme échec ; une correspondance ISIN par le nom seul exige une place confirmée.
- **Workflows** : le job `scan` valide les JSON avant commit et se positionne explicitement sur la branche source ; `test-telegram.yml` a permissions, concurrence et timeout. Aucun `schedule` GitHub (Cronjob.org conservé).
- **Tests** : nouveau fichier `.github/workflows/tests/test_corrections_2026_12_26.py` ; le test de reset isole `bp.REJECTION_FILE` pour ne plus supprimer `memoire_rejets_24h.json`.

## [2026-12-25] — Dépôt Bourse_Pepites_2.0 autonome et site migré

- **Planification** : Cronjob.org reste le déclencheur du workflow mémoire de `Bourse_Pepites_2.0` via `workflow_dispatch`. Aucun `schedule` GitHub Actions n'est ajouté. Le run 2 suit par `workflow_run`.
- **Site** : GitHub Pages est activé sur `Bourse_Pepites_2.0` à l'adresse `https://charlybtn.github.io/Bourse_Pepites_2.0/`. Le tableau de bord lit uniquement `suivi.json` et `derniere_execution.json` de `Bourse_Pepites_2.0` et synchronise les choix vers son `memoire_alertes.json`.
- **Ancien dépôt supprimé** : `charlybtn/Bourse_Pepites` et son site ne sont plus utilisés.
- **Tests et documentation** : `test_scanner_static.py`, README.md, AGENTS.md, GUIDE_COMPLET_DEPOT.md, NOTES_CORRECTIONS.md mis à jour.

## [2026-12-25] — Gain net minimal en pourcentage et alerte unique

- **Gain net minimal** : suppression du seuil fixe de 40 € (`MIN_NET_GAIN_EUR`). Nouveau seuil `MIN_NET_GAIN_PCT` (défaut 10.0) : le gain net doit atteindre 10 % du montant investi après frais et prélèvements, soit 25 € nets sur 250 €. Le budget par titre reste 250 € (`BUDGET_PAR_TRADE`).
- **Télémétrie** : `config.min_net_gain_pct`, `audit.potential_net_gain_eur.min_net_gain_pct_required`, `near_misses[].net_pct` et `near_misses[].min_net_gain_pct`.
- **Alerte unique** : parmi tous les titres qui passent les filtres et qui ne sont pas dans le dossier d'exclusion, une seule alerte est retenue. Priorité à la chance de réussite (`p_win` décroissant), puis au gain net en euros en cas d'égalité. `MAX_ALERTES_PAR_RUN` est supprimé.
- **Dossier d'exclusion aligné sur le site** : suppression du délai fixe anti-spam de 30 jours (`DELAI_ANTI_SPAM_JOURS`, `anti_spam_days`). Un titre envoyé sur Telegram reste exclu tant que son alerte est ouverte dans `suivi.json` (`achat`/`en_cours`). Il sort du dossier après une vente, une suppression (« Je ne l'ai pas prise ») ou une fermeture automatique (objectif, stop, délai de 30 séances). Le tableau de bord écrit ces actions dans `memoire_alertes.json` via l'API GitHub avec un jeton stocké sur le téléphone ; le scan lit ce fichier via `load_exclusion_tickers`.
- **Tests et documentation** : `test_scanner_static.py`, `test_corrections_2026_12_25.py`, README.md, AGENTS.md, GUIDE_COMPLET_DEPOT.md, NOTES_CORRECTIONS.md et index.html mis à jour.

## [2026-12-24] — Corrections du rapport DeepSeek et harmonisation des docs

- **Shards divergents** : `merge_universe.py` ne filtre plus les shards dont le `generation_id` diffère. Tous les shards sont fusionnés, le statut est forcé à `incomplete` et `generation_ids`, `generation_conflict`, `divergent_shards` sont publiés dans `universe.json` et le manifest.
- **Suivi, lecture différée** : si `suivi.json` local est absent, `suivi._read` lit le fichier distant même avec `GITHUB_WRITE_DEFER=1`. Les alertes distantes ne sont plus écrasées.
- **Fusion SQLite** : une table ignorée par `persist_history._merge_missing_rows` (colonnes différentes, clé primaire ou colonne de fraîcheur absente) est signalée par un message `Fusion partielle` sur la sortie d'erreur.
- **Tests** : nouveau fichier `.github/workflows/tests/test_corrections_2026_12_24.py`.
- **Documentation harmonisée** : README, AGENTS.md, GUIDE_COMPLET_DEPOT.md, NOTES_CORRECTIONS.md et memoire_poubelle/README.md alignés sur le code (spread inconnu sans `incomplete`, reprise des bandes par cache, statut de l'univers, écriture différée, TTL de la poubelle, dépendances). Variable `VERIFICATION_MAX_PAR_RUN` retirée du workflow collect.

## [2026-12-23] — Corrections de l'audit interne

- **Suivi, écritures différées** : `suivi._read` lit seulement `suivi.json` local quand `GITHUB_WRITE_DEFER=1`. Deux alertes du même run ne s'effacent plus.
- **Suivi, expiration** : `actualiser_suivi` compare l'horizon au champ `seances` (séances depuis la date d'alerte) et non plus au nombre total de lignes de l'historique, qui inclut 20 séances de contexte.
- **Curseur de collecte** : `load_shard_universe` relit la progression dans la table `discovery_state` (clé `progress:<fichier>`) quand le fichier local est absent. Un shard ne repart plus du curseur 0 à chaque run.
- **Ordre de collecte** : nouveaux candidats triés par `_sort_candidates_by_history_age` (sans historique d'abord, puis historique le plus ancien).
- **Poubelle** : `_active_trash_tickers` supprime aussi les anciennes entrées `not_pea` (filtre PEA supprimé le 2026-12-22).
- **Télémétrie** : `derniere_execution.json` publie `score_min` et `min_volume_ratio` dans `config`.
- **Tableau de bord** : si aucune date d'historique n'atteint la date d'alerte, la trajectoire part de la fin de l'historique (`ia = n`) au lieu du premier point.
- **Guide** : filtre de capitalisation et TTL de 14 jours retirés (sections 6 et 7).
- **Tests** : `.github/workflows/tests/test_corrections_2026_12_23.py` couvre les deux bugs de `suivi.py`, le curseur, le tri, la poubelle et la télémétrie.

## [2026-12-23] — Paliers de probabilité selon le score

- **Règle validée** : le seuil de probabilité baisse par paliers quand le score technique dépasse le minimum de 40 : 55 → 59 %, 70 → 57 %, 85 → 56 %, 100 → 55 %. L'intervalle 40–54 reste à 60 %. Le plancher est 55 %.
- **Plancher économique** : le seuil ne descend jamais sous le seuil de rentabilité (`p_break_even + 0,05`, plafonné à 0,75).
- **Inchangé** : borne basse statistique 0,40, gain net minimal 40 €, calcul sur le score technique.
- **Télémétrie** : `derniere_execution.json` publie `probability_score_tiers` dans `config` ; `near_misses` affiche le seuil effectif `p_min`.
- **Simulation sur le run précédent** : 3 titres passent en plus le filtre probabilité (UNI.MC, 0A0X.L, DNQ.F), aucun n'atteint 40 € de gain net. 0 alerte en plus.
- **Docs** : README, AGENTS.md et GUIDE_COMPLET_DEPOT.md alignés.
- **Tests** : paliers, plancher de rentabilité, borne basse et gain net verrouillés.

## [2026-12-23] — Seuil technique assoupli

- **Moyenne 200 jours conservée** : le critère `cours au-dessus de la MM200` reste à 20 points, sans changement.
- **Volume** : `VOLUME_RATIO_MIN` passe de 1,5 à 1,0 par défaut. Le titre gagne 15 points si le volume du jour atteint au moins la moyenne des 20 séances.
- **Score minimum** : `SCORE_MIN` passe de 50 à 40 par défaut. Les autres critères et leurs points ne changent pas.
- **Docs** : README, AGENTS.md et GUIDE_COMPLET_DEPOT.md alignés.
- **Tests** : `pytest -q .github/workflows/tests` → 179 tests réussis.

## [2026-12-22 nuit] — Suppression de 4 filtres

- **Filtres supprimés, sans remplacement** : capitalisation < 20 M€ (`Config.min_market_cap`, `CAPITALISATION_MIN_EUR` dans le workflow, raison `capitalisation_sous_seuil`), type non action (`quoteType` non EQUITY, raison `instrument_non_action`), spread inconnu promu en `incomplete` (`spread_inconnu`, compteur `spread_unknown_promoted`), filtre PEA (`Config.pea_filter`, `FILTRE_PEA`, `PEA_COUNTRIES`, `pea_eligible`, raison `not_pea`).
- **Poubelle** : `_active_trash_tickers` supprime les anciennes entrées `capitalisation_sous_seuil` et `instrument_non_action` pour que ces titres soient réévalués. Leurs TTL sont retirés de `TRASH_TTL_BY_REASON`.
- **Diagnostics** : `rejected_market_cap`, `rejected_type` et `spread_unknown_promoted` retirés du screener ; clés manifest `screener_rejected_type` et `screener_spread_unknown_promoted` retirées. La capitalisation inconnue et le type inconnu restent des flags `incomplete` informatifs. Euronext n'ajoute plus `spread_inconnu`.
- **Tests** : `pytest -q .github/workflows/tests` → 173 tests réussis.

## [2026-12-22 soir] — Découverte plus complète, reprise des bandes, source Euronext

- **Reprise des bandes en échec** : chaque bande de découverte terminée est enregistrée dans la table `discovery_state` (clé `band:<low>-<high>`, âge max `DECOUVERTE_BANDE_CACHE_JOURS` = 7 j). Si un shard manque ou si une bande est incomplète (coupe-circuit Yahoo, délai), `merge_universe.py` la complète avec le dernier résultat complet de la bande. Champs `recovered_bands` et `recovered_symbols` dans `universe.json` et `universe_manifest.json`. Le cache est vidé par `reset_universe_all`.
- **2e requête de découverte sans `intradayprice`** : `_list_band` lance en plus une requête Yahoo sur `eodprice` (même bande, mêmes places), puis filtre localement le prix dans la bande et fusionne sans doublon (`_list_band_eod`). Compteurs `eodprice_received` / `eodprice_added`. Vérifié en direct : la requête eodprice retrouve un titre dont `intradayprice` est nul (`CTPNV.AS`).
- **Source d'historique Euronext Live** (`market_data_sources.py`) : liste officielle des actions des marchés réglementés Euronext (773 actions EUR, 6 places : Paris, Amsterdam, Bruxelles, Lisbonne, Milan, Dublin) + historique quotidien OHLCV ajusté CSV (2 ans max), sans clé. `euronext_history_frame` complète un historique Yahoo absent ou sous le plancher (`EURONEXT_HISTORIQUE=1` dans le job `collect`). Les titres en quarantaine couverts par Euronext sont retentés une fois, puis requarantainés avec la raison `historique_tres_court_euronext_verifie` s'ils échouent encore. Nouveaux compteurs `history_euronext_*` (manifest + `merge_shards.py`).
- **Découverte complémentaire Euronext** (`EURONEXT_DECOUVERTE=1` dans le job `merge-universe`) : ajoute les actions Euronext absentes du screener Yahoo, mêmes seuils (EUR, prix, liquidité), en `incomplete` (capitalisation et spread inconnus), sans reprendre la poubelle active ; ISIN enregistrés dans `isin_registry` (source `euronext`). Mesure sur le run #15 : 253 actions Euronext hors univers Yahoo, 42 passent prix + liquidité, 31 déjà en poubelle → 11 nouveaux titres.
- **Tests** : `pytest -q .github/workflows/tests` → 173 tests réussis. Vérifs locales en plus : requête eodprice, reprise de bande manquante, complément Euronext, secours historique Euronext.

## [2026-12-22] — Moins de requêtes Yahoo et un seul commit par scan (Pépites 2.0)

- **Quarantaine des historiques courts** : les titres dont l'historique est sous le plancher (`historique_tres_court_moins_60`, `historique_tres_court_60_a_plancher`) sont inscrits dans la table SQLite `history_quarantine` du shard (`agents_bourse.py`) et ignorés par la collecte pendant 30 jours (`HISTORIQUE_COURT_QUARANTAINE_JOURS`). Ils ne sont plus inscrits dans `history_retry`. Le manifeste porte `short_history_quarantined` et `short_history_quarantined_this_run`. La table est fusionnée par `persist_history.py` et vidée par `reset_universe_all`. Constat du run #3 : 10 466 titres demandés, 1 455 historiques reçus, 9 580 échecs « historique très court < 60 séances ».
- **Un seul commit par scan** : `GITHUB_WRITE_DEFER=1` dans le job `scan` de `bourse-pepites.yml`. `github_write` et `suivi._write` écrivent seulement en local ; l'étape Git « Sauvegarder les fichiers de suivi » fait un seul commit (suivi, rejets, alertes, télémétrie) au lieu de trois à quatre. Les builds Pages annulés disparaissent.

## [2026-12-21] — Pépites 2.0 (nouveau dépôt propre)

- **Nouveau départ** : dépôt neuf sans l'historique Git de l'ancien dépôt (7 117 commits, 306 Mo). Les fichiers d'état repartent de valeurs vides.
- **Point 1 — progression sans bruit** : `collect_market_data.py` n'appelle plus `save_scan_progress` à chaque lot. `save_scan_progress` (`agents_bourse.py`) n'écrit plus sur GitHub pour une génération d'univers de shard : fichier local + table `discovery_state` du shard. Enregistrement une seule fois en fin de shard. `PROGRESSION_GITHUB_SYNC=1` rétablit l'envoi GitHub.
- **Point 2 — workflows** : `cache_bourse.sqlite3` retiré des étapes `actions/cache` (découverte et collecte) ; `cache: pip` ajouté aux jobs `collect` et `merge` ; `discover-universe` passe de `timeout-minutes: 30` à `90` pour couvrir `--max-runtime 60`.
- **Point 3 — audit d'efficacité** : bloc `audit` dans `derniere_execution.json` (compteurs du funnel et gain net potentiel `min`/`median`/`max`, nombre de titres atteignant `min_net_gain_required`). Aucun seuil modifié (choix A conservé).
- **Docs** : README, AGENTS.md et GUIDE_COMPLET_DEPOT.md alignés (cache Actions, timeout découverte, progression, audit).
- **Tests** : `pytest -q .github/workflows/tests` → 173 tests réussis.

## [2026-12-21] — Historiques faibles acceptés avec avertissement

- **Règle** : un historique de 160 à 209 séances n'est plus rejeté. Il est exporté, analysé par le scanner, et l'alerte affiche « ⚠️ Attention historique faible : N séances ». Sous 160 séances, le titre reste exclu (la simulation exige 150 rendements, plus une marge pour la séance partielle).
- **Code** : constantes `HISTORY_FULL_SESSIONS` (210) et `HISTORY_WEAK_MIN_SESSIONS` (160, réglable par `HISTORIQUE_FAIBLE_MIN_SEANCES`) remplacent les seuils 210 en dur (`agents_bourse.py`, `collect_market_data.py`). `indicators()` renvoie `weak_history` et `history_sessions` ; `trend` reste False sans moyenne mobile 200 jours.
- **Diagnostics** : les échecs sous le plancher sont comptés par tranche (`historique_tres_court_moins_60`, `historique_tres_court_60_a_plancher`) ; nouveau compteur `weak_history_exported` (manifest, additionné par `merge_shards.py`) ; `metadata.json` porte `weak_history`.
- **Tests** : nouveau `test_historique_faible.py` ; `test_reprise_isin_sources.py` mis à jour pour les nouvelles raisons d'échec.

## [2026-12-20 bis] — Reprise persistante, ISIN élargi, diagnostics

- **Reprise persistante** (remplace la règle du 2026-12-18 sur l'absence de reprise) : table SQLite `history_retry`, second passage titre par titre dans le même run (`retry_failed_histories`, `download_single_history`), délai exponentiel plafonné à 72 h, 8 tentatives. Les files `a_verifier` et JSON `a_reessayer` restent supprimées.
- **ISIN** : nouvelle chaîne `resolve_isin_chain` (fiche Yahoo, registre, yfinance, Aandelenpagina, référentiel Twelve Data sans clé) appliquée à tout historique transmis. Un titre sans ISIN reste dans le run avec `isin_missing=true` et un ⚠️ dans l'alerte. Les ISIN du registre sont maintenant injectés dans `metadata.json` (auparavant, seuls les titres ayant des fondamentaux les recevaient).
- **Diagnostics** : `history_failure_reasons`, `history_retry_*`, `isin_stats` et `isin_missing_exported` dans le manifest, additionnés par `merge_shards.py`.
- **`persist_history.py`** : `history_retry` ajoutée aux tables fusionnées à la restauration (hors critère des 50 %).
- **Tests** : nouveau `test_reprise_isin_sources.py` ; `test_scanner_static.py` aligné sur la nouvelle règle de reprise.
- **Choix du 2026-12-20** : spread inconnu toujours compté comme incomplet ; sources externes sans clé uniquement.

## [2026-12-20] — Correction de l'échec du reset et fiabilisation

- **Cause de l'échec du run Mémoire #92** : `reset-universe` vide des tables, puis `persist_history.py save` refusait la sauvegarde (moins de 50 % des lignes du snapshot distant). Le job échouait et `discover-universe`, `merge-universe`, `collect` et `merge` étaient ignorés.
- **Workflow mémoire** : `FORCE_SNAPSHOT_SAVE=1` limité à la sauvegarde du job `reset-universe` ; `SHARD: discovery` ajouté au job `discover-universe` (il restaurait la branche `history-store` au lieu de `history-store-discovery`) ; reset des tables d'univers dans les 12 bases de shards ; cache Actions non restauré si `reset_all=true` ; sauvegarde de `merge-universe` uniquement si `success()` ; timeout de `reset-universe` porté à 60 minutes.
- **Workflow scanner** : échec explicite (annotation d'erreur) si aucun artefact mémoire exploitable, au lieu d'un run vert sans analyse.
- **`agents_bourse.py`** : `github_delete` ne renvoie plus `True` quand l'état du fichier est indéterminé (erreur réseau ou HTTP inattendu) ; nouveau `_github_file_state`.
- **Tests** : nouveau fichier `test_corrections_2026_12_20.py` (reset puis save, garde 50 %, workflows, `github_delete`).
- **Documentation** : README (reset, `CIBLE_MAX_PCT`, mémoire des rejets) et guide alignés sur le code (spread/ISIN inconnus promus, plus de file a_verifier, découverte en 12 shards).

## [2026-12-19 soir] — Découverte en 12 shards parallèles, bouton reset univers, actions Node 24

- **Découverte en 12 shards parallèles** : `DISCOVERY_BANDS` = 12 bandes de prix contiguës couvrant [1, 250] €. Chaque shard (`discover_universe_shard`) traite une seule bande, sans écriture SQLite (`screener(..., persist=False)`), et écrit `universe_shard_N.json` + `universe_manifest_shard_N.json`.
- **`merge_universe.py`** (nouveau) : fusion des 12 shards de découverte. Applique `trash_updates`, `isin_updates`, `isin_lookup_updates` en SQLite (`history-store-discovery`), déduplique par ISIN puis nom normalisé, somme les diagnostics, écrit `universe.json`. Statut `complete` uniquement si les 12 shards sont présents et complets ; sinon `incomplete` avec `shards_missing`.
- **`reset_universe.py`** (nouveau) + input `reset_all` + job `reset-universe` : efface `trash_memory`, `universe_membership`, `isin_lookup_cache`, `discovery_state`, et supprime les `etat_scan_progression_shard0..11.json` + `memoire_rejets_24h.json` (local + GitHub via `github_delete`). **Conserve** `histories`, `fundamentals`, `news`, `isin_registry`.
- **Workflow mémoire refondu** : jobs `tests` → `reset-universe` (conditionnel) → `discover-universe` (matrix 12) → `merge-universe` → `collect` (matrix 12) → `merge`. `collect` dépend de `merge-universe`. Variable `UNIVERSE_GENERATION_ID=${{ github.run_id }}` partagée par les 12 shards.
- **Versions d'actions mises à jour** : `actions/checkout@v5`, `actions/setup-python@v6`, `actions/upload-artifact@v5`, `actions/download-artifact@v5`, `actions/github-script@v8`. `actions/cache@v4` laissé (à vérifier sur GitHub Releases avant v5).
- **`agents_bourse.py`** : ajout de `DISCOVERY_BANDS`, `discovery_bands_for_shard()`, `discover_universe_shard()`, `build_universe_shard_payload()`, `reset_universe_all()`, `github_delete()`, `_current_generation_id()`. `screener(bands=None, persist=True)` : en mode `persist=False`, sérialise trash/isin/isin_lookup dans `SCREENER_LAST_*_UPDATES` pour export JSON.
- **`collect_market_data.py`** : ajout de `_write_shard_discovery()`, basculement automatique en mode parallèle dans `run_discovery()` si `total_shards > 1`.
- **Tests** : ajout de `test_discovery_bands_cover_full_price_range`, `test_discovery_bands_for_shard_returns_exact_band`, `test_discover_universe_shard_functions_exist`, `test_screener_persist_false_returns_updates_in_globals`, `test_merge_universe_script_exists`, `test_reset_universe_script_exists`, `test_workflow_has_reset_all_input_and_job`, `test_workflow_discover_universe_is_matrix_12`, `test_workflow_has_merge_universe_job_and_collect_depends_on_it`, `test_workflow_uses_updated_action_versions`, `test_scanner_workflow_uses_github_script_v8`, `test_discover_universe_shard_runs_one_band`, `test_discover_universe_shard_does_not_write_trash_to_sqlite`, `test_discover_universe_shard_rejects_invalid_total_shards`, `test_reset_universe_all_clears_trash_and_preserves_histories`, `test_reset_universe_all_with_delete_files_removes_state_json`, `test_merge_universe_dedupes_candidates`, `test_merge_universe_applies_trash_updates`, `test_merge_universe_missing_shard_marks_incomplete`, `test_merge_universe_no_shards_returns_error`, `test_github_delete_calls_api`.
- **Documentation** : README, AGENTS, CHANGELOG, NOTES_CORRECTIONS mis à jour.

## [2026-12-19] — Exchanges resserrés, devise EUR obligatoire, dédup par nom, incomplete propagé

- **`EXCHANGES` restreint aux 13 places principales** : `PAR, AMS, BRU, LIS, MIL, MCE, LSE, HEL, VIE, ISE, ATH, FRA, GER`. Retrait des secondaires allemandes (`BER, DUS, HAM, MUN, STU`) et MTF (`TAL, AQS, IOB, LIT, RIS`).
- **Devise EUR obligatoire** : absente (`devise_inconnue`) ou non-EUR (`devise_non_eur`) → trash TTL 7 jours.
- **Dédup par nom normalisé** : `_normalize_name()` + fusion dans `_dedupe_by_isin`.
- **Propagation `incomplete` dans `metadata.json`**.
- **Diagnostics enrichis** : `duplicate_name`, `rejected_currency_unknown`, `rejected_currency`, `rejected_type`, `unknown_type`.
- **Tests et documentation** alignés.

## [2026-12-18 soir] — Choix A assumé, pas de file de reprise, near misses, incomplets acceptés

- **Choix A assumé** : `MIN_NET_GAIN_EUR` (40.0) et `MIN_WIN_PROBABILITY` (0.60) conservés, exposés en env vars.
- **Télémétrie** : `near_misses` (10 titres les plus proches du seuil) dans `derniere_execution.json`.
- **Règle 2026-12-18** : plus de file `a_verifier` ni `a_reessayer`. Données inconnues → `incomplete=True` + `incomplete_reasons`. Seuls les rejets confirmés vont en trash.
- **`agents_bourse.screener`** : données inconnues acceptées avec flag. `screener_bands()` filtré contre `CFG`.
- **`agents_bourse.discover_universe`** : `incomplete_symbols` propagé.
- **`collect_market_data.py`** : suppression de `verify_review_tickers`.
- **`github_write`** : copie locale systématique au succès API.
- **`merge_shards.py`** : `history_refresh_hours` dynamique ; retour 2 si `count_mismatches` sur 12/12.

## [2026-12-17 soir] — TTL différencié, bandes filtrées, merge strict, doc alignée

- **TTL poubelle différencié** (`TRASH_TTL_BY_REASON`) : 7 j volatil, 14 j capitalisation, 30 j reste.
- **`screener_bands()` filtré contre `CFG.price_min`/`price_max`**.
- **`github_write`** : copie locale systématique.
- **`merge_shards.py`** : `history_refresh_hours` dynamique + retour 2 si mismatch.
- **`collect_market_data.py`** : `_purge_parquet_cache()` appelée une seule fois.
- **Documentation** : `GUIDE_COMPLET_DEPOT.md` réécrit ; bandeau `[OBSOLÈTE]` dans `RAPPORT_CORRECTIONS.md`.

## [2026-12-17] — Découverte unique, reprise exacte, mémoire sécurisée, fusion contrôlée

- Découverte unique par cycle, `universe_generation_id`, statut complet/incomplet, reprise par tranche.
- `persist_history.py` réécrit (branche absente ≠ erreur Git, sélection intégrité/complétude/fraîcheur, publication atomique).
- `merge_shards.py` : compteurs additionnés, provenance shard, manifest final.
- Tests fonctionnels `test_pipeline_robustness.py`.

## [2026-12-16] — ISIN facultatif, 12 shards

- ISIN facultatif.
- Documentation alignée 12 shards + `history-store-0..11`.
- `REJECTION_TTL_HOURS` porté à 30 jours.
- `persist_history.save()` refuse d'écraser une branche dont le snapshot est > 2× la base locale.

## [2026-12-14] — 8 shards

- Passage à 8 jobs de collecte en parallèle.
- `matrix.shard: [0..7]`.
- Fichiers `etat_scan_progression_shardX.json` et branches `history-store-X`.
- Job `merge`.

## [2026-12-13] — Fiabilité et cohérence

- `_safe_symbol()` dans 3 fichiers.
- Vérification intégrité post-restauration.
- `curl_cffi>=0.7.0`.
- Cache `.yfinance_tz_cache/`.
- Retry backoff dans `download_histories`.
- `_purge_expired_rejections()`.
- Cache parquet.
- Téléchargement multi-thread.

## Notes pour les futures modifications

1. `MIN_WIN_PROBABILITY = 0.60`, `MIN_NET_GAIN_EUR = 40.0`, `TAUX_BORNE_BASSE_MIN = 0.40` : barrières en dur (choix A assumé).
2. `safe_symbol` doit rester identique dans les 3 fichiers.
3. Les fichiers `-wal` et `-shm` ne doivent jamais être mis en cache par GitHub Actions.
4. Le run 2 ne doit jamais appeler Yahoo.
5. Aucun `schedule:` dans les workflows.
6. Règles ATR à conserver telles quelles.
7. Le funnel final ne doit pas être assoupli.
8. Architecture parallèle (12 shards collecte) : conserver `SHARD` dans l'environnement, ne pas écraser les branches `history-store-*`.
9. Ne jamais réintroduire de file `a_verifier` ni `a_reessayer` (règle 2026-12-18).
10. Ne jamais réintroduire les secondaires allemandes ni MTF dans `EXCHANGES`.
11. Devise EUR obligatoire : jamais d'`incomplete` pour devise inconnue.
12. Découverte : 12 shards parallèles, `persist=False`, mises à jour SQLite sérialisées et appliquées par `merge_universe.py`.
13. Reset univers : `reset_all=true` efface poubelle/membership/lookup/discovery/états JSON ; conserve histories/fundamentals/news/isin_registry.
14. `actions/cache@v4` : passer à `v5` quand disponible (vérifier GitHub Releases).