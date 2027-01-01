Notes de déploiement (état actuel)

---
Note complémentaire (01/01/2027) — conflit suivi.json : nouvelle alerte du scan conservée

Demande de l'utilisateur : ajouter un test du cas où le run 2 ajoute une nouvelle alerte dans `suivi.json` pendant que le run 1 change `collecte_maj`. La résolution doit garder l'alerte du scan et le `collecte_maj` du run 1. Dans `.github/workflows/bourse-pepites.yml`, la résolution compare maintenant `origin/main` (stage Git `:2:`) à l'ancêtre commun (`:1:`) hors `collecte_maj` : si `origin/main` n'a changé que `collecte_maj`, la version du scan est gardée en entier (nouvelle alerte comprise) et reçoit le `collecte_maj` du run 1, puis `git add suivi.json`, `GIT_EDITOR=true git rebase --continue` et le push. Le job échoue toujours si un autre fichier est en conflit, si l'ancêtre commun manque ou si `origin/main` a changé autre chose que `collecte_maj`. Le scanner, les seuils et les écritures différées ne changent pas. Aucune dépendance ajoutée.
Fichiers modifiés : .github/workflows/bourse-pepites.yml, .github/workflows/tests/test_scanner_static.py, AGENTS.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (01/01/2027) — conflit de rebase sur suivi.json résolu dans l'étape de sauvegarde

Demande de l'utilisateur : l'étape « Sauvegarder les fichiers de suivi » du run 2 ne doit plus échouer quand `origin/main` a changé `collecte_maj` (commit du run 1) pendant que le run 2 change `maj`. Dans `.github/workflows/bourse-pepites.yml`, si `git pull --rebase origin "$TARGET_BRANCH"` échoue, l'étape vérifie que le seul fichier en conflit est `suivi.json` puis compare la version distante (stage Git `:2:`) et la version du scan (`:3:`) : si elles ne diffèrent que par `maj` et `collecte_maj`, la version du scan est conservée avec le `collecte_maj` de `origin/main`, puis `git add suivi.json`, `GIT_EDITOR=true git rebase --continue` et le push. Tout autre conflit (autre fichier ou différence dans les alertes) arrête toujours le job avec un message explicite. Le scanner, les seuils et les écritures différées ne changent pas. Aucune dépendance ajoutée.
Fichiers modifiés : .github/workflows/bourse-pepites.yml, .github/workflows/tests/test_scanner_static.py, AGENTS.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (01/01/2027) — filtre entreprises : une fiche vide est refusée (cas 21ON.DE)

Demande de l'utilisateur : renforcer le filtre « entreprises seulement » pour écarter les produits sans fiche, comme l'ETP 21Shares 21ON.DE, sans changer les seuils. `is_company_security(info)` refuse maintenant une fiche vide ou absente, ainsi qu'une fiche sans aucun champ d'identité d'entreprise (`longName`, `shortName`, `sector`, `industry`, `longBusinessSummary`, `country`, `city`, `state`, `address1`, `website`). Le filtre s'applique toujours aux funnels chute et pépite avant les seuils, avec les compteurs `drop_non_company_filtered` et `non_company_filtered`. Un titre réel dont la fiche Yahoo est vide est aussi écarté tant que sa fiche reste vide (par exemple PUM.DE ou MONC.MI dans les derniers historiques). Aucun seuil ne change, aucun appel réseau, aucune dépendance.
Fichiers modifiés : agents_bourse.py, .github/workflows/tests/test_chutes_2026_12_29.py, AGENTS.md, README.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (01/01/2027) — le site n'affiche que les titres envoyés sur Telegram

Demande de l'utilisateur : retirer du site les titres non achetés et n'afficher que les titres envoyés sur Telegram. Dans `index.html`, le bloc « Chutes détectées (dernier scan) » est supprimé (`<div id="chutes">` et son rendu depuis `derniere_execution.json`). Les seules cartes affichées viennent de `suivi.json`, qui n'enregistre une alerte que si l'envoi Telegram a réussi. Le scan, les seuils et les fichiers de données ne changent pas.
Fichiers modifiés : index.html, .github/workflows/tests/test_chutes_2026_12_29.py, AGENTS.md, README.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (01/01/2027) — verrouillage du SHA entre le run 1 et le run 2

Demande de l'utilisateur : le run 2 doit récupérer exactement le commit du run 1 et l'écrire dans ses logs. Dans `.github/workflows/bourse-pepites.yml`, l'étape `memory_run` s'exécute désormais avant `actions/checkout`. Après avoir trouvé l'artefact, elle lit le commit du run mémoire choisi par l'API (`getWorkflowRun`, champ `head_sha`), l'écrit dans le journal (`Commit verrouille du run memoire <id> : <sha>`) et l'exporte dans `head_sha`. Le dépôt est récupéré à ce commit (`ref: ${{ steps.memory_run.outputs.head_sha || github.sha }}`). Si le commit est illisible, le job échoue avec un message explicite. Une étape « Verifier le commit du code analyse » compare `git rev-parse HEAD` au commit attendu, affiche les deux valeurs dans les logs et échoue si elles diffèrent. Le run 1 n'est pas modifié. Aucun seuil, aucun appel réseau, aucune dépendance.
Fichiers modifiés : .github/workflows/bourse-pepites.yml, .github/workflows/tests/test_pipeline_robustness.py, AGENTS.md, README.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (01/01/2027) — entreprises seulement aussi pour les pépites ; 3NVD.AS effacé

Demande de l'utilisateur : appliquer le filtre « entreprises seulement » aux chutes et aux pépites, et effacer 3NVD.AS. Dans `run_scan`, la boucle des alertes pépites (`scored`) appelle `is_company_security(company_info)` après le dossier d'exclusion et avant le tri ; compteur `non_company_filtered`, exposé dans `audit.funnel`. Tous les seuils du funnel pépite et du funnel chute restent inchangés (score technique 40, probabilité 60 % par paliers, borne basse 40 %, gain net 10 %, une alerte par run, tri par `p_win`). L'alerte 3NVD.AS est retirée de `suivi.json` (restent GIL.DE et GDS.PA). Aucun appel réseau, aucune dépendance.
Fichiers modifiés : agents_bourse.py, suivi.json, .github/workflows/tests/test_chutes_2026_12_29.py, AGENTS.md, README.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (30/12/2026) — alertes de chute : entreprises seulement (produits à effet de levier exclus)

Demande de l'utilisateur : exclure de l'alerte de chute les produits à effet de levier comme 3NVD.AS ; seules les entreprises doivent être alertées. Le run 136 a envoyé une alerte sur 3NVD.AS (Leverage Shares 3x NVIDIA ETP Securities, XS2820604770), un ETP à effet de levier 3x sur NVIDIA que Yahoo classe en `quoteType EQUITY` avec `typeDisp Equity`. Nouveau `is_company_security(info)` : refuse un `quoteType` ou `typeDisp` de produit (`TYPES_NON_ENTREPRISE` : ETF, MUTUALFUND, INDEX, CURRENCY, CRYPTOCURRENCY, FUTURE, OPTION, WARRANT, ETP, ETC, ETN, STRUCTURED...) et un nom qui contient un mot-clé de produit (`PRODUIT_NON_ENTREPRISE_RE` : ETP, ETC, ETN, ETF, UCITS, WARRANT, LEVERAGED, OPEN END, Leverage Shares, IncomeShares, 21Shares, Xtrackers, iShares, VanEck, CoinShares, Bitwise, WisdomTree, DDA Physical, nxtAssets, « 3x Long », « 2x Daily Leveraged », « X Short », « Daily Short »...). Une fiche vide ou absente n'est pas un indice de produit : le titre reste autorisé (cas 21ON.DE). Dans `run_scan`, le filtre s'applique dans le funnel chute après le dossier d'exclusion et avant les seuils (`count("drop_non_company_filtered")`, exposé dans `audit.funnel` et `audit.chutes.produits_exclus`). Aucun seuil ni filtre existant ne change (baisse ≥ 50 % sur 30 séances, `p_win` ≥ 60 % sur 252 séances, gain net ≥ 10 %, une alerte par run, tri par `p_win`). Aucun appel réseau, aucune dépendance. Le funnel pépite n'est pas touché.
Fichiers modifiés : agents_bourse.py, .github/workflows/tests/test_chutes_2026_12_29.py, AGENTS.md, README.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (30/12/2026) — chance de réussite sur 1 mois, 6 mois et 1 an

Demande de l'utilisateur : donner un pourcentage de réussite sur 1 an, mais aussi sur 1 mois et 6 mois. `CHUTE_HORIZONS` = (« 1 mois », 21), (« 6 mois », 126), (« 1 an », 252). `chute_probability_horizons(h, stop_pct, seed, news_score)` fait un seul tirage Monte-Carlo sur 252 séances (même cible fixe de 10 % net après frais et prélèvements, même stop, rendements recentrés) et calcule pour chaque durée la part des simulations qui atteignent la cible avant le stop dans cette durée. La valeur à 252 séances est identique au `p_win` de `chute_probability`. `format_drop_alerts` affiche « Chance d'atteindre la cible (indicatif) : 1 mois : X% | 6 mois : Y% | 1 an : Z% » (ancien format à un an conservé si `p_win_horizons` est absent). `run_scan` transmet `p_win_horizons`. Aucun seuil ni filtre ne change (filtre et tri sur le `p_win` à 252 séances, 60 % minimum), aucun appel réseau, aucune dépendance.
Fichiers modifiés : agents_bourse.py, .github/workflows/tests/test_chutes_2026_12_29.py, AGENTS.md, README.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (30/12/2026) — analyse de la baisse dans l'alerte de chute

Demande de l'utilisateur : dans la présentation de l'entreprise, dire pourquoi le titre a autant chuté et pourquoi il pourrait remonter, pour donner envie d'acheter avec un avis fiable et juste. `company_analysis(alert)` ajoute après « Présentation : … » trois lignes en français : « Pourquoi la baisse : … » (baisse en % et en séances, cours de départ et d'arrivée, RSI en survente, actualités ; la cause exacte est dite absente des données hors ligne quand aucune actualité n'existe), « Pourquoi ça pourrait remonter : … » (trésorerie disponible, marge opérationnelle, bénéfice, croissance, ROE, endettement contenu, RSI bas, objectif moyen et avis moyen des analystes de la fiche Yahoo avec leur nombre) et « Risques : … » (marge nette ou ROE négatif, bénéfices en baisse, trésorerie négative, dette / capitaux propres ≥ 150 %, ratio courant < 1, actualités défavorables, cours sous la MM200 hors historique faible, puis « la baisse peut continuer : le stop limite la perte, il ne l'empêche pas. Un avis n'est pas une garantie de gain. »). `run_scan` ajoute `trend` aux candidates de chute et transmet `d["fundamentals"] = drop_info`. Aucun gain n'est promis, aucun appel réseau, aucune dépendance, aucun seuil changé. Les alertes pépite gardent uniquement la présentation.
Fichiers modifiés : agents_bourse.py, .github/workflows/tests/test_chutes_2026_12_29.py, AGENTS.md, README.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (30/12/2026) — présentation de l'entreprise dans les alertes

Demande de l'utilisateur : dans l'alerte Telegram de chute, tout ce qui suit le RSI est en anglais et ne sert pas. Remplacement de la ligne « Description : … » par « Présentation : … » en français, dans les alertes de chute et de pépite. `company_presentation(alert)` construit le texte hors ligne avec la fiche de collecte : pays, secteur, activité, siège et site (tables internes `PAYS_FR`, `SECTEUR_FR`, `ACTIVITE_FR`). `run_scan` transmet `country`, `sector`, `industry`, `city`, `website` aux alertes. Sans champ exploitable, la ligne affiche « Présentation non disponible. ». Aucun appel réseau, aucune dépendance, aucun seuil changé.
Fichiers modifiés : agents_bourse.py, .github/workflows/tests/test_chutes_2026_12_29.py, .github/workflows/tests/test_infos_titres_2026_12_29.py, AGENTS.md, README.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (30/12/2026) — chance de remontée des chutes

Cause du problème signalé (alertes « Chute » toutes à 60,0 %) : `chute_probability` cherchait par dichotomie la plus forte cible dont la probabilité restait juste au-dessus de 60 %. La probabilité affichée était donc le seuil lui-même (3000 ou 3001 simulations sur 5000), avec des cibles différentes selon le titre.
Règle validée par l'utilisateur : pour les chutes, même exigence que le funnel pépite d'origine, soit 60 % de chance de gagner 10 % net après frais et impôts. La cible est fixe : hausse nécessaire pour un gain net de `MIN_NET_GAIN_PCT` (10 % du montant investi) après frais de courtage (0,35 % par transaction) et prélèvements (18,6 %), depuis le prix d'achat maximal (cours × 1,01), soit environ +14,2 % du cours (`drop_net_target_pct`). `chute_probability` calcule la probabilité réelle de l'atteindre avant le stop sur 252 séances. Le titre est retenu si `p_win` ≥ `CHUTE_PROBABILITE_CIBLE` (0,60) et si le gain net à la cible est ≥ 10 % (`drop_below_probability`, `drop_below_net_gain`). Une seule alerte de chute par run : tri par `p_win` décroissant, gain net en euros en cas d'égalité (comme les pépites). `format_drop_alerts` ajoute la ligne « Gain après taxe/impôt ».
Rien ne change pour les autres exigences : baisse ≥ 50 % sur 30 séances (`CHUTE_MIN_PCT`, `CHUTE_FENETRE_SEANCES`), stop `max(0,8 %, 2 × ATR)`, horizon 252 séances, alerte unique, dossier d'exclusion, seuils du funnel pépite inchangés.
Fichiers modifiés : agents_bourse.py, .github/workflows/tests/test_chutes_2026_12_29.py, AGENTS.md, README.md, CHANGELOG.md, NOTES_CORRECTIONS.md.

---
Note complémentaire (26/12/2026) — corrections de l'audit des runs #104–#106

Corrections appliquées : compteur `seances` après l'heure d'alerte (clôture Paris 17:30) ; `suivi.json` corrompu sauvegardé en `.corrompu` avant relecture distante ; écritures locales atomiques ; `p_win: null` sans trajectoire sur le site (légende « trajectoire non calculée »), actions `memoire_alertes.json` fusionnées au chargement, plus de `onclick` inline, saisies validées ; dossier d'exclusion bloquant si `suivi.json` est illisible ; gain net vérifié au prix d'achat maximal (`prix × 1,01`) ; `_apply_shard_updates` transactionnel et bandes reprises dans `completed_bands` ; `merge_shards.py` échoue sur tout écart de comptage ; checkpoint WAL contrôlé dans `persist_history.save` ; pause des fondamentaux sans arrêter les historiques ; 404 Euronext non compté comme échec ; correspondance ISIN par nom seul soumise à une place confirmée ; validation JSON avant commit du scan ; `test-telegram.yml` borné ; test de reset isolé de `memoire_rejets_24h.json`.
Les seuils ne changent pas : `MIN_WIN_PROBABILITY=0.60`, paliers 55→0,59 ; 70→0,57 ; 85→0,56 ; 100→0,55, `MIN_NET_GAIN_PCT=10.0`, borne basse 0,40.
Fichiers modifiés : suivi.py, index.html, agents_bourse.py, collect_market_data.py, merge_universe.py, merge_shards.py, persist_history.py, market_data_sources.py, .github/workflows/bourse-pepites.yml, .github/workflows/test-telegram.yml, .github/workflows/tests/test_pipeline_robustness.py, .github/workflows/tests/test_corrections_2026_12_26.py (nouveau), AGENTS.md, GUIDE_COMPLET_DEPOT.md, README.md, CHANGELOG.md, NOTES_CORRECTIONS.md, RAPPORT_CORRECTIONS.md.

---
Note complémentaire (25/12/2026) — dépôt autonome

`Bourse_Pepites_2.0` fonctionne seul : Cronjob.org continue de déclencher son workflow mémoire (`workflow_dispatch`), le run 2 suit par `workflow_run`, et le site est publié par GitHub Pages à l'adresse `https://charlybtn.github.io/Bourse_Pepites_2.0/`. Le site lit uniquement les fichiers de `Bourse_Pepites_2.0`. Aucun `schedule` GitHub Actions n'est ajouté (choix de garder Cronjob.org). L'ancien dépôt `Bourse_Pepites` est supprimé.
Fichiers modifiés : .github/workflows/bourse-pepites-memoire.yml, .github/workflows/tests/test_scanner_static.py, README.md, AGENTS.md, GUIDE_COMPLET_DEPOT.md, NOTES_CORRECTIONS.md, CHANGELOG.md.

---
Note complémentaire (25/12/2026) — gain net en pourcentage et alerte unique

Règle validée par l'utilisateur : le seuil fixe de 40 € de gain net (`MIN_NET_GAIN_EUR`) est supprimé. Le gain net minimal est 10 % du montant investi (`MIN_NET_GAIN_PCT`, défaut 10.0), après frais de courtage et prélèvements de 18,6 %. Sur 250 € investis, cela fait 25 € nets (environ 13 % de hausse du cours avant impôts et frais). Une seule alerte est envoyée par run : parmi les titres qui passent tous les filtres, le titre retenu a la plus haute chance de réussite (`p_win`) ; le gain net en euros départage les ex æquo. `MAX_ALERTES_PAR_RUN` est supprimé. La télémétrie expose `min_net_gain_pct` et `min_net_gain_pct_required`.
Dossier d'exclusion (même date) : le délai fixe anti-spam de 30 jours est supprimé. Un titre envoyé reste exclu tant que son alerte est ouverte sur le site (statut `achat` ou `en_cours` dans `suivi.json`). Il sort du dossier en cas de vente (prix de sortie enregistré), de suppression (« Je ne l'ai pas prise ») ou de fermeture automatique (objectif, stop, délai de 30 séances). Le tableau de bord synchronise ces actions dans `memoire_alertes.json` via l'API GitHub avec un jeton saisi sur le téléphone. Restaurer une alerte non prise remet le titre dans le dossier.
Fichiers modifiés : agents_bourse.py, .github/workflows/tests/test_scanner_static.py, .github/workflows/tests/test_corrections_2026_12_25.py, README.md, AGENTS.md, GUIDE_COMPLET_DEPOT.md, NOTES_CORRECTIONS.md, CHANGELOG.md, index.html.

---
Note complémentaire (23/12/2026) — paliers de probabilité

Règle validée : le seuil de probabilité baisse selon le score technique (55 → 0,59 ; 70 → 0,57 ; 85 → 0,56 ; 100 → 0,55 ; plancher 55 %). Le seuil de rentabilité (frais + 18,6 % + 5 points) reste prioritaire. Borne basse 0,40 inchangée ; le gain net de 40 € a été remplacé le 25/12 par 10 % (voir note ci-dessus). Simulation sur le run du 23/12 : 3 titres passent en plus (UNI.MC, 0A0X.L, DNQ.F), aucun n'atteint 40 € de gain net.
Fichiers modifiés par cette série de corrections : agents_bourse.py, collect_market_data.py, persist_history.py, merge_shards.py, merge_universe.py (nouveau), reset_universe.py (nouveau), .github/workflows/bourse-pepites-memoire.yml, .github/workflows/bourse-pepites.yml, .github/workflows/tests/test_scanner_static.py, .github/workflows/tests/test_pipeline_robustness.py, README.md, AGENTS.md, CHANGELOG.md, NOTES_CORRECTIONS.md.
Les fichiers d'état de progression actuels sont etat_scan_progression_shard0.json à etat_scan_progression_shard11.json (un par shard de collecte). Il n'existe plus de fichier etat_scan_progression.json unique.
Premier run après déploiement : lancer manuellement Bourse Pepites Memoire, avec reset_all=true pour repartir proprement de zéro (efface poubelle, découverte, progression, fichiers JSON ; conserve les historiques SQLite). Les shards reconstruisent alors leur état à partir de la première génération d'univers commune.
Résultat attendu dans le journal : 12 shards de découverte (une bande de prix chacun), un merge-universe qui fusionne les 12 en universe.json, puis 12 shards de collecte.
Le run 2 utilise exactement les artefacts du run mémoire qui l'a déclenché et refuse un artefact absent, illisible ou sans historique.

---
Notes complémentaires (17/12/2026)

Nom historique : memoire_rejets_24h.json — le TTL réel est de 30 jours (REJECTION_TTL_HOURS = 30 * 24). Le suffixe "_24h" est un vestige. Ne pas renommer sans coordination.

TTL poubelle différencié : les raisons volatiles (prix_hors_plage, spread_trop_eleve, liquidite_sous_seuil, devise_inconnue, devise_non_eur) sont conservées 7 jours, les raisons stables (regularite_volume_sous_seuil et default) 30 jours. Les anciennes entrées capitalisation_sous_seuil, instrument_non_action et not_pea sont supprimées de trash_memory par _active_trash_tickers.

---
Notes complémentaires (18/12/2026 soir) — choix A + règle 2026-12-18

Choix assumé : MIN_WIN_PROBABILITY (0.60) est conservé. Depuis le 2026-12-25, le gain net minimal est 10 % du montant investi (MIN_NET_GAIN_PCT) : l'ancien seuil fixe de 40 € (MIN_NET_GAIN_EUR) est supprimé. Des runs sans alerte sont normaux.

Règle 2026-12-18 : aucune file a_verifier ni a_reessayer.
- Données incomplètes (liquidité, capitalisation, prix, type inconnus) → ACCEPTÉES avec flag incomplete=True + incomplete_reasons.
- Propagation : screener → discover_universe → universe.json → load_shard_universe → state["incomplete_symbols"] → run_scan → export_cumulative_cache → metadata.json → run 2.
- save_scan_progress force state["a_reessayer"] = [] et state["a_verifier"] = [].
- verify_review_tickers supprimée de collect_market_data.py.
- Seuls les rejets confirmés vont en trash_memory.
- near_misses publiés dans derniere_execution.json (10 titres les plus proches du seuil).

---
Notes complémentaires (19/12/2026) — exchanges resserrés, devise EUR obligatoire, dédup par nom

Contexte : les logs du run du 18/12 ont montré que la découverte ne bouclait que 1/6 tranches en 60 minutes, avec ~34 700 résultats sur les tranches 1-15 €, et que 90 % des historiques téléchargés étaient insuffisants. Cause : cotations secondaires allemandes et MTF renvoyées en masse par Yahoo pour chaque petite société, sans historique quotidien exploitable.

Corrections appliquées :
- EXCHANGES restreint aux 13 places principales : PAR, AMS, BRU, LIS, MIL, MCE, LSE, HEL, VIE, ISE, ATH, FRA, GER. Retrait de BER, DUS, HAM, MUN, STU, TAL, AQS, IOB, LIT, RIS.
- Devise obligatoire EUR : devise absente (devise_inconnue) ou non-EUR (devise_non_eur) → trash TTL 7 jours.
- Dédup par nom normalisé en complément de l'ISIN.
- Propagation incomplete dans metadata.json.
- Diagnostics enrichis (duplicate_name, rejected_currency_unknown, rejected_currency, rejected_type, unknown_type).

---
Notes complémentaires (19/12/2026 soir) — découverte 12 shards parallèles + reset univers + actions Node 24

1) Découverte en 12 shards parallèles

- `DISCOVERY_BANDS` = 12 bandes de prix contiguës couvrant [1, 250] € :
  0:[1,2[ 1:[2,3[ 2:[3,5[ 3:[5,8[ 4:[8,12[ 5:[12,18[ 6:[18,25[ 7:[25,35[ 8:[35,50[ 9:[50,75[ 10:[75,120[ 11:[120,250]
- `discovery_bands_for_shard(shard, total_shards)` retourne la bande exacte du shard. Refuse si `total_shards != 12` ou hors bornes.
- `discover_universe_shard(shard, total_shards, force_reset)` appelle `screener(bands=..., persist=False)` : aucune écriture SQLite. Les mises à jour `trash/isin/isin_lookup` sont sérialisées dans `universe_shard_N.json` (champs `trash_updates`, `isin_updates`, `isin_lookup_updates`).
- `collect_market_data.py --discover-only --shard N --total-shards 12` écrit `universe_data/universe_shard_N.json` + `universe_manifest_shard_N.json`.
- Job `merge-universe` (nouveau) appelle `merge_universe.py merge --shards-dir universe_data_shards --output-dir universe_data --expected 12`.
- `merge_universe.py` :
  - contrôle les `generation_id` (les 12 shards partagent `${{ github.run_id }}`) ; en cas de divergence, conserve tous les shards et force `incomplete` (`generation_ids`, `generation_conflict`, `divergent_shards`, règle 2026-12-24) ;
  - applique `trash_updates`, `isin_updates`, `isin_lookup_updates` en SQLite (base discovery restaurée avant, sauvegardée après via `persist_history.py`) ;
  - déduplique par ISIN puis nom normalisé ;
  - somme les diagnostics ;
  - écrit `universe.json` (même structure que `build_universe_payload`) et `universe_manifest.json` ;
  - reprend une bande manquante ou incomplète depuis le cache de découverte (7 jours) ;
  - statut `complete` uniquement si toutes les bandes sont couvertes (complètes ou reprises du cache) et sans divergence de `generation_id`, sinon `incomplete` avec `shards_missing`.
- Le job `collect` dépend de `merge-universe` (et non plus de `discover-universe`). `collect` reçoit `universe.json` comme avant.

2) Reset univers (« supprime univers »)

- Nouveau fichier `reset_universe.py` (appelle `bp.reset_universe_all(delete_state_files=True)`).
- Nouveau job `reset-universe` dans `bourse-pepites-memoire.yml`, conditionnel sur `inputs.reset_all == true`, placé entre `tests` et `discover-universe`.
- Efface : `trash_memory`, `universe_membership`, `isin_lookup_cache`, `discovery_state` (SQLite) ; supprime `etat_scan_progression_shard0..11.json` et `memoire_rejets_24h.json` (local + GitHub via API DELETE).
- Conserve : `histories`, `fundamentals`, `news`, `isin_registry` (cache précieux).
- Utilité : après une modification de code (filtre, exchange, seuil), un seul clic sur `reset_all=true` remet l'univers à zéro sans perdre les historiques déjà téléchargés.

3) Versions d'actions GitHub (Node.js 24)

- `actions/checkout@v5`
- `actions/setup-python@v6`
- `actions/upload-artifact@v5`
- `actions/download-artifact@v5`
- `actions/github-script@v8` (workflow run 2)
- `actions/cache@v4` laissé tel quel — à passer à `v5` dès disponibilité (vérifier https://github.com/actions/cache/releases avant bascule).

Vérification recommandée après déploiement : `pytest -q .github/workflows/tests`.