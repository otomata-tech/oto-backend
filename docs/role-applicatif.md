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

> Suivi : otomata-tech/socle#30. **Statut** : appliqué, bascule faite en prod : le
> service y joint la base sous le rôle applicatif. Une instance où `OTO_MCP_APP_ROLE`
> est absente tourne exactement comme avant.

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

| | `OTO_MCP_APP_ROLE` absente | `OTO_MCP_APP_ROLE` posée |
|---|---|---|
| le démarrage | joue `init_db` sous `DATABASE_URL` | ne joue AUCUN DDL ; le dit au journal (`boot: schéma non joué`) |
| le schéma du démarrage | — | `oto-mcp base preparer`, par la livraison, avant le démarrage de la couleur |
| `oto-mcp migrer`, la garde des migrations d'une cible, les commandes d'exploitation du propriétaire (ci-dessous) | sous `DATABASE_URL` | sous `OTO_MCP_MIGRATION_DATABASE_URL`, qui remplace `DATABASE_URL` dans CE processus ; sans elle, refus nommé |
| `oto-mcp migrer upgrade/downgrade/stamp` | — | rejoue la table des droits juste après (`role_applicatif.rejouer_les_droits`) |
| `OTO_MCP_MIGRATION_DATABASE_URL` dans l'environnement du service | refus de démarrer | refus de démarrer |

**Une instance basculée le déclare** : `OTO_MCP_ROLE_APPLICATIF_EXIGE=1` (interrupteur
oui/non, `interrupteurs.oui_non` ; une autre valeur refuse le démarrage). Posée, le régime y
est obligatoire : sans `OTO_MCP_APP_ROLE`, ou sous une connexion qui n'est pas celle du rôle,
le démarrage refuse et la sonde échoue. Elle se lit d'abord, toujours : une valeur illisible
refuse, rôle déclaré ou non. Absente, un avertissement au journal, et rien d'autre ne change :
une instance non basculée tourne comme avant.

`role_applicatif.prendre_l_url_des_migrations` est le seul lieu qui lit l'URL du
propriétaire. Il la substitue à `DATABASE_URL` pour tout le processus de l'étape des
migrations : le pool, Alembic (`db/migrations/env.py`) et les sous-processus lancés par la
garde d'une cible lisent la même base sous le même rôle, sans seconde source.

`oto-mcp base preparer` (`oto_mcp/preparer_base.py`) joue `db.init_db` : la même fonction
que le démarrage, sa transaction, son verrou consultatif, ses nouvelles tentatives. Le DDL
n'a pas changé d'un ordre ; seul change QUI le joue et QUAND.

## La table des droits

`db/droits_du_role.py` dit, objet par objet, ce que le rôle a le droit de faire. Première
version, au grain de la table : `SELECT, INSERT, UPDATE, DELETE` sur chacune des tables du
schéma né par `init_db`, `SELECT` sur la vue, `USAGE` sur chaque séquence ; rien sur
`alembic_version`. Ce que le rôle perd par rapport au propriétaire : tout DDL, la
propriété, `TRUNCATE`, `REFERENCES`, `TRIGGER`, le registre des migrations.

Pourquoi pas plus fin d'emblée : le service écrit aussi par SQL composé (purges et imports
de périmètre, ré-adressage des comptes sur toutes les colonnes `*_sub`, `ON CONFLICT DO
UPDATE` qui exige `UPDATE`), qu'un relevé textuel ne voit pas — un premier relevé laissait
sans `UPDATE` des tables écrites par `ON CONFLICT DO UPDATE`. Resserrer une table (ajout
seul, `UPDATE` par colonne) se fera table par table, prouvé par la suite jouée sous le rôle.

**Les fonctions** se déclarent à part (`FONCTIONS`, « nom(arguments) » → `EXECUTE`) : la
livraison retire tout `EXECUTE` accordé au rôle dans le schéma, puis les accorde ; la sonde
les compare comme les autres droits. **Les droits tolérés** (`TOLERES`) sont accordés par
la livraison en plus de la table, mais le contrôle ne les compte ni en manque ni en trop.

**Une séquence possédée par une colonne se déclare « table.colonne »** (`"tool_calls.id":
SEQUENCE`), jamais par son nom. Possédée : née d'un `SERIAL`, d'un `OWNED BY` ou d'une
identité (dépendance `a` ou `i` dans `pg_depend`). Son nom suit la table à sa naissance,
pas à un renommage : une base historique garde l'ancien. `tool_calls` est née
`tool_call_log` (renommée au démarrage le 13/06/2026, `_migrate_tool_call_log`) ; sur une
telle base, sa séquence s'appelle encore `tool_call_log_id_seq`, qu'une base neuve n'a
jamais. La comparaison lit la clé de chaque objet dans le catalogue
(`role_applicatif.objets_du_schema`), et le `GRANT` vise le nom réel. Une séquence
autonome, sans colonne propriétaire (`resource_grants_share_id_seq`), se déclare par son
nom. Deux objets sous la même clé : refus nommé.

Pourquoi pas une migration `ALTER SEQUENCE … RENAME` : elle ne corrige que les noms déjà
connus, sur les bases déjà vues, et chaque renommage futur rouvrirait l'écart ; elle se
jouerait sous le propriétaire avant la montée, une étape de plus. La colonne propriétaire
désigne la séquence de la même façon sur toutes les bases.

Rôle déclaré, `oto-mcp base preparer` rejoue la table DANS la transaction du schéma
(`init_db(apres=…)` → `role_applicatif.appliquer`) : contrôle que le rôle désigné est un
rôle applicatif (ni `public`, ni `pg_*`, ni le rôle des migrations, ni superutilisateur,
ni membre de ce rôle), puis `REVOKE ALL` sur toutes les tables et séquences du schéma —
ce qui emporte aussi les droits par colonne —, puis les `GRANT` de la table. Le service ne
crée aucune table temporaire : `TEMPORARY` sur la base est retiré au rôle et à `PUBLIC`
quand le rôle des migrations possède la base ; sinon, le contrôle qui suit décide : admis au
rôle seul sur une [base créée par l'hébergeur](#une-base-créée-par-lhébergeur), refusé
partout ailleurs, jusqu'à ce que le propriétaire de la base le retire. Un objet du
schéma absent de la table, ou l'inverse, fait échouer la livraison et rien n'est appliqué :
**une table neuve déclare ses droits dans le commit qui la crée**. Jamais d'`ALTER DEFAULT
PRIVILEGES` : une table née d'une migration reçoit ses droits dans la même transaction.

Le droit de connexion à la base n'est pas dans cette table. En prod, la base ne donne pas
`CONNECT` à `PUBLIC` : le rôle applicatif a besoin d'un `GRANT CONNECT ON DATABASE <base> TO
<rôle>`. Le code ne l'accorde pas. C'est un geste d'exploitation, fait à la création du rôle
(étape 2 de la bascule).

**Un test qui lit le catalogue ou écrit par SQL composé se joue sous le rôle.** Les bancs
à base (`live`) se connectent sous le propriétaire, superutilisateur du serveur de test :
ils ne voient ni un droit manquant, ni ce qu'`information_schema` cache au rôle (toute
table où il n'a aucun droit). La fixture `dsn_role_applicatif` (`tests/conftest.py`)
accorde la table des droits par `appliquer` et y pointe `DATABASE_URL`. S'y jouent
l'effacement d'org et la purge de tenant. Un code du service qui lit la liste des tables la
lit dans `pg_catalog`.

## Le contrôle au démarrage et la sonde

- **Un seul prédicat** (`role_applicatif.exces_du_role`), évalué par le propriétaire
  après avoir accordé la table (la livraison échoue et rien n'est appliqué) et par le
  service sur lui-même (démarrage, sonde). Il refuse un rôle :
  - superutilisateur, `CREATEROLE`, `CREATEDB`, `BYPASSRLS` ou `REPLICATION` ;
  - membre d'un autre rôle, `NOINHERIT` compris (`SET ROLE` suffit à en prendre les
    droits), sauf liste blanche explicite `APPARTENANCES_ADMISES`, vide ;
  - qui a `CREATE` sur un schéma, quel qu'il soit, ou `CREATE` ou `TEMPORARY` sur la
    base ;
  - propriétaire (ou membre d'un propriétaire) d'une relation, d'une fonction, d'un type
    ou d'un schéma ;
  - qui reçoit sur une relation, à lui ou à `PUBLIC`, un droit hors `SELECT`, `INSERT`,
    `UPDATE`, `DELETE`, `USAGE` (`PRIVILEGES_ADMIS`) ;
  - dont le schéma de l'application donne un droit à `PUBLIC` sur une relation, même
    dans `PRIVILEGES_ADMIS` (`alembic_version` compris) ;
  - qui reçoit un droit sur une relation ou un schéma hors du schéma de l'application ;
  - dont le schéma de l'application porte une fonction `SECURITY DEFINER`, hors liste
    nommée `SECURITY_DEFINER_ADMISES` : nom et arguments exacts, possédée par le
    propriétaire de la table qu'elle sert, en plpgsql, corps égal au texte attendu, pour
    seul réglage `search_path = <schéma>, pg_temp`, fermée à `PUBLIC` ;
  - hors du schéma de l'application, si une fonction `SECURITY DEFINER` y est exécutable
    par `PUBLIC`, ou si une relation y donne un droit DML à `PUBLIC` ; les objets d'une
    extension (`pg_depend`, `deptype = 'e'`) n'y entrent pas ;
  - qui reçoit un droit avec `GRANT OPTION`, sur une relation, une colonne, une fonction,
    un schéma ou la base ;
  - qui pose, ou reçoit, un privilège par défaut (`pg_default_acl`).

  Deux points de cette liste sont admis sur une base créée par l'hébergeur, et là
  seulement (section suivante).
  `EXECUTE`, donné à `PUBLIC` par défaut sur les fonctions ordinaires, n'entre pas dans
  le contrôle.
- **Démarrage** (`role_applicatif.controler_le_demarrage`, en tête de
  `_prepare_database`) : sous le régime, refus si la session n'est pas ouverte ET jouée
  sous `OTO_MCP_APP_ROLE` (`session_user` = `current_user` = le rôle), si le prédicat
  refuse le rôle, ou s'il lui MANQUE un droit de la table. En bleu/vert, la couleur neuve
  ne devient pas saine et l'ancienne continue de servir. Un droit DML EN TROP est dit sans
  refuser : c'est l'état d'un retour arrière, dont le code précède une table accordée
  depuis.
- **Sonde** : `oto-mcp maintenance role-applicatif` relit sous la connexion du service les droits
  réels (ACL de `pg_class`, `pg_attribute` et `pg_namespace`, droits à `PUBLIC` dans le
  schéma compris) et lève sur tout écart, manquant ou en trop. Quel que soit le régime,
  elle lève si cette connexion est jouée sous le propriétaire du schéma.
  Elle est dans `maintenance all` (timer quotidien) ; `--strict` rend 1, pour un contrôle
  après un geste de l'hébergeur sur les droits d'un rôle, qui REMPLACE ses `GRANT`. Un
  écart (hors `--dry-run`) alerte l'équipe : courriel aux admins de plateforme de
  l'instance (`alertes_equipe`) et suivi d'erreurs ; la sortie du minuteur reste 0.
  L'alerte ne part que sur une instance qui déclare le régime (`OTO_MCP_APP_ROLE` posée,
  ou `OTO_MCP_ROLE_APPLICATIF_EXIGE` à oui ou illisible) ; ailleurs, un avertissement au
  journal. Une base injoignable n'est pas un écart : elle a son propre message, au
  journal et au suivi d'erreurs, sans courriel.
- Régime d'avant la bascule : le démarrage le dit au journal, la sonde ne compare pas les
  droits. Sur une instance déclarée basculée (`OTO_MCP_ROLE_APPLICATIF_EXIGE`), ce régime
  est un refus.

## Une base créée par l'hébergeur

Une base créée par l'interface de l'hébergeur lui appartient, et l'ouvrir à un rôle y pose
deux droits que le propriétaire du schéma ne peut pas retirer : `TEMPORARY` sur la base, et
des privilèges par défaut du rôle de l'hébergeur, qui ne jouent que sur les objets que ce
rôle crée lui-même. Le contrôle admet ces deux points, et rien d'autre. Aucun réglage : il
lit les faits en base (`role_applicatif._BASE_DE_L_HEBERGEUR`), à la livraison, au démarrage
et à la sonde.

- **Le cas** : le propriétaire de la base n'est le propriétaire d'aucune relation du schéma
  de l'application, aucun de ces propriétaires n'est membre de son rôle (`SET ROLE`
  suffirait à retirer les deux droits), et le rôle applicatif non plus. Le propriétaire du
  schéma se lit sur ses relations, pas sur le schéma : depuis PostgreSQL 15, `public`
  appartient à `pg_database_owner`, donc au propriétaire de la base, sur toute base.
- **`TEMPORARY` sur la base** : admis au rôle, refusé si `PUBLIC` l'a aussi. Une table
  temporaire ne vit que dans la session du rôle ; la fonction `SECURITY DEFINER` admise met
  `pg_temp` en dernier dans son `search_path`.
- **Un privilège par défaut** : admis s'il est posé par le propriétaire de la base, que
  celui-ci ne possède aucun objet du schéma de l'application, et qu'aucun de ses privilèges
  par défaut ne donne à `PUBLIC` plus que PostgreSQL ne le fait seul. Dès qu'il possède un
  objet du schéma : refus. Les objets d'une extension (`pg_depend`, `deptype = 'e'`) ne
  comptent pas : c'est l'hébergeur qui installe les extensions. Une relation, elle, compte
  toujours.

`CREATE` ou un droit transmissible sur la base, un privilège par défaut posé par un autre
rôle, l'appartenance au rôle de l'hébergeur : refusés comme ailleurs. Quand la base
appartient au propriétaire du schéma, rien de ceci ne joue. Essais :
`tests/test_role_applicatif_hebergeur.py`.

## Les commandes d'exploitation du propriétaire

Certaines commandes posent ou rejouent du DDL, ou des gestes réservés au propriétaire.
Elles sont admises sous le propriétaire, lancées par la livraison ou par un opérateur avec
`migration.env`, **jamais depuis le service en marche** ni depuis `maintenance all` (que le
timer joue sous le rôle applicatif) :

| commande | ce qui exige le propriétaire |
|---|---|
| `oto-mcp perimetre naitre` | le schéma entier (`init_db`) |
| `oto-mcp perimetre import`, `perimetre journal import` | `ALTER TABLE … DISABLE/ENABLE TRIGGER USER`, `setval` |
| `oto-mcp maintenance check-boot` | rejoue le DDL du démarrage (transaction annulée) |
| `oto-mcp maintenance index-concurrents` | `CREATE INDEX CONCURRENTLY` |
| `deploy/archive_connector_acl.py` (par le lanceur, `--script`) | `COMMENT ON TABLE` (l'attestation d'export) |

Régime déclaré sans `OTO_MCP_MIGRATION_DATABASE_URL` : chacune refuse avant toute
connexion, en nommant la commande (`prendre_l_url_des_migrations(geste)`). Aucune n'est
appelée par le code servi (vérifié : `export_perimetre` n'est importé que par sa commande,
`check_boot` et `index_concurrents` ne le sont que par `maintenance`), ni n'est dans
`maintenance._ALL` (garde : `tests/test_role_applicatif.py`). Les exports de périmètre ne
font que lire : ils restent sous `DATABASE_URL`.

**Une migration lancée à la main** (`oto-mcp migrer upgrade|downgrade|stamp`, hors
`--sql`) rejoue la table des droits juste après, dans sa propre transaction, comme la
livraison. Si le rejeu échoue, la migration reste faite et la commande sort en erreur en le
disant ; la sonde (`maintenance role-applicatif`) fait foi.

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

## Ce que la bascule demande (exploitant), dans l'ordre

Pour notre box ; une cible, au même ordre, avec `$ETC_ROLE` et sa déclaration.

1. **Deux montées avec ce code** dans les deux couleurs, régime toujours absent : le retour
   arrière redémarre la couleur précédente, qui doit savoir ne pas jouer le schéma.
2. Créer le rôle applicatif (`LOGIN`, ni superutilisateur, ni `CREATEDB`, ni `CREATEROLE`,
   membre d'aucun rôle), sans aucun droit hormis `GRANT CONNECT ON DATABASE <base> TO <rôle>`.
3. **Changer le mot de passe du propriétaire.** Le nouveau ne va que dans
   `/etc/oto-mcp/migration.env`, écrit root:root 600 (la livraison refuse tout autre
   propriétaire ou mode) : `OTO_MCP_APP_ROLE=<rôle>` et
   `OTO_MCP_MIGRATION_DATABASE_URL=<URL du propriétaire, nouveau mot de passe>`.
4. Retirer `CREATE` sur le schéma `public` à `PUBLIC` et au rôle (`REVOKE CREATE ON
   SCHEMA public FROM PUBLIC`), si la version de PostgreSQL ne l'a pas déjà fait.
5. Remplacer `DATABASE_URL` dans le Secret Manager (`/prod`) par l'URL du rôle applicatif,
   puis **détruire les anciennes versions** de ce secret (elles portent l'URL du
   propriétaire), et poser `OTO_MCP_APP_ROLE=<rôle>` dans `/opt/oto-mcp/.env`, à la même
   valeur que dans `migration.env` (la livraison le vérifie).
6. Recopier `deploy/oto-backend.sh` du tag dans `/opt/deploy/` (copie posée à la main,
   `docs/deploiement.md`), puis monter un tag : l'étape des migrations joue le schéma et
   la table des droits, la couleur démarre sous le rôle (ou refuse, en nommant l'écart).
7. Vérifier : `oto-mcp maintenance role-applicatif --strict` par le lanceur (sortie 0), et les
   lignes `boot: schéma non joué` au journal de la couleur.
8. Ajouter `-p EnvironmentFile=/etc/oto-mcp/migration.env` aux lignes `migrer` de
   l'exploitation (le rejeu des droits suit alors chaque `migrer upgrade`), et aux
   commandes d'exploitation du propriétaire.

Retour en arrière : retirer `OTO_MCP_APP_ROLE` de `.env`, remettre l'URL du propriétaire
dans `DATABASE_URL`, supprimer `migration.env`, remonter.

**Ce que la livraison vérifie** (`deploy/oto-backend.sh`, `deploy/cible/deployer.sh`) :
`migration.env` root:root 600 ; `OTO_MCP_APP_ROLE` à la même valeur dans l'environnement
du service et dans `migration.env` ; l'URL du propriétaire absente de l'environnement du
service. La sortie de `base preparer` va au journal système (`journalctl -t
oto-mcp-preparer` sur notre box, `journalctl -t oto-preparer-<rôle>` sur une cible),
jamais dans celle du déploiement, qui n'en dit que le statut. Le journal d'une couleur
n'y est plus recopié, ni après une montée ni après un échec : le déploiement donne la
commande `journalctl -u <unité>@<couleur>` à lancer en root sur la machine.

**L'URL du propriétaire est un secret hors serveur** (`env_secrets.HORS_SERVEUR`,
`DU_FICHIER_DES_MIGRATIONS`) : jamais tirée du Secret Manager ni déclarée ; le lanceur
la laisse passer à une commande (`base preparer`, `migrer`, commandes du propriétaire) et
la refuse au serveur, qui la refuse aussi lui-même.

## Risques

Les risques résiduels sont suivis au registre de sécurité privé.

## Conflits avec la règle, ouverts

Aucun ne reste. Les index d'unicité de clé métier du datastore (`ds_bkey_<ns_id>`, posés et
retirés à la requête) sont levés par la PR #2316 (clé métier des datastores) : migrations
`20261219_0125` et `20261219_0130_retrait_ds_bkey`. Le code ne pose plus aucun index par
tableau ; UN index unique partiel `uq_datastore_rows_bkey` vient du schéma. En prod, il ne
reste aucun `ds_bkey_*`.

Tranchés : l'import de périmètre, les maintenances `check-boot` et `index-concurrents`, et
`deploy/archive_connector_acl.py` (son `COMMENT ON TABLE` est l'attestation d'export
qu'exige la révision `0053_connector_acl_retiree`) sont des commandes d'exploitation du
propriétaire (section plus haut).
- **`backfill_unipile_member_scope`**, au démarrage, porte un DDL one-shot (clé primaire
  de `unipile_accounts`) ; il ne fait plus rien sur une base où il a déjà tourné, et
  échoue en avertissement sinon.

## Historique

- 2026-12-19 : les deux régimes, l'étape des migrations à la livraison
  (`oto-mcp base preparer`), le refus de l'URL du propriétaire dans le service.
- 2026-12-19 : la table des droits rejouée dans la transaction du schéma, le contrôle du
  rôle au démarrage, la sonde `maintenance role-applicatif`.
- 2026-12-19 : prédicat unique du rôle étendu (appartenances, tous les schémas,
  propriété des fonctions et types, droits hors DML y compris à PUBLIC, session) ;
  livraison : `migration.env` root:root 600, même rôle des deux côtés, sortie de
  `preparer` au journal système ; l'URL du propriétaire classée secret hors serveur.
- 2026-12-19 : arbitrage — import de périmètre, `check-boot`, `index-concurrents` sous le
  propriétaire seulement (refus nommé sinon) ; `migrer` rejoue la table des droits.
- 2026-12-21 : une séquence possédée par une colonne se déclare « table.colonne » ; le
  `GRANT` vise son nom réel. Une base historique refusait la livraison :
  `tool_call_log_id_seq` (table renommée) contre `tool_calls_id_seq` déclaré.
- 2026-12-22 : `OTO_MCP_ROLE_APPLICATIF_EXIGE`, la déclaration d'une instance basculée ;
  prédicat étendu (droits à `PUBLIC` dans le schéma, droits hors du schéma, `TEMPORARY`
  sur la base, fonctions `SECURITY DEFINER` hors liste nommée, `GRANT OPTION`, privilèges
  par défaut) ; la livraison retire `TEMPORARY` ; la sonde refuse le propriétaire du
  schéma dans tous les régimes et alerte l'équipe sur un écart, sur une instance qui
  déclare le régime ; les objets d'extension sortent du contrôle hors du schéma.
- 2026-12-22 : l'effacement d'org et la purge de tenant se jouent sous le rôle, et leurs
  bancs aussi (`dsn_role_applicatif`) ; le schéma se lit dans `pg_catalog`.
