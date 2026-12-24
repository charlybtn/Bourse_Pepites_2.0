Mémoire poubelle
Les rejets déterministes des premiers préfiltres sont conservés dans la table SQLite trash_memory de cache_bourse.sqlite3 avec un délai différencié : 7 jours pour les raisons volatiles (prix hors plage, spread trop élevé, liquidité sous seuil, devise inconnue ou non-EUR), 30 jours pour les raisons stables (regularite_volume_sous_seuil et default).
Un titre rejeté est ignoré lors des reconstructions d'univers suivantes tant que expires_at est dans le futur.
À expiration, la ligne est supprimée et le titre redevient éligible à l'évaluation.
Une donnée absente ou non vérifiable n'est pas mise en quarantaine : le titre est accepté avec le flag incomplete et ses raisons dans incomplete_reasons.
Cette mémoire est sauvegardée avec la base SQLite sur la branche GitHub history-store-<N> ou history-store-discovery.
