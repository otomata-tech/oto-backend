"""Le manifeste d'une app : sa forme, et ce que son AUTEUR peut réellement toucher.

Une app s'exécute chez son lecteur, avec les droits du lecteur ; son manifeste dit
quels tableaux, champs et agents elle peut toucher. Le serveur le juge À L'ÉCRITURE
(`create`, `update`, `restore`) :
- **la forme** — mêmes règles que le lecteur de manifeste du front, pour qu'un agent
  apprenne son erreur en écrivant, pas à l'ouverture de l'app ; taille bornée
  (`MAX_MANIFEST`) ;
- **l'auteur** — chaque tableau déclaré doit se résoudre POUR L'AUTEUR, chaque champ
  déclaré exister dans son schéma ;
- **l'org du PROJET** — chaque tableau et chaque agent déclarés vivent dans l'org du
  projet de l'app (`org_du_projet`), jamais dans l'org active de l'auteur ni du
  lecteur : une app rangée dans un projet de l'org A ne lit pas un tableau de B.

**Chaque tableau est RÉSOLU à l'écriture et rangé par son numéro** (`table` devient
le `ns_id`) : un nom résout dans l'org active de qui le lit, et à l'APPEL l'app sert
un lecteur qui n'est pas l'auteur — le même nom y désignerait un autre tableau. À
l'appel (`apps_appel.py`), la règle « droits = auteur ∩ lecteur » juge ce numéro.

**`set`, `add`, `remove` et `agents` bornent les gestes** de l'appel d'une app
(`write_cell`, `update_row`, `add_row`, `upsert_row`, `remove_row`, `start_agent`,
`agent_runs`, `run_result`), chacun servi avec le consentement du lecteur
(`apps_appel.py`, oto-backend#1386). Un champ de `set` porte la liste de ses valeurs,
`"text"` : un texte libre borné (`MAX_TEXTE_LIBRE`), ou un TYPE (`"number"`,
`"boolean"`, `"date"`) : toute valeur de ce type, posée par `update_row` / `upsert_row`. `remove: true` laisse l'app supprimer une ligne qu'elle a montrée ;
rangé seulement quand il est vrai — un manifeste sans suppression garde sa forme.
Un tableau déclaré `files: true` garde des fichiers JOINTS à ses lignes (`upload_file`,
`list_files`, `file_url`, `delete_file` avec `table` et `row_id`).
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

ALIAS = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
MAX_HEIGHT = 4000
DEFAULT_HEIGHT = 480
# Un ERP migré déclare un tableau par table métier (≈ 150) : 300 laisse le double.
# Rien ne grandit avec ce nombre en requêtes : l'appel ne touche que l'alias qu'il nomme ;
# l'écriture résout tous les tableaux d'un coup (`auteur`), l'ouverture par un éditeur
# d'une app qui prête juge leur prêt d'un coup (`apps._pret_vu`) — même nombre de
# requêtes à 3 et à 300 (`tests/test_apps_acces_groupe_db.py`). Les agents restent à
# 100 : rien ne le demande.
MAX_TABLES = 300
MAX_AGENTS = 100
MAX_RECIPES = 50
# Le manifeste sérialisé, en caractères : il est relu à CHAQUE appel d'une app ouverte
# (`db.apps.get_for_call`, une ligne, sans le HTML). 300 tableaux × 25 champs avec `set`
# et `add` font ≈ 210 000 caractères ; la marge tient des rôles qui resserrent les
# champs. Reste sous le HTML (`apps.MAX_HTML`, 1 000 000), servi à l'ouverture.
MAX_MANIFEST = 400_000
# Ce qu'une app trie et filtre toujours, déclaré ou non.
DATES = frozenset({"_created_at", "_updated_at"})
# `set: {champ: "text"}` : le champ prend un texte LIBRE (email, téléphone, poste…),
# au plus `MAX_TEXTE_LIBRE` caractères ; le vide efface. Même geste, même jeton.
TEXTE_LIBRE = "text"
MAX_TEXTE_LIBRE = 2000
# `set: {champ: "number" | "boolean" | "date"}` : le champ prend toute valeur de ce
# TYPE (un nombre, un booléen, une date ISO) — ou `null`, qui l'efface. Posé par
# `update_row` / `upsert_row` (une valeur JSON typée) ; `write_cell` ne porte qu'un
# texte et les refuse. Un manifeste sans eux garde sa forme.
TYPES_LIBRES = frozenset({"number", "boolean", "date"})
# Ce qu'un champ de `set` peut déclarer au lieu d'une liste de valeurs.
GENRES_LIBRES = TYPES_LIBRES | {TEXTE_LIBRE}


def _liste_de_noms(v: Any) -> Optional[list[str]]:
    if not isinstance(v, list) or any(not isinstance(x, str) or not x for x in v):
        return None
    return v


def _recettes(brut: Any, tables: dict, problems: list[str]) -> dict[str, dict]:
    """`recipes: {nom: "slug" | {slug, version?, params?: [noms], table?: tableau}}` —
    les recettes publiées de l'org que l'app LANCE (`start_recipe`). `params` : les
    seuls paramètres que l'app passe à chaque lancement (les autres prennent leur
    défaut) ; `table` : le nom d'un tableau du manifeste, celui où le run écrit (exigé
    d'une recette déclarative, jugé à l'écriture par `auteur`). La version est ÉPINGLÉE
    à l'écriture (`auteur`) : celle passée, sinon la publiée du moment."""
    out: dict[str, dict] = {}
    if brut is None:
        return out
    if not isinstance(brut, dict):
        problems.append("`recipes` must map a name to a recipe.")
        return out
    if len(brut) > MAX_RECIPES:
        problems.append(f"At most {MAX_RECIPES} recipes.")
    for alias, r in brut.items():
        where = f"recipes.{alias}"
        if not ALIAS.match(alias):
            problems.append(f"`{alias}` isn't a usable recipe name.")
            continue
        entry = r if isinstance(r, dict) else {"slug": r}
        slug = entry.get("slug")
        if not isinstance(slug, str) or not slug.strip():
            problems.append(f"{where}.slug is missing (the org recipe's slug).")
            continue
        inconnues = sorted(set(entry) - {"slug", "version", "params", "table"})
        if inconnues:
            problems.append(f"{where}: unknown keys: {', '.join(inconnues)}.")
        version = entry.get("version")
        if version is not None and (isinstance(version, bool) or not isinstance(version, int)
                                    or version <= 0):
            problems.append(f"{where}.version must be a published version number.")
            version = None
        params: list[str] = []
        if entry.get("params") is not None:
            params = _liste_de_noms(entry["params"]) or []
            if not params and entry["params"]:
                problems.append(f"{where}.params must be a list of param names.")
        table = entry.get("table")
        if table is not None and (not isinstance(table, str) or table not in tables):
            problems.append(f"{where}.table must name a table of this manifest.")
            table = None
        out[alias] = {"slug": slug.strip(), "version": version,
                      "params": list(dict.fromkeys(params)), "table": table}
    return out


def forme(raw: Any) -> tuple[dict, list[str]]:
    """Le manifeste normalisé et la liste de ce qui ne va pas (vide = valide).
    Ne lit aucune base."""
    problems: list[str] = []
    if not isinstance(raw, dict):
        return {}, ["The manifest must be a JSON object."]
    if len(json.dumps(raw, ensure_ascii=False)) > MAX_MANIFEST:
        return {}, [f"The manifest is at most {MAX_MANIFEST} characters of JSON."]
    tables: dict[str, dict] = {}
    raw_tables = raw.get("tables") or {}
    if not isinstance(raw_tables, dict):
        problems.append("`tables` must map a name to a table.")
        raw_tables = {}
    if len(raw_tables) > MAX_TABLES:
        problems.append(f"At most {MAX_TABLES} tables.")
    for alias, t in raw_tables.items():
        where = f"tables.{alias}"
        if not ALIAS.match(alias):
            problems.append(f"`{alias}` isn't a usable table name.")
            continue
        if not isinstance(t, dict):
            problems.append(f"{where} must be an object with a `table`.")
            continue
        ref = str(t["table"]) if isinstance(t.get("table"), (int, str)) and str(t.get("table")).strip() else None
        if ref is None:
            problems.append(f"{where}.table is missing.")
            continue
        fields = None
        if t.get("fields") is not None:
            fields = _liste_de_noms(t["fields"])
            if fields is None:
                problems.append(f"{where}.fields must be a list of names.")
        sets: dict[str, list[str] | str] = {}
        if t.get("set") is not None:
            if not isinstance(t["set"], dict):
                problems.append(f"{where}.set must map a field to its allowed values.")
            else:
                for f, vals in t["set"].items():
                    if isinstance(vals, str) and vals in GENRES_LIBRES:
                        sets[f] = vals
                        continue
                    ok = _liste_de_noms(vals)
                    if ok is None:
                        problems.append(f"{where}.set.{f} must be a list of values, "
                                        f"\"{TEXTE_LIBRE}\" for free text, or one of "
                                        "\"number\", \"boolean\", \"date\".")
                    else:
                        sets[f] = ok
        add: list[str] = []
        if t.get("add") is not None:
            add = _liste_de_noms(t["add"]) or []
            if not add and t["add"]:
                problems.append(f"{where}.add must be a list of names.")
        tables[alias] = {"table": ref.strip(), "fields": fields, "set": sets, "add": add}
        if t.get("remove") is not None:
            if not isinstance(t["remove"], bool):
                problems.append(f"{where}.remove must be true or false.")
            elif t["remove"]:
                tables[alias]["remove"] = True
        # `files: true` : des fichiers JOINTS aux lignes de ce tableau (`apps_appel`,
        # « Des fichiers sur une ligne »). Posé seulement quand il l'est : le manifeste
        # normalisé d'une app qui n'en déclare pas ne change pas.
        if t.get("files") is not None:
            if not isinstance(t["files"], bool):
                problems.append(f"{where}.files must be true or false.")
            elif t["files"]:
                tables[alias]["files"] = True
    agents: dict[str, dict] = {}
    raw_agents = raw.get("agents") or {}
    if not isinstance(raw_agents, dict):
        problems.append("`agents` must map a name to an agent id.")
        raw_agents = {}
    if len(raw_agents) > MAX_AGENTS:
        problems.append(f"At most {MAX_AGENTS} agents.")
    for alias, a in raw_agents.items():
        if not ALIAS.match(alias):
            problems.append(f"`{alias}` isn't a usable agent name.")
            continue
        entry = a if isinstance(a, dict) else {"id": a}
        try:
            aid = int(entry.get("id"))
        except (TypeError, ValueError):
            aid = 0
        if aid <= 0:
            problems.append(f"agents.{alias} must be an agent id.")
            continue
        run = entry.get("run") is True
        agents[alias] = {"id": aid, "run": run, "input": run and entry.get("input") is True}
    height = raw.get("height")
    height = min(int(height), MAX_HEIGHT) if isinstance(height, (int, float)) and height > 0 else DEFAULT_HEIGHT
    clean = {
        "title": raw.get("title") if isinstance(raw.get("title"), str) else None,
        "height": height,
        "tables": tables,
        "agents": agents,
        "files": raw.get("files") is True,
    }
    recettes = _recettes(raw.get("recipes"), tables, problems)
    if recettes:
        # Rangé seulement quand l'app en déclare : un manifeste sans recette garde sa forme.
        clean["recipes"] = recettes
    # `me: true` : l'app lit QUI l'ouvre (`oto.me()` — l'identifiant, l'adresse vérifiée,
    # le nom et le rôle d'app du lecteur, lui seul). Rangé seulement quand il est vrai :
    # un manifeste sans lui garde sa forme.
    if raw.get("me") is not None:
        if not isinstance(raw["me"], bool):
            problems.append("`me` must be true or false.")
        elif raw["me"]:
            clean["me"] = True
    # Le mode strict des sections (`apps_sections.strict`) : seul un `false` explicite
    # l'éteint ; absent, il suit les rôles.
    if raw.get("strict_sections") is not None:
        if not isinstance(raw["strict_sections"], bool):
            problems.append("`strict_sections` must be true or false.")
        else:
            clean["strict_sections"] = raw["strict_sections"]
    # Les rôles (`apps_roles.py`) : jugés contre ce que le manifeste vient d'ouvrir.
    from . import apps_roles
    problems += apps_roles.forme(raw, clean, ALIAS.match)
    return clean, problems


def org_du_projet(project_id: int) -> Optional[int]:
    """L'org où vit le projet d'une app — celle de ses tableaux et de ses agents.
    Un projet perso sans org de rangement vit dans l'org perso de son propriétaire,
    comme la liste des projets le range (`db/projects.py`). None = aucune (projet
    inconnu, ou de la plateforme) : l'app n'y déclare alors rien."""
    from .. import org_store, ownership

    org, connue = ownership.org_ou_vit("project", str(int(project_id)))
    if connue:
        return org
    owner = ownership.owner_of("project", str(int(project_id)))
    if owner is not None and owner[0] == "user":
        return org_store.home_org(str(owner[1]))
    return None


def org_de_l_app(app: dict) -> Optional[int]:
    """L'org où vit une app — celle de ses tableaux et de ses agents, celle où elle se
    liste. Celle de son PROPRIÉTAIRE : l'org, l'org de l'équipe ; pour une app perso,
    l'org où elle a été créée (`context_org_id`), sinon l'org perso de la personne —
    comme un tableau perso. None = aucune : l'app n'y déclare alors rien."""
    from .. import group_store, org_store

    t, i = app.get("owner_type"), app.get("owner_id")
    if t == "org" and i is not None:
        return int(i)
    if t == "group" and i is not None:
        g = group_store.get_group(int(i))
        return int(g["org_id"]) if g else None
    if t == "user" and i is not None:
        return (int(app["context_org_id"]) if app.get("context_org_id")
                else org_store.home_org(str(i)))
    return None


def lisible(t: dict, champ: str) -> bool:
    """Un champ que le tableau déclaré `t` ouvre — ou l'élément d'une liste par sa
    colonne (`tags[]`, `contacts[].role`). Sans liste de champs, tout ce que le lecteur
    voit. La règle de l'appel (`apps_appel.py`) et de la lecture du HTML (`apps_html.py`)."""
    fields = t.get("fields")
    return fields is None or champ.split("[")[0].split(".")[0] in fields


def tableau_de_l_org(ns_id: str, org_id: Optional[int]) -> bool:
    """Le tableau `ns_id` vit-il dans l'org `org_id` ? Org inconnue = non."""
    from .. import ownership

    if org_id is None:
        return False
    org, connue = ownership.org_ou_vit(ownership.TYPE_RESSOURCE_DATASTORE, str(ns_id))
    return connue and org is not None and int(org) == int(org_id)


def auteur(sub: str, project_org: Optional[int], clean: dict) -> list[str]:
    """Ce que l'AUTEUR ne peut pas toucher parmi ce que le manifeste déclare, et ce qui
    ne vit pas dans l'org de l'app (`project_org`, `org_de_l_app`). Range au passage le numéro de
    chaque tableau résolu dans `clean` (`table`)."""
    from .. import db, ownership
    from ..datastore.core import DatastoreAmbigu, DatastoreNotFound, make_store
    from ..datastore.errors import TableauParNom

    from .apps_roles import TYPES_DE_PERIMETRE, champs_de_perimetre, champs_nommes

    problems: list[str] = []
    roles_nomment = champs_nommes(clean)
    perimetres = champs_de_perimetre(clean)
    store = make_store(sub)
    # Les tableaux que la résolution groupée tranche sans hésiter (`trouver_plusieurs`) :
    # une requête pour tous, leur org jugée d'un coup. Les autres — et tout le lot sous
    # un store qui ne l'offre pas — passent tableau par tableau, comme avant.
    trouver = getattr(store, "trouver_plusieurs", None)
    trouves = trouver([t["table"] for t in clean["tables"].values()]) if trouver else {}
    origines = ownership.orgs_ou_vivent_les_tableaux(
        {str(l["id"]): l for l in trouves.values() if l is not None}) if trouves else {}
    from ..datastore import acces_agent as aga
    for alias, t in clean["tables"].items():
        ligne = trouves.get(str(t["table"]))
        if str(t["table"]) in trouves and ligne is None:
            # Introuvable pour l'auteur : le refus de `DatastoreNotFound` ci-dessous.
            problems.append(f"tables.{alias}: table `{t['table']}` isn't one you can read here.")
            continue
        if ligne is not None:
            # Ce que `_resolve` puis `get_schema` auraient rendu et retenu.
            ns_id = store.retenir(ligne)
            schema = aga.schema_servi(ligne.get("schema"))
            org, connue = origines[str(ns_id)]
            dans_l_org = (project_org is not None and connue and org is not None
                          and int(org) == int(project_org))
        else:
            try:
                ns_id = store._resolve(t["table"])
                schema = store.get_schema(t["table"])
            except TableauParNom as e:
                problems.append(f"tables.{alias}: {e.indice}")
                continue
            except (DatastoreNotFound, DatastoreAmbigu):
                # Même phrase qu'un tableau absent ou invisible : rien ne dit lequel.
                problems.append(f"tables.{alias}: table `{t['table']}` isn't one you can read here.")
                continue
            dans_l_org = tableau_de_l_org(str(ns_id), project_org)
        if not dans_l_org:
            problems.append(f"tables.{alias}: table `{t['table']}` isn't in this app's "
                            "organization.")
            continue
        t["table"] = str(ns_id)
        types = {f.get("key"): f.get("type") for f in (schema or {}).get("fields") or []
                 if isinstance(f, dict)}
        declared = set(types)
        # Un périmètre de lignes (`roles.<r>.rows`) vise une colonne DÉCLARÉE, d'un type
        # qu'une égalité compare — jugé même sur un tableau sans schéma : un champ
        # inconnu n'y matcherait aucune ligne, sans rien dire.
        for champ in sorted(perimetres.get(alias, set())):
            if champ not in declared:
                problems.append(f"tables.{alias}: a role's rows scope names `{champ}`, "
                                "which the table doesn't declare.")
            elif types[champ] not in TYPES_DE_PERIMETRE:
                problems.append(f"tables.{alias}: a role's rows scope can't use `{champ}` "
                                f"(type {types[champ]}): a text, number, email, enum or "
                                "link column only.")
        # Un rôle à périmètre de lignes ne CHOISIT pas la clé métier (unique sur tout le
        # tableau : « existe déjà » trahirait la ligne d'un autre). Dit ici pour l'auteur ;
        # jugé à chaque geste sur le schéma vivant (`apps_appel._cle_hors_perimetre`).
        cle = (schema or {}).get("key")
        if isinstance(cle, str) and cle:
            from .apps_roles import resserrer
            for nom, r in (clean.get("roles") or {}).items():
                lignes = (r.get("rows") or {}).get(alias)
                if not lignes or cle in lignes:
                    continue
                vu = (resserrer(clean, nom).get("tables") or {}).get(alias) or {}
                if cle in (vu.get("add") or []) or cle in (vu.get("set") or {}):
                    problems.append(f"roles.{nom}: `{cle}` is the unique key of table "
                                    f"`{alias}`, which this role scopes to its rows — it "
                                    "can't add or set it (remove it from `add` / `set`).")
        if not declared:
            continue
        named = (set(t["fields"] or []) | set(t["set"]) | set(t["add"])
                 | roles_nomment.get(alias, set()))
        unknown = sorted(n for n in named if n not in declared)
        if unknown:
            problems.append(f"tables.{alias}: no such field: {', '.join(unknown)}.")
    # Un même agent déclaré sous deux noms ne se relit pas (mémoire de ce seul jugement).
    agents_vus: dict[int, bool] = {}
    for alias, a in clean["agents"].items():
        if project_org is not None and a["id"] not in agents_vus:
            agents_vus[a["id"]] = db.get_trigger(a["id"], int(project_org)) is not None
        if project_org is None or not agents_vus[a["id"]]:
            problems.append(f"agents.{alias}: agent {a['id']} isn't one of this app's "
                            "organization.")
    problems += _recettes_de_l_auteur(sub, project_org, clean)
    return problems


def recettes_du_role(org: Optional[int], manifest: dict, nommees: list[str]) -> dict:
    """Le manifeste servi à un rôle (`apps_roles.resserrer`), sans les recettes qui
    écrivent chez un tiers et que le rôle ne nomme pas : l'appel les lui refuserait
    (`recipe_not_open_to_role`)."""
    gardees = {a: r for a, r in (manifest.get("recipes") or {}).items()
               if a in nommees or not _ecrit_dehors(org, r)}
    sans = {k: v for k, v in manifest.items() if k != "recipes"}
    return {**sans, "recipes": gardees} if gardees else sans


def _ecrit_dehors(org: Optional[int], r: dict) -> bool:
    """La version épinglée déclare-t-elle des écritures ? Introuvable : non, l'appel dit
    alors ce qui manque."""
    from . import _declencheur_recette as R
    from ._types import AuthzDenied
    if org is None:
        return False
    try:
        _, v = R._fiche_et_version(int(org), r["slug"], r.get("version"))
    except AuthzDenied:  # noqa: SILENT — la recette n'est plus là : dit au lancement
        return False
    return bool(R.ecritures_dehors(v.get("body") or {}))


def recettes_a_signaler(org: Optional[int], manifest: Optional[dict]) -> list[str]:
    """Les avertissements d'une écriture sur ses recettes, lus dans la version ÉPINGLÉE :
    celle qui ne tourne que pour qui l'a publiée, celle qui écrit chez un tiers et qu'un
    rôle ne reçoit pas faute de la nommer. Un refus de l'écriture se dit ailleurs
    (`_recettes_de_l_auteur`). En tête, l'instance qui ne les ouvre pas à cette org."""
    from . import _declencheur_recette as R
    from . import apps_recettes_ouvertes, apps_roles
    from ._types import AuthzDenied

    out: list[str] = []
    m = manifest or {}
    recettes = m.get("recipes") or {}
    if org is None:
        return out
    if recettes and not apps_recettes_ouvertes.ouvertes(org):
        out.append("Recipes are saved but closed: this instance doesn't let this "
                   "organization's apps start recipes yet (`start_recipe` is refused, and "
                   "viewers get a manifest without `recipes`). The instance's operator opens "
                   f"it ({apps_recettes_ouvertes.ENV}).")
    for alias, r in recettes.items():
        try:
            _, v = R._fiche_et_version(int(org), r["slug"], r.get("version"))
        except AuthzDenied:  # noqa: SILENT — la recette n'est plus là : dit au lancement
            continue
        sans = [n for n, role in (m.get("roles") or {}).items() if "recipes" not in role
                and alias in (apps_roles.resserrer(m, n).get("recipes") or {})]
        if sans and R.ecritures_dehors(v.get("body") or {}):
            out.append(f"Recipe “{alias}” writes outside the app: role(s) "
                       f"{', '.join(f'`{n}`' for n in sans)} don't get it. Name it in "
                       "their `recipes` to open it.")
        publieur = v.get("decided_by")
        # Un compte vide ne publie rien : seule reste la règle « pour tous ».
        if not R.tourne_pour(int(org), v, ""):
            out.append(f"Recipe “{alias}”: version {v['version']} of `{r['slug']}` was "
                       f"published by {R.nom_du_compte(publieur) or 'an unknown account'}, "
                       "who isn't an org admin: this app runs it for them only. To open it "
                       "to every viewer, an org admin publishes it (`oto_recipe op=publish "
                       f"slug={r['slug']} version={v['version']}`).")
    return out


def _recettes_de_l_auteur(sub: str, org: Optional[int], clean: dict) -> list[str]:
    """Chaque recette déclarée : une recette de l'org de l'app, à une version PUBLIÉE —
    épinglée ici dans `clean` (celle passée, sinon la publiée du moment) —, des `params`
    que la recette déclare, aucun paramètre requis sans défaut que l'app ne passerait
    pas, et un tableau d'écriture que l'AUTEUR peut écrire (exigé d'une recette
    déclarative). L'auteur doit être membre de l'org : un lancement est un run hébergé,
    il n'existe qu'au nom d'un membre."""
    from .. import org_store
    from ..recipes import code as code_recette
    from . import _declencheur_recette as R
    from ._types import AuthzDenied

    problems: list[str] = []
    recettes = clean.get("recipes") or {}
    if not recettes:
        return problems
    if org is None or org_store.get_org_role(int(org), sub) is None:
        return ["recipes: only a member of this app's organization declares its recipes."]
    for alias, r in recettes.items():
        where = f"recipes.{alias}"
        try:
            _, v = R._fiche_et_version(int(org), r["slug"], r.get("version"))
        except AuthzDenied as e:
            problems.append(f"{where}: {e.message}")
            continue
        r["version"] = int(v["version"])
        corps = v.get("body") or {}
        if R.tableaux_declares(corps):
            problems.append(f"{where}: the recipe declares `tables`; from an app, a recipe "
                            "writes the app's table only.")
        if R.cree_des_tableaux(corps):
            problems.append(f"{where}: the recipe declares `data_create_datastore`; a run "
                            "started from an app can't link tables to a project.")
        if R.supprime_des_lignes(corps) and \
                ((clean.get("tables") or {}).get(r.get("table") or "") or {}).get("remove") \
                is not True:
            problems.append(f"{where}: the recipe deletes rows; its `table` must be one "
                            "of the app's tables declared `remove: true`.")
        declares = corps.get("params") or {}
        inconnus = [p for p in r["params"] if p not in declares]
        if inconnus:
            problems.append(f"{where}.params: the recipe declares no param "
                            f"{', '.join(f'`{p}`' for p in inconnus)}.")
        requis = [n for n, spec in declares.items()
                  if isinstance(spec, dict) and spec.get("required") and "default" not in spec
                  and n not in r["params"]]
        if requis:
            problems.append(f"{where}.params must list the required param(s) "
                            f"{', '.join(f'`{p}`' for p in requis)}: the app passes them.")
        t = (clean.get("tables") or {}).get(r.get("table") or "")
        if t is None:
            if not code_recette.est_code(corps):
                problems.append(f"{where}.table is required: a declarative recipe writes "
                                "its rows into a table.")
            continue
        if not str(t.get("table")).isdigit():
            continue  # le tableau lui-même est déjà refusé plus haut
        try:
            R._tableau_ecrivable(t["table"], sub, int(org))
            parent = R.tableau_parent(corps)
            if parent is not None:
                if parent == str(t["table"]):
                    problems.append(f"{where}.table: the recipe goes through the rows of that "
                                    "table (`for_each`), it must write into another one.")
                elif not tableau_de_l_org(parent, org):
                    problems.append(f"{where}: table {parent}, whose rows the recipe goes "
                                    "through and marks, isn't in this app's organization.")
                R._tableau_ecrivable(parent, sub, int(org))
        except AuthzDenied as e:
            problems.append(f"{where}.table: {e.message}")
    return problems
