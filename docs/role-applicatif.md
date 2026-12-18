---
title: Le rôle applicatif — le schéma à la livraison, le service sans DDL
type: explanation
description: >-
  Règle « Migrations » de la convention commune : le service joint la base sous un rôle
  qui ne fait que du DML ; le propriétaire ne sert qu'à l'étape des migrations, jouée par
  la livraison avant le démarrage. Deux régimes, déclarés par `OTO_MCP_APP_ROLE` : absent,
  rien ne change ; posé, le démarrage ne joue plus de DDL et l'étape des migrations le
  joue sous `OTO_MCP_MIGRATION_DATABASE_URL`. Ce que la bascule demande, dans l'ordre, et
  les conflits qui restent ouverts.
---

# Le rôle applicatif

> Suivi : otomata-tech/socle#30. **Statut** : appliqué par le code, bascule à faire.
> Aucune instance n'a le régime posé : tant que `OTO_MCP_APP_ROLE` est absente, tout
> tourne exactement comme avant.

## La règle

La convention commune (section « Migrations » du socle) demande, pour chaque application
d'une instance PostgreSQL partagée :

1. les migrations se jouent à l'étape de livraison, sous le propriétaire, jamais au
   démarrage — ni `create_all`, ni `CREATE TABLE IF NOT EXISTS`, ni migration au
   lancement ;
2. une table des droits, rejouée à chaque livraison dans la transaction des migrations :
   retrait total, puis la table ; jamais d'`ALTER DEFAULT PRIVILEGES` pour accorder ;
3. le service refuse de démarrer sous un rôle propriétaire, membre du propriétaire,
   superutilisateur, ou qui a `CREATE` sur le schéma ;
4. l'URL du propriétaire est dans `/etc/<app>/migration.env` (root 600), lue par la seule
   étape des migrations, jamais dans l'environnement du service.

## Ce que le démarrage faisait

Tout le schéma naissait au démarrage, dans `server._prepare_database` → `db.init_db` →
`db._init.apply_boot_schema` : le schéma assemblé (`db/_schema.py`, `CREATE TABLE IF NOT
EXISTS` de chaque domaine), environ 150 ordres additifs (`ALTER … ADD COLUMN IF NOT EXISTS`,
index, contraintes, fonctions et déclencheurs), les extensions `vector` et `pg_trgm`
(`db/_prerequis.py`), les `DROP` des tables retirées, des semis et réécritures one-shot
dans la même transaction, et la version Alembic d'une base neuve (`db/_version_alembic.py`).
Les révisions Alembic, elles, se jouent à part : à la main après le tag sur notre box
(`docs/migrations-versionnees.md` §5.1), à la montée avant le démarrage sur une instance
cible (`docs/instance-cible.md`). Le tout sous `DATABASE_URL`, celle du propriétaire.

## Deux régimes

| | `OTO_MCP_APP_ROLE` absente (aujourd'hui) | `OTO_MCP_APP_ROLE` posée |
|---|---|---|
| le démarrage | joue `init_db` sous `DATABASE_URL` | ne joue AUCUN DDL ; le dit au journal (`boot: schéma non joué`) |
| le schéma du démarrage | — | `oto-mcp base preparer`, par la livraison, avant le démarrage de la couleur |
| `oto-mcp migrer`, `perimetre naitre`, la garde des migrations d'une cible | sous `DATABASE_URL` | sous `OTO_MCP_MIGRATION_DATABASE_URL`, qui remplace `DATABASE_URL` dans CE processus |
| `OTO_MCP_MIGRATION_DATABASE_URL` dans l'environnement du service | refus de démarrer | refus de démarrer |

`role_applicatif.prendre_l_url_des_migrations` est le seul lieu qui lit l'URL du
propriétaire. Il la substitue à `DATABASE_URL` pour tout le processus de l'étape des
migrations : le pool, Alembic (`db/migrations/env.py`) et les sous-processus lancés par la
garde d'une cible lisent la même base sous le même rôle, sans seconde source.

`oto-mcp base preparer` (`oto_mcp/preparer_base.py`) joue `db.init_db` : la même fonction
que le démarrage, sa transaction, son verrou consultatif, ses nouvelles tentatives. Le DDL
n'a pas changé d'un ordre ; seul change QUI le joue et QUAND.

## L'étape des migrations à la livraison

**Notre box** (`deploy/oto-backend.sh`, crochet `bg_garde_avant_demarrage` de la
bibliothèque bleu/vert, après l'installation du tag dans la couleur inactive et avant son
démarrage) :

- ni `/etc/oto-mcp/migration.env` ni `OTO_MCP_APP_ROLE` dans `/opt/oto-mcp/.env` : rien,
  gestes d'avant à l'identique (`tests/deploy/gestes_bleu_vert/`) ;
- les deux, et `migration.env` porte `OTO_MCP_APP_ROLE` et
  `OTO_MCP_MIGRATION_DATABASE_URL` : `lanceur_secrets.py base preparer` sous `systemd-run`,
  avec l'environnement du service plus `migration.env`, dans l'arbre du tag. Un échec : la
  couleur ne démarre pas, rien ne bascule (scénarios `prod-role-*`) ;
- un régime à moitié posé, ou l'URL du propriétaire dans `.env` : refus nommé, rien ne
  démarre.

Les révisions Alembic restent un geste manuel sur notre box (§5.1, chantier en pause sur
décision du dirigeant) ; sous le régime, la ligne `systemd-run` de §5 prend en plus
`-p EnvironmentFile=/etc/oto-mcp/migration.env`.

**Une instance cible** (`deploy/cible/deployer.sh`) : même règle de cohérence, sur
`OTO_MCP_APP_ROLE` déclarée dans `roles.<rôle>.env` (donc `app.env`) et
`$ETC_ROLE/migration.env`, posé par l'exploitant et jamais par la déclaration (qui refuse
`OTO_MCP_MIGRATION_DATABASE_URL`). Sous le régime, la garde des migrations reçoit
`migration.env`, migre sous le propriétaire, puis `base preparer` joue le schéma, avant le
démarrage. La garde du retour arrière lit aussi sous le propriétaire.

## Ce que la bascule demandera (exploitant), dans l'ordre

Pour notre box ; une cible, au même ordre, avec `$ETC_ROLE` et sa déclaration.

1. **Deux montées avec ce code** dans les deux couleurs, régime toujours absent : le retour
   arrière redémarre la couleur précédente, qui doit savoir ne pas jouer le schéma.
2. Créer le rôle applicatif (`LOGIN`, ni superutilisateur, ni `CREATEDB`, ni `CREATEROLE`,
   ni membre du propriétaire), sans aucun droit.
3. Écrire `/etc/oto-mcp/migration.env` (root:root 600) : `OTO_MCP_APP_ROLE=<rôle>` et
   `OTO_MCP_MIGRATION_DATABASE_URL=<URL du propriétaire>` — celle que porte aujourd'hui
   `DATABASE_URL`.
4. Retirer `CREATE` sur le schéma `public` à `PUBLIC` et au rôle (`REVOKE CREATE ON
   SCHEMA public FROM PUBLIC`), si la version de PostgreSQL ne l'a pas déjà fait.
5. Remplacer `DATABASE_URL` dans le Secret Manager (`/prod`) par l'URL du rôle applicatif,
   et poser `OTO_MCP_APP_ROLE=<rôle>` dans `/opt/oto-mcp/.env`.
6. Recopier `deploy/oto-backend.sh` du tag dans `/opt/deploy/` (copie posée à la main,
   `docs/deploiement.md`), puis monter un tag : l'étape des migrations joue le schéma, la
   couleur démarre sous le rôle.
7. Ajouter `-p EnvironmentFile=/etc/oto-mcp/migration.env` aux lignes `migrer` de
   l'exploitation.

Retour en arrière : retirer `OTO_MCP_APP_ROLE` de `.env`, remettre l'URL du propriétaire
dans `DATABASE_URL`, supprimer `migration.env`, remonter.

## Conflits avec la règle, ouverts

Ils ne bloquent pas ce code, qui ne bascule rien ; ils bloquent la bascule.

- **Les index d'unicité de clé métier du datastore** (`db/datastore.py`,
  `datastore_ensure_key_index` / `datastore_drop_key_index`) : un `CREATE UNIQUE INDEX
  CONCURRENTLY ds_bkey_<ns_id> ON datastore_rows` (et son `DROP`) joué **à la requête**,
  quand un utilisateur déclare, change ou retire la clé d'un tableau
  (`data_set_schema`, `data_patch_schema`, `data_create_datastore` avec schéma, liaison
  d'un tableau à un projet, import, annulation du copilote, `data_delete_datastore`), et
  par la maintenance quotidienne (`maintenance key-indexes`, dans `all`). Un rôle sans
  propriété de `datastore_rows` ne peut ni le poser ni le retirer. Il faut changer de
  forme avant la bascule — par exemple une colonne de clé normalisée sur
  `datastore_rows` et UN index unique partiel `(ns_id, clé)` posé par le schéma, sans
  plus aucun index par tableau.
- **`oto-mcp perimetre import`** (`export_perimetre/importation.py`) joue `ALTER TABLE …
  DISABLE/ENABLE TRIGGER USER` et `setval` : il exige le propriétaire. C'est un geste
  d'exploitation sur une base neuve ; à ranger dans l'étape des migrations ou à réécrire.
- **`oto-mcp maintenance check-boot`, `index-concurrents`, `key-index-rebuild`** :
  gestes manuels de DDL ; sous le régime, ils se jouent avec `migration.env`.
- **`deploy/archive_connector_acl.py`** pose un `COMMENT ON TABLE` (attestation lue par
  la révision `0053`) : même chose.
- **`backfill_unipile_member_scope`**, au démarrage, porte un DDL one-shot (clé primaire
  de `unipile_accounts`) ; il ne fait plus rien sur une base où il a déjà tourné, et
  échoue en avertissement sinon.

## Historique

- 2026-12-19 : les deux régimes, l'étape des migrations à la livraison
  (`oto-mcp base preparer`), le refus de l'URL du propriétaire dans le service.
