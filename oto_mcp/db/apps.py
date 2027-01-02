"""Apps : lecture et écriture des tables `apps`, `app_revisions`, `app_projects`,
`app_consents`, `app_files`, `app_row_files`, `app_row_file_deletions`, `app_table_access` et `app_reads` (le journal des
lectures, en compteurs par jour).

NON aplati dans `db.*` : `create`/`get`/`update` sont trop communs pour la surface
plate. Les appelants écrivent `db.apps.<fn>`.

**La révision (`rev`) est une ETag de contenu**, comme celle des pages
(`projects.doc_rev`) : les 16 premiers caractères d'un md5 du titre, du manifeste, du
HTML et de la vignette. Aucune colonne ne la porte ; une écriture qui la reçoit
(`expected_rev`) et trouve un autre contenu est refusée (`AppConflict`) au lieu
d'écraser l'édition d'un autre.

**Chaque mise à jour écrit d'abord l'état précédent dans `app_revisions`**, sous le
verrou de la ligne : de quoi restaurer, et de quoi dire qui a changé quoi. **Seules
les `MAX_REVISIONS` plus récentes sont gardées**, purgées dans la même transaction :
un HTML pèse jusqu'à 5 000 000 de caractères, et un agent qui réécrit son app en
boucle remplirait la base sans borne. **Une version PUBLIÉE (`published_at`) échappe à
cette purge** : elle a sa propre borne, `MAX_PUBLISHED` — publier est un geste, pas une
sauvegarde (`db/app_versions.py`, brouillon et publication).

**Puis un budget en octets, par app** (`BUDGET_REVISIONS`, HTML brut, versions
publiées COMPRISES) : compter les versions ne borne pas le poids d'une app qui grandit
(250 copies d'un million de caractères). Au-delà du budget, les plus anciennes tombent,
ordinaires comme publiées — sauf les `PLANCHER_ORDINAIRES` et `PLANCHER_PUBLIEES` plus
récentes de chaque sorte, gardées quel que soit leur poids. Une app à brouillon n'écrit
de révision qu'en publiant : sans ce plancher-là, son historique serait tout entier
hors budget ou tout entier gardé. La taille se lit par `octet_length`, qui ne
décompresse pas le HTML stocké (mesuré : 3 blocs lus contre 1 753 pour `length`).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Iterable, Optional

from psycopg.types.json import Jsonb

from . import app_ecrivains, app_elargi, objets_a_retirer
from ._conn import _connect

# Ce qu'une LISTE rend : de quoi dessiner une carte, jamais le HTML (une app pèse
# des dizaines de Ko ; la liste d'une org en servait sinon des centaines).
_CARTE = ("id, owner_type, owner_id, context_org_id, title, thumbnail, created_by, "
          "created_at, updated_by, edited_by, updated_at, archived_at")
# L'état vivant est-il une version publiée, sa note, et l'app passe-t-elle par un
# brouillon : de quoi dire au lecteur quelle version il ouvre. Jamais le brouillon
# lui-même (`db/app_versions.py`), réservé à ses éditeurs.
_VERSION = "drafts_enabled, published_at, version_note"
# Qui l'app PRÊTE, depuis quand, et si le prêt vaut pour le code VIVANT (`docs/apps.md`
# § Une app qui prête l'accès de quelqu'un). Le prêt vaut pour le code que la personne
# nommée a APPROUVÉ : `acts_as_manifest` est l'empreinte du manifeste qu'elle a prêté,
# remise à NULL (prêt SUSPENDU) dès qu'une autre personne écrit l'app — HTML, titre,
# vignette ou manifeste (`ecrire_sous_verrou`). L'empreinte est calculée par PostgreSQL
# (le texte d'un jsonb est canonique — clés ordonnées, espaces normalisés), au prêt comme
# à la lecture : une liste dit l'état d'un prêt sans lire ni manifeste ni HTML.


def _empreinte(expr: str) -> str:
    """L'empreinte SQL du manifeste `expr` (un jsonb) : sha256 de son texte en UTF-8, en
    hexadécimal. Le seul endroit où elle s'écrit."""
    return f"encode(sha256(convert_to(({expr})::text, 'UTF8')), 'hex')"


def _pret(prefixe: str = "") -> str:
    p = prefixe
    return (f"{p}acts_as, {p}acts_as_at, ({p}acts_as IS NOT NULL AND "
            f"{p}acts_as_manifest = {_empreinte(p + 'manifest')}) AS acts_as_current")


_PRET = _pret()
# Le même, pour les listes (`a.` devant chaque colonne).
_PRET_A = _pret("a.")
# L'arbre d'une app en plusieurs fichiers (`db/app_arbres.py`) et son empreinte, qui
# entre dans son `rev` : renommer ou recouper ses fichiers ne change pas le HTML
# assemblé, mais change l'app. NULL = une app d'un seul fichier.
_ARBRE = ("tree_id, (SELECT t.sha256 FROM app_trees t WHERE t.id = apps.tree_id) "
          "AS tree_sha")
# `acts_as_off` (le prêt coupé exprès) : l'app entière seule, jamais une liste.
_TOUT = (_CARTE + ", manifest, html, " + _VERSION + ", " + _PRET + ", acts_as_off, "
         + app_ecrivains.LUS + ", "
         + _ARBRE)
# Les révisions ORDINAIRES gardées par app ; les versions publiées, à part.
MAX_REVISIONS = 50
MAX_PUBLISHED = 200
# Le poids des révisions d'une app (HTML brut, toutes sortes), au plus ; et ce que le
# budget ne touche jamais : les plus récentes de chaque sorte.
BUDGET_REVISIONS = 100 * 1024 * 1024
PLANCHER_ORDINAIRES = 10
PLANCHER_PUBLIEES = 20


class AppConflict(Exception):
    """L'app a changé depuis la lecture de l'appelant : rien n'a été écrit."""

    def __init__(self, current_rev: str):
        super().__init__(current_rev)
        self.current_rev = current_rev


class PretChange(Exception):
    """Ce sur quoi un prêt a été jugé (`set_acts_as`, `juge`) a changé avant son
    écriture : rien n'a été écrit, l'appelant rejuge."""


def app_rev(title: str, manifest: Any, html: str, thumbnail: Any) -> str:
    """L'ETag d'un état d'app — stable pour un même contenu, quel que soit l'ordre
    des clés JSON."""
    h = hashlib.md5()
    for part in (title, json.dumps(manifest, sort_keys=True), html,
                 json.dumps(thumbnail, sort_keys=True)):
        h.update((part or "").encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:16]


def _html_du_rev(html: Optional[str], tree_sha: Optional[str]) -> str:
    """Ce que le `rev` lit du contenu : le HTML, et pour une app en plusieurs fichiers
    l'empreinte de son arbre en plus. Sans arbre, le HTML seul — le `rev` d'une app
    d'un seul fichier est celui d'avant, à l'octet près."""
    return (html or "") if not tree_sha else f"{html or ''}\x00tree:{tree_sha}"


def rev_de(row: dict) -> str:
    """Le `rev` d'une ligne d'app (titre, manifeste, HTML, vignette, arbre)."""
    return app_rev(row["title"], row["manifest"], _html_du_rev(row["html"], row.get("tree_sha")),
                   row["thumbnail"])


def with_rev(row: Optional[dict]) -> Optional[dict]:
    if row is None or "html" not in row:
        return row
    return {**row, "rev": rev_de(row)}


def create(owner: tuple[str, str], context_org_id: Optional[int], *, title: str,
           manifest: dict, html: str, thumbnail: Optional[dict], by: str,
           project_id: Optional[int] = None) -> dict:
    """Une app neuve, à `owner`, créée dans l'org `context_org_id` — et rangée dans
    `project_id` s'il est donné, dans la même transaction."""
    with _connect() as conn:
        row = conn.execute(
            f"INSERT INTO apps (owner_type, owner_id, context_org_id, title, manifest, html, "
            f"thumbnail, created_by, updated_by, edited_by, manifest_by, html_by, writers_at) "
            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW()) "
            f"RETURNING {_TOUT}",
            (owner[0], str(owner[1]), context_org_id, title, Jsonb(manifest), html,
             Jsonb(thumbnail) if thumbnail is not None else None, by, by, by, by, by),
        ).fetchone()
        if project_id is not None:
            conn.execute("INSERT INTO app_projects (app_id, project_id, filed_by) "
                         "VALUES (%s, %s, %s)", (row["id"], project_id, by))
        apprendre_les_images(conn, row, html, manifest)
    return with_rev(row)


def apprendre_les_images(conn, app: dict, html: Optional[str],
                         manifest: Optional[dict]) -> None:
    """Les adresses que le HTML et le manifeste ENREGISTRÉS d'une app font connaître
    (`oto_mcp/images_connues.py`), posées au registre dans la transaction de
    l'écriture et rattachées à l'org de l'app (`app` : sa ligne, propriétaire compris).
    Toute écriture d'app passe ici : création, `ecrire_sous_verrou` (mise à jour,
    patch, restauration, publication) et le brouillon (`app_versions.write_draft`) — un
    brouillon s'ouvre aussi. Lot éteint : rien."""
    from .. import images_connues as ic
    from . import images_connues as reg
    if not ic.arme():
        return
    texte_du_manifeste = json.dumps(manifest, ensure_ascii=False) if manifest else None
    urls = ic.urls_du_texte(html, texte_du_manifeste)
    if urls:
        ic.retenir_avec(conn, urls, "app", reg.org_d_une_app(app))


def get(app_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(f"SELECT {_TOUT} FROM apps WHERE id = %s", (app_id,)).fetchone()
    return with_rev(row)


def get_for_call(app_id: int) -> Optional[dict]:
    """L'app SANS son HTML — ce qu'un appel d'app ouverte relit à chaque fois
    (`capabilities/apps_appel.py`) : le manifeste, le projet, l'auteur. Le HTML
    (jusqu'à 5 000 000 de caractères, `MAX_HTML`) n'est servi qu'à l'ouverture
    (`op=get`)."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_CARTE}, manifest, {_PRET} FROM apps WHERE id = %s", (app_id,)).fetchone()


def carte(app_id: int) -> Optional[dict]:
    """La CARTE d'une app (titre, propriétaire, archivage), sans manifeste ni HTML : ce
    que relit une liste qui la nomme sans l'ouvrir (les favoris d'une org,
    `capabilities/orgs/favoris.py`). None = l'app n'existe pas."""
    with _connect() as conn:
        return conn.execute(f"SELECT {_CARTE} FROM apps WHERE id = %s", (app_id,)).fetchone()


def _archives(archived: bool) -> str:
    return "a.archived_at IS NOT NULL" if archived else "a.archived_at IS NULL"


def list_for_projects(project_ids: Iterable[int], *, archived: bool = False) -> list[dict]:
    """Les apps RANGÉES dans les projets donnés, cartes seules, les plus récemment
    changées d'abord. Ranger ne donne aucun accès : l'appelant filtre ce qu'il lit."""
    ids = sorted({int(p) for p in project_ids})
    if not ids:
        return []
    with _connect() as conn:
        return conn.execute(
            f"SELECT DISTINCT {', '.join('a.' + c.strip() for c in _CARTE.split(','))}, "
            f"{_PRET_A} FROM apps a JOIN app_projects f ON f.app_id = a.id "
            f"WHERE f.project_id = ANY(%s) AND {_archives(archived)} "
            "ORDER BY a.updated_at DESC, a.id DESC",
            (ids,),
        ).fetchall()


def list_for_owners(owners: list[tuple[str, str]], *, archived: Optional[bool] = False,
                    createur: Optional[tuple[str, int, bool]] = None) -> list[dict]:
    """Les apps POSSÉDÉES par `owners` (paires collectives : org, équipes), plus — avec
    `createur` (`ownership.mes_objets_ici`) — les apps PERSO de `sub` créées dans cette
    org (et, dans son org perso, celles sans org de création). `archived=None` : toutes."""
    clauses, params = [], []
    if owners:
        clauses.append("(a.owner_type, a.owner_id) IN (SELECT * FROM unnest(%s::text[], %s::text[]))")
        params += [[o[0] for o in owners], [str(o[1]) for o in owners]]
    if createur is not None:
        csub, corg, sans_org = createur
        clauses.append("(a.owner_type = 'user' AND a.owner_id = %s AND (a.context_org_id = %s"
                       + (" OR a.context_org_id IS NULL" if sans_org else "") + "))")
        params += [csub, corg]
    if not clauses:
        return []
    arch = "" if archived is None else f" AND {_archives(archived)}"
    with _connect() as conn:
        return conn.execute(
            f"SELECT {', '.join('a.' + c.strip() for c in _CARTE.split(','))}, {_PRET_A} "
            f"FROM apps a WHERE ({' OR '.join(clauses)}){arch} "
            "ORDER BY a.updated_at DESC, a.id DESC",
            tuple(params),
        ).fetchall()


def list_granted_to(principals: list[tuple[str, str]], *, archived: bool = False) -> list[dict]:
    """Les apps PARTAGÉES à l'un des `principals` (partage vivant), cartes seules, avec
    la meilleure permission (`permission` : `write` > `read`)."""
    from ._partage_vivant import PARTAGE_VIVANT_G

    if not principals:
        return []
    with _connect() as conn:
        cols = ', '.join('a.' + c.strip() for c in _CARTE.split(','))
        return conn.execute(
            f"SELECT {cols}, {_PRET_A}, max(g.permission) AS permission "
            "FROM resource_grants g JOIN apps a ON a.id::text = g.resource_id "
            f"WHERE g.resource_type = 'app' AND {PARTAGE_VIVANT_G} "
            "AND (g.principal_type, g.principal_id) IN "
            "(SELECT * FROM unnest(%s::text[], %s::text[])) "
            f"AND {_archives(archived)} GROUP BY a.id ORDER BY a.updated_at DESC, a.id DESC",
            ([p[0] for p in principals], [str(p[1]) for p in principals]),
        ).fetchall()


#: Le rang d'un rôle de partage d'app, pour dire le plus fort d'une org (`visibilites`) :
#: View < Use < Edit/Manage. `manager` se dit `editor` à l'écran des apps.
_RANG_DU_ROLE_SQL = ("CASE role WHEN 'viewer' THEN 1 WHEN 'contributor' THEN 2 "
                     "WHEN 'editor' THEN 3 WHEN 'manager' THEN 3 END")
_ROLE_DU_RANG = {1: "viewer", 2: "contributor", 3: "editor"}


def visibilites(orgs: dict[int, Optional[int]]) -> dict[int, dict]:
    """Qui VOIT chacune des apps, au-delà de son propriétaire : `{"org":
    "editor"|"contributor"|"viewer"|None, "people": n}` — le rôle du partage VIVANT à l'org OÙ VIT
    l'app (`orgs` : id de l'app → son org, `apps_manifeste.org_de_l_app`), et le nombre
    de personnes ou d'équipes nommées. Un partage à une AUTRE org ne compte pas : il
    n'est pas « toute l'org », et le dire en révélerait l'existence. La forme des agents
    (`runner_triggers.visibilites_d_agents`) : l'écran des apps dit « Vous seul » d'une
    app que personne d'autre ne voit, comme les tableaux et les agents. UNE requête pour
    toute une liste ; une app sans partage vaut `{"org": None, "people": 0}`. Le rôle
    se lit par son RANG (`_RANG_DU_ROLE`), pas par la projection `permission` : un
    partage Use (`contributor`) projette `read` comme un `viewer`, et l'écran doit les
    distinguer. `manager` se dit `editor`, comme avant."""
    from ._partage_vivant import PARTAGE_VIVANT

    out = {int(i): {"org": None, "people": 0} for i in orgs}
    if not out:
        return out
    ids = [str(i) for i in out]
    with _connect() as conn:
        rows = conn.execute(
            "SELECT resource_id, "
            f"  max({_RANG_DU_ROLE_SQL}) FILTER (WHERE principal_type = 'org' "
            "                            AND principal_id = o.org) AS org, "
            "  count(*) FILTER (WHERE principal_type <> 'org') AS people "
            "FROM resource_grants JOIN unnest(%s::text[], %s::text[]) AS o(id, org) "
            "  ON o.id = resource_id "
            f"WHERE resource_type = 'app' AND {PARTAGE_VIVANT} GROUP BY resource_id",
            (ids, [None if orgs[int(i)] is None else str(orgs[int(i)]) for i in ids]),
        ).fetchall()
    for r in rows:
        out[int(r["resource_id"])] = {
            "org": _ROLE_DU_RANG.get(r["org"]),
            "people": int(r["people"] or 0)}
    return out


def list_all() -> list[dict]:
    with _connect() as conn:
        return conn.execute(f"SELECT {_CARTE} FROM apps ORDER BY id").fetchall()


def owner(app_id: int) -> Optional[dict]:
    with _connect() as conn:
        return conn.execute(
            "SELECT owner_type, owner_id, context_org_id FROM apps WHERE id = %s",
            (app_id,)).fetchone()


def reparent(app_id: int, owner_type: str, owner_id: str,
             context_org_id: Optional[int] = None) -> None:
    """Change le propriétaire ; `context_org_id` (donné pour un propriétaire personne)
    dit dans quelle org l'app vit désormais. Les fichiers joints par elle aux lignes d'un
    tableau d'une autre org restent à ce tableau, et ne la désignent plus."""
    from .datastore_ns import org_ou_vit_sql, oublier_le_rangement_d_ailleurs
    with _connect() as conn, conn.transaction():
        conn.execute("UPDATE apps SET owner_type = %s, owner_id = %s, "
                     "context_org_id = COALESCE(%s, context_org_id) WHERE id = %s",
                     (owner_type, str(owner_id), context_org_id, app_id))
        oublier_le_rangement_d_ailleurs(conn, "apps", app_id)
        conn.execute("UPDATE app_row_files f SET app_id = NULL FROM apps a WHERE a.id = %s "
                     f"AND f.app_id = a.id AND f.org_id IS DISTINCT FROM {org_ou_vit_sql('a')}",
                     (app_id,))


def projects_of(app_ids: Iterable[int]) -> dict[int, list[int]]:
    """`{app_id: [project_id, …]}` — où chaque app est rangée."""
    ids = sorted({int(a) for a in app_ids})
    if not ids:
        return {}
    with _connect() as conn:
        rows = conn.execute(
            "SELECT app_id, project_id FROM app_projects WHERE app_id = ANY(%s) "
            "ORDER BY filed_at", (ids,)).fetchall()
    out: dict[int, list[int]] = {i: [] for i in ids}
    for r in rows:
        out[int(r["app_id"])].append(int(r["project_id"]))
    return out


def file(app_id: int, project_id: int, by: str) -> None:
    with _connect() as conn:
        conn.execute("INSERT INTO app_projects (app_id, project_id, filed_by) "
                     "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (app_id, project_id, by))


def unfile(app_id: int, project_id: int) -> bool:
    with _connect() as conn:
        return conn.execute("DELETE FROM app_projects WHERE app_id = %s AND project_id = %s",
                            (app_id, project_id)).rowcount > 0


def update(app_id: int, *, by: str, edited_by: Optional[str] = None,
           expected_rev: Optional[str] = None,
           title: Optional[str] = None, manifest: Optional[dict] = None,
           html: Optional[str] = None, thumbnail: Any = ...,
           published: bool = False, note: Optional[str] = None,
           fichiers: Any = ...,
           noms: Optional[app_ecrivains.Noms] = None,
           html_entier: bool = False, approuve: bool = True) -> Optional[dict]:
    """Change les champs donnés (`thumbnail=None` l'efface ; omis, il reste). Écrit
    l'état précédent dans `app_revisions` d'abord. `None` = app inconnue.
    `fichiers` : l'arbre d'une app en plusieurs fichiers (`[(chemin, contenu)]`, dont
    `html` est l'assemblage), `None` pour revenir à un seul fichier ; omis, un `html`
    écrit sans son arbre fait aussi de l'app une app d'un seul fichier.
    `published` : l'état écrit est une version publiée (`op=restore`), avec `note`.
    `by` devient l'auteur de l'app ; `edited_by` (défaut : `by`) dit qui a écrit.
    `approuve` : `ecrire_sous_verrou`.
    `noms` : ceux du contenu qu'une restauration remet ; `html_entier` : `html` est envoyé
    entier, pas retouché (`app_ecrivains`)."""
    with _connect() as conn:
        prior = conn.execute(
            f"SELECT {_TOUT} FROM apps WHERE id = %s FOR UPDATE", (app_id,)).fetchone()
        if prior is None:
            return None
        current = rev_de(prior)
        if expected_rev is not None and expected_rev != current:
            raise AppConflict(current)
        arbre: Any = ...
        if fichiers is not ...:
            arbre = None if fichiers is None else _poser_l_arbre(conn, app_id, fichiers, html)
        row = ecrire_sous_verrou(conn, prior, by=by, edited_by=edited_by, title=title,
                                 manifest=manifest,
                                 html=html, thumbnail=thumbnail, published=published,
                                 note=note, arbre=arbre, noms=noms, html_entier=html_entier,
                                 approuve=approuve)
    return with_rev(row)


def _poser_l_arbre(conn, app_id: int, fichiers: list[tuple[str, str]],
                   html: Optional[str]) -> int:
    """Stocke l'arbre que l'écriture pose. L'invariant se tient ICI : le HTML écrit est
    l'assemblage de l'arbre, à l'octet près — jamais un arbre qui dirait autre chose
    que ce que l'app sert."""
    from . import app_arbres
    if html is None or "".join(c for _, c in fichiers) != html:
        raise ValueError("le HTML écrit n'est pas l'assemblage de l'arbre")
    return app_arbres.stocker(conn, app_id, fichiers)


def ecrire_sous_verrou(conn, prior: dict, *, by: str, edited_by: Optional[str] = None,
                       title: Optional[str] = None,
                       manifest: Optional[dict] = None, html: Optional[str] = None,
                       thumbnail: Any = ..., published: bool = False,
                       note: Optional[str] = None, extra_sets: Iterable[str] = (),
                       arbre: Any = ...,
                       noms: Optional[app_ecrivains.Noms] = None,
                       html_entier: bool = False, approuve: bool = True) -> dict:
    """Le cœur d'une écriture de l'état vivant, sur la ligne `prior` déjà verrouillée
    (`FOR UPDATE`) par l'appelant : garde l'état remplacé dans `app_revisions` (avec sa
    marque de version publiée et sa note), purge, écrit. Partagé par `update` et la
    publication d'un brouillon (`db/app_versions.publish`), qui le fait dans SA
    transaction. Changer le manifeste ou le HTML sans publier fait de l'état vivant
    une écriture ordinaire : il perd sa marque de version publiée.

    `arbre` : l'id de l'arbre que l'état écrit nomme (`db/app_arbres.py`), `None` = un
    seul fichier ; omis, un `html` écrit sans arbre le remet à `None` — un HTML et un
    arbre qui ne diraient pas la même chose ne coexistent jamais. Une révision d'une app
    en plusieurs fichiers garde son arbre, pas une copie du HTML (`html` vide).

    La révision ne garde la marque de version publiée que si cette écriture REMPLACE
    la version (manifeste, HTML, ou une publication) : changer la carte d'une version
    publiée la garde vivante, et en ferait sinon une deuxième copie épinglée.

    `noms` : de qui vient le contenu écrit, quand ce n'est pas de qui l'écrit (un
    brouillon publié, une version restaurée) ; omis, `app_ecrivains.apres`.

    `approuve` : faux (un jeton d'API), la personne dont l'app prête l'accès n'approuve pas
    en l'écrivant un manifeste qui ouvre davantage (`app_elargi`) : le prêt est suspendu."""
    app_id = prior["id"]
    avant = app_ecrivains.connus(prior, conn)
    if noms is None:
        noms = app_ecrivains.apres(avant, prior, edited_by or by, manifest, html, html_entier)
    remplace = published or manifest is not None or html is not None
    if html is not None and arbre is ...:
        arbre = None
    arbre_d_avant = prior.get("tree_id")
    conn.execute(
        "INSERT INTO app_revisions (app_id, title, manifest, html, thumbnail, edited_by, "
        "author, published_at, note, saved_at, tree_id, manifest_by, html_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (app_id, prior["title"], Jsonb(prior["manifest"]),
         "" if arbre_d_avant else prior["html"],
         Jsonb(prior["thumbnail"]) if prior["thumbnail"] is not None else None,
         prior.get("edited_by") or prior["updated_by"], prior["updated_by"],
         prior.get("published_at") if remplace else None,
         prior.get("version_note") if remplace else None, prior.get("updated_at"),
         arbre_d_avant, *avant),
    )
    # Deux bornes : les révisions ordinaires, puis les versions publiées — jamais l'une
    # ne pousse l'autre dehors.
    for publiees, garde in (("IS NULL", MAX_REVISIONS), ("IS NOT NULL", MAX_PUBLISHED)):
        conn.execute(
            f"DELETE FROM app_revisions WHERE app_id = %s AND published_at {publiees} "
            "AND id NOT IN (SELECT id FROM app_revisions WHERE app_id = %s "
            f"AND published_at {publiees} ORDER BY id DESC LIMIT %s)",
            (app_id, app_id, garde),
        )
    _purger_au_budget(conn, app_id)
    # `by` = l'AUTEUR, dont les droits bornent l'app ; `edited_by` = qui a écrit son
    # code. Un éditeur qui n'atteint pas tous les tableaux de l'app écrit sans en devenir
    # l'auteur (`capabilities/apps.py::_auteur_garde`) : les deux diffèrent alors, et
    # chaque geste de l'app demande l'accord du lecteur (`apps_appel.accord_exige`).
    # Une écriture qui ne remplace ni le manifeste ni le HTML (titre, vignette) ne
    # reprend jamais à son nom le code d'un autre :
    # - si elle change l'auteur (un éditeur qui atteint tout renomme l'app), `edited_by`
    #   garde qui a écrit le code servi — sinon il l'effacerait, et `accord_exige`
    #   tomberait sur un HTML que le nouvel auteur n'a pas écrit ;
    # - si une autre personne que l'auteur la fait, elle est notée comme écrivain (par
    #   prudence : l'accord est exigé, l'auteur est prévenu) ;
    # - l'auteur en place qui ne change que la carte laisse `edited_by` tel quel.
    sets = ["updated_at = NOW()", app_ecrivains.POSES, "updated_by = %s", *extra_sets]
    params: list = [*noms, by]
    ecrivain = edited_by or by
    if remplace:
        sets.append("edited_by = %s")
        params.append(ecrivain)
    elif by != prior["updated_by"]:
        sets.append("edited_by = %s")
        params.append(prior.get("edited_by") or prior["updated_by"])
    elif ecrivain != by:
        sets.append("edited_by = %s")
        params.append(ecrivain)
    if title is not None:
        sets.append("title = %s")
        params.append(title)
    if manifest is not None:
        sets.append("manifest = %s")
        params.append(Jsonb(manifest))
    if html is not None:
        sets.append("html = %s")
        params.append(html)
    if thumbnail is not ...:
        sets.append("thumbnail = %s")
        params.append(Jsonb(thumbnail) if thumbnail is not None else None)
    if arbre is not ...:
        sets.append("tree_id = %s")
        params.append(arbre)
    if prior["acts_as"]:
        if prior["acts_as"] != (edited_by or by) or (
                not approuve and manifest is not None
                and app_elargi.elargit(prior["manifest"], manifest)):
            # Le prêt vaut pour le code que la personne nommée a approuvé : toute écriture
            # par quelqu'un d'autre le SUSPEND, jusqu'à ce qu'elle prête à nouveau, sur la
            # version qu'elle a lue (`op=act_as`, `expected_rev`). Jugé sur qui ÉCRIT
            # (`edited_by`), jamais sur l'auteur gardé : un éditeur sans les tableaux
            # écrit sous l'auteur d'avant, qui peut être la personne nommée. Par elle, mais
            # sous un jeton, un manifeste ÉLARGI le suspend aussi.
            sets.append("acts_as_manifest = NULL")
        elif manifest is not None:
            # Réécrit par elle, le prêt la suit — s'il valait encore : sa propre écriture
            # n'approuve pas ce qu'une autre personne a changé avant elle (comparé à
            # l'ANCIEN manifeste, dans le même UPDATE).
            sets.append(f"acts_as_manifest = CASE WHEN acts_as_manifest = "
                        f"{_empreinte('manifest')} THEN {_empreinte('%s::jsonb')} "
                        "ELSE acts_as_manifest END")
            params.append(Jsonb(manifest))
    if published:
        sets += ["published_at = NOW()", "version_note = %s"]
        params.append(note)
    elif manifest is not None or html is not None:
        sets += ["published_at = NULL", "version_note = NULL"]
    if manifest is not None or html is not None:
        apprendre_les_images(conn, prior, html, manifest)
    row = conn.execute(
        f"UPDATE apps SET {', '.join(sets)} WHERE id = %s RETURNING {_TOUT}",
        (*params, app_id),
    ).fetchone()
    from . import app_arbres
    app_arbres.ramasser(conn, app_id)
    return row


# Le poids cumulé du plus récent au plus ancien, et le rang de chaque révision dans sa
# sorte : tombe ce qui dépasse le budget hors des planchers. `octet_length` : la taille
# brute sans décompresser (un `length` lirait chaque HTML stocké).
# Une révision d'une app en PLUSIEURS FICHIERS n'a pas de HTML (`html` vide) : elle pèse
# les contenus qu'elle est la plus RÉCENTE à citer (`_OCTETS_NEUFS`) — ce que la base
# garde de plus pour elle, un contenu partagé par dix versions comptant une fois. Le
# budget borne ainsi les octets réellement stockés, pas la taille assemblée : sinon une
# app découpée perdrait son historique aussi vite qu'avant, pour des versions qui ne
# coûtent presque rien. Une révision d'un seul fichier pèse son HTML, comme avant.
_OCTETS_NEUFS = (
    "SELECT id, SUM(size) AS octets FROM ("
    "  SELECT r2.id, b.size, "
    "         ROW_NUMBER() OVER (PARTITION BY x.sha ORDER BY r2.id DESC) AS n "
    "  FROM app_revisions r2 JOIN app_trees t ON t.id = r2.tree_id "
    "  CROSS JOIN LATERAL unnest(t.blobs) AS x(sha) "
    "  JOIN app_blobs b ON b.app_id = t.app_id AND b.sha256 = x.sha "
    "  WHERE r2.app_id = %s) u WHERE n = 1 GROUP BY id")
_AU_DELA_DU_BUDGET = (
    "SELECT id FROM (SELECT r.id, r.published_at IS NULL AS ordinaire, "
    "SUM(octet_length(r.html) + COALESCE(c.octets, 0)) "
    "OVER (ORDER BY r.id DESC ROWS UNBOUNDED PRECEDING) AS cumul, "
    "ROW_NUMBER() OVER (PARTITION BY r.published_at IS NULL ORDER BY r.id DESC) AS rang "
    f"FROM app_revisions r LEFT JOIN ({_OCTETS_NEUFS}) c ON c.id = r.id "
    "WHERE r.app_id = %s) r "
    "WHERE cumul > %s AND rang > CASE WHEN ordinaire THEN %s ELSE %s END")


def _purger_au_budget(conn, app_id: int) -> int:
    """Retire les révisions de `app_id` au-delà de `BUDGET_REVISIONS`, les plus anciennes
    d'abord, planchers gardés. Dans la transaction de l'appelant ; rend le nombre retiré."""
    return conn.execute(
        f"DELETE FROM app_revisions WHERE id IN ({_AU_DELA_DU_BUDGET})",
        (app_id, app_id, BUDGET_REVISIONS, PLANCHER_ORDINAIRES, PLANCHER_PUBLIEES),
    ).rowcount


# Ce qui, sur la ligne de l'app, décide d'un prêt (`set_acts_as`, `juge`) : sa version
# (`rev`), qui l'a écrite, qui la prête déjà, si le prêt est coupé, à qui elle est et où
# elle vit. Le reste (appartenances, partages, réglage d'org) se rejuge à chaque lecture.
_JUGE_DU_PRET = ("rev", "updated_by", "edited_by", "manifest_by", "html_by", "acts_as", "acts_as_current",
                 "acts_as_off", "owner_type", "owner_id", "context_org_id")


def set_acts_as(app_id: int, sub: Optional[str], expected_rev: Optional[str] = None,
                juge: Optional[dict] = None,
                pour: Optional[tuple[str, str]] = None, *,
                org_id: Optional[int] = None, a_tous: bool = False) -> Optional[dict]:
    """L'app prête les droits de `sub`, sur son manifeste VIVANT de cet instant (lu sous
    le verrou de la ligne : une écriture concurrente ne passe pas entre la lecture et
    l'empreinte) — ou plus rien (`sub=None`). `expected_rev` : la version que la personne
    a VUE ; une autre sous le verrou → `AppConflict`, rien n'est prêté (elle ne prête
    pas un manifeste qu'elle n'a pas lu). Ni révision ni `updated_by` : le contenu de
    l'app ne change pas. `None` = app inconnue. Le jugement (qui peut prêter, et quoi)
    est celui de la capacité (`capabilities/apps.py`, `op=act_as` ; `apps_pret.py`, au
    partage).

    `juge` = la ligne sur laquelle l'appelant a jugé (ou les seules colonnes qui ont
    compté) : relue ICI sous le verrou de la ligne, elle doit être la même sur ce qui
    décide du prêt (`_JUGE_DU_PRET`), sinon `PretChange` et rien n'est écrit. C'est ce
    qui fait de la décision et de l'écriture UNE transaction — `apps_verrou`, lui, ne
    tient rien quand l'instance n'exige pas le standard de sécurité.

    Ne plus prêter (`sub=None`) COUPE le prêt (`acts_as_off`), même si personne ne
    prêtait : un partage ne le rallume pas. Prêter lève la coupure.

    `pour` = le seul partage que ce prêt sert (`(type, id)`, ou `("email", adresse)` en
    attente) : les autres, qui ne voyaient pas ces données, restent sans elles. Omis en
    prêtant : l'app les montre à tous ceux à qui elle est partagée, sauf à qui, hors de
    l'organisation `org_id`, a été partagé SANS elles — `a_tous` les leur ouvre aussi."""
    with _connect() as conn, conn.transaction():
        prior = with_rev(conn.execute(
            f"SELECT {_TOUT} FROM apps WHERE id = %s FOR UPDATE", (app_id,)).fetchone())
        if prior is None:
            return None
        if expected_rev is not None and prior["rev"] != expected_rev:
            raise AppConflict(prior["rev"])
        if juge is not None and any(prior[c] != juge[c] for c in _JUGE_DU_PRET if c in juge):
            raise PretChange()
        if sub is not None:
            _a_qui_sert_le_pret(conn, app_id, pour, org_id, a_tous)
        return with_rev(conn.execute(
            "UPDATE apps SET acts_as = %s, "
            "acts_as_manifest = CASE WHEN %s::text IS NULL THEN NULL "
            f"ELSE {_empreinte('manifest')} END, "
            "acts_as_at = CASE WHEN %s::text IS NULL THEN NULL ELSE NOW() END, "
            "acts_as_off = (%s::text IS NULL) "
            f"WHERE id = %s RETURNING {_TOUT}",
            (sub, sub, sub, sub, app_id)).fetchone())


# Un partage `g` à quelqu'un de l'organisation `%(org)s` : elle, une de ses équipes, un de
# ses membres. Tout le reste est dehors.
_DANS_L_ORG_G = (
    "((g.principal_type = 'org' AND g.principal_id = %(org)s::bigint::text) "
    " OR (g.principal_type = 'group' AND EXISTS (SELECT 1 FROM org_groups e "
    "     WHERE e.id::text = g.principal_id AND e.org_id = %(org)s::bigint)) "
    " OR (g.principal_type = 'user' AND EXISTS (SELECT 1 FROM org_members o "
    "     WHERE o.sub = g.principal_id AND o.org_id = %(org)s::bigint)))")


def _a_qui_sert_le_pret(conn, app_id: int, pour: Optional[tuple[str, str]],
                        org_id: Optional[int], a_tous: bool) -> None:
    """Marque les partages de l'app, faits et en attente, que le prêt posé ne sert pas.
    Sans `pour` : ceux de l'organisation perdent leur marque ; dehors, seulement `a_tous`."""
    if pour is not None:
        ptype, pid = pour[0], str(pour[1])
        conn.execute(
            "UPDATE resource_grants SET app_sans_pret = "
            "(principal_type, principal_id) IS DISTINCT FROM (%(t)s::text, %(p)s::text) "
            "WHERE resource_type = 'app' AND resource_id = %(app)s",
            {"t": ptype, "p": pid, "app": str(app_id)})
        conn.execute(
            "UPDATE org_invitations SET resource_sans_pret = "
            "NOT (%(t)s::text = 'email' AND lower(email) = lower(%(p)s::text)) "
            "WHERE resource_kind = 'app' AND resource_id = %(app)s AND accepted_at IS NULL",
            {"t": ptype, "p": pid, "app": str(app_id)})
        return
    conn.execute(
        "UPDATE resource_grants g SET app_sans_pret = NULL "
        "WHERE g.resource_type = 'app' AND g.resource_id = %(app)s AND g.app_sans_pret "
        f"AND (%(tous)s OR {_DANS_L_ORG_G})",
        {"app": str(app_id), "org": org_id, "tous": a_tous})
    if a_tous:
        conn.execute(
            "UPDATE org_invitations SET resource_sans_pret = NULL WHERE resource_kind = 'app' "
            "AND resource_id = %s AND accepted_at IS NULL", (str(app_id),))


def prives_du_pret(app_id: int, org_id: Optional[int], preteur: Optional[str]) -> int:
    """Combien de personnes HORS de l'organisation tiennent l'app par les seuls partages
    faits SANS ses données, adresses en attente comprises : celles que `a_tous` servirait."""
    from ..org_store.invitations import _PENDING
    from ._partage_vivant import PARTAGE_VIVANT_G
    with _connect() as conn:
        row = conn.execute(
            "WITH p AS (SELECT g.principal_type AS t, g.principal_id AS i, "
            "    g.app_sans_pret IS TRUE AS sans FROM resource_grants g "
            f"  WHERE g.resource_type = 'app' AND g.resource_id = %(app)s AND {PARTAGE_VIVANT_G}), "
            "gens AS ("
            "  SELECT i AS sub, sans FROM p WHERE t = 'user' "
            "  UNION ALL SELECT m.sub, sans FROM p JOIN org_members m "
            "    ON t = 'org' AND m.org_id::text = i "
            "  UNION ALL SELECT m.sub, sans FROM p JOIN org_group_members m "
            "    ON t = 'group' AND m.group_id::text = i), "
            "prives AS (SELECT sub FROM gens WHERE sub IS DISTINCT FROM %(preteur)s "
            "  GROUP BY sub HAVING bool_and(sans)) "
            "SELECT (SELECT COUNT(*) FROM prives WHERE NOT EXISTS (SELECT 1 FROM org_members o "
            "    WHERE o.org_id = %(org)s::bigint AND o.sub = prives.sub)) "
            "  + (SELECT COUNT(DISTINCT lower(email)) FROM org_invitations "
            "     WHERE resource_kind = 'app' AND resource_id = %(app)s "
            f"    AND resource_sans_pret AND {_PENDING}) AS n",
            {"app": str(app_id), "org": org_id, "preteur": preteur}).fetchone()
    return int(row["n"])


def servis_par_le_pret(app_id: int, org_id: Optional[int], preteur: str) -> dict:
    """Combien de personnes lisent par ce que l'app prête, `preteur` non compté :
    `{people, outside}`, `outside` = hors de l'org de l'app. Ses propriétaires et les
    partages vivants, équipes et organisations dépliées ; un partage fait sans les données
    ne compte pas."""
    from ._partage_vivant import PARTAGE_VIVANT_G
    with _connect() as conn:
        row = conn.execute(
            "WITH tenants AS ("
            "  SELECT owner_type AS t, owner_id::text AS i FROM apps WHERE id = %(app)s "
            "  UNION SELECT g.principal_type, g.principal_id FROM resource_grants g "
            "  WHERE g.resource_type = 'app' AND g.resource_id = %(app)s::text "
            f"   AND g.app_sans_pret IS NOT TRUE AND {PARTAGE_VIVANT_G}), "
            "gens AS ("
            "  SELECT i AS sub FROM tenants WHERE t = 'user' "
            "  UNION SELECT m.sub FROM tenants JOIN org_members m "
            "    ON t = 'org' AND m.org_id::text = i "
            "  UNION SELECT m.sub FROM tenants JOIN org_group_members m "
            "    ON t = 'group' AND m.group_id::text = i) "
            "SELECT COUNT(*) AS people, COUNT(*) FILTER (WHERE NOT EXISTS ("
            "  SELECT 1 FROM org_members o WHERE o.org_id = %(org)s AND o.sub = gens.sub)) "
            "  AS outside FROM gens WHERE sub <> %(preteur)s",
            {"app": int(app_id), "org": org_id, "preteur": preteur}).fetchone()
    return {"people": int(row["people"]), "outside": int(row["outside"])}


def partage_sert_le_pret(app_id: int, principal_type: str, principal_id: str) -> bool:
    """Le partage vivant de ce principal montre-t-il ce que l'app prête ?"""
    partages = app_shares_of(str(app_id), [(principal_type, str(principal_id))])
    return any(not g["app_sans_pret"] for g in partages)


def apps_act_as_de_l_org(org_id: int) -> Optional[bool]:
    """Le réglage d'une org : ses apps peuvent-elles prêter (`orgs.apps_act_as`).
    `None` = l'org n'a rien choisi (le défaut de l'instance s'applique, `apps_appel`)
    ou n'existe pas."""
    with _connect() as conn:
        row = conn.execute("SELECT apps_act_as AS v FROM orgs WHERE id = %s",
                           (int(org_id),)).fetchone()
    return None if row is None or row["v"] is None else bool(row["v"])


def poser_apps_act_as(org_id: int, valeur: Optional[bool]) -> bool:
    """Pose le réglage (`None` = revenir au défaut de l'instance). Faux si l'org n'existe pas."""
    with _connect() as conn:
        row = conn.execute("UPDATE orgs SET apps_act_as = %s WHERE id = %s RETURNING id",
                           (valeur, int(org_id))).fetchone()
    return row is not None


def set_archived(app_id: int, archived: bool) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "UPDATE apps SET archived_at = CASE WHEN %s THEN COALESCE(archived_at, NOW()) "
            f"ELSE NULL END WHERE id = %s RETURNING {_TOUT}",
            (archived, app_id),
        ).fetchone()
    return with_rev(row)


def revisions(app_id: int, limit: int = MAX_REVISIONS + MAX_PUBLISHED) -> list[dict]:
    """Les états antérieurs, du plus récent au plus ancien — sans leur HTML : les
    révisions ordinaires gardées ET les versions publiées, que la purge garde à part."""
    with _connect() as conn:
        return conn.execute(
            "SELECT id, app_id, title, edited_by, author, created_at, published_at, note, "
            "saved_at "
            "FROM app_revisions WHERE app_id = %s ORDER BY id DESC LIMIT %s",
            (app_id, limit),
        ).fetchall()


def revision(app_id: int, revision_id: int) -> Optional[dict]:
    """Un état antérieur, entier. `app_id` est dans la clause : la révision d'une
    autre app ne se restaure pas ici. Celle d'une app en plusieurs fichiers rend son
    HTML RÉASSEMBLÉ, et ses fichiers (`files`, `[(chemin, contenu)]`)."""
    from . import app_arbres
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, app_id, title, manifest, html, thumbnail, edited_by, author, "
            "created_at, published_at, note, saved_at, tree_id, manifest_by, html_by "
            "FROM app_revisions WHERE id = %s AND app_id = %s",
            (revision_id, app_id),
        ).fetchone()
        if row is None or not row.get("tree_id"):
            return row
        fichiers = app_arbres.fichiers(int(row["tree_id"]), conn)
    return {**row, "html": "".join(c for _, c in fichiers or []), "files": fichiers}


def project_owners(project_ids: Iterable[int]) -> dict[str, tuple[str, str]]:
    """`{project_id: (owner_type, owner_id)}` des projets VIVANTS donnés, en une
    requête — de quoi juger l'accès à tous d'un coup (`ownership.can_access_many`)."""
    ids = sorted({int(p) for p in project_ids})
    if not ids:
        return {}
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, owner_type, owner_id FROM projects WHERE id = ANY(%s) "
            "AND archived_at IS NULL",
            (ids,),
        ).fetchall()
    return {str(r["id"]): (r["owner_type"], str(r["owner_id"])) for r in rows}


# ── Gestes d'app : consentement du lecteur, et ce qu'une app lit des runs ────────

def consent_issue(app_id: int, sub: str, action: str, fingerprint: str,
                  token_hash: str, ttl_seconds: int) -> None:
    """Pose un consentement NEUF, non brûlé, valable `ttl_seconds`."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO app_consents (token_hash, app_id, sub, action, fingerprint, "
            "expires_at) VALUES (%s, %s, %s, %s, %s, now() + make_interval(secs => %s))",
            (token_hash, app_id, sub, action, fingerprint, ttl_seconds),
        )


def consent_burn(app_id: int, sub: str, action: str, fingerprint: str,
                 token_hash: str, geste_id: Optional[str]) -> Optional[int]:
    """Brûle le consentement s'il désigne EXACTEMENT ce geste (même app, lecteur,
    action, arguments), n'a pas servi et n'a pas expiré — en une écriture, de sorte que
    deux appels concurrents ne le brûlent pas deux fois. Rend son id, ou None."""
    with _connect() as conn:
        row = conn.execute(
            "UPDATE app_consents SET used_at = now(), geste_id = %s "
            "WHERE token_hash = %s AND app_id = %s AND sub = %s AND action = %s "
            "AND fingerprint = %s AND used_at IS NULL AND expires_at > now() "
            "RETURNING id",
            (geste_id, token_hash, app_id, sub, action, fingerprint),
        ).fetchone()
    return int(row["id"]) if row else None


def consent_job(consent_id: int, job_id: int) -> None:
    """Le travail qu'un consentement a lancé — le journal dit quel run vient de l'app."""
    with _connect() as conn:
        conn.execute("UPDATE app_consents SET job_id = %s WHERE id = %s",
                     (job_id, consent_id))


def agent_jobs(org_id: int, trigger_id: int, limit: int) -> list[dict]:
    """Les derniers travaux d'un agent, du plus récent au plus ancien : statut, dates,
    erreur, et QUI les a lancés (`sub`) — l'appelant décide ce qu'il en montre."""
    with _connect() as conn:
        return conn.execute(
            "SELECT id, status, run_id, sub, created_at, finished_at, last_error "
            "FROM runner_jobs WHERE org_id = %s "
            "AND payload->>'trigger_id' = %s ORDER BY id DESC LIMIT %s",
            (org_id, str(int(trigger_id)), limit),
        ).fetchall()


def job_of_org(org_id: int, job_id: int) -> Optional[dict]:
    """Un travail de l'org, avec l'agent dont il est un run (`trigger_id`, texte tel
    que posé par le serveur dans sa charge ; NULL hors agent) et qui l'a lancé."""
    with _connect() as conn:
        return conn.execute(
            "SELECT id, status, run_id, sub, created_at, finished_at, last_error, "
            "payload->>'trigger_id' AS trigger_id "
            "FROM runner_jobs WHERE id = %s AND org_id = %s",
            (job_id, org_id),
        ).fetchone()


_RECETTES_EN_VOL = (
    "SELECT COUNT(*)::int AS n FROM runner_jobs WHERE org_id = %s "
    "AND status IN ('pending', 'held', 'claimed') AND sub = %s "
    "AND payload->>'app_id' = %s AND payload->>'app_recipe' = %s")


def recipe_jobs_in_flight(org_id: int, app_id: int, alias: str, sub: str) -> int:
    """Les lancements d'une recette d'app par CE lecteur qui attendent ou tournent encore
    (`pending`, `held`, `claimed`) — un second clic ne double pas le run. Un AVIS, lu avant
    l'accord : ce qui fait foi est `enqueue_recipe_job`."""
    with _connect() as conn:
        row = conn.execute(_RECETTES_EN_VOL,
                           (org_id, sub, str(int(app_id)), alias)).fetchone()
    return int(row["n"]) if row else 0


def enqueue_recipe_job(org_id: int, app_id: int, alias: str, sub: str, payload: dict,
                       consent_id: int) -> Optional[int]:
    """Enfile le travail d'une recette d'app et le note sur son consentement, SI aucun
    autre lancement de cette recette par ce lecteur n'attend ni ne tourne — compte et
    insertion dans la même transaction, sous un verrou consultatif propre au (lecteur,
    app, recette) : deux accords brûlés au même instant n'enfilent qu'un travail. Rend son
    id, ou None sans rien enfiler."""
    from .runner_jobs import enqueue_job

    with _connect() as conn:
        with conn.transaction():
            # Le verrou dans une instruction À PART : le compte doit voir ce que la
            # transaction qui le tenait vient de valider.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                         (f"app_recipe:{int(app_id)}:{alias}:{sub}",))
            if conn.execute(_RECETTES_EN_VOL,
                            (org_id, sub, str(int(app_id)), alias)).fetchone()["n"]:
                return None
            job_id = int(enqueue_job(org_id, "start", payload=payload, sub=sub, conn=conn)["id"])
            conn.execute("UPDATE app_consents SET job_id = %s WHERE id = %s",
                         (job_id, consent_id))
    return job_id


def app_recipe_job(org_id: int, job_id: int) -> Optional[dict]:
    """Un travail de l'org lancé par une recette d'app : son app et son nom dans le
    manifeste (posés par le serveur à l'enfilage, `start_recipe`), qui l'a lancé, et
    ce que le worker a déclaré en le concluant (`result`, le reçu de la recette)."""
    with _connect() as conn:
        return conn.execute(
            "SELECT id, status, run_id, sub, created_at, finished_at, last_error, result, "
            "payload->>'app_id' AS app_id, payload->>'app_recipe' AS app_recipe "
            "FROM runner_jobs WHERE id = %s AND org_id = %s "
            "AND payload->>'app_recipe' IS NOT NULL",
            (job_id, org_id),
        ).fetchone()


def run_results(run_ids: Iterable[str], sub: str, org_id: int) -> dict[str, dict]:
    """`{run_id: {outcome, note}}` — ce que l'agent a conclu (`run_finish`), en une
    requête sur la clé primaire. Seulement les runs de `sub` dans `org_id` : un travail
    qui nomme un run ne donne pas à le lire."""
    ids = sorted({r for r in run_ids if r})
    if not ids:
        return {}
    with _connect() as conn:
        rows = conn.execute(
            "SELECT run_id, outcome, note FROM runs "
            "WHERE run_id = ANY(%s) AND sub = %s AND org_id = %s", (ids, sub, int(org_id))
        ).fetchall()
    return {r["run_id"]: {"outcome": r["outcome"], "note": r["note"]} for r in rows}


# ── Fichiers déposés dans une app ────────────────────────────────────────────

_FICHIER = "id, app_id, sub, s3_key, name, media_type, size, text_status, origin, created_at"


class StorageFull(Exception):
    """Le fichier ferait dépasser un plafond du lecteur : `scope` = `app` (dans cette
    app) ou `viewer` (toutes apps confondues). Rien n'a été inséré."""

    def __init__(self, scope: str):
        super().__init__(scope)
        self.scope = scope


def file_add(app_id: int, sub: str, s3_key: str, name: str, media_type: str,
             size: int, text: Optional[str] = None, text_status: Optional[str] = None,
             origin: str = "upload", *, max_app_bytes: int,
             max_viewer_bytes: int) -> dict:
    """Range un fichier, SOUS les plafonds de `sub` — compte et insertion dans la même
    transaction, sous un verrou consultatif propre au lecteur : deux dépôts concurrents
    ne passent pas tous deux sous la borne (le compte d'avant, dans la capacité, n'est
    qu'un avis précoce). Lève `StorageFull` sans rien insérer."""
    with _connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                     (f"app_files:{sub}",))
        tot = conn.execute(
            "SELECT COALESCE(sum(size) FILTER (WHERE app_id = %s), 0) AS app, "
            "COALESCE(sum(size), 0) AS tout FROM app_files "
            "WHERE sub = %s AND app_id IS NOT NULL", (app_id, sub)).fetchone()
        if int(tot["app"]) + size > max_app_bytes:
            raise StorageFull("app")
        if int(tot["tout"]) + size > max_viewer_bytes:
            raise StorageFull("viewer")
        return conn.execute(
            f"INSERT INTO app_files (app_id, sub, s3_key, name, media_type, size, text, "
            f"text_status, origin) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
            f"RETURNING {_FICHIER}",
            (app_id, sub, s3_key, name, media_type, size, text, text_status, origin),
        ).fetchone()


def files_text(file_ids: Iterable[int]) -> dict[int, Optional[str]]:
    """`{id: texte extrait au dépôt}` — lu à part : il peut peser des centaines de Ko."""
    ids = sorted({int(i) for i in file_ids})
    if not ids:
        return {}
    with _connect() as conn:
        rows = conn.execute("SELECT id, text FROM app_files WHERE id = ANY(%s)", (ids,)).fetchall()
    return {int(r["id"]): r["text"] for r in rows}


def bytes_of(app_id: int, sub: str) -> int:
    """Ce que `sub` garde dans l'app, en octets (la purge de 30 jours borne la fenêtre)."""
    with _connect() as conn:
        return int(conn.execute(
            "SELECT COALESCE(sum(size), 0) AS n FROM app_files WHERE app_id = %s AND sub = %s",
            (app_id, sub)).fetchone()["n"])


def bytes_of_viewer(sub: str) -> int:
    """Ce que `sub` garde dans TOUTES les apps, en octets (`app_files_sub_idx`)."""
    with _connect() as conn:
        return int(conn.execute(
            "SELECT COALESCE(sum(size), 0) AS n FROM app_files "
            "WHERE sub = %s AND app_id IS NOT NULL", (sub,)).fetchone()["n"])


def files_of(app_id: int, sub: str, limit: int) -> list[dict]:
    """Les fichiers que `sub` a déposés dans l'app, du plus récent au plus ancien."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_FICHIER} FROM app_files WHERE app_id = %s AND sub = %s "
            "ORDER BY id DESC LIMIT %s",
            (app_id, sub, limit),
        ).fetchall()


# Purgeable : plus vieux que la rétention, OU sans app (app supprimée : `ON DELETE SET
# NULL` laisse la ligne pour que son objet soit retiré, jamais orphelin).
_PURGEABLE = "(app_id IS NULL OR created_at < now() - make_interval(days => %s))"


def files_older_than(days: int, limit: int, pas_avant: datetime) -> list[dict]:
    """Les fichiers à purger — déposés il y a plus de `days` jours, ou dont l'app a été
    supprimée —, les plus anciens d'abord, `limit` au plus : de quoi purger par tranches
    sans charger la table. Ceux échus avant `pas_avant` (`objets_a_retirer.pas_avant`)
    restent."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT id, s3_key FROM app_files WHERE {_PURGEABLE} "
            "AND created_at + make_interval(days => %s) >= %s ORDER BY id LIMIT %s",
            (days, days, pas_avant, limit),
        ).fetchall()


def count_files_older_than(days: int, pas_avant: datetime) -> dict[str, int]:
    """`purgeables`, et `anciens` : ceux que `pas_avant` écarte."""
    with _connect() as conn:
        return dict(conn.execute(
            "SELECT count(*) FILTER (WHERE NOT ancien) AS purgeables, "
            "  count(*) FILTER (WHERE ancien) AS anciens FROM ("
            "  SELECT created_at + make_interval(days => %s) < %s AS ancien "
            f"  FROM app_files WHERE {_PURGEABLE}) f", (days, pas_avant, days)).fetchone())


def delete_files(file_ids: Iterable[int]) -> list[str]:
    """Supprime des fichiers et met leur objet dans la file de retrait ; rend les clés."""
    return objets_a_retirer.deplacer("app_files", sorted({int(i) for i in file_ids}), sub="sub")


def file_of(app_id: int, sub: str, file_id: int) -> Optional[dict]:
    """UN fichier de l'app, déposé par `sub` — None sinon (inconnu, d'une autre app ou
    d'un autre lecteur : la même réponse)."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_FICHIER} FROM app_files WHERE id = %s AND app_id = %s AND sub = %s",
            (file_id, app_id, sub),
        ).fetchone()


# ── Fichiers joints à une ligne de tableau ───────────────────────────────────

_FICHIER_DE_LIGNE = ("id, ns_id, row_id, app_id, uploaded_by, s3_key, name, media_type, "
                     "size, origin, created_at")


# Ce qu'un dépôt a pour écrire son objet, une fois sa ligne réservée.
RESERVATION = "1 hour"


# Le compte, s'il existe encore : tenu jusqu'à la fin de la transaction, pour que son
# effacement ne passe pas entre la lecture et l'écriture.
_COMPTE_VIVANT = "(SELECT sub FROM users WHERE sub = %s FOR KEY SHARE)"


def row_file_reserve(ns_id: int, row_id: str, org_id: int, app_id: int, by: str, s3_key: str,
                     name: str, media_type: str, size: int, origin: str = "upload", *,
                     max_row_files: int, max_table_bytes: int) -> dict:
    """Réserve la place d'un fichier sur une ligne AVANT d'écrire son objet : sa clé est
    en base quoi qu'il arrive ensuite, et il n'est servi à personne tant que
    `row_file_ready` n'a pas confirmé. SOUS les plafonds du tableau — compte et insertion
    dans la même transaction, sous un verrou consultatif propre au TABLEAU : deux dépôts
    concurrents ne passent pas tous deux sous la borne. Lève `StorageFull` (`row` : la
    ligne a déjà son nombre maximal de fichiers ; `table` : le tableau, ses octets) sans
    rien insérer. Le compte de `by` effacé entre-temps : le fichier est gardé, sans déposant."""
    with _connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                     (f"app_row_files:{ns_id}",))
        tot = conn.execute(
            "SELECT count(*) FILTER (WHERE row_id = %s) AS n, "
            "COALESCE(sum(size), 0) AS octets FROM app_row_files WHERE ns_id = %s",
            (row_id, ns_id)).fetchone()
        if int(tot["n"]) + 1 > max_row_files:
            raise StorageFull("row")
        if int(tot["octets"]) + size > max_table_bytes:
            raise StorageFull("table")
        return conn.execute(
            f"INSERT INTO app_row_files (ns_id, row_id, org_id, app_id, uploaded_by, s3_key, name, "
            f"media_type, size, origin, erase_after) "
            f"VALUES (%s, %s, %s, %s, {_COMPTE_VIVANT}, %s, %s, %s, %s, %s, "
            f"now() + interval '{RESERVATION}') "
            f"RETURNING {_FICHIER_DE_LIGNE}",
            (ns_id, row_id, org_id, app_id, by, s3_key, name, media_type, size, origin),
        ).fetchone()


def row_file_ready(file_id: int) -> Optional[dict]:
    """L'objet est écrit : le fichier réservé est servi. None si la réservation n'est plus
    là (retirée par la purge après son heure)."""
    with _connect() as conn:
        return conn.execute(
            f"UPDATE app_row_files SET erase_after = NULL WHERE id = %s "
            f"RETURNING {_FICHIER_DE_LIGNE}", (file_id,)).fetchone()


def row_files_bytes(ns_id: int) -> int:
    """Ce que le tableau garde en fichiers joints, en octets (avis avant tout octet)."""
    with _connect() as conn:
        return int(conn.execute(
            "SELECT COALESCE(sum(size), 0) AS n FROM app_row_files WHERE ns_id = %s",
            (ns_id,)).fetchone()["n"])


def row_files_count(ns_id: int, row_id: str) -> int:
    with _connect() as conn:
        return int(conn.execute(
            "SELECT count(*) AS n FROM app_row_files WHERE ns_id = %s AND row_id = %s",
            (ns_id, row_id)).fetchone()["n"])


def row_files_of(ns_id: int, row_id: str, limit: int) -> list[dict]:
    """Les fichiers joints à la ligne, du plus récent au plus ancien."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_FICHIER_DE_LIGNE} FROM app_row_files WHERE ns_id = %s AND row_id = %s "
            "AND erase_after IS NULL ORDER BY id DESC LIMIT %s",
            (ns_id, row_id, limit),
        ).fetchall()


def row_file_of(ns_id: int, row_id: str, file_id: int) -> Optional[dict]:
    """UN fichier joint à CETTE ligne — None sinon (inconnu, ou d'une autre ligne : la
    même réponse)."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_FICHIER_DE_LIGNE} FROM app_row_files "
            "WHERE id = %s AND ns_id = %s AND row_id = %s AND erase_after IS NULL",
            (file_id, ns_id, row_id),
        ).fetchone()


# Une ligne de fichier dont la ligne de tableau (ou le tableau) n'existe plus.
_SANS_LIGNE = ("(f.ns_id IS NULL OR NOT EXISTS (SELECT 1 FROM datastore_rows r "
               "WHERE r.ns_id = f.ns_id AND r.row_id = f.row_id))")


def mark_orphan_row_files() -> tuple[int, int]:
    """Pose `orphaned_at` sur les fichiers dont la ligne n'existe plus, le retire de ceux
    dont la ligne est revenue (restaurée) : `(posés, levés)`."""
    with _connect() as conn:
        poses = conn.execute(
            f"UPDATE app_row_files f SET orphaned_at = now() "
            f"WHERE f.orphaned_at IS NULL AND {_SANS_LIGNE}").rowcount
        leves = conn.execute(
            f"UPDATE app_row_files f SET orphaned_at = NULL "
            f"WHERE f.orphaned_at IS NOT NULL AND NOT {_SANS_LIGNE}").rowcount
    return poses, leves


# Ce que la purge retire : l'orphelin au-delà du délai, le dépôt jamais confirmé.
_LIGNE_PURGEABLE = (f"((f.orphaned_at < now() - make_interval(days => %s) AND {_SANS_LIGNE}) "
                    "OR f.erase_after < now())")


def purgeable_row_files(days: int, limit: int) -> list[dict]:
    """Les fichiers orphelins depuis plus de `days` jours, toujours sans ligne, et les
    dépôts réservés que rien n'a confirmés."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT f.id, f.s3_key FROM app_row_files f WHERE {_LIGNE_PURGEABLE} "
            "ORDER BY f.id LIMIT %s", (days, limit),
        ).fetchall()


def count_purgeable_row_files(days: int) -> int:
    with _connect() as conn:
        return int(conn.execute(
            f"SELECT count(*) AS n FROM app_row_files f WHERE {_LIGNE_PURGEABLE}", (days,),
        ).fetchone()["n"])


def delete_row_files(file_ids: Iterable[int]) -> int:
    """Oublie ces fichiers. À n'appeler qu'une fois leur objet retiré du stockage : la
    ligne porte la seule trace de sa clé."""
    ids = sorted({int(i) for i in file_ids})
    if not ids:
        return 0
    with _connect() as conn:
        return conn.execute("DELETE FROM app_row_files WHERE id = ANY(%s)", (ids,)).rowcount


# ── La trace des retraits de fichiers joints ─────────────────────────────────

#: Combien de mois se garde la trace d'un retrait, comptés depuis le retrait. La phrase que
#: lit la personne avant de retirer un fichier le dit (`apps_appel`, `delete_file`).
SUPPRESSIONS_MOIS = 12
_ECHUE = f"deleted_at < now() - interval '{SUPPRESSIONS_MOIS} months'"


def row_file_forget(file_id: int, by: str) -> None:
    """Oublie un fichier joint, son objet déjà retiré du stockage, et garde la trace de qui
    l'a fait — d'une seule transaction. Un déposant dont le compte n'existe plus n'est pas
    nommé. Le tableau d'une personne sans org ne laisse pas de trace : nul ne la lirait."""
    from .datastore_ns import org_du_tableau
    with _connect() as conn, conn.transaction():
        f = conn.execute("DELETE FROM app_row_files WHERE id = %s "
                         "RETURNING id, ns_id, row_id, uploaded_by", (int(file_id),)).fetchone()
        org = org_du_tableau(conn, f["ns_id"]) if f and f["ns_id"] is not None else None
        if org is None:
            return
        conn.execute(
            "INSERT INTO app_row_file_deletions (org_id, file_id, ns_id, row_id, uploaded_by, "
            "deleted_by) VALUES (%s, %s, %s, %s, "
            f"{_COMPTE_VIVANT}, {_COMPTE_VIVANT})",
            (org, f["id"], f["ns_id"], f["row_id"], f["uploaded_by"], by))


def row_file_traced(ns_id: int) -> bool:
    """Le retrait d'un fichier de ce tableau laissera-t-il une trace ? Non s'il est à une
    personne sans aucune org (`row_file_forget`)."""
    from .datastore_ns import org_du_tableau
    with _connect() as conn:
        return org_du_tableau(conn, ns_id) is not None


def row_file_deletions(org_id: int, before: Optional[int], limit: int) -> list[dict]:
    """La trace d'une org, la plus récente d'abord ; `before` : le numéro de la dernière
    ligne lue."""
    with _connect() as conn:
        return conn.execute(
            "SELECT d.id, d.file_id, d.ns_id, d.row_id, d.deleted_at, "
            "  d.uploaded_by IS NOT NULL AS up_connu, u.name AS up_name, u.email AS up_email, "
            "  d.deleted_by IS NOT NULL AS by_connu, b.name AS by_name, b.email AS by_email "
            "FROM app_row_file_deletions d LEFT JOIN users u ON u.sub = d.uploaded_by "
            "LEFT JOIN users b ON b.sub = d.deleted_by "
            f"WHERE d.org_id = %s AND NOT (d.{_ECHUE}) AND (%s::bigint IS NULL OR d.id < %s) "
            "ORDER BY d.id DESC LIMIT %s", (int(org_id), before, before, int(limit))).fetchall()


def count_expired_row_file_deletions() -> int:
    with _connect() as conn:
        return int(conn.execute(f"SELECT count(*) AS n FROM app_row_file_deletions "
                                f"WHERE {_ECHUE}").fetchone()["n"])


def purge_row_file_deletions() -> int:
    with _connect() as conn:
        return conn.execute(f"DELETE FROM app_row_file_deletions WHERE {_ECHUE}").rowcount


def app_shares_of(app_id: str, principals: list[tuple[str, str]]) -> list[dict]:
    """Chaque partage VIVANT de l'app que tiennent ces principals, rôle posé ou non :
    `[{principal_type, principal_id, app_role, app_scope, app_sans_pret}]`
    (`capabilities/apps_roles.choix_du_lecteur` : le rôle ET le périmètre de lignes du
    partage retenu). UNE requête pour tous les principals."""
    from ._partage_vivant import PARTAGE_VIVANT_G

    if not principals:
        return []
    with _connect() as conn:
        return conn.execute(
            "SELECT g.principal_type, g.principal_id, g.app_role, g.app_scope, g.app_sans_pret "
            "FROM resource_grants g "
            "JOIN unnest(%s::text[], %s::text[]) AS pr(t, i) "
            "  ON g.principal_type = pr.t AND g.principal_id = pr.i "
            "WHERE g.resource_type = 'app' AND g.resource_id = %s "
            f"AND {PARTAGE_VIVANT_G} ORDER BY g.principal_type, g.principal_id",
            ([p[0] for p in principals], [str(p[1]) for p in principals], str(app_id)),
        ).fetchall()


def set_app_scope(app_id: str, principal_type: str, principal_id: str,
                  scope: Optional[dict]) -> bool:
    """Pose (ou retire, `scope` None) le périmètre de lignes du partage de ce principal
    (`{numéro de tableau: {champ: valeur}}`). Faux = aucun partage de l'app."""
    with _connect() as conn:
        row = conn.execute(
            "UPDATE resource_grants SET app_scope = %s WHERE resource_type = 'app' "
            "AND resource_id = %s AND principal_type = %s AND principal_id = %s RETURNING 1",
            (Jsonb(scope) if scope else None, str(app_id), principal_type, str(principal_id)),
        ).fetchone()
    return row is not None


def set_app_role(app_id: str, principal_type: str, principal_id: str,
                 role: Optional[str]) -> bool:
    """Pose (ou retire, `role` None) le rôle d'app du partage VIVANT de ce principal.
    Faux = ce principal n'en a aucun : un rôle ne se pose que sur un partage vivant (celui
    d'un partage échu reste, et vaut de nouveau s'il est repris, `db.grant_resource`)."""
    from ._partage_vivant import PARTAGE_VIVANT

    with _connect() as conn:
        row = conn.execute(
            "UPDATE resource_grants SET app_role = %s WHERE resource_type = 'app' "
            "AND resource_id = %s AND principal_type = %s AND principal_id = %s "
            f"AND {PARTAGE_VIVANT} RETURNING 1",
            (role, str(app_id), principal_type, str(principal_id)),
        ).fetchone()
    return row is not None


def app_role_grants(app_id: str) -> list[dict]:
    """Les partages VIVANTS de l'app avec leur rôle d'app (NULL = le rôle par défaut)."""
    from ._partage_vivant import PARTAGE_VIVANT

    with _connect() as conn:
        return conn.execute(
            "SELECT principal_type, principal_id, role, app_role, app_scope, expires_at "
            "FROM resource_grants WHERE resource_type = 'app' AND resource_id = %s "
            f"AND {PARTAGE_VIVANT} ORDER BY principal_type, principal_id", (str(app_id),),
        ).fetchall()


def expired_app_grants(app_id: str) -> list[dict]:
    """Les partages ÉCHUS de l'app, avec leur rôle d'app et leur périmètre : la liste
    d'administration `expired_grants` d'`op=roles`, et rien d'autre. Un partage échu ne
    donne aucun droit : tout ce qui juge un partage lit `app_role_grants` (les vivants)."""
    from ._partage_vivant import PARTAGE_VIVANT

    with _connect() as conn:
        return conn.execute(
            "SELECT principal_type, principal_id, role, app_role, app_scope, expires_at "
            "FROM resource_grants WHERE resource_type = 'app' AND resource_id = %s "
            f"AND NOT {PARTAGE_VIVANT} ORDER BY principal_type, principal_id", (str(app_id),),
        ).fetchall()


def _sous_son_partage() -> str:
    """La jointure qui fait VALOIR une ligne `app_table_access a` : le même principal
    tient, vivant, le partage de l'app sous lequel elle a été ouverte (`share_id`). Un
    partage reposé — après retrait, échéance, transfert — porte une autre identité :
    ce qui avait été ouvert sous l'ancien ne revit pas (`docs/apps.md` § Accès par l'app)."""
    from ._partage_vivant import PARTAGE_VIVANT_G

    return ("JOIN resource_grants g ON g.resource_type = 'app' "
            "  AND g.resource_id = a.app_id::text AND g.principal_type = a.principal_type "
            "  AND g.principal_id = a.principal_id AND g.share_id = a.share_id "
            f"  AND {PARTAGE_VIVANT_G} ")


def through_app_access(app_id: int, ns_id: int,
                       principals: list[tuple[str, str]]) -> Optional[str]:
    """Le droit que l'un de ces principals tient sur le tableau À TRAVERS cette app
    (`app_table_access`) : `write` > `read`, None = aucun. Ne compte que sous le partage
    VIVANT de l'app qui l'a vu ouvrir (`_sous_son_partage`)."""
    if not principals:
        return None
    with _connect() as conn:
        row = conn.execute(
            "SELECT max(a.permission) AS p FROM app_table_access a "
            "JOIN unnest(%s::text[], %s::text[]) AS pr(t, i) "
            "  ON a.principal_type = pr.t AND a.principal_id = pr.i "
            + _sous_son_partage() +
            "WHERE a.app_id = %s AND a.ns_id = %s",
            ([p[0] for p in principals], [str(p[1]) for p in principals], int(app_id),
             int(ns_id)),
        ).fetchone()
    return row["p"] if row else None


def grant_through_app(app_id: int, ns_id: int, principal_type: str, principal_id: str,
                      permission: str, by: str) -> bool:
    """Ouvre le tableau à ce principal à travers l'app, SOUS son partage vivant de l'app
    (son `share_id`, numéroté ici s'il date d'avant la colonne). Faux = aucun partage
    vivant : rien n'est écrit. Rouvrir sous un partage reposé lie la ligne au neuf."""
    from ._partage_vivant import PARTAGE_VIVANT

    cle = (str(app_id), principal_type, str(principal_id))
    with _connect() as conn:
        with conn.transaction():
            conn.execute(
                "UPDATE resource_grants SET share_id = nextval('resource_grants_share_id_seq') "
                "WHERE resource_type = 'app' AND resource_id = %s AND principal_type = %s "
                f"AND principal_id = %s AND share_id IS NULL AND {PARTAGE_VIVANT}", cle)
            cur = conn.execute(
                "INSERT INTO app_table_access (app_id, ns_id, principal_type, principal_id, "
                "permission, share_id, granted_by) "
                "SELECT %s, %s, principal_type, principal_id, %s, share_id, %s "
                "FROM resource_grants WHERE resource_type = 'app' AND resource_id = %s "
                f"AND principal_type = %s AND principal_id = %s AND {PARTAGE_VIVANT} "
                "ON CONFLICT (app_id, ns_id, principal_type, principal_id) DO UPDATE SET "
                "permission = EXCLUDED.permission, share_id = EXCLUDED.share_id, "
                "granted_by = EXCLUDED.granted_by, granted_at = NOW()",
                (int(app_id), int(ns_id), permission, by, *cle))
            return cur.rowcount > 0


def revoke_through_app(app_id: int, principal_type: str, principal_id: str) -> int:
    with _connect() as conn:
        return conn.execute(
            "DELETE FROM app_table_access WHERE app_id = %s AND principal_type = %s "
            "AND principal_id = %s", (int(app_id), principal_type, str(principal_id)),
        ).rowcount


def through_app_of_table(ns_id: int) -> list[dict]:
    """Chaque accès par une app qui VAUT sur ce tableau, avec l'app (pour son gérant)."""
    with _connect() as conn:
        return conn.execute(
            "SELECT a.app_id, ap.title AS app_title, a.principal_type, a.principal_id, "
            "a.permission FROM app_table_access a JOIN apps ap ON ap.id = a.app_id "
            + _sous_son_partage() +
            "WHERE a.ns_id = %s ORDER BY a.app_id, a.principal_type, a.principal_id",
            (int(ns_id),),
        ).fetchall()


def revoke_through_app_tables(app_id: int, principal_type: str, principal_id: str,
                              ns_ids: list[int]) -> int:
    with _connect() as conn:
        return conn.execute(
            "DELETE FROM app_table_access WHERE app_id = %s AND principal_type = %s "
            "AND principal_id = %s AND ns_id = ANY(%s)",
            (int(app_id), principal_type, str(principal_id), [int(n) for n in ns_ids]),
        ).rowcount


def through_app_of(app_id: int) -> list[dict]:
    """Chaque accès par l'app qui VAUT sur cette app (pour `op=roles`) : une ligne restée
    d'un partage disparu ne s'y montre pas — elle ne rend rien."""
    with _connect() as conn:
        return conn.execute(
            "SELECT a.ns_id, a.principal_type, a.principal_id, a.permission "
            "FROM app_table_access a " + _sous_son_partage() +
            "WHERE a.app_id = %s ORDER BY a.principal_type, a.principal_id, a.ns_id",
            (int(app_id),),
        ).fetchall()


def app_of_run(job_id: int, sub: str) -> Optional[int]:
    """L'app depuis laquelle `sub` a lancé ce travail (consentement `start_agent` brûlé
    sur lui), None sinon."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT app_id FROM app_consents WHERE job_id = %s AND sub = %s "
            "AND action = 'start_agent' AND used_at IS NOT NULL ORDER BY id DESC LIMIT 1",
            (int(job_id), sub),
        ).fetchone()
    return int(row["app_id"]) if row else None


# --- Le journal des lectures d'app (`app_reads`, `docs/apps.md` § Journal des lectures).

#: Ce que le journal garde : la purge (`maintenance app-reads`) et la borne de lecture.
READS_RETENTION_DAYS = 180
#: Au plus, les lignes d'une lecture du journal (une par lecteur, tableau, accès, jour).
READS_MAX = 2000

_JOUR_UTC = "(NOW() AT TIME ZONE 'UTC')::date"


def note_reads(app_id: int, sub: str, lues: Iterable[tuple]) -> int:
    """Ajoute aux compteurs du jour (UTC) ce qu'un appel a servi : `lues` = des
    `(ns_id, access, row_reads, aggregate_reads, rows_served)`, déjà sommés par
    `(ns_id, access)` par l'appelant — un `ON CONFLICT DO UPDATE` refuse de toucher deux
    fois la même ligne dans une requête. UNE requête, en autocommit de son emprunt ;
    les clés triées : deux appels concurrents verrouillent dans le même ordre. Un
    tableau supprimé entre la lecture et l'écriture est sauté (jointure)."""
    lignes = sorted((int(ns), str(acc), int(r), int(a), int(n)) for ns, acc, r, a, n in lues)
    if not lignes:
        return 0
    cols = list(zip(*lignes))
    with _connect() as conn:
        return conn.execute(
            "INSERT INTO app_reads (app_id, day, ns_id, sub, access, row_reads, "
            "aggregate_reads, rows_served) "
            f"SELECT %s, {_JOUR_UTC}, x.ns, %s, x.acc, x.r, x.a, x.n "
            "FROM unnest(%s::bigint[], %s::text[], %s::int[], %s::int[], %s::bigint[]) "
            "AS x(ns, acc, r, a, n) JOIN user_datastores d ON d.id = x.ns "
            "ORDER BY x.ns, x.acc "
            "ON CONFLICT (app_id, day, ns_id, sub, access) DO UPDATE SET "
            "row_reads = app_reads.row_reads + EXCLUDED.row_reads, "
            "aggregate_reads = app_reads.aggregate_reads + EXCLUDED.aggregate_reads, "
            "rows_served = app_reads.rows_served + EXCLUDED.rows_served, "
            "last_at = NOW()",
            (int(app_id), sub, list(cols[0]), list(cols[1]), list(cols[2]), list(cols[3]),
             list(cols[4])),
        ).rowcount


_COLONNES_LUES = ("r.app_id, ap.title AS app_title, r.ns_id, d.namespace AS table_name, r.sub, "
                  "u.email, r.access, r.day, r.row_reads, r.aggregate_reads, r.rows_served, "
                  "r.first_at, r.last_at")
_JOINTURES_LUES = ("FROM app_reads r JOIN apps ap ON ap.id = r.app_id "
                   "JOIN user_datastores d ON d.id = r.ns_id "
                   "LEFT JOIN users u ON u.sub = r.sub")


def reads_of_app(app_id: int, days: int, ns_ids: Optional[list[int]] = None) -> list[dict]:
    """Le journal d'UNE app sur les `days` derniers jours (UTC, aujourd'hui compris),
    les plus récents d'abord, `READS_MAX` lignes au plus ; `ns_ids` : ces tableaux
    seulement (None = tous)."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_COLONNES_LUES} {_JOINTURES_LUES} WHERE r.app_id = %s "
            f"AND r.day > {_JOUR_UTC} - %s "
            "AND (%s::bigint[] IS NULL OR r.ns_id = ANY(%s::bigint[])) "
            "ORDER BY r.day DESC, r.last_at DESC LIMIT %s",
            (int(app_id), int(days), ns_ids, ns_ids, READS_MAX),
        ).fetchall()


def reads_of_tables(ns_ids: list[int], days: int) -> list[dict]:
    """Le journal de ces tableaux, par toutes les apps, sur les `days` derniers jours."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_COLONNES_LUES} {_JOINTURES_LUES} WHERE r.ns_id = ANY(%s::bigint[]) "
            f"AND r.day > {_JOUR_UTC} - %s "
            "ORDER BY r.day DESC, r.last_at DESC LIMIT %s",
            ([int(n) for n in ns_ids], int(days), READS_MAX),
        ).fetchall()


_READS_PURGEABLES = f"day <= {_JOUR_UTC} - %s"


def count_purgeable_reads(days: int = READS_RETENTION_DAYS) -> int:
    with _connect() as conn:
        return int(conn.execute(
            f"SELECT count(*) AS n FROM app_reads WHERE {_READS_PURGEABLES}", (int(days),),
        ).fetchone()["n"])


def purge_reads(days: int = READS_RETENTION_DAYS) -> int:
    """Retire les jours du journal des lectures au-delà de `days`. Rend combien."""
    with _connect() as conn:
        return conn.execute(
            f"DELETE FROM app_reads WHERE {_READS_PURGEABLES}", (int(days),),
        ).rowcount or 0
