---
title: Commandes
type: how-to
description: >-
  Recettes d'exécution du backend oto : lancer les tests (le venv local n'a pas
  pytest — recette exacte), tester un clone sans réinstaller les deps et ses deux
  pièges d'import, RECONNAÎTRE le faux rouge du venv partagé en retard sur le pin
  oto-core (une grappe de rouges « No module named 'oto.tools.<connecteur>' » qui
  n'est PAS ton lot — §Pin oto-core), déployer (push main = CI seule, tag v* = prod),
  lire les logs, inspecter la base managée, et les gotchas de registre d'outils hors
  serveur. À charger avant toute exécution de test, de déploiement ou d'inspection
  de prod.
---

```bash
# Transport stdio RETIRÉ (2026-06-13) : oto-mcp ne se sert qu'en streamable_http
# (toujours authentifié Logto). Usage local = CLI `oto`. Pour un serveur local,
# lancer en http avec les LOGTO_* et taper avec un bearer.

# Tests — le venv .venv N'A PAS pytest (extra `dev` non installé) et `uv run pytest`
# crée un env éphémère SANS les deps projet (piège, ModuleNotFoundError). Recette :
uv pip install --python .venv/bin/python "pytest>=8.0" "pytest-asyncio>=0.24"
.venv/bin/python -m pytest -q
# La CI lance la MÊME commande : au tag, si elle n'est pas déjà verte sur ce commit, sans chemin (suite complète) ;
# au push sur `main`, suivie des fichiers que retient `scripts/selection_tests.py` (volets
# touchés + socle, `tests/volets.toml`, #1185) — le même script se lance à la main :
# `python3 scripts/selection_tests.py --base origin/main --tete HEAD` (`--brouillon` : ce que joue une PR en brouillon). Globber (`tests/*.py tests/*/`)
# reste permis (#508) : `tests/conftest.py` passé en argument est remplacé par un nœud vide
# (`pytest_collect_file`, tests/conftest.py) — sans lui, `import file mismatch` (trois
# `conftest.py` partagent le basename) interrompait toute la collecte.
# ⚠️ **`<checkout-partagé>/.venv` est PARTAGÉ entre N sessions parallèles** — ce qu'on y
# installe, on l'installe chez les voisines, au milieu de leurs runs. Poser pytest est le
# SEUL geste tolérable : additif, et il ne touche pas oto-core.
# **Y réinstaller oto-core (`pip install --force-reinstall …`) est INTERDIT ici** : la
# commande est juste sur un venv qu'on possède SEUL (venv jeté d'un scratchpad, runner CI,
# poste mono-session) et fausse sur celui-ci, où elle règle son propre faux rouge en le
# déplaçant chez les voisines. Ce qu'il faut faire à la place : §Pin oto-core → « Faux
# rouge ». ⚠️ **Toute recette qui écrit dans un environnement doit dire LEQUEL elle
# suppose** — sans cette phrase, elle est fausse pour la moitié de ceux qui la lisent, et
# ils la suivront justement PARCE QU'elle est documentée (vécu le 01/09).

# Tester un CLONE (clone scratchpad, ou `git archive <commit>` pour isoler un commit du WIP
# voisin du tree partagé) SANS réinstaller les deps : réutiliser le venv local (deps+pytest
# présents) en résolvant `oto_mcp` depuis le clone.
#   cd <clone> && PYTHONPATH=<clone> \
#     <checkout-partagé>/.venv/bin/python -m pytest -q tests/...
#
# ⚠️ **Le `cd <clone>` n'est PAS cosmétique : c'est LUI qui fait marcher la recette.**
# `PYTHONPATH` seul NE PRIME PAS sur l'editable install — son finder vit dans `sys.meta_path`,
# consulté AVANT `sys.path`. Lancé depuis `<checkout-partagé>`, le même PYTHONPATH importe
# donc `<checkout-partagé>/oto_mcp` : on croit tester le clone, on teste le tree partagé.
# Le mode d'échec est un **faux négatif silencieux** — vécu 11/08, un agent a conclu « le
# code d'avant passe déjà mes 16 tests » en testant en réalité son propre correctif, ce qui
# invalide la seule chose que le clone servait à prouver.
# **Valider l'instrument avant d'en tirer une conclusion**, une ligne suffit :
#   cd <clone> && PYTHONPATH=<clone> <checkout-partagé>/.venv/bin/python -c \
#     "import oto_mcp.db.search as m; print(m.__file__)"   # doit pointer DANS le clone
#
# ⚠️ **2e piège (12/08) : la validation ci-dessus ne couvre PAS un fichier NEUF.** Si ton
# lot CRÉE un module (ex. `grants_chain.py`), le finder editable le sert depuis
# <checkout-partagé> même avec le `cd` — le clone de HEAD ne l'a pas, l'import retombe sur
# le tree partagé, et la ligne de validation ne l'attrape pas (elle teste un module qui
# existe des deux côtés). Le test « rouge sur le code d'avant » devient alors un mensonge.
# Parade : un `sitecustomize.py` dans le clone qui retire les finders editable :
#   import sys; sys.meta_path = [f for f in sys.meta_path
#                                if "__editable__" not in type(f).__module__]
# Puis re-valider en important LE MODULE NEUF : il doit lever ImportError dans le clone.
# ⚠️ **3e piège (26/08, revécu en masse le 01/09) : le venv porte une COPIE FIGÉE
# d'oto-core.** `.venv` a une version INSTALLÉE de la lib, pas un lien vers le checkout —
# elle ne bouge donc pas quand le tronc bump son pin. Le mode d'échec va dans les DEUX sens :
#   • trop VIEUX → `ModuleNotFoundError: No module named 'oto.tools.<neuf>'` en masse
#     (48 échecs + 33 erreurs le 26/08 sur airtable/tavily/waalaxy ; 28 rouges le 01/09 sur
#     tally/lemlist) : un faux ROUGE qu'on impute au tronc ou à son propre lot, alors que
#     rien n'est cassé ;
#   • trop RÉCENT (ou PYTHONPATH sur un checkout en avance) → un vert local sur des méthodes
#     que le pin du tronc n'a PAS : faux VERT, et la garde version-skew le rattrape en CI.
# Parade : **NE PAS réaligner `<checkout-partagé>/.venv` ni `git pull` `<checkout oto-core partagé>`**
# — les deux sont PARTAGÉS entre N sessions //, les muter casse le WIP des voisines. On
# clone oto-core à part AU TAG ÉPINGLÉ. Recette complète, la trace exacte à reconnaître et
# la ligne qui tranche : **§Pin oto-core → « Faux rouge : le venv partagé est en retard
# sur le pin »**, en bas de ce fichier.

# Tests À BASE (fixture `pg_dsn`) : elle prend `OTO_TEST_PG_DSN` s'il existe, sinon monte
# un PostgreSQL JETABLE via docker (sur un POSTE ; la CI installe PostgreSQL sur le runner,
# §Suite parallèle en CI) — étiqueté `oto-test=1`, `PGDATA` en tmpfs (aucun
# volume), rangé dans le `tests.slice` de l'utilisateur quand la suite y tourne (Docker sans root,
# ses limites s'appliquent ; ailleurs rien ne change), retiré au finalizer ET sur atexit/SIGTERM/SIGINT ; chaque session balaie
# d'abord les conteneurs étiquetés de plus de 2 h (#640, `tests/_pg_hygiene.py`). Un
# `oto-test-pg-*` de plus d'une heure est un orphelin : `docker rm -f -v` (sans `-v`
# le volume anonyme reste — c'était la fuite du chemin normal). Sans
# l'un ni l'autre, ces tests sont **SKIPPÉS** — et un vert local sans base ne vaut RIEN
# contre la CI qui en a une (tronc cassé une heure ainsi le 23/08). Vérifier le compte de
# skips : `pytest -q -rs` ne doit montrer AUCUN skip motivé par l'absence de PostgreSQL.

# Convention : tester la LOGIQUE PURE (helpers hors DB, ex. `effective_for_group`,
# `_connector_blocked`/seams) + les gardes de capacité par stub ; le chemin SQL est vérifié
# au déploiement (le job `test` du CI tourne le vrai suite avec toutes les deps).

# ── Suite parallèle en CI : des PARTS sur plusieurs runners (#1111) ─────────
# La suite ne tourne plus sur UN runner (`-n 4`, ~14 min le 08/10) mais répartie en N
# parts, une par runner : `.github/workflows/suite-tests.yml` (réutilisable, `workflow_call`,
# entrées `cible` — chemins de tests, vide = suite complète — et `ref`). Appelé au push par
# ci.yml (cible = la sélection #1185) et au tag par deploy.yml (cible vide, ref
# du tag validée par le job `tag`). Jobs :
#   `plan`      → N et la répartition, depuis les DURÉES mesurées par fichier
#                 (`scripts/durees_suite.json`, LPT, déterministe ; ~120 s de cas par
#                 worker, plafond 8 → 7 parts pour la suite complète sur 4 cœurs) ;
#   `part`      → la matrice : ses fichiers RECALCULÉS DEPUIS LE DISQUE (un fichier absent
#                 des durées tombe quand même dans une part, à la médiane), sa collecte
#                 mesurée, son `-n` dérivé, `pytest -n … --dist loadgroup --junitxml` ;
#                 sa base = PostgreSQL 17 + pgvector INSTALLÉS SUR LE RUNNER (paquets PGDG,
#                 ~30 s), servis par `OTO_TEST_PG_DSN` — AUCUNE image docker en CI depuis le
#                 09/10/2026 (Docker Hub « toomanyrequests » sur l'IP partagée des runners,
#                 sept parts rouges, aucun test en cause) ; les postes gardent docker ;
#   `reference` → la collecte de toujours (`pytest` sans chemin, ou la cible) + `uv lock --check` ;
#   `verdict`   → l'AGRÉGATEUR : union des collectes des parts = référence, sans doublon,
#                 sinon ROUGE (un test perdu ne laisse pas la CI verte et aveugle) ; fusionne
#                 les `junit-shard-<i>` en `junit-suite` (même sur un rouge : le constat
#                 #1185 de deploy.yml le lit) ; publie `suite-durees` sur une suite complète verte.
# Côté appelant, `test` n'est plus qu'un job simple (`needs: [suite]`, `if: always()`) qui
# rougit sauf si la suite a conclu `success` : un job appelé par `uses:` s'affiche
# « suite / … », or la garde de mise en prod et le script de bascule lisent un job nommé
# EXACTEMENT `test`. Le script : `scripts/repartir_suite.py` (`plan`, `part`, `reference`,
# `verifier`, `mesurer`, `fusionner`), bancs `tests/test_repartir_suite_1111.py`.
#
# Régénérer les durées (après un run COMPLET et vert — tag, ou push à sélection complète) :
#   gh run download <run_id> --repo otomata-tech/oto-backend -n suite-durees -D /tmp/durees
#   cp /tmp/durees/durees_suite.json scripts/durees_suite.json   # puis commit
# Le résumé du job `verdict` dit de combien les durées ont dérivé du fichier versionné.
# Le fichier du 08/10 est une AMORCE (mesure locale × 2,65, calée sur un run CI).
#
# ⚠️ Artefacts à nom fixe (`suite-part-<i>`, `junit-shard-<i>`, `suite-reference`,
# `junit-suite`, `suite-durees`) : un MÊME run qui appellerait deux fois `suite-tests.yml`
# les ferait entrer en collision (`overwrite: true` : le second écraserait le premier, et
# le verdict jugerait un mélange). Un seul appel par run, ou préfixer les noms par une entrée.
#
# Le nombre de workers N'EST PAS deviné, ni recopié : chaque part mesure le pic de SA
# collecte et lit `MemAvailable` de SA machine, puis applique la règle d'`empreinte-collecte`
# (marge 20 %, un process pour le contrôleur, borné par les cœurs — 4 sur un runner 4 vCPU,
# la mémoire n'étant pas le facteur limitant). C'est la leçon du 07/09 (quatre workers
# calibrés sur un poste à 28 cœurs → OOM killer, tronc rouge 6 h) appliquée : ne pas
# recopier un chiffre d'ailleurs, le lire sur CETTE machine.
#
# **`--dist loadgroup` est obligatoire avec `-n`** (#963) : un module à fixture module-scopée
# (`pg_module_dsn`, `live`) reste sur UN worker (`tests/_groupes_xdist.py`, marqueur
# `xdist_group` posé sur ~2 000 tests de ~230 fichiers, le plus gros groupe = 124 tests) ; les
# autres restent répartis test par test. Avec `load` (le défaut), deux tests d'un module
# atterrissaient sur deux workers, donc sur DEUX bases jetables : rouge intermittent sur un
# test sans rapport avec le changement. Un run série n'est pas concerné. Entre PARTS, l'unité
# est le fichier (les groupes portent le nom de leur fichier) ; un `xdist_group("…")` écrit à
# la main réunit ses fichiers dans la même part : un groupe ne se scinde jamais.
#
# ⚠️ **`-n 4` nu casse la suite — vérifié, pas supposé.** `pg_box` (fixture `pg_dsn`,
# session-scopée) passe par `_jeton_de_suite.py`, qui borne à `OTO_TEST_PG_PLACES=2`
# places PG simultanées — pensé pour le POSTE PARTAGÉ (plusieurs sessions d'agents qui se
# gênent, #07/09). Sous xdist, chaque WORKER est son propre process, donc sa propre
# session : dès que 2 des 4 workers touchent une base, ils tiennent leurs 2 places pour
# TOUTE leur durée de vie (scope session), et les 2 autres restent bloqués dans
# `jeton.prendre()` dès qu'ils ont eux aussi un test à base à jouer — jusqu'à ce qu'un des
# deux premiers workers épuise sa file entière. Reproduit le 14/09/2026 sur un clone
# jetable : 921 s (PLUS LENT que la suite série) et 414 erreurs en cascade (toute
# collecte de tests à base qui suit, dans le worker bloqué, échoue à la même fixture).
#
# Chaque part CI **relève `OTO_TEST_PG_PLACES` au nombre de ses workers** (écrit dans
# `$GITHUB_ENV` par `repartir_suite.py part`, pour cette part seule). C'est sûr ICI et nulle
# part ailleurs : un job CI est un conteneur ISOLÉ — ses workers sont les SEULS acteurs sur
# leurs bases jetables, il n'y a pas de voisine à protéger. Relever la même valeur sur le
# poste de dev partagé serait faux : là, la garde protège contre une VRAIE contention
# inter-sessions que la capacité de la machine ne change pas (cf. `_jeton_de_suite.py`).
# **Ne jamais relever `OTO_TEST_PG_PLACES` par défaut, seulement dans une part CI.**

# ── AVANT DE POUSSER : l'arbre du COMMIT s'importe-t-il ? ────────────────────
# Une référence poussée SANS SON OBJET (`from . import x` commité, `x.py` jamais
# `git add`é) est invisible pour son auteur et visible pour tous les autres : son
# répertoire de travail complète le commit, donc chez lui tout s'importe. Vécu le
# 02/09/2026 — toute la suite échouait à la COLLECTE, préproduction sautée, plus rien
# ne pouvait partir en prod. La classe NAÎT du staging sélectif, qu'on impose pourtant
# pour protéger le WIP des sessions voisines : rien, au moment du commit, ne dit qu'on
# vient de pousser un import sans son fichier.
.venv/bin/python scripts/arbre-importable.py          # juge HEAD, pas le répertoire
.venv/bin/python scripts/arbre-importable.py <ref>    # juge n'importe quelle ref
# Il extrait l'arbre par `git archive`, l'importe DE LÀ, et vérifie module par module
# que ce qui entre dans `sys.modules` sort bien de cet arbre — il embarque donc la
# parade au finder editable décrite plus haut, sans `sitecustomize.py` à poser.
# Sorties : 0 = s'importe · 1 = référence sans objet (le message nomme le `git add`)
#           2 = RIEN N'A PU ÊTRE JUGÉ (jamais un vert muet).
# ⚠️ « 9 607 tests collectés chez moi » ne prouve RIEN sur le commit : c'est le disque
# qu'on mesure. Le même contrôle tourne en CI (job `arbre-importable`, sur les PR ET
# sur le tronc) ; un rouge rend le run « CI » rouge, donc refuse le tag (garde du tronc).

# Deploy — modèle tronc unique (refonte 2026-07-20, ADR 0020 ; plus de préproduction
# depuis le 19/11/2026) :
#   push `main`  → CI SEULE (« CI », ci.yml : sélection + socle, contrats des
#                  consommateurs) — aucun serveur ne suit le tronc
#   tag  `v*`    → PROD    (« Deploy prod », deploy.yml : suite complète en parts
#                  parallèles (`suite-tests.yml`, agrégée par `test`), puis script
#                  serveur oto-backend.sh <tag> : git reset --hard <tag> → prod. La
#                  suite complète ne se rejoue pas si elle est déjà verte sur ce commit
#                  exact, `scripts/suite_verte.py` ; le push joue volets touchés + socle,
#                  ou la suite complète si le diff est transverse)
# Le deploy = SSH box dédiée via runner self-hosted : reset au ref +
# **`uv sync --frozen`** (le jeu exact de `uv.lock` ; un ref sans verrou est refusé,
# docs/verrou-dependances.md) + restart + **smoke HTTP**
# (GET 200 /.well-known/oauth-protected-resource) + **rollback auto** si
# install/restart/smoke échoue. La couleur démarre par deploy/lanceur_secrets.py, celui
# du tag (secrets tirés par nom, #967 lot 5, depuis le 30/09/2026).
#
# Tronc = travailler sur `main`, commit, push : la CI juge, rien ne se déploie.
# Claude Code (web) ouvre ses PR sur main → merge = CI sur le tronc, toujours rien de servi.
git push origin main            # → CI (aucun déploiement)

# Prod = acte explicite : taguer un commit de main + pousser le tag.
git tag v1.2.3 && git push origin v1.2.3   # → PROD (tags v* immuables, ruleset)
# ⚠️ La prod EXIGE que le sha du tag soit sur main (pointe ou ancêtre) ET que le run
# « CI » poussé sur main à ce sha exact soit vert, job `test` compris
# (`scripts/garde_tronc_vert.py`) ; puis la suite complète verte sur ce sha, jouée si elle manque. Donc :
# taguer la pointe d'une poussée sur main dont le run « CI » est vert. Un refus nomme ce
# qu'il a lu — l'identifiant du run et sa conclusion exacte —, il n'y a rien à deviner.
# Porte de secours (run CI purgé, incident GitHub) : lancer « Deploy prod » en
# workflow_dispatch avec `sans_garde_tronc: true` — délibéré, tracé, et hors d'atteinte
# d'une simple poussée de tag. La suite complète du tag se rejoue toujours.

# Logs
ssh -i ~/.ssh/<clé> root@<box> "journalctl -u oto-mcp -f"

# DB inspect (PG managed) — depuis la box (env du process inclut DATABASE_URL via .env)
# ⚠️ `psql` n'est PAS installé sur la box dédiée → passer par le venv + psycopg :
ssh -i ~/.ssh/<clé> root@<box> 'cd /opt/oto-mcp && set -a; . .env; set +a; ./.venv/bin/python -c "
import os, psycopg
with psycopg.connect(os.environ[\"DATABASE_URL\"]) as c:
    for r in c.execute(\"SELECT sub, email, role FROM users\"): print(r)
"'
# ⚠️ Depuis le passage de la box au lanceur (#967 lot 5, 30/09/2026), le `.env` ne porte plus AUCUN secret
# et `. .env` ne donne plus `DATABASE_URL` : passer par le lanceur (§Un script d'entretien
# par le lanceur, plus bas) — son `--script` prend un fichier, ici `python -c` n'en est pas un.

# ⚠️ Même besoin pour tout script d'ENTRETIEN lancé à la main (`python -m scripts.X`) :
# il n'hérite pas de l'environnement du service systemd, donc il sort en
# « RuntimeError: DATABASE_URL not set » avant d'avoir rien fait. Sourcer d'abord :
#   cd /opt/oto-mcp && set -a && . ./.env && set +a && ./.venv/bin/python -m scripts.X
# Vécu 19/08 sur scripts.archive_empty_kb_projects (dry-run par défaut, --apply pour agir).
# ⚠️ Cela ne valait que tant que le `.env` portait les secrets : depuis le passage au lanceur
# (#967 lot 5, 30/09/2026), `. ./.env` ne suffit plus → `lanceur --script scripts/X.py` (§suivant).

# ⚠️ Un script HORS SERVEUR ne voit AUCUN outil : `tool_registry.boot_tool_names()`
# rend [] tant que le registre n'est pas réchauffé (le serveur le fait au lifespan).
# Toute validation de nom d'outil renvoie alors un `unknown_tool` TROMPEUR — vécu
# 05/08, j'ai failli annoncer un blocage inexistant. Diagnostic fidèle :
#   register_all(mcp := FastMCP("x")); tool_registry.bind(mcp)
#   asyncio.run(tool_registry.warm_registry(mcp))   # → 665 outils, la validation passe

# ⚠️ Déchiffrer un credential ad-hoc : OTO_MCP_MASTER_KEY n'est PAS dans .env
# (fetchée au boot depuis Secret Manager) → recette complète + pièges (RuntimeError
# ≠ InvalidTag ; status_for = credential_status, jamais get_credential_with_meta) :
# docs/connector-vault.md §Déchiffrer un credential ad-hoc.
```

## Un script d'entretien par le lanceur (#967 lot 5)

Depuis que notre box est passée au lanceur générique (30/09/2026), le `.env` ne porte plus que le non-secret :
`DATABASE_URL`, `OTO_MCP_MASTER_KEY`, les clés S3… n'existent que dans l'environnement que
`deploy/lanceur_secrets.py` construit à chaque démarrage. Un script lancé à la main les
reçoit de lui, comme le service, et non d'un `.env` qu'on sourcerait. Le lanceur lit la clé
d'API du Secret Manager dans `$CREDENTIALS_DIRECTORY/scw` : hors d'une unité, c'est
`systemd-run` qui la présente (`LoadCredential`), à la façon des unités de maintenance.
**Mode Key Manager du coffre** (docs/connector-vault.md §Les modes de clé) : un script qui
chiffre ou déchiffre ouvre lui-même son trousseau, avec la clé d'API de `Decrypt`. Une fois
`/etc/oto-mcp/scw-kms.key` posé, ajouter à la ligne `systemd-run` ci-dessous
`-p LoadCredential=scw-kms:/etc/oto-mcp/scw-kms.key` ; jamais avant (un chemin absent fait
échouer la commande). En mode plate, la recette reste telle quelle. Un script ponctuel ou
un rattrapage de données qui déchiffre en a besoin dès que la base porte des lignes `0x02` ;
sous Key Manager seul, c'est sa seule clé. Le rechiffrement de fond lui-même :
`lanceur maintenance rechiffrer-coffre [--apply | --verifier] [--lot N]`, avec la même ligne
`LoadCredential=scw-kms` (docs/connector-vault.md §Le rechiffrement de fond).
`maintenance all` sort en `2`, sans jouer aucun travail, si le trousseau déclaré ne s'ouvre
pas ; `systemctl status` de l'unité le montre en échec.

```bash
# Sur la box (prod).
lanceur() {
  # l'arbre de la couleur ACTIVE, pas /opt/oto-mcp (qui est l'arbre bleu)
  local A=/opt/oto-mcp-$(cat /etc/oto-mcp/active-prod)
  sudo systemd-run --pipe --wait --quiet --collect \
    -p WorkingDirectory="$A" \
    -p EnvironmentFile=/opt/oto-mcp/.env -p EnvironmentFile=/etc/oto-mcp/lanceur-prod.env \
    -p LoadCredential=scw:/etc/oto-mcp/scw.key \
    "$A/.venv/bin/python" "$A/deploy/lanceur_secrets.py" "$@"
}
lanceur maintenance retention --dry-run                    # le serveur (`oto-mcp …`)
lanceur migrer current                                     # Alembic (docs/migrations-versionnees.md §5)
lanceur --script scripts/archive_empty_kb_projects.py      # un script de l'arbre, sous son Python
lanceur --script deploy/archive_tool_calls.py --dry-run    # l'archive du journal
lanceur --noms                                             # les NOMS de l'environnement, jamais une valeur
```

- `--script CHEMIN [args]` : un fichier `.py` **de l'arbre** (chemin relatif), exécuté par le
  Python du venv de l'arbre — pas `python -m scripts.X`, qui n'est pas un fichier. Ce qui
  n'est pas un fichier (`python -c "…"`) se joue en le posant dans un script de l'arbre, ou
  se lit par `oto-mcp` lui-même.
- `--noms` ne démarre rien : il lit les secrets comme un démarrage, refuse comme lui s'il en
  manque un, et imprime les noms, triés. **Ne jamais** afficher les valeurs d'un secret.
- Le lanceur **refuse** un secret déjà présent dans l'environnement : ne pas sourcer un
  ancien `.env` (`.env.avant-lot5`) devant lui.

## Maintenance — les travaux qui ont quitté le boot (ADR 0065 lot 0)

```bash
# Sur la box, avec l'environnement du service (jamais une copie du .env) :
sudo systemctl start oto-mcp-maintenance.service          # la passe complète, à la main
sudo journalctl -u oto-mcp-maintenance -n 50 --no-pager   # ce qu'elle a fait, avec ses durées
systemctl list-timers oto-mcp-maintenance.timer           # le prochain tir

# Un travail seul, et d'abord À BLANC — sur la base de PROD, la
# première question devant une purge est « combien de lignes ? ».
# ⚠️ Ces `sudo -E env $(cat .env)` valaient tant que le `.env` portait `DATABASE_URL` ; depuis
# le passage au lanceur (#967 lot 5, 30/09/2026), même geste par `lanceur maintenance …` (§précédent).
sudo -E env $(cat /opt/oto-mcp/.env | xargs) \
  /opt/oto-mcp/.venv/bin/oto-mcp maintenance retention --dry-run
#   retention | blocks | key-indexes            les travaux du timer (`key-indexes` :
#                                               vérification EN LECTURE SEULE de la clé
#                                               métier matérialisée — docs/datastore.md)
#   revisions                                   (timer) purge du journal des révisions
#                                               de ligne au-delà de
#                                               OTO_JOURNAL_REVISIONS_RETENTION_DAYS
#                                               (90 j), sauf l'import d'une ligne
#                                               vivante — docs/datastore.md
#   app-reads                                   (timer) purge du journal des lectures
#                                               d'app au-delà de 180 jours (jours UTC)
#                                               — docs/apps.md § Journal des lectures
#   alertes-credential | all                    (idem : `all` joue le timer)
#   instagram-tokens                            renouvelle les autorisations
#                                               Instagram avant leur terme. ⚠️ Ce
#                                               jeton ne se renouvelle que TANT
#                                               QU'IL VIT (pas de refresh_token
#                                               chez Meta) : sauter la passe assez
#                                               longtemps ne dégrade pas la
#                                               connexion, elle la PERD, et seule
#                                               l'utilisatrice peut la refaire.
#                                               Le timer ne tourne qu'en PROD :
#                                               une connexion posée en preprod
#                                               n'est renouvelée qu'à l'usage.
#   check-boot                                  rejoue l'ORDRE du boot en transaction
#                                               ANNULÉE — un diagnostic sans effet,
#                                               jouable contre la base servie
#   cles-en-doublon [--apply]                   fusionne les lignes d'un tableau qui
#                                               portent la même clé métier (le remède
#                                               que nomme la révision de `bkey`) —
#                                               À BLANC par défaut, hors `all`

# Purge rétroactive des jetons écrits en clair dans le journal (#558). Le SEUL travail
# qui est à blanc PAR DÉFAUT : ici c'est `--apply` qui écrit, pas `--dry-run` qui
# retient. Hors `all` et hors timer — il réécrit des lignes servies aux lentilles de
# supervision, sur la base de prod.
sudo -E env $(cat /opt/oto-mcp/.env | xargs) \
  /opt/oto-mcp/.venv/bin/oto-mcp maintenance journal-tokens            # compte
sudo -E env $(cat /opt/oto-mcp/.env | xargs) \
  /opt/oto-mcp/.venv/bin/oto-mcp maintenance journal-tokens --apply    # écrit
```

⚠️ **Le timer n'est posé qu'en PROD**, par `deploy/oto-backend.sh` au tag (jamais à la
main, jamais en crontab) : deux exécutants sur la même base se disputeraient les mêmes
lignes.

### Durée et contenu des copies gardées — `OTO_CONTENUS_REDUITS`

Réglage d'installation (`oto_mcp/contenus_reduits.py`), lu par le serveur ET par
`oto-mcp maintenance` : le poser dans l'environnement des deux. Le serveur écrit l'état retenu à
chaque démarrage (`contenus gardés : …`) ; une valeur mal formée refuse de démarrer.

| | absent ou `0` | `1` |
| --- | --- | --- |
| Messages envoyés ou préparés, au journal | gardés tels quels, erreurs comprises | empreinte et taille, nature de l'erreur |
| Emails planifiés finis | gardés sans durée | contenu retiré après 7 ou 30 jours |
| Travaux de transcription | texte, vocabulaire et nom de fichier gardés | repères seuls si la page porte le texte, nom retiré après 7 jours, tout retiré avec la page |

N'en dépendent pas : le masquage des secrets et des réglages de connecteurs, les rapports
techniques, l'effacement de l'audio, la file des objets à retirer.

Posé plus tard, il vaut pour ce qui finit ensuite. Ce qui a fini avant est compté (`anciens`)
et attend `OTO_EMAILS_PLANIFIES_ANCIENS` ou `OTO_TRANSCRIPTIONS_ANCIENNES`, qui ne réduisent
rien sans lui (le second vaut aussi, seul, pour l'audio des anciens travaux). Une exception :
supprimer une page vide ses travaux de transcription, anciens compris. Retiré plus tard, il
arrête toute réduction ; ce qui est déjà réduit ne revient pas.

### Durée de conservation des emails planifiés — `oto-mcp maintenance emails-planifies`

Avec `OTO_CONTENUS_REDUITS=1`, le timer quotidien réduit les emails planifiés finis : 7 jours
après l'envoi, 30 après un échec définitif ou une annulation (`db/conservation_emails.py`).
Partent le destinataire, les copies, l'objet, le corps, l'adresse de réponse et le détail de l'erreur ; restent le
résultat, les dates, l'expéditeur et le transport. Un email en attente n'est jamais touché.
Les emails finis AVANT cette règle sont comptés (`anciens`), et réduits seulement si
`OTO_EMAILS_PLANIFIES_ANCIENS` est posé dans l'environnement de l'instance. Ce qui est réduit
ne revient que d'une sauvegarde de la base.

```bash
lanceur maintenance emails-planifies --dry-run
```

### Durée de conservation des travaux de transcription — `oto-mcp maintenance transcriptions`

Le timer quotidien joue `transcriptions` (texte, nom de fichier, détail d'échec) et
`transcriptions-audio` (audio de travail resté après la fin de son travail) ; la règle est
dans `db/conservation_transcriptions.py`. Le premier ne vide rien sans
`OTO_CONTENUS_REDUITS=1` ; le second n'en dépend pas. Les travaux finis AVANT elle sont
comptés à chaque passage, jamais touchés, tant que `OTO_TRANSCRIPTIONS_ANCIENNES` n'est pas posé
dans l'environnement de l'instance.

```bash
lanceur maintenance transcriptions --dry-run         # compte, dont `detail_anciens`
lanceur maintenance transcriptions-audio --dry-run
```

`detail_anciens` dit ce que le réglage ferait des anciens : `texte_dans_la_page` (la copie
part), `page_supprimee` (tout part), `copie_gardee` (page retouchée ou incomplète : la copie
reste), `sans_texte`, `echecs`. Le réglage posé, le passage suivant du timer les traite, par
lots ; ce qu'il vide ne revient que d'une sauvegarde de la base. L'audio dit `sans_travail`
n'est jamais retiré. Les autres sont effacés, et leurs anciennes versions suivent la durée de
vie du stockage, sauf quand la transcription a réussi : elles partent avec l'audio. Celle d'un
échec part sept jours après (`echecs_a_terme`) ; un échec d'avant cette règle n'est pas compté.

### Copier le coffre des connecteurs renommés — `oto-mcp maintenance copies-du-coffre`

La copie re-chiffrée du coffre d'un connecteur renommé (`sharepoint` → `microsoft`,
`http` → `api` ; liste `maintenance.copies_declarees`), additive et idempotente. Le
démarrage la joue ; la porte d'une instance cible la joue AVANT `migrer upgrade head`
(`deploy/cible/migrations_a_jour.py`), parce qu'une révision de renommage repointe vers
les copies et lève sans elles. À la main, sous le lanceur (la clé maîtresse est requise —
sans elle, refus, code 2) : `lanceur_secrets.py maintenance copies-du-coffre`, puis
`migrer upgrade head`. Pas un travail : elle n'est pas dans `all`, et son code de sortie
dit si la migration peut suivre.

### Retirer les références orphelines — `oto-mcp maintenance orphelins` (#905)

Les lignes qui nomment un connecteur absent du catalogue servi (constat :
`oto_admin_monitoring op=connecteurs_orphelins`, où l'ancien nom d'un connecteur renommé porte
`renomme_en` et se compte à part dans `total_renommes`) ne résolvent rien. La commande les
retire : installations, retraits et activations supprimés, noms retirés du kit des orgs
(`array_remove`, les autres noms restent). **À blanc par défaut**, `--appliquer` pour
écrire ; une transaction courte par table (15 s / 5 s de verrou), relue après coup,
idempotente. **Jamais les credentials ni leurs instances** sans `--credentials`, refusé
(code 1) tant que `--preavis-echu AAAA-MM-JJ` n'est pas une date passée : le préavis à
leurs propriétaires d'abord. Les réglages (`connector_settings`) sont lus, jamais retirés.
`--connecteur NOM` (répétable) borne la commande à ces orphelins : un préavis ne couvre
que les clés qu'il nomme, les autres orphelins ne sont ni lus ni touchés ; nommer un
connecteur servi est refusé (code 1).
Sorties : 0 fait, 1 refus, 2 erreur, 3 un orphelin reste à la relecture (relancer).

Le catalogue est le registre du code qui tourne : lancée depuis un commit, la commande
juge avec SON registre. Le rapport à blanc doit nommer les mêmes connecteurs que le
constat servi avant tout `--appliquer`. Depuis le commit, sans tag (une seule exécution
sur la base) :

```bash
SHA=<commit> A=/opt/oto-mcp-$(cat /etc/oto-mcp/active-prod) T=/tmp/orphelins-$SHA
sudo git -C "$A" fetch -q origin && sudo mkdir -p "$T" \
  && sudo git -C "$A" archive "$SHA" | sudo tar -x -C "$T" && sudo ln -sfn "$A/.venv" "$T/.venv"
orphelins() {   # le lanceur de l'arbre extrait ; PYTHONPATH : `oto_mcp` est celui du commit
  sudo systemd-run --pipe --wait --quiet --collect -p WorkingDirectory="$T" \
    -p Environment=PYTHONPATH="$T" \
    -p EnvironmentFile=/opt/oto-mcp/.env -p EnvironmentFile=/etc/oto-mcp/lanceur-prod.env \
    -p LoadCredential=scw:/etc/oto-mcp/scw.key \
    "$T/.venv/bin/python" "$T/deploy/lanceur_secrets.py" maintenance orphelins "$@"
}
orphelins                 # à blanc : comparer au constat servi
orphelins --appliquer     # écrit ; relancer à blanc ensuite : « aucun » partout
orphelins --credentials --preavis-echu <date> --connecteur <nom>   # les clés d'UN orphelin
```

### Poser les empreintes de double authentification — `oto-mcp maintenance empreintes-2fa`

Le webhook Logto ferme toutes les sessions d'un compte au PREMIER passage de son constat
de double authentification, quand aucune empreinte n'est posée (`docs/auth-logto.md`
§Double authentification : la livraison ne permet pas d'exclure un facteur retiré). La
commande pose, une fois, l'empreinte des comptes existants — ceux de l'annuaire primaire
(sub sans `:`) qui ont une ligne `users` et aucune empreinte —, lue par la Management API
de Logto (le client du constat), **sans jamais fermer de session** et **sans jamais
écraser** une empreinte posée entre-temps par le webhook. Comptes lus par pages de 200, en
lecture seule sous `statement_timeout` 15 s ; un appel Logto par compte, borné à 10 s.
**À blanc par défaut** (lit les facteurs et compte), `--appliquer` pour écrire ;
idempotente. Le rapport n'affiche que des nombres : comptes sans empreinte, empreintes
posées (à blanc : à poser), facteurs non lus chez Logto, et, appliquée, empreintes déjà
posées par le webhook entre la lecture et la pose. Un compte non lu est journalisé par son
sub (jamais une adresse ni un secret). Sorties : 0 fait, 2 erreur (base ; les empreintes
déjà posées le restent), 3 il reste à faire (à blanc : des empreintes à poser ; dans les
deux cas : un compte non lu — relancer, ou constater qu'il n'existe plus dans l'annuaire).

Exige le credential de management Logto de l'instance : depuis le commit, sous le lanceur,
comme `orphelins` (§précédent, même extraction de l'arbre, une seule exécution sur la
base), avec `maintenance empreintes-2fa` puis `maintenance empreintes-2fa --appliquer`,
puis à blanc de nouveau (« empreintes à poser : 0 »). **Ordre** : la jouer avant le tag
qui ferme au premier passage (elle ne lit que `users` et `empreintes_2fa`, qui existent
déjà) ou juste après, et en tout cas AVANT d'abonner le webhook à `PostSignIn` : sans
empreinte, chaque première connexion fermerait les sessions de son compte une fois.
Les comptes nés ensuite reçoivent la leur à `PostRegister`.

### Créer l'application Logto d'un assistant — `oto-mcp maintenance assistant-logto`

Un assistant sans CIMD se connecte par une application Logto tierce, créée une fois par
instance (`docs/auth-logto.md` §Les clients sans CIMD). La commande la crée, déclare ses
droits (`email`, `profile`), relit le tout et affiche la variable à poser.

```bash
assistant-logto le-chat                    # à blanc : dit ce qui serait créé
assistant-logto le-chat --appliquer        # crée, relit, affiche OTO_MCP_DCR_LE_CHAT_CLIENT_ID=…
assistant-logto grok --appliquer           # de même pour Grok
assistant-logto gemini --retour <adresse affichée par Gemini> \
  --secret-vers <fichier neuf> --appliquer # une application par personne
```

`--type SPA` crée une application à renouvellement systématique au lieu de `Native`, le
défaut ; le type ne se change plus après la création. Pour Gemini, l'application a un
secret : il s'écrit dans le fichier donné, neuf et en 600, et n'est jamais affiché ; le
remettre à la personne avec l'identifiant, puis détruire le fichier.

Rejouée, la commande retrouve l'application en place et ne crée rien ; elle ne modifie ni
ne supprime jamais une application. Une application non tierce à la même adresse de retour,
ou « DCR · » d'une version antérieure, est signalée en avertissement, sans bloquer. « INCOMPLÈTE » : ne pas poser l'identifiant, retirer
l'application à la main dans la console Logto, puis rejouer. Codes de sortie : 0 en place
et complète, 2 erreur, 3 à blanc et à créer. Exige `LOGTO_ENDPOINT` et le credential de
management Logto de l'instance ; n'ouvre pas la base.

### Retirer les jetons rangés dans `meta` — `oto-mcp maintenance jetons-en-meta`

`connector_credentials.meta` ne porte aucune clé de forme jeton (liste fermée
`credentials_store.BEARER_META_KEYS` : `access_token`, `refresh_token`, `id_token`) ; des
lignes d'avant en portent encore — le jeton d'accès Google, et des connecteurs retirés que
plus aucun code ne lit. La commande retire ces clés (`meta - 'clé'`) pour une liste FERMÉE
de connecteurs : `google`, `memento`, `atlassian`, `folkmcp` (tous par défaut,
`--connecteur NOM` répétable pour une partie ; un autre nom est refusé, code 1). Elle ne
supprime aucune ligne, ne touche ni au secret, ni aux autres satellites (un satellite
scellé comme `session_jar_enc` n'est pas une clé de la liste), ni à `set_at`.
**À blanc par défaut**, `--appliquer` pour écrire ; une transaction bornée (15 s / 5 s de
verrou), relue après coup, idempotente. Le rapport ne dit que connecteur, clé et nombre de
lignes, **jamais une valeur**. Sorties : 0 fait, 1 refus, 2 erreur, 3 une clé reste à la
relecture (relancer).

⚠️ **Pour `google` : seulement APRÈS le déploiement du code qui ne range plus le jeton
dans `meta`, l'ancienne couleur arrêtée.** Le code d'avant, tant qu'il sert, réécrit
`access_token` à son prochain refresh. Depuis le commit, comme `orphelins` (§précédent,
même extraction de l'arbre, une seule exécution sur la base) :

```bash
jetons() {
  sudo systemd-run --pipe --wait --quiet --collect -p WorkingDirectory="$T" \
    -p Environment=PYTHONPATH="$T" \
    -p EnvironmentFile=/opt/oto-mcp/.env -p EnvironmentFile=/etc/oto-mcp/lanceur-prod.env \
    -p LoadCredential=scw:/etc/oto-mcp/scw.key \
    "$T/.venv/bin/python" "$T/deploy/lanceur_secrets.py" maintenance jetons-en-meta "$@"
}
jetons                 # à blanc : par connecteur, les clés et leur nombre de lignes
jetons --appliquer     # écrit ; relancer à blanc ensuite : « aucune » partout
```

### Sceller les secrets d'application — `oto-mcp maintenance secrets-d-application`

Les secrets de l'application OAuth de l'instance (`client_secret`, `app_secret`,
`user_client_secret`, `signing_secret` de microsoft, jefacture, mento, instagram_meta, hubspot,
slack, linkedin_ads, meta_ads) sont rangés au coffre (`docs/connector-vault.md` §Secrets de
l'application de l'INSTANCE) ; une base d'avant les porte encore en clair dans
`connector_settings`. La commande prend **toute** clé de forme secret au palier
plateforme (critère `connector_settings.a_la_forme_d_un_secret`), pas une liste de
connecteurs écrite pour une base : une instance peut porter, par exemple, hubspot
(`client_secret`, `user_client_secret`), meta_ads (`app_secret`) et slack (`client_secret`,
`signing_secret`), et chacune est traitée de même. La commande les scelle : pour chaque
ligne de forme secret au palier plateforme, UNE transaction courte (15 s / 5 s de verrou) qui scelle au coffre, relit et
vérifie le déchiffrement (comparé, jamais affiché), puis efface la ligne en clair — un échec
annule la ligne entière. **À blanc par défaut**, `--appliquer` pour écrire,
`--appliquer --sans-effacer` pour sceller et vérifier en gardant le clair. Idempotente :
un secret déjà au coffre à l'identique est « déjà au coffre » (son clair effacé avec
`--appliquer`). Une ancienne carte (`sharepoint`) va sous son porteur (`microsoft`) si
celui-ci n'a pas de valeur, sinon sa ligne est une copie périmée, effacée. N'imprime
**jamais une valeur** : connecteur, clé, état (`à déplacer`, `déplacé`, `copié au coffre,
clair conservé`, `déjà au coffre`…). Clé maître requise (sinon refus, code 2).
Sorties : 0 fait, 1 refus (un écart — le coffre porte une autre valeur — ou un secret hors
palier plateforme : ces lignes ne sont pas touchées, à trancher à la main), 2 erreur (la
ligne en échec reste intacte), 3 il reste à faire (à blanc : il y a des lignes à sceller).

**Ordre de mise en prod — aucune fenêtre où une connexion OAuth échoue.** Le code d'avant
lit le clair, le code d'après lit le coffre seul :

1. **Juste avant la bascule**, depuis un arbre extrait du SHA du tag : à blanc, puis
   `--appliquer --sans-effacer`, puis à blanc encore (tout « déjà au coffre », code 0).
   Le coffre porte les secrets ET le clair reste : les deux codes lisent.
2. **Tag**, bascule de la prod sur le code neuf, qui lit le coffre.
3. **Après la bascule de la prod**, depuis l'arbre du tag : `--appliquer` (efface le
   clair, chaque ligne « déjà au coffre, clair effacé »), puis à blanc : « aucun secret
   dans connector_settings », code 0.

⚠️ Entre 1 et 3, **aucune rotation** d'un de ces secrets : posée par le code d'avant, elle
irait au clair seul ; l'étape 3 la verrait en écart (code 1) et n'effacerait rien. Une
instance cible qui a sa propre base joue les mêmes étapes avant de monter le tag.

```bash
SHA=<commit> A=/opt/oto-mcp-$(cat /etc/oto-mcp/active-prod) T=/tmp/secrets-app-$SHA
sudo git -C "$A" fetch -q origin && sudo mkdir -p "$T" \
  && sudo git -C "$A" archive "$SHA" | sudo tar -x -C "$T" && sudo ln -sfn "$A/.venv" "$T/.venv"
secrets_app() {   # le lanceur de l'arbre extrait ; PYTHONPATH : `oto_mcp` est celui du commit
  sudo systemd-run --pipe --wait --quiet --collect -p WorkingDirectory="$T" \
    -p Environment=PYTHONPATH="$T" \
    -p EnvironmentFile=/opt/oto-mcp/.env -p EnvironmentFile=/etc/oto-mcp/lanceur-prod.env \
    -p LoadCredential=scw:/etc/oto-mcp/scw.key \
    "$T/.venv/bin/python" "$T/deploy/lanceur_secrets.py" maintenance secrets-d-application "$@"
}
secrets_app                               # à blanc
secrets_app --appliquer --sans-effacer    # étape 1 : scelle, garde le clair
secrets_app --appliquer                   # étape 3, après la bascule : efface le clair
```

### Sceller les jetons de lien — `oto-mcp maintenance jetons-de-lien`

Le lien public d'une page et le lien d'une procédure partagée sont rangés chiffrés
(`oto_mcp/db/jetons_de_lien.py`) : l'enveloppe `*_enc` (clé maître, AAD de la ligne) pour
réafficher le lien, l'empreinte `*_hash` pour résoudre un lien entrant. Le code ne lit et
n'écrit que cette forme. Une base d'avant porte encore des jetons dans la colonne en clair
(`docs.public_token`, `process_shares.token`) : la commande les scelle. Pour chaque ligne,
UNE transaction courte (15 s / 5 s de verrou) scelle l'enveloppe et l'empreinte, relit et
vérifie que l'enveloppe se rouvre sur le même jeton (comparé, jamais affiché), puis vide le
clair — un échec annule la ligne entière. Avec l'effacement, elle retire aussi les deux
autres copies en clair d'un jeton : `acquired_via.token` sur la fiche d'un compte né d'un
partage (remplacé par `share_id`) et `public_token` dans `nodes.props`. **À blanc par
défaut**, `--appliquer` pour écrire, `--appliquer --sans-effacer` pour sceller en gardant le
clair. Idempotente. N'imprime **jamais un jeton** : table, id, état. Clé maître requise, et
les colonnes chiffrées (posées par le démarrage du code neuf) — sinon refus, code 2.
Sorties : 0 fait, 1 refus (un écart : l'enveloppe porte un autre jeton — la ligne n'est pas
touchée), 2 erreur (la ligne en échec reste intacte), 3 il reste à faire.

**Ordre de mise en prod.** Le code d'avant lit et écrit le clair, celui d'après l'enveloppe
seule, sans repli :

1. **Tag**, bascule de la prod : le démarrage du code neuf pose `*_enc` et `*_hash` (et
   lève le `NOT NULL` de `process_shares.token`).
2. **Bascule faite** : la couleur neuve sert.
3. **Aussitôt la bascule faite**, depuis l'arbre actif (celui du tag) : à blanc,
   `--appliquer`, puis à blanc encore (« aucun jeton de lien en clair », code 0).

Entre 2 et 3, un lien émis avant ne répond pas (404) ; la commande le rouvre, sous le même
jeton. On ne scelle **pas avant la bascule** (comme le ferait `--sans-effacer`) : tant que
le code d'avant sert, il peut retirer un lien public en vidant le seul clair, et
l'enveloppe scellée plus tôt rouvrirait ce lien retiré après la bascule. Une instance cible
joue l'étape 3 après sa montée.

```bash
A=/opt/oto-mcp-$(cat /etc/oto-mcp/active-prod)
jetons() {
  sudo systemd-run --pipe --wait --quiet --collect -p WorkingDirectory="$A" \
    -p EnvironmentFile=/opt/oto-mcp/.env -p EnvironmentFile=/etc/oto-mcp/lanceur-prod.env \
    -p LoadCredential=scw:/etc/oto-mcp/scw.key \
    "$A/.venv/bin/python" "$A/deploy/lanceur_secrets.py" maintenance jetons-de-lien "$@"
}
jetons                # à blanc
jetons --appliquer    # scelle, vérifie, vide le clair
jetons                # « aucun jeton de lien en clair », code 0
```

La colonne en clair, vide, est retirée par une révision d'une PR suivante, une fois l'étape
3 jouée sur toutes les bases vivantes.

### Les lecteurs d'app qui cliquaient — `oto-mcp maintenance apps-lecteurs-actifs`

Depuis le rôle Use d'une app (`contributor`, `docs/apps.md`), un partage `viewer` ouvre
l'app sans en cliquer les boutons ; avant lui, tout lecteur cliquait. La commande liste les
partages d'app `viewer` vivants — nominatifs, d'équipe, d'org — par lesquels quelqu'un a
fait un geste (`app_consents` brûlé) dans les `--jours` derniers jours (30), sur une app non
archivée, et qui ne cliquerait plus autrement : ni propriétaire (la personne, un membre de
l'org ou de l'équipe propriétaire, un admin de l'org de l'équipe), ni titulaire d'un partage
`contributor`, `editor` ou `manager`. **À blanc par défaut** (transaction en lecture seule) :
c'est l'audit. `--appliquer` les passe en `contributor` dans UNE transaction (15 s / 5 s de
verrou) ; idempotente. N'imprime que des identifiants (app, type et id du principal) et des
comptes. Sorties : 0 rien à faire / fait, 2 erreur ou base qui n'admet pas encore
`contributor` (rien n'est promu), 3 il reste à promouvoir.

**Ordre de mise en prod**, sur chaque base vivante (une instance cible : avant sa montée) :

1. `oto-mcp migrer upgrade head` AVANT la bascule : la révision `20261119_1300_app_use_role`
   élargit le CHECK des rôles ; le code d'avant n'en voit rien.
2. La commande à blanc, AVANT la bascule : l'audit. `--appliquer` est une DÉCISION de
   l'opérateur, prise après lecture de l'audit ; elle ne promeut que les partages listés,
   jamais tous les `viewer` (ni la révision ni le démarrage n'en promeuvent aucun). Jouée
   avant la bascule, elle ne laisse aucun de ces lecteurs sans clic.
3. Tag, bascule.

Un démarrage du code d'AVANT entre 2 et 3 ramène les `contributor` à `viewer` (son
rattrapage de rôle ne les connaît pas) : rejouer alors l'étape 2 après la bascule.

Les étapes 1 et 2 se jouent depuis l'arbre du COMMIT à livrer (la révision et la commande
n'existent pas dans le code d'avant), comme tout outil d'exploitation lancé avant son tag :
`A` désigne cet arbre, posé à côté de l'actif, jamais l'arbre servi.

```bash
A=<arbre du commit à livrer, son .venv installé>
lecteurs() {
  sudo systemd-run --pipe --wait --quiet --collect -p WorkingDirectory="$A" \
    -p EnvironmentFile=/opt/oto-mcp/.env -p EnvironmentFile=/etc/oto-mcp/lanceur-prod.env \
    -p LoadCredential=scw:/etc/oto-mcp/scw.key \
    "$A/.venv/bin/python" "$A/deploy/lanceur_secrets.py" maintenance apps-lecteurs-actifs "$@"
}
lecteurs                # l'audit, à blanc
lecteurs --appliquer    # sur décision, après lecture de l'audit
lecteurs                # « aucun partage viewer par lequel quelqu'un cliquait », code 0
```

### Le standard de sécurité des apps, à blanc — `oto-mcp maintenance apps-standard`

Avant d'allumer `OTO_APPS_STANDARD_SECURITE_EXIGE` (`docs/apps.md` § App security
standard) : ce que le standard refuserait. Pour chaque app, archivées comprises, la
commande lit son exposition (partages Utiliser vivants à un autre que son propriétaire,
partages Utiliser en attente, prêt `act_as`), puis juge avec le code servi
(`apps_garde_fous.violations`) sa version en ligne avec les périmètres posés sur ses
partages, puis son brouillon, et compte les tableaux bornés sous plusieurs alias.
**Lecture seule** (une transaction `READ ONLY`, 15 s). N'imprime que des identifiants
d'app et des comptes par règle : une ligne par app exposée, hors standard ou bornée sous
plusieurs alias, puis le total. Sorties : 0 aucune app exposée hors standard en ligne, 2
erreur, 3 au moins une — l'allumage la refuserait au premier geste.

Elle se joue depuis l'arbre du commit qui la porte, comme `apps-lecteurs-actifs`
ci-dessus (même lanceur, `maintenance apps-standard`).

Allumé, `apps-lecteurs-actifs --appliquer` écarte les partages des apps hors standard en
ligne : rapportés (« écarté »), jamais promus.

### Les images des apps d'avant le lot — `oto-mcp maintenance images-connues-reprise`

Le lot des images connues (`docs/apps.md` §Images) n'apprend une adresse qu'à l'écriture :
les apps enregistrées avant lui ne sont pas connues, et le jour où le cadre refermera
`img-src`, leurs images disparaîtraient. La commande lit le HTML et le manifeste, vivants
et brouillons, de chaque app non archivée, et apprend leurs adresses d'image comme une
écriture d'app le ferait, rattachées à l'org de l'app, sous les mêmes plafonds. Sûr : ce
qui est enregistré l'a été avant toute lecture. Les LIGNES d'avant le lot ne sont pas
reprises. **À blanc par défaut** (le compte) ; `--appliquer` exige le lot allumé
(`OTO_IMAGES_CONNUES_ENABLED=1`). N'imprime que des comptes. Idempotente (une adresse
connue ne bouge pas). Sorties : 0 fait / rien à faire, 2 erreur ou lot éteint, 3 à blanc
avec des adresses à apprendre. Elle se rejoue aussi sur une instance cible après le
déplacement d'une org (le registre ne part pas avec l'export).

## Pin oto-core — une version déployée = une coordonnée reproductible

- **`oto-core` PINNÉ sur un tag git** (`oto-core[anonymize] @ git+…@vX.Y.Z` dans `pyproject.toml` — l'extra est `anonymize`, `browser` a été retiré côté backend et n'est resté que sur le CLI local ; plus `@main` flottant ni dép `oto-cli`) : une version déployée = coordonnée reproductible. ⚠️ **`pip` ne réinstalle PAS une dép VCS déjà présente** (`oto-core` "satisfait" quelle que soit sa version) → `pip install -e .` seul ne monte JAMAIS oto-core au tag bumpé. Le deploy installe **par le verrou** (`uv sync --frozen`, #932) : oto-core au commit que `uv.lock` désigne, plus de force-reinstall. Bump connecteurs = tag oto-core + édit du pin **+ `uv lock` dans le même commit** (le verrou est versionné, la CI installe par lui et refuse un verrou en retard — `docs/verrou-dependances.md`) + deploy (PAS de `git pull` box). Cf. ADR 0020. ⚠️ **Symptôme trompeur en LOCAL** : des tests rouges peuvent être un venv en retard sur le pin, pas du code cassé (05/08 : 17 rouges sur un connecteur neuf ; 26/08 : 48 ; 01/09 : 28) → **sous-section ci-dessous**, qui porte la trace exacte à reconnaître et la recette. (⚠️ ancienne box a un VIEUX oto-mcp décommissionné/stoppé avec un editable legacy `oto-cli` pré-split — ne pas s'y fier, le runtime live est la box dédiée.) ⚠️ **Le pin est un champ que TOUTES les sessions // éditent → régressions silencieuses récurrentes** : vécu 2026-07-07, un commit concurrent a réécrit le pin `v1.18.0→v1.17.0` et **cassé un tool déployé SANS erreur** (le tool était enregistré, sa méthode absente de l'ancien oto-core → `AttributeError` seulement à l'appel). Toujours bumper en **superset** (tag haut ⊇ tags bas) ; à la moindre divergence de pin en merge/rebase, **garder la version haute**.
- **Lire ce qui est RÉELLEMENT installé, sans SSH** : `curl -s https://mcp.oto.cx/api/version` rend le tag du backend servi **et** `oto_core.tag` — l'installé, pas le pin. ⚠️ **Ne PAS demander à `pip show oto-core`** : son numéro est **gelé à 1.100.0** depuis que les tags ont cessé de bumper le champ `version` du manifeste (mesuré le 01/09/2026 : `1.100.0` annoncé pour un `v1.101.0` installé). La coordonnée fiable est ce que pip **écrit** à l'installation, `direct_url.json` — c'est elle que sert `/api/version`. Localement : `.venv/bin/python -c "from oto_mcp import version; print(version.oto_core())"`. Cf. `docs/version-servie.md`.

### Faux rouge : le venv partagé est en retard sur le pin

> **Depuis le 01/09/2026, la suite te le DIT — tu n'as plus à reconnaître le motif.**
> `tests/_oto_core_pin.py` compare le tag oto-core **installé** (lu dans `direct_url.json`) au
> tag **épinglé** par le manifeste, et affiche une bannière `=== PIN oto-core ===` **aux deux
> bouts du run** — au démarrage, et surtout en fin de run, contre les `FAILED`, là où on se
> demande à qui sont ces rouges. Elle **nomme les deux versions** (« installé dans ce venv :
> v1.101.0 / épinglé par pyproject : v1.103.0 ») : c'est le couple qui se comprend d'un coup,
> pas le mot « divergence ». **En local**, les tests qui portent le marqueur
> `exige_pin_oto_core` sont alors **passés comme non concluants** plutôt que rouges — un rouge
> qui ne prouve rien vaut moins qu'un test explicitement non concluant. **En CI, jamais** : la
> garde version-skew doit y rester mordante, c'est là qu'elle protège la prod.
>
> ⚠️ **La bannière ne survit pas à `| grep passed`** (#790, mesuré le 01/09/2026 : elle
> s'imprime sur des lignes à côté de celle qui contient ce mot, donc un filtre — le geste le
> plus courant sur neuf mille tests — l'avale). Depuis, `pytest_report_teststatus`
> (`conftest.py`) range ces skips à part **dans le résumé final de pytest lui-même** — la SEULE
> ligne garantie de contenir « passed ». `8924 passed, 103 skipped, …` devient
> `8924 passed, 5 skipped, 98 non concluant(s) — venv ≠ pin oto-core vX.Y.Z, …` : le nombre ne
> change pas, mais il **distingue** désormais les skips ordinaires des skips du pin, et **nomme**
> la version attendue — même lu au travers d'un `grep`.
>
> Ce qui suit reste vrai, et sert à comprendre ce que la bannière annonce.

**Reconnaître AVANT d'enquêter.** Lancée depuis `<checkout-partagé>` (ou avec son `.venv`), la
suite sort une grappe de rouges concentrée sur les connecteurs **les plus récents** — jamais sur
le domaine que ton lot touche. Relevé du **01/09/2026**, redécouvert le même jour par **six
sessions** qui ont chacune payé l'enquête (une **septième** l'a repayée le soir même, en le
remontant cette fois comme « le tronc est rouge, plus aucune PR ne peut entrer » — la CI était
verte de bout en bout ; c'est cette septième qui a fait poser la bannière) :

```
FAILED tests/test_tally.py::…                                                        (22)
FAILED tests/test_lemlist_surface_coverage.py::…                                     (3)
FAILED tests/test_lemlist_tools.py::test_client_exposes_methods_called_by_campaign_tools
FAILED tests/test_tools_client_methods_exist.py::…_on_pinned_core[lemlist]
FAILED tests/test_tools_client_methods_exist.py::…_on_pinned_core[lemlist_crm]
28 failed, 8647 passed          (suite complète)
28 failed, 146 passed, 1 skipped   (les cinq fichiers seuls)
```

Au fond de la trace, l'un de ces trois messages :

- `ModuleNotFoundError: No module named 'oto.tools.tally'` — le module n'existe pas dans
  l'oto-core **installé** ;
- `AssertionError: lemlist_crm.py appelle des méthodes absentes de LemlistClient (oto-core
  épinglé) : [...] — bump le pin oto-core dans CETTE PR (version-skew, cf. leçon folk_user)` ;
- `AssertionError: exception(s) sur une méthode qui n'atteint plus l'API : ['unsubscribe_lead']`
  / `exception(s) sur un paramètre inexistant : ['get_lead.version', …]`.

⚠️ **Les deux derniers accusent la mauvaise pièce** : ils te disent « ton pin » ou « ta liste
d'exceptions », alors que ce qui manque est **le client** dans l'oto-core installé. Ils sont
écrits pour la CI, où oto-core est installé AU tag — là-bas leur accusation est juste.

⚠️ **Et le discriminant « ça dit *No module named* » ne couvre que la MOITIÉ des cas.** C'est ce
trou-là qui a fait mettre trois de ces rouges de côté comme « les vrais, distincts des faux
rouges », pendant sept enquêtes. Il n'attrape qu'un connecteur **AJOUTÉ** après la version
installée — `tally` n'existe nulle part dans un v1.101.0, donc l'import casse net et le message
est sans ambiguïté. Un connecteur **déjà présent mais RABOUGRI** échoue tout autrement : le
client `lemlist` fait **724 lignes en v1.101.0 et 2547 en v1.102.0** (le lot « exposer l'API
entière »), donc en venv périmé les tools appellent un client d'avant son élargissement et le
message devient « méthodes appelées mais absentes du client » / « exception(s) sur un paramètre
inexistant » — trait pour trait **une vraie régression de version-skew**. Ne pas trier au
message, donc, mais **compter** : 22 `tally` + 3 `lemlist_surface_coverage` + 3 autres = **28**,
le compte exact du relevé ci-dessus. Tout ce qui est dans les 28 est environnemental.

⚠️ **Corollaire, et c'est le piège coûteux** : `NON_EXPOSEES` / `PARAMETRES_NON_TRANSMIS` de
`test_lemlist_surface_coverage.py` **ne se vident pas pour faire taire ces tests**. Le test
accuse la liste, mais c'est le client qui manque : la vider rend vert tout de suite, détruit la
couverture, et redevient rouge au prochain bump. Le test est juste — il est simplement exercé
contre le mauvais oto-core.

**La phrase qui tranche : ces rouges sont PRÉEXISTANTS et ENVIRONNEMENTAUX, ton lot ne les a pas
causés.** Ne pas enquêter : **vérifier**, en rejouant sur `origin/main` **pristine** dans un clone
jeté (recette ci-dessous). Mêmes rouges sur pristine ⇒ ils ne sont pas à toi, et la CI — qui
installe au tag — passe intégralement.

**Le contrôle en deux lignes** — lire le **tag git installé**, pas le numéro de version :

```bash
grep -o '"requested_revision":"[^"]*"' \
  <checkout-partagé>/.venv/lib/python3.*/site-packages/oto_core-*.dist-info/direct_url.json
grep -o 'oto-core\.git@v[0-9.]*' pyproject.toml     # les deux doivent coïncider
```

01/09 : installé `v1.101.0`, épinglé `v1.103.0` → `tally` n'existe nulle part dans le venv, et
`lemlist` y est une version d'avant sa surface complète. ⚠️ **`pip show oto-core` et le nom du
`dist-info` MENTENT ici** : le champ `version` d'oto-core est resté à `1.100.0` de v1.101.0 à
v1.103.0, donc l'instrument affiche le même numéro pour l'installé périmé et pour le bon —
un instrument qui ne peut pas voir l'écart qu'on lui demande de mesurer. Seul
`requested_revision` est la coordonnée.

**La recette qui marche — deux clones jetés, zéro écriture sur du partagé.**
⚠️ **Ne PAS force-réinstaller oto-core dans `<checkout-partagé>/.venv`, ne PAS `git pull`
`<checkout oto-core partagé>`** : les deux sont utilisés **en même temps par N sessions parallèles**, les
muter casse le WIP des voisines. Ces deux commandes ne sont pas fausses en soi — elles
supposent un environnement qu'on possède **seul** (venv jeté d'un scratchpad, runner CI, poste
mono-session), et c'est cette hypothèse jamais écrite qui les rend dangereuses ici : elles
règlent le faux rouge de celui qui les lance en le déplaçant chez ses voisines. Le 01/09, une
session les a reprises de bonne foi **parce qu'elles étaient documentées** — d'où leur retrait de
ce fichier, et cette phrase à leur place. Et un checkout en AVANCE sur le pin fabrique le faux VERT
symétrique (vert local sur des méthodes que le tronc n'épingle pas, rattrapé en CI par la garde
version-skew).

```bash
SP=<ton scratchpad>                        # jamais <checkouts partagés>
git clone git@github.com:otomata-tech/oto-backend.git "$SP/bk"     # origin/main pristine
git clone git@github.com:oto-now/connectors.git    "$SP/core"
TAG=$(grep -o 'oto-core\.git@v[0-9.]*' "$SP/bk/pyproject.toml" | cut -d@ -f2)
git -C "$SP/core" checkout "$TAG"          # oto-core AU tag que CE tronc épingle

cd "$SP/bk"                                # le `cd` n'est pas cosmétique (cf. §Tests)
export PYTHONPATH="$SP/core:$SP/bk"        # `oto` est un namespace package : PYTHONPATH
                                           # prime sur le site-packages du venv
<checkout-partagé>/.venv/bin/python -m pytest -q > "$SP/pristine.txt" 2>&1
```

Le venv partagé ne sert que de **fournisseur de dépendances tierces et de pytest, en lecture
seule** — on ne lui installe rien. **Valider l'instrument AVANT de conclure**, les deux chemins
doivent pointer dans les clones :

```bash
<checkout-partagé>/.venv/bin/python -c \
  "import oto_mcp, oto.tools as t; print(oto_mcp.__file__); print(t.__path__)"
```

Éprouvé le 01/09/2026 : les 28 rouges disparaissent et `origin/main` sort **8676 passed,
1 skipped, 3 xfailed** en 3 min 20. Ton lot se rejoue ensuite dans le même clone
(`git fetch && git checkout <ta branche>`), même commande — la comparaison est alors propre.

**Comparer les LISTES d'échecs, jamais les nombres.** Deux comptes égaux peuvent recouvrir deux
ensembles différents ; le compte de `passed` est le témoin le plus lisible, mais il ne remplace
pas le diff :

```bash
grep '^FAILED' "$SP/pristine.txt" | sort > "$SP/a"; grep '^FAILED' "$SP/lot.txt" | sort > "$SP/b"
diff "$SP/a" "$SP/b"        # vide = aucune régression, quel que soit le compte
```

⚠️ **Et ne JAMAIS mesurer à travers un `| tail -N`** : la liste des `FAILED` est tronquée pendant
que le résumé, lui, annonce le vrai total. Vécu le 01/09 — 24 lignes capturées pour un résumé à
28, ce qui se lit « moins d'échecs qu'avant », soit l'inverse d'une régression : le mensonge
confortable, celui qu'on ne va pas questionner. Rediriger la sortie **entière** dans un fichier,
puis filtrer.

⚠️ **Ces chiffres sont datés et bougeront au prochain bump du pin.** Ce qui ne bouge pas, c'est la
forme : une grappe de rouges sur les connecteurs les plus récents, hors du domaine de ton lot,
avec `No module named 'oto.tools.<connecteur>'` au fond ⇒ contrôle `requested_revision` vs pin,
puis pristine.
