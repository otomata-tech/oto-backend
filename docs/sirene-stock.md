---
title: SIRENE stock
type: reference
description: >-
  Le stock complet SIRENE (~43M établissements, parquet ~2 Go) interrogé en DuckDB depuis l'
  Object Storage : source, creds, perfs, refresh, tools MCP `fr_stock_*` et routes REST.
---

# SIRENE stock — DuckDB sur parquet INSEE

> Extrait de `CLAUDE.md` le 2026-08-27 — le contenu n'a pas changé, seule sa place a bougé.
> La carte garde le résumé + le pointeur ; le détail (schémas, incidents datés et leurs
> leçons) vit ici.

## Source, perfs, refresh, surfaces

Stock complet (~43M établissements, parquet ~2GB) interrogé via DuckDB :
- **Source = Object Storage** (ADR 0002 résolu 2026-06-22) : la box dédiée n'est PAS
  co-localisée avec le parquet → `SIRENE_STOCK_PARQUET_PATH=s3://<seau>/sirene/StockEtablissement.parquet`,
  lu en **httpfs** (range reads, pruning de row groups). Creds DuckDB via env
  `SIRENE_STOCK_S3_{ENDPOINT,REGION,KEY_ID,SECRET,URL_STYLE}` (url_style=`path` pour
  Scaleway — `vhost` 3× plus lent). Le module accepte aussi un chemin local ou une URL
  `https://` publique. **Perfs box (2 vCPU)** : lookup point ~2s, scan filtré ~20-30s.
  ⚠️ Pour CHERCHER des boîtes (secteur/zone/taille), préférer **`fr_search`**
  (API recherche-entreprises indexée, <1s, filtre `categorie_entreprise` PME/ETI/GE) ;
  le parquet = lookups ponctuels + **bulk** (cf. ci-dessous) + énumération exhaustive >10k.
- **Codes NAF** : le stock passe de la NAF rév. 2 à la NAF 2025 quand FOD charge le fichier de
  2027 ; aucun code n'est commun aux deux listes. Ni table de passage ni traduction ici : le 400
  de FOD qui nomme les successeurs d'un ancien code arrive entier à l'agent, par `fr_search` et
  `fr_stock_search` (`fod/http._refus_nomme`, `tests/fod/test_fod_refus_naf.py`), et en 400 à
  l'appelant de `GET /api/sirene/search` (`error` = le `code`, `details` = le corps).
- Refresh : data.gouv republie mensuellement (URL datée → `deploy/refresh_sirene_stock_s3.sh`
  résout l'URL via l'API data.gouv puis push S3, à lancer sur la box de prod ; **cron non installé** —
  le parquet bouge lentement, refresh manuel quand ça compte).
- Query layer : `france_opendata.sirene_stock` (lib PyPI `france-opendata[stock]`, **>=0.11** = support s3:///httpfs).
- MCP tools `fr_stock_*` (ex-`sirene_stock_*`, fusionnés dans le connecteur `sirene` le 2026-06-22 — même domaine entreprises FR, namespace `fr`) : **`fr_stock_enrich(sirens=[...])`** (bulk — sièges d'une LISTE en UN scan), `fr_stock_siege`, `fr_stock_etablissements`, `fr_stock_siret`, `fr_stock_search` (`sieges_only=True` = siège strict). Pendant parquet des `fr_*` live.
- REST `/api/sirene/{headquarters(POST,batch),siege,etablissements,siret,search,info}` (noms de routes **inchangés** — `oto-cli`/`oto-core` en dépendent ; orthogonaux aux noms MCP).
- Consommé par `oto-cli` (`SireneStock` HTTP client, oto-core >=1.8 — `get_headquarters_addresses` = 1 POST batch, plus N appels) — voir ADR 0001 + 0002 dans le privé `otomata-private`.

## `categorie_entreprise` et `fr_groupe` — le piège de ciblage

> Reprise mot pour mot du `CLAUDE.md` (2026-08-31), qui n'en garde plus qu'un résumé.

⚠️ **`categorie_entreprise` (PME/ETI/GE) est calculée par l'INSEE sur le périmètre GROUPE,
jamais sur l'entité** — une filiale minuscule sort en « GE ». C'est un faux négatif de
ciblage vécu (4 leads sur 5 écartés à tort). **`fr_groupe`** (`tools/fr_groupe.py`, #337)
sépare les deux : il remonte/descend la chaîne par les **mandataires personnes morales du
RNE**, commissaires aux comptes exclus, chaque lien qualifié (`forte` = détention impliquée /
`moyenne` = mandat social / `faible` = ni l'un ni l'autre). ⚠️ **Le RBE est fermé au public
depuis le 31/07/2024** : une SAS sans mandataire personne morale sort `indeterminee`, ce qui
ne veut PAS dire « indépendante ». `motifs_indetermination` dit mécaniquement pourquoi
(`aucun_mandataire_personne_morale`, `controle_des_comptes`, `sans_siren`,
`liens_non_traverses`, `lien_vers_elle_meme`) : un mandataire personne morale **sans SIREN**
(souvent étranger, hors RNE) est rendu dans `exclus.sans_siren` avec sa dénomination et sa
qualité brutes, sans qu'on en déduise un pays (oto#209) — et le descendant s'appuie sur l'index plein texte amont
(qui indexe les dirigeants), donc il rend un ÉCHANTILLON dès `candidats_tronques=true`. Le
contrat amont vérifié (ce que `q` sait faire, les bornes 25/page et 10 000) vit dans la
docstring du module.
