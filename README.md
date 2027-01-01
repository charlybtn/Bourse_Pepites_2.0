Bourse Pépites — Chasseur de Pépites
Screener indicatif d'actions européennes. Aucun ordre n'est passé automatiquement et aucun rendement n'est garanti.

## Version 2.0 — dépôt Pépites 2.0 (2026-12-21)

Nouveau départ sur un dépôt neuf, sans l'historique Git de l'ancien dépôt. Trois changements seulement :

1. **Plus de commit de progression à chaque lot.** En collecte répartie (12 shards), `save_scan_progress` n'envoie plus `etat_scan_progression_shardN.json` à l'API GitHub après chaque lot de 25 titres. La progression est écrite dans le fichier local du runner et dans la table `discovery_state` de la base du shard, déjà persistée sur `history-store-N`. Elle est enregistrée une seule fois en fin de shard. En mode mono (legacy), le comportement GitHub est conservé. `PROGRESSION_GITHUB_SYNC=1` rétablit l'ancien envoi.
2. **Cache Actions allégé et cache pip.** Le cache Actions ne contient plus `cache_bourse.sqlite3` : la base est persistée uniquement sur les branches `history-store-*`. Le cache Actions garde `yahoo_cooldown.json`, `.yfinance_tz_cache/` et `.yfinance_parquet_cache/`. `cache: pip` est activé dans tous les jobs qui installent les dépendances. Le timeout de `discover-universe` passe à 90 minutes pour couvrir son `--max-runtime 60` (il était à 30 minutes).
3. **Télémétrie d'audit du funnel.** `derniere_execution.json` contient un bloc `audit` : compteurs du funnel (`below_technical_score`, `below_probability_or_lower_bound`, `passed_probability`, `below_min_net_gain`, etc.) et statistiques du gain net potentiel (`min`, `median`, `max`, nombre de titres qui atteignent `min_net_gain_pct_required`). Aucun seuil n'est modifié.

Corrections du 2026-12-23 : la progression d'un shard est relue depuis `discovery_state` (`progress:<fichier>`) quand le fichier local est absent ; les nouveaux candidats sont triés sans historique d'abord, puis historique le plus ancien ; l'expiration des alertes compte `seances` (séances depuis la date d'alerte).

Corrections du 2026-12-24 (rapport DeepSeek) : en écriture différée, `suivi._read` lit le fichier local quand il existe et le fichier distant quand il est absent ; `merge_universe.py` conserve tous les shards même si les `generation_id` diffèrent et force alors `discovery_status = incomplete` ; une table ignorée par la fusion de `persist_history.py` (schéma différent) est signalée sur la sortie d'erreur.

Corrections du 2026-12-26 (audit des runs #104–#106) : le compteur `seances` ne compte que les séances postérieures à l'heure d'alerte (clôture Paris 17:30) ; `suivi.json` corrompu est sauvegardé en `.corrompu` ; le tableau de bord n'affiche pas de trajectoire quand `p_win` est `null` (« trajectoire non calculée »), lit `memoire_alertes.json` au chargement, n'utilise plus de `onclick` inline et valide les saisies ; le dossier d'exclusion est bloquant si `suivi.json` est illisible ; le gain net est vérifié au prix d'achat maximal (`prix × 1,01`) ; `_apply_shard_updates` est transactionnel ; `merge_shards.py` échoue sur tout écart de comptage ; le checkpoint WAL est contrôlé avant sauvegarde ; une limite Yahoo sur les fondamentaux n'arrête plus la collecte des historiques.

Les fichiers d'état (`etat_scan_progression_shard*.json`, `memoire_rejets_24h.json`, `memoire_alertes.json`, `derniere_execution.json`, `suivi.json`) partent de valeurs vides dans ce nouveau dépôt.

## Architecture des exécutions

`.github/workflows/bourse-pepites-memoire.yml` : run 1, déclenché par Cronjob.org via `workflow_dispatch` ou manuellement. Aucun `schedule` GitHub Actions n'est utilisé. Il collecte les données et publie `bourse-pepites-market-data`.

L'architecture du run 1 comporte :

1. **tests** bloquants (`pytest -q .github/workflows/tests`) ;
2. **reset-universe** conditionnel (input `reset_all=true`) : efface la poubelle, la découverte, la progression et les fichiers `etat_scan_progression_shard*.json` — voir section « Reset univers » ;
3. **discover-universe** en **12 shards parallèles** : chaque shard interroge le screener Yahoo sur une bande de prix contiguë couvrant [1, 250] €. Aucune écriture SQLite côté shard : les mises à jour `trash`, `isin`, `isin_lookup` sont sérialisées dans `universe_shard_N.json` ;
4. **merge-universe** (`merge_universe.py`) : fusionne les 12 `universe_shard_N.json`, applique les mises à jour SQLite, déduplique par ISIN puis par nom normalisé, écrit `universe.json` unique ;
5. **collect** en **12 shards** : chaque shard consomme exactement `universe.json` (jamais de screener), filtre les tickers par hash MD5 et collecte historiques, fondamentaux, actualités ;
6. **merge** (`merge_shards.py`) : fusionne les 12 artefacts de collecte en un seul `bourse-pepites-market-data`.

Si l'artefact d'univers est absent ou invalide, les shards de collecte échouent sans découverte de secours.

`.github/workflows/bourse-pepites.yml` : run 2, déclenché automatiquement à la fin du run 1 ou manuellement. Il analyse exclusivement l'artefact du run mémoire en mode offline. Le run 2 ne doit effectuer aucun appel Yahoo ni autre appel de données de marché. Les mises à jour du suivi utilisent l'artefact offline. Le run 1 est limité à 170 minutes par shard (timeout du job : 185 minutes). Le run 2 utilise les historiques disponibles, même si la collecte est partielle, à condition qu'au moins un historique prioritaire exploitable soit présent. Le scanner est limité à 300 minutes.

**Verrouillage du code sur le run 1 (règle 2027-01-01).** Le run 2 identifie d'abord le run mémoire source (déclencheur, `memory_run_id` manuel ou dernier run terminé), lit son commit `head_sha` par l'API GitHub, récupère le dépôt exactement à ce commit (`ref: ${{ steps.memory_run.outputs.head_sha || github.sha }}`), puis vérifie que `git rev-parse HEAD` égale ce commit. Le commit du run 1 et celui du code analysé sont écrits dans les logs ; le job échoue si les deux diffèrent. Un scan lancé pendant un changement de code utilise donc toujours le code du run 1.

**Tableau de bord unique.** Un seul site : `https://charlybtn.github.io/Bourse_Pepites_2.0/` (dépôt `Bourse_Pepites_2.0`). Son `index.html` lit `suivi.json` et `derniere_execution.json` de `Bourse_Pepites_2.0` uniquement. Les choix de suivi (vente, « Je ne l'ai pas prise », restauration) sont synchronisés dans `memoire_alertes.json` de `Bourse_Pepites_2.0` avec un jeton GitHub saisi sur le site et stocké seulement dans le navigateur. Le site Pages de `Bourse_Pepites_2.0` doit rester activé. L'ancien dépôt `Bourse_Pepites` et son site sont supprimés.

## Découverte en 12 shards (bandes de prix)

Les 12 bandes sont contiguës et couvrent [1, 250] € :

- 0 : [1, 2[   1 : [2, 3[   2 : [3, 5[
- 3 : [5, 8[   4 : [8, 12[  5 : [12, 18[
- 6 : [18, 25[ 7 : [25, 35[ 8 : [35, 50[
- 9 : [50, 75[ 10 : [75, 120[ 11 : [120, 250]

Chaque shard écrit `universe_data/universe_shard_N.json` et `universe_manifest_shard_N.json`. Le merge (`merge_universe.py`) :

- contrôle les `generation_id` (les 12 shards partagent `${{ github.run_id }}`). En cas de divergence, il conserve tous les shards, retient le plus fréquent et force `discovery_status = incomplete` (`generation_ids`, `generation_conflict`, `divergent_shards`) ;
- applique `trash_updates`, `isin_updates`, `isin_lookup_updates` en SQLite dans la base `history-store-discovery` (restaurée avant, sauvegardée après par le workflow) ;
- déduplique candidats + symbols + incomplete_symbols (ISIN connu, sinon nom normalisé ≥ 4 caractères sans fusionner deux ISIN différents) ;
- somme les compteurs `diagnostics` ;
- remplit une bande manquante ou incomplète avec le dernier résultat complet enregistré dans `discovery_state` (cache de 7 jours, champs `recovered_bands` et `recovered_symbols`) ;
- écrit `universe.json` avec `discovery_status = complete` uniquement si toutes les bandes sont couvertes (complètes ce run ou reprises du cache) et sans divergence de `generation_id` ; sinon `incomplete` avec `shards_missing`.

En mode mono (legacy, `total_shards=1`), le comportement d'origine est conservé (une seule passe, 6 bandes classiques).

## Règle 2026-12-18 : aucune file de vérification ni file JSON de reprise

Il n'existe plus de file `a_verifier` ni de file JSON `a_reessayer`. Les deux sont vidées en permanence par `save_scan_progress` et ne sont jamais alimentées.

Un titre dont les données sont incomplètes au screener (liquidité, capitalisation, prix inconnus, type inconnu) est **accepté** dans l'univers avec un flag `incomplete=True` et la liste des raisons dans `incomplete_reasons`. Le flag est propagé jusqu'au run 2 via `metadata.json` (champs `incomplete` et `incomplete_reasons` par titre). Il est traité comme les autres par le run 1 (téléchargement d'historique, fondamentaux, actualités) et par le run 2 (analyse offline).

Seuls les rejets confirmés vont en `trash_memory` : **devise absente ou non-EUR**, prix explicitement hors plage, liquidité explicitement sous seuil, spread explicitement trop élevé. Depuis le 2026-12-22, les filtres capitalisation, type non action, spread inconnu promu et PEA sont supprimés.

La reprise des historiques en échec est décrite dans la section « Règle 2026-12-20 » ci-dessous.

## Règle 2026-12-20 : reprise persistante, ISIN élargi, diagnostics

**Reprise des historiques.** Un titre dont l'historique échoue est repris titre par titre dans un second passage du même run (30 minutes et 400 titres au maximum : `REPRISE_MAX_MINUTES`, `REPRISE_MAX_TITRES`). Il est ensuite suivi dans la table SQLite `history_retry` de la base du shard (délai de 6 h, 12 h, 24 h, plafonné à 72 h, 8 tentatives : `REPRISE_TENTATIVES_MAX`). Un arrêt technique (délai ou coupe-circuit Yahoo) ne compte pas comme tentative. Les titres sous le plancher d'historique ne sont pas repris dans le même run. `REPRISE_ACTIVEE=0` désactive le second passage.

**Quarantaine historique court (règle 2026-12-22).** Un titre dont l'historique est sous le plancher (< 160 séances) est inscrit dans la table SQLite `history_quarantine` du shard et ignoré par la collecte pendant `HISTORIQUE_COURT_QUARANTAINE_JOURS` jours (30 par défaut). Il n'est plus redemandé à Yahoo à chaque cycle (environ 9 000 requêtes évitées par run) et n'entre plus dans `history_retry`. Le manifeste shard porte `short_history_quarantined` et `short_history_quarantined_this_run`. Après l'échéance, le titre est retenté une fois.

**Historique faible (règle 2026-12-21).** Un titre de 160 à 209 séances (au lieu de 210 minimum) n'est plus rejeté : il est exporté, analysé, et l'alerte Telegram affiche « ⚠️ Attention historique faible : N séances ». La moyenne mobile 200 jours étant indisponible, le critère de tendance n'est pas accordé, ce qui rend le score plus prudent. En dessous de 160 séances, le titre reste exclu, car la simulation exige 150 rendements. Le plancher se règle avec `HISTORIQUE_FAIBLE_MIN_SEANCES` (minimum 60). Les échecs sous le plancher sont comptés par tranche dans `history_failure_reasons` (`historique_tres_court_moins_60`, `historique_tres_court_60_a_plancher`), et `weak_history_exported` donne le nombre d'historiques faibles transmis.

**ISIN.** Pour chaque historique transmis, l'ISIN est cherché dans l'ordre : fiche Yahoo, registre local, yfinance, Aandelenpagina, référentiel public Twelve Data (sans clé ; abandonné pour le run s'il exige une clé ou après 3 refus ; 200 requêtes au maximum par run, `TWELVEDATA_MAX_PAR_RUN` ; `TWELVEDATA_REFERENTIEL=0` le désactive). Un échec est mémorisé 24 h. **Un titre sans ISIN reste dans le run** : `metadata.json` porte `isin_missing=true` et l'alerte Telegram affiche « ⚠️ Information manquante : ISIN ».

**Diagnostics.** Le manifest contient `history_failure_reasons` (lot_vide_ou_erreur, absent_reponse_yahoo, historique_court, erreur_lecture, split_echec, arret_circuit_ou_delai), `history_retry_attempted`, `history_retry_recovered`, `history_retry_pending`, `isin_stats` et `isin_missing_exported`. Le manifest fusionné les additionne.

Les files `a_verifier` et JSON `a_reessayer` restent supprimées.

## Univers et préfiltrage

Actions ordinaires en **EUR obligatoire** sur les **13 places principales** :

`PAR` (Paris), `AMS` (Amsterdam), `BRU` (Bruxelles), `LIS` (Lisbonne), `MIL` (Milan), `MCE` (Madrid), `LSE` (Londres), `HEL` (Helsinki), `VIE` (Vienne), `ISE` (Dublin), `ATH` (Athènes), `FRA` (Francfort), `GER` (Xetra).

Les places secondaires allemandes (`BER`, `DUS`, `HAM`, `MUN`, `STU`) et les MTF (`TAL`, `AQS`, `IOB`, `LIT`, `RIS`) sont retirées : elles ramenaient des dizaines de milliers de cotations sans historique exploitable et saturaient la découverte.

- Prix : 1 € à 250 €.
- Valeur quotidienne moyenne échangée : au moins 5 000 €.
- Spread maximal : 2 %.
- **Devise obligatoire EUR** : absente → `devise_inconnue` (TTL 7 j) ; non-EUR → `devise_non_eur` (TTL 7 j). Une devise inconnue n'est **jamais** acceptée en `incomplete`.
- Si le spread est inconnu, le titre est accepté sans flag `incomplete`. Un spread connu supérieur à 2 % est rejeté.
- Régularité du volume : 90 % des 60 dernières séances.
- ISIN facultatif : validé par format et clé lorsqu'il existe, sans bloquer le titre s'il est absent.
- Déduplication : d'abord par ISIN quand il est connu ; sinon par nom normalisé (`longName`/`shortName`, ≥ 4 caractères) quand au moins l'un des deux n'a pas d'ISIN ou que les ISIN sont identiques. Ne fusionne jamais deux ISIN différents avec le même nom. Le titre gardé est celui avec le meilleur rang (`isPrimaryListing`, `daily_value`, `market_cap`).
- Aucun nouveau filtre ATR. Les règles ATR existantes sont conservées.
- Score technique (2026-12-23) : minimum **40 points sur 100** (`SCORE_MIN`, au lieu de 50). Le critère du volume du jour exige désormais **au moins 1,0 fois la moyenne des 20 séances** (`VOLUME_RATIO_MIN`, au lieu de 1,5). Le critère du cours au-dessus de la moyenne mobile 200 jours est conservé.

Yahoo Finance reste prioritaire. Si l'ISIN manque dans le screener Yahoo, le programme interroge l'API publique Aandelenpagina, sans clé, limitée à 100 requêtes/minute/IP. Seule une correspondance non ambiguë ticker/place est acceptée. Les places sont comparées par groupe (`VENUE_ALIASES`) : Xeta/Francfort (`XETA`, `XETR`, `XFRA`), Milan (`MTAA`, `XMIL`), Vienne (`WBAH`, `XWBO`), etc. La liste officielle Euronext et le référentiel public Twelve Data complètent la recherche. Le nom manquant est cherché dans le profil Aandelenpagina puis dans OpenFIGI (sans clé).

### Informations des titres dans les alertes (2026-12-29)

Nom, ISIN et description d'un titre alerté viennent des données de collecte. `export_cumulative_cache` transmet l'identité des fiches de fondamentaux même plus anciennes que le cache de 3 h : sans cela, GIL.DE (DMG MORI) était alerté avec le ticker comme nom, sans ISIN ni description. Le scan Telegram est strictement hors ligne : Google n'est pas interrogeable au moment de l'alerte (pas d'API gratuite, blocage des robots). Toute recherche se fait donc à la collecte : Yahoo, Aandelenpagina (ISIN, description), liste officielle Euronext (ISIN), Twelve Data (ISIN), OpenFIGI (nom). Si une information reste introuvable après ces sources, l'alerte le signale par « ⚠️ Information manquante : ISIN ».

### Présentation en français dans les alertes (2026-12-30)

La description anglaise de Yahoo n'est plus affichée dans les alertes Telegram. La dernière ligne est une présentation courte en français, « Présentation : … », construite hors ligne avec la fiche de collecte : pays, secteur, activité, siège et site (`company_presentation`, tables internes `PAYS_FR`, `SECTEUR_FR`, `ACTIVITE_FR`). Exemple : « Ramsay Générale de Santé SA est une société française du secteur de la santé (cliniques et établissements de soins). Siège : Saint-Ouen-sur-Seine. Site : ramsaysante.fr. ». Sans champ exploitable (ETP, fiche vide) : « Présentation non disponible. ».

**Analyse d'une alerte de chute (2026-12-30).** Après la présentation, `company_analysis(alert)` ajoute en français pourquoi le titre a baissé, pourquoi il pourrait remonter et les risques. Tout vient des données hors ligne : ampleur et durée de la baisse, RSI, actualités, fiche fondamentale (trésorerie disponible, marge opérationnelle, bénéfice, croissance, ROE, dette, ratio courant) et avis d'analystes de la fiche Yahoo (`targetMeanPrice`, `numberOfAnalystOpinions`, `recommendationKey`, traduit en « achat fort », « achat », « conserver », « vente », « vente forte »). Sans actualité, la ligne le dit : la cause exacte n'est pas dans les données hors ligne. Les points faibles sont toujours affichés dans la ligne « Risques » et le message finit par « Un avis n'est pas une garantie de gain. ». Exemple réel simulé (GDS.PA, Ramsay, données hors ligne du 30/12) : « Pourquoi la baisse : le cours a perdu 65.3% en 24 séances (de 8.26 € à 2.87 €) ; RSI à 29, en zone de survente : la baisse a été rapide ; la cause exacte n'est pas dans les données hors ligne (aucune actualité récente disponible). » puis « Pourquoi ça pourrait remonter : trésorerie disponible positive (259.4 M€) ; marge opérationnelle positive (3.7%) ; chiffre d'affaires en hausse (2.1%) ; RSI bas (29) : le titre est très vendu, un rebond technique est possible ; objectif moyen des analystes à 7.30 € (2 avis), soit +154.4% par rapport au cours ; avis moyen des analystes : achat fort (2 analyste(s)). » et « Risques : marge nette négative (-0.9%) ; rentabilité des capitaux négative (-2.3%) ; endettement élevé (dette / capitaux propres 349%) ; liquidité comptable tendue (ratio courant 0.78) ; cours sous sa moyenne mobile 200 jours (tendance de fond baissière) ; la baisse peut continuer : le stop limite la perte, il ne l'empêche pas. Un avis n'est pas une garantie de gain. ». Aucun seuil ni calcul de probabilité ne change.

**Entreprises seulement (2026-12-30, cas 3NVD.AS).** Les alertes (chute et pépite) n'alertent que des entreprises. Depuis le 2027-01-01, le filtre s'applique aussi au funnel pépite, après le dossier d'exclusion (`non_company_filtered` dans `audit.funnel`). `is_company_security(info)` écarte les produits à effet de levier et les trackers (ETP, ETC, ETN, ETF, UCITS, warrants, « Leverage Shares », « 3x Long », « Daily Leveraged », etc.) en regardant `quoteType`, `typeDisp` et le nom (`longName`, `shortName`), car Yahoo classe ces produits en `quoteType EQUITY`. Une fiche vide, absente ou sans aucun champ d'identité d'entreprise est refusée : un produit sans fiche comme 21ON.DE n'est plus autorisé (renforcement du 2027-01-01). Un titre réel dont la fiche Yahoo est vide est aussi écarté tant que sa fiche reste vide. Le compteur `drop_non_company_filtered` (exposé dans `audit.chutes.produits_exclus`) donne le nombre de produits écartés. Les seuils et les filtres ne changent pas.

**Chance de réussite sur 1 mois, 6 mois et 1 an (2026-12-30).** L'alerte de chute affiche maintenant les trois durées : « Chance d'atteindre la cible (indicatif) : 1 mois : X% | 6 mois : Y% | 1 an : Z% ». `chute_probability_horizons(h, stop_pct, seed, news_score)` fait un seul tirage Monte-Carlo sur 252 séances (même cible fixe de 10 % net, même stop, rendements recentrés) et compte, pour 21, 126 et 252 séances, la part des simulations qui atteignent la cible avant le stop dans la durée. La probabilité ne baisse jamais avec une durée plus longue. Le filtre et le tri gardent le `p_win` à 252 séances (60 % minimum) : aucun seuil ne change.

Les titres rejetés par un filtre déterministe sont enregistrés dans `trash_memory`. TTL différencié par raison :

- 7 jours : `prix_hors_plage`, `spread_trop_eleve`, `liquidite_sous_seuil`, `devise_inconnue`, `devise_non_eur` ;
- 30 jours : `regularite_volume_sous_seuil`, `default`.

## Reset univers (« supprime univers »)

Le workflow du run 1 expose deux inputs :

- `reset_universe=true` : force une nouvelle génération d'univers (le curseur repart de zéro, la découverte n'est pas réutilisée) ;
- `reset_all=true` : **repart de zéro** — efface la poubelle (`trash_memory`), l'appartenance (`universe_membership`), le cache de lookup ISIN (`isin_lookup_cache`), l'état de découverte (`discovery_state`), et supprime tous les fichiers `etat_scan_progression_shard0..11.json` (local et GitHub via API DELETE) ainsi que `memoire_rejets_24h.json`. **Conserve** `histories`, `fundamentals`, `news`, `isin_registry` (cache précieux). Un job `reset-universe` dédié s'exécute avant `discover-universe`.

Utilité : après une modification de code (filtre, exchange, seuil), un seul clic sur `reset_all=true` remet l'univers à zéro sans perdre les historiques déjà téléchargés.

## Historique et sources de données

Premier historique : 2 ans. Mise à jour incrémentale : delta récent avec recouvrement d'environ cinq séances. Rafraîchissement cible : toutes les 3 heures. Les historiques sont conservés dans SQLite sur une fenêtre glissante d'environ 740 jours et exportés cumulativement ; ils ne sont pas supprimés au bout de 48 heures. Le TTL de 48 heures concerne les fondamentaux et les actualités.

Yahoo Finance est toujours interrogé en premier. Si les actualités Yahoo sont absentes, GDELT DOC 2.0 est essayé avec cache et temporisation. GDELT couvre une fenêtre glissante de trois mois. Les données complémentaires gardent leur provenance.

## Stockage permanent

`persist_history.py` restaure et sauvegarde `cache_bourse.sqlite3` sur des branches GitHub dédiées (`history-store-0` à `history-store-11` pour chaque shard de collecte, `history-store-discovery` pour la découverte et le merge-universe). La branche est remplacée par un snapshot racine à chaque run. Depuis la version 2.0, la base SQLite n'est plus dupliquée dans le cache Actions ; seuls `yahoo_cooldown.json`, `.yfinance_tz_cache/` et `.yfinance_parquet_cache/` y restent. La base est compressée puis segmentée en fragments de 90 Mio maximum. Le script vérifie `PRAGMA integrity_check` et refuse un snapshot compressé supérieur à 500 Mio.

Restauration : une branche absente autorise un premier cycle ; toute erreur Git, réseau ou d'authentification arrête le job et interdit la sauvegarde qui suivrait. La base locale ou distante est choisie par intégrité, puis complétude (lignes des tables essentielles), puis fraîcheur, avec fusion transactionnelle des lignes manquantes. Sauvegarde : snapshot construit en espace temporaire, intégrité SQLite, archive gzip, fragments et sommes de contrôle vérifiés avant publication ; le snapshot distant précédent reste intact tant que la nouvelle référence n'est pas publiée et confirmée. Une base locale de moins de 50 % du snapshot distant est refusée (`FORCE_SNAPSHOT_SAVE=1` pour forcer).

La sauvegarde permanente nécessite : `contents: write` dans le workflow (déjà déclaré) ; dans GitHub, Settings → Actions → General → Workflow permissions : Read and write permissions ; aucune règle de branche ne doit bloquer la création/mise à jour des branches `history-store-*`.

## Limitation Yahoo

2 s minimum entre appels par processus, 2 threads yfinance par défaut (`YAHOO_MAX_WORKERS`), lots de 25 titres, coupe-circuit de 3 h. Les compteurs d'appels, de pauses et d'attente sont publiés dans les manifests.

## Tableau de bord

`index.html` conserve la courbe blanche du cours réel. Une seconde courbe montre la trajectoire entre le prix d'entrée et le prix cible sur l'horizon prévu. Sa couleur est recalculée à chaque actualisation à partir de la probabilité de réussite issue des simulations Monte-Carlo : verte si au moins 50 % des trajectoires simulées atteignent la cible, rouge en dessous. Si la probabilité n'est pas calculée (`p_win: null`), la trajectoire n'est pas dessinée et la légende indique « trajectoire non calculée ».

## Actions choisies

`actions_choisies.json` : liste `tickers` que tu choisis (format Yahoo, exemple `STMPA.PA`). Le job `merge` du run 1 télécharge l'historique 2 ans de chaque titre choisi dans `pipeline_data/chosen/` (`fetch_chosen_stocks`). À chaque run 2, chaque titre est testé avec cet historique hors ligne et les résultats vont dans `actions_choisies_stats.json` : cours, date, variation sur 1, 5, 20 et 60 séances, moyennes mobiles 20 et 50, RSI 14, direction (« hausse », « baisse », « stable ») sur 1 séance, 5 séances et 20 séances, tendance (cours au-dessus ou en dessous des MM20 et MM50), plus les compteurs et variations moyennes de la liste. Un titre absent de l'historique hors ligne est marqué « historique indisponible ». Ce test est informatif : il ne change aucun seuil ni le funnel.

## Reset de l'univers (`reset_all`)

Le job `reset-universe` vide `trash_memory`, `universe_membership`, `isin_lookup_cache` et `discovery_state` dans la base de découverte **et** dans les 12 bases `history-store-0` à `history-store-11`, puis supprime les fichiers de progression. Ce vidage fait chuter le nombre de lignes sous 50 % du snapshot distant : `persist_history.py save` le refuserait. Le job positionne donc `FORCE_SNAPSHOT_SAVE=1`, uniquement pour ses propres sauvegardes. Les jobs `discover-universe` et `collect` ne restaurent pas le cache Actions quand `reset_all=true`, sinon les anciennes lignes réapparaîtraient à la restauration.

## Détection des chutes de prix (2026-12-29)

Le scanner détecte aussi les titres qui ont fortement baissé sur une fenêtre récente. Exemple : Stellantis entre le 27 octobre et le 17 novembre 2026 (clôture 3,713 € → 3,32 €, soit −10,6 % en 15 séances, et −22,5 % depuis le plus haut de la fenêtre à 4,284 €), ou GIL.DE (DMG MORI) : 47,7 € → 22,6 €, soit −52,6 % en 19 séances.

- Règle : baisse d'au moins **50 %** (`CHUTE_MIN_PCT`) de la dernière clôture depuis le plus haut close des **30 séances précédentes au maximum** (`CHUTE_FENETRE_SEANCES`).
- Cette détection est indépendante du score technique : un titre en baisse est refusé par le funnel « pépite » (cours sous la MM200, RSI bas).
- Chance de remontée (règle du 2026-12-30, même exigence que le funnel pépite) : `chute_probability` simule 5000 trajectoires sur **1 an** (`CHUTE_HORIZON_SEANCES`, défaut 252) avec les rendements récents recentrés (la chute passée n'est pas prolongée). La cible est fixe : la hausse nécessaire pour gagner **10 % net** (`MIN_NET_GAIN_PCT`) après frais de courtage (0,35 % par transaction) et prélèvements (18,6 %), depuis le prix d'achat maximal (cours × 1,01), soit environ +14,2 % du cours (`drop_net_target_pct`). La probabilité affichée est la part réelle des simulations qui atteignent cette cible avant le stop sur 1 an. Un titre n'est alerté que si cette probabilité atteint **60 %** (`CHUTE_PROBABILITE_CIBLE`, défaut 0.60) et si le gain net à la cible atteint 10 %. La probabilité n'est plus calibrée sur le seuil : elle varie selon le titre et le stop.
- Une seule alerte de chute par run. Comme pour les pépites, le titre retenu est celui qui a la plus haute probabilité (`p_win`) ; le gain net en euros départage les ex æquo. L'alerte Telegram « Chute : … » donne les dates, les deux cours, la baisse en %, le plus haut de la fenêtre, puis le prix d'entrée, la sortie, le stop, le gain après taxe/impôt et la chance d'atteindre la cible sur 1 an.
- L'alerte est enregistrée dans `suivi.json` avec la stratégie `chute` et un horizon de 252 séances : elle apparaît sur le tableau de bord et entre dans le dossier d'exclusion comme les autres alertes (pas de répétition tant qu'elle est ouverte).
- `derniere_execution.json` contient `audit.chutes` : fenêtre, seuil, horizon, probabilité minimale (`probabilite_cible`), gain net minimal, nombre de chutes détectées, nombres écartées pour probabilité ou pour gain net et les 10 plus fortes baisses du run ; le tableau de bord ne les affiche pas : seuls les titres envoyés sur Telegram (alertes de `suivi.json`) figurent sur le site (décision de l'utilisateur du 2027-01-01).
- Réglages : `CHUTE_FENETRE_SEANCES` (défaut 30), `CHUTE_MIN_PCT` (défaut 50.0), `CHUTE_HORIZON_SEANCES` (défaut 252), `CHUTE_PROBABILITE_CIBLE` (défaut 0.60). Le gain net minimal est celui du funnel pépite : `MIN_NET_GAIN_PCT` (défaut 10.0).

## Cible de gain

`CIBLE_MAX_PCT` vaut 0 par défaut : la cible n'est pas fixe, elle est dérivée de l'ATR (`max(target_min_pct, atr_pct * 3)`). Une valeur supérieure à 0 impose une cible fixe en pourcentage.

## Dossier d'exclusion des alertes

Un titre envoyé sur Telegram entre dans un dossier d'exclusion : il n'est plus reproposé tant que son alerte reste ouverte sur le site. La durée d'exclusion est donc la durée réelle de l'alerte sur le site, sans délai fixe de 30 jours.

- Le dossier est formé des alertes de `suivi.json` au statut `achat` ou `en_cours`.
- Il sort du dossier quand l'alerte est vendue (prix de sortie enregistré), quand tu la supprimes (« Je ne l'ai pas prise ») ou quand le scan la ferme (objectif atteint, stop atteint, délai de 30 séances dépassé).
- Restaurer une alerte non prise remet le titre dans le dossier.
- Les actions du site sont écrites dans `memoire_alertes.json` (clé `ticker|date_alerte`, statut `vendue` ou `non_prise`). Le site utilise un jeton GitHub limité au dépôt `Bourse_Pepites_2.0` (contenu lecture/écriture), saisi dans le champ en bas de page et gardé seulement sur le téléphone.

## Mémoire des rejets

`memoire_rejets_24h.json` (nom historique) a un TTL de 30 jours (`REJECTION_TTL_HOURS`). Le scanner l'écrit à chaque run mais ne la relit pas pour ignorer des titres : elle sert de journal de diagnostic.

## Paramètres de risque conservés (choix A assumé, 2026-12-18)

Le funnel final de sélection n'est pas assoupli, sauf la règle validée du 2026-12-23 sur les paliers de probabilité. Barrières en place : probabilité minimale de réussite de 60 % (`MIN_WIN_PROBABILITY`, exposée en variable d'environnement, valeur par défaut 0.60), abaissée par paliers selon le score technique : 55 → 59 %, 70 → 57 %, 85 → 56 %, 100 → 55 %. Le seuil ne descend jamais sous le seuil de rentabilité (frais + prélèvements + 5 points). Borne basse statistique minimale de 40 %, gain net minimal de 10 % du montant investi (`MIN_NET_GAIN_PCT`, exposée en variable d'environnement, valeur par défaut 10.0), soit 25 € nets sur 250 €. Si plusieurs titres passent tous les filtres, une seule alerte est envoyée : priorité à la chance de réussite (`p_win`), le gain net départage les ex æquo. Le taux de prélèvements est de 18,6 % et les frais modélisés de courtage de 0,35 % par transaction. L'analyse est indicative uniquement.

**Choix assumé** : le seuil de gain net de 10 % du montant investi après impôts et taxes (25 € nets sur 250 €) et le seuil de 60 % de probabilité de base sont en place. Le système est conçu comme un détecteur d'événements rares. Des runs sans alerte sont le comportement attendu. Les `near_misses` (10 titres les plus proches du seuil, avec raison `probability` ou `net_gain`) sont publiés dans `derniere_execution.json` pour diagnostic. Le bloc `audit` (version 2.0) donne aussi le gain net potentiel atteignable avec la cible dérivée de l'ATR, avant filtres, pour vérifier si le seuil de 10 % est structurellement atteignable avec un budget de 250 €.

## Versions d'actions GitHub (Node.js 24)

- `actions/checkout@v5`
- `actions/setup-python@v6`
- `actions/upload-artifact@v5`
- `actions/download-artifact@v5`
- `actions/github-script@v8` (workflow run 2)
- `actions/cache@v4` (à passer à v5 dès que disponible — vérifier sur https://github.com/actions/cache/releases)

## Première mise en service après remplacement des fichiers

Vérifier les permissions Actions indiquées dans « Stockage permanent ». Pour un premier run ou après une modification des préfiltres, activer `reset_all=true` pour repartir proprement de zéro. Attendre la fin du run 1 : le run 2 se déclenchera automatiquement si l'artefact contient des historiques prioritaires. Configurer Cronjob.org pour appeler le workflow mémoire de `Bourse_Pepites_2.0`. Ne pas ajouter de `schedule` GitHub Actions. Le site est `https://charlybtn.github.io/Bourse_Pepites_2.0/`.