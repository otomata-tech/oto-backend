"""Le service n'émet pas de DDL : il vit dans les migrations et les foyers déclarés.

Sous le rôle applicatif (règle « Migrations » de la convention commune), le compte du
service n'a plus que le DML : un `CREATE INDEX`, un `DROP INDEX` ou un `ALTER TABLE` émis
en cours de requête est REFUSÉ par la base. Le DDL a trois places, et trois seulement :

- les révisions Alembic (`oto_mcp/db/migrations/`) ;
- le schéma du démarrage, joué sous le propriétaire à la livraison (`oto-mcp base
  preparer`) : `db/_init.py`, `db/schema/`, et les modules qui DÉCLARENT un fragment que
  `_init.py` ou une révision exécute (constantes, `poser(conn)`) ;
- les commandes d'exploitation déclarées, jouées sous le propriétaire
  (`oto-mcp maintenance index-concurrents`, l'import d'un périmètre).

Deux gardes, lues dans le SOURCE (l'AST : les chaînes, hors docstrings et commentaires) :

1. tout module qui porte un texte de DDL est un foyer DÉCLARÉ ici, avec sa raison — un
   module neuf qui en porte rougit, et la liste ne fait que rétrécir (un foyer qui n'en
   porte plus doit en sortir) ;
2. les chemins de REQUÊTE — le datastore (`db/datastore.py`, `db/datastore_ns.py`,
   `datastore/`), les capacités, l'API, les slots, la maintenance quotidienne — n'en
   portent AUCUN dans le corps d'une fonction. C'est là que vivait le DDL des index de clé
   métier `ds_bkey_<ns>` jusqu'au 19/12/2026 (`db/cle_metier.py`).

Le banc dynamique `tests/datastore/test_cle_metier_colonne.py` relève, par un déclencheur
d'événement, qu'aucun geste de schéma du datastore n'émet de DDL sur une vraie base.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
_DDL = re.compile(r"\b(CREATE\s+(UNIQUE\s+)?INDEX|DROP\s+INDEX|ALTER\s+TABLE|ALTER\s+INDEX)\b",
                  re.I)

_DEMARRAGE = "fragment du schéma du démarrage ou d'une révision, joué sous le propriétaire"

#: Les foyers DÉCLARÉS du DDL, hors migrations. Chaque entrée dit pourquoi.
FOYERS: dict[str, str] = {
    "oto_mcp/db/_init.py": "le schéma du démarrage (`oto-mcp base preparer`)",
    "oto_mcp/db/_ddl_garde.py": "le verdict « ordre sans rien à faire » du démarrage",
    "oto_mcp/db/index_concurrent.py": (
        "les index CONCURRENTLY : révision, démarrage d'une base neuve, et la commande "
        "d'exploitation `oto-mcp maintenance index-concurrents`"),
    "oto_mcp/export_perimetre/importation.py": (
        "commande d'exploitation : l'import d'un périmètre suspend les déclencheurs"),
    "oto_mcp/env_inventory.py": "texte de l'inventaire des variables, jamais exécuté",
    **{f"oto_mcp/db/schema/{n}.py": _DEMARRAGE for n in (
        "alertes", "apps", "billing", "connectors", "copilot", "credits", "datastore",
        "effacements", "emails", "embeddings", "grants", "guides", "jev",
        "lectures_sensibles", "legal", "nodes", "orgs", "outreach", "portee",
        "procedures", "projects", "runs", "stockage", "tokens", "transcription", "unipile", "usage")},
    **{f"oto_mcp/db/{n}.py": _DEMARRAGE for n in (
        "alertes_agents", "alertes_slack", "apollo_reveals", "causes_agents", "cle_metier",
        "contraintes_create_table", "copilot", "datastore_commentaires", "datastore_ns",
        "doc_archivage", "invitations_ressource", "issues_des_travaux", "jetons_de_lien",
        "journal_calls", "journal_jour", "journal_revisions", "modeles_eteints",
        "org_d_inscription", "projects", "recipes", "regions_de_modeles", "responsables",
        "revision", "rowlock", "runner_fleets", "runner_hooks", "runner_jobs",
        "runner_triggers", "search", "slack_reglage", "suggestions_commentaires",
        "transcription", "unipile", "user_subscriptions", "valeurs_servies")},
}

#: Les chemins de requête : aucun DDL dans le corps d'une fonction.
CHEMINS_DE_REQUETE = ("oto_mcp/db/datastore.py", "oto_mcp/db/datastore_ns.py",
                      "oto_mcp/datastore/", "oto_mcp/capabilities/", "oto_mcp/api/",
                      "oto_mcp/slots.py", "oto_mcp/maintenance.py")


def _docstrings(arbre) -> set:
    ids = set()
    for n in ast.walk(arbre):
        if (isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and n.body and isinstance(n.body[0], ast.Expr)
                and isinstance(n.body[0].value, ast.Constant)):
            ids.add(id(n.body[0].value))
    return ids


def _ddl(noeud, exclus: set) -> list[str]:
    return [c.value for c in ast.walk(noeud)
            if isinstance(c, ast.Constant) and isinstance(c.value, str)
            and id(c) not in exclus and _DDL.search(c.value)]


def _modules():
    for f in sorted((RACINE / "oto_mcp").rglob("*.py")):
        rel = f.relative_to(RACINE).as_posix()
        if "/migrations/" in rel:
            continue
        arbre = ast.parse(f.read_text(encoding="utf-8"))
        yield rel, arbre, _docstrings(arbre)


def test_tout_ddl_du_service_vit_dans_un_foyer_declare():
    hors = {rel: _ddl(a, d)[:2] for rel, a, d in _modules() if rel not in FOYERS and _ddl(a, d)}
    assert not hors, (
        "du DDL hors des foyers déclarés — sous le rôle applicatif, la base le refusera "
        "en cours de requête. Sa place est une révision (`oto_mcp/db/migrations/`), le "
        "schéma du démarrage ou une commande d'exploitation ; un foyer neuf se déclare "
        f"dans `FOYERS` avec sa raison : {hors}")


def test_la_liste_des_foyers_ne_fait_que_retrecir():
    avec = {rel for rel, a, d in _modules() if _ddl(a, d)}
    perimes = sorted(set(FOYERS) - avec)
    assert not perimes, f"foyers qui ne portent plus de DDL, à retirer de `FOYERS` : {perimes}"


def test_aucun_chemin_de_requete_n_emet_de_ddl():
    fautifs = {}
    for rel, arbre, docs in _modules():
        if not rel.startswith(CHEMINS_DE_REQUETE):
            continue
        for fn in ast.walk(arbre):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and _ddl(fn, docs):
                fautifs[f"{rel}:{fn.name}"] = _ddl(fn, docs)[:1]
    assert not fautifs, (
        "DDL dans le corps d'une fonction d'un chemin de requête : le rôle applicatif "
        f"le refusera. Il va dans une révision : {fautifs}")


def test_la_garde_voit_un_ddl_compose_en_f_string():
    """Témoin : sans lui, une garde aveugle aux f-strings serait verte par construction —
    l'ancien `datastore_ensure_key_index` composait son DDL par `psycopg.sql`."""
    arbre = ast.parse('def f(n):\n    x = f"DROP INDEX IF EXISTS {n}"\n'
                      '    y = sql.SQL("CREATE UNIQUE INDEX CONCURRENTLY {t} ON t")\n')
    assert len(_ddl(arbre, _docstrings(arbre))) == 2
