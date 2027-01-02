"""Projets (ADR 0030/0032) : conteneur, liens typés, docs arborescents, fichiers bruts, activité.

Extrait de l'ex-monolithe `db.py` (barreau final). Fonctions de domaine — la
plomberie est dans `_conn`. Ré-exporté par `db/__init__`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Any, Callable, Iterable, Iterator, Optional

import psycopg

logger = logging.getLogger(__name__)

from . import objets_a_retirer
from ._conn import _connect, transaction_d_ecriture
from . import jetons_de_lien as _jetons
from ._partage_vivant import PARTAGE_VIVANT, PARTAGE_VIVANT_G
from . import backlinks as _backlinks
from . import conservation_transcriptions as _transcriptions
from . import favoris as _favoris
from .datastore import (
    create_datastore,
    datastore_insert_row,
    datastore_list_rows,
    get_datastore_by_id,
    set_datastore_schema,
)
from .datastore_ns import resolve_datastore_ids_by_name
from .index_concurrent import IndexConcurrent
from .users import upsert_user


# --- Projets (couche d'organisation, owned resource ADR 0030) ----------------
# Dossier d'affichage (docs/projects.md §Dossier d'affichage) : posé par la révision
# `0063_projects_folder` ET par le démarrage, sous garde de catalogue — même DDL.
COLONNE_FOLDER = "folder"
DDL_COLONNE_FOLDER = f"ALTER TABLE projects ADD COLUMN IF NOT EXISTS {COLONNE_FOLDER} TEXT"
# Rang d'affichage (docs/projects.md §Rang d'affichage) : posé par la révision
# `0069_projects_position` ET par le démarrage, sous garde de catalogue — même DDL.
COLONNE_POSITION = "position"
DDL_COLONNE_POSITION = (f"ALTER TABLE projects ADD COLUMN IF NOT EXISTS {COLONNE_POSITION} "
                        "DOUBLE PRECISION")
# Rang d'affichage d'un LIEN (docs/projects.md §Rang d'affichage d'un lien) : posé par la
# révision `20261021_1615_links_position` ET par le démarrage, sous garde de catalogue —
# même DDL.
COLONNE_POSITION_LIEN = "position"
DDL_COLONNE_POSITION_LIEN = (f"ALTER TABLE project_links ADD COLUMN IF NOT EXISTS "
                             f"{COLONNE_POSITION_LIEN} DOUBLE PRECISION")
# ⚠️ Cette liste est le SEUL chemin de lecture d'un projet (`get_project_by_id`,
# `get_project_by_mcp_slug`, listes…). Une colonne écrite mais absente d'ici est une
# colonne MORTE : la valeur part en base et ne revient jamais. Vécu — `mcp_expose_docs`
# et `mcp_instructions_md`, ajoutés en #310 sans être ajoutés ici, donnaient trois
# symptômes sans cause apparente (le flag « exposer les pages » relu à false et donc
# inerte au serving ; les instructions du projet jamais servies au handshake, le
# destinataire recevant le préambule générique ; l'avertissement « aucune instruction
# publiée » émis même après en avoir publié). Tenu par
# `tests/test_project_columns_are_read.py`, qui croise le DDL.
_PROJECT_COLS = ("id, owner_type, owner_id, context_org_id, name, icon, folder, position, brief_md, created_by, "
                 "is_template, mcp_slug, mcp_access, mcp_tools, mcp_expose_datastore, "
                 "mcp_expose_datastore_write, mcp_expose_docs, mcp_instructions_md, "
                 "excluded_url_prefixes, archived_at, created_at, updated_at")

# Publication MCP (ADR 0032, amende #44) : label de sous-domaine `<slug>.mcp.oto.cx`.
_MCP_SLUG_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{1,}[a-z0-9])$")  # >=3 chars, pas de - en bord
# anonymous = sans login + LISTÉ (annuaire public) ; secret = sans login mais NON listé,
# slug non devinable (URL secrète, généré serveur) ; org = JWT Logto + org épinglée.
_MCP_ACCESS = ("off", "anonymous", "secret", "org")
# Les modes en pause : ni publiables (`capabilities/_publication.refuser_mode_en_pause`),
# ni servis (`get_project_by_mcp_slug`). La valeur reste valide en base.
# Un mode ne rouvre que sur des projets republiés sous un nom neuf.
MCP_ACCESS_EN_PAUSE = ("secret",)
# La forme des noms du mode `secret` (`capabilities/projects._gen_secret_slug`) : un suffixe
# généré de 32 caractères hexadécimaux. Aucun autre mode ne la prend.
_SLUG_SECRET_RE = re.compile(r"(?:^|-)[0-9a-f]{32}$")


def create_project(owner_type: str, owner_id: str, name: str,
                   brief_md: str = "", created_by: Optional[str] = None,
                   context_org_id: Optional[int] = None) -> int:
    """Crée un projet possédé par `(owner_type, owner_id)` (ADR 0030). owner_id = sub
    (perso) | org.id::text | group.id::text. `context_org_id` (ADR 0030 amendé) = l'org de CONTEXTE d'un projet perso (owner='user') — sépare la
    propriété (la personne) du contexte de travail (l'org, pour la résolution des
    credentials, l'org d'origine affichée, et l'org où il se liste pour son propriétaire,
    29/09/2026) ; NULL pour un projet non-perso (contexte = owner)."""
    if owner_type == "user":
        upsert_user(owner_id)
    with _connect() as conn:
        row = conn.execute(
            "INSERT INTO projects (owner_type, owner_id, context_org_id, name, brief_md, created_by) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (owner_type, owner_id, context_org_id, name, brief_md, created_by),
        ).fetchone()
        from .search import stamp_rank_vector
        stamp_rank_vector(conn, "projects", "id = %s", (int(row["id"]),))
        return int(row["id"])


def get_project_by_id(project_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_PROJECT_COLS} FROM projects WHERE id = %s", (project_id,),
        ).fetchone()
        return dict(row) if row else None


def get_projects_by_ids(project_ids: Iterable[int]) -> dict[int, dict]:
    """`get_project_by_id` pour un LOT — une requête, pas une par projet. Les ids absents
    manquent au dict (archivés compris, comme `get_project_by_id`)."""
    ids = sorted({int(i) for i in project_ids})
    if not ids:
        return {}
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_PROJECT_COLS} FROM projects WHERE id = ANY(%s)", (ids,),
        ).fetchall()
        return {int(r["id"]): dict(r) for r in rows}


def list_projects_for_owners(owners: list[tuple[str, str]], *,
                             include_archived: bool = False,
                             templates_only: bool = False,
                             createur: Optional[tuple[str, int, bool]] = None) -> list[dict]:
    """Projets possédés par l'un des `(owner_type, owner_id)` (perso + orgs/groupes).
    `templates_only` = ne garder que les modèles publiés (`is_template`, ADR 0032 §7 B5a).
    `createur` = `(sub, org, sans_org)` (`ownership.mes_objets_ici`) : s'y ajoutent les
    projets PERSONNELS de `sub` rangés dans l'org `org` (`context_org_id`) et, si
    `sans_org` (son org perso), ceux qui n'ont pas d'org de création."""
    if not owners and createur is None:
        return []
    otypes = [o[0] for o in owners]
    oids = [o[1] for o in owners]
    csub, corg, csans_org = createur if createur is not None else (None, None, False)
    sql = (f"SELECT {_PROJECT_COLS} FROM projects p "
           "WHERE ((p.owner_type, p.owner_id) IN "
           "        (SELECT o.t, o.i FROM unnest(%s::text[], %s::text[]) AS o(t, i)) "
           "   OR (p.owner_type = 'user' AND p.owner_id = %s "
           "       AND (p.context_org_id = %s OR (%s AND p.context_org_id IS NULL)))) ")
    if not include_archived:
        sql += "AND p.archived_at IS NULL "
    if templates_only:
        sql += "AND p.is_template "
    sql += "ORDER BY p.updated_at DESC"
    with _connect() as conn:
        rows = conn.execute(sql, (otypes, oids, csub, corg, csans_org)).fetchall()
        return [dict(r) for r in rows]


def project_grant_counts(project_ids: list[int]) -> dict[int, int]:
    """Nombre de partages VIVANTS (`resource_grants`, échus exclus — oto#39) par projet, en UNE requête — alimente la
    pastille « partagé » de l'index (ADR 0032, refonte UX). `resource_id` est stocké en
    texte (l'id du projet) → comparaison sur un tableau de str. Projets sans grant absents
    de la map (get(...) = 0)."""
    if not project_ids:
        return {}
    with _connect() as conn:
        rows = conn.execute(
            "SELECT resource_id, count(*) AS n FROM resource_grants "
            f"WHERE resource_type = 'project' AND resource_id = ANY(%s) AND {PARTAGE_VIVANT} "
            "GROUP BY resource_id",
            ([str(p) for p in project_ids],),
        ).fetchall()
        return {int(r["resource_id"]): int(r["n"]) for r in rows}


def list_projects_granted_to(principals: list[tuple[str, str]]) -> list[dict]:
    """Projets PARTAGÉS aux principals donnés (`resource_grants`, ADR 0030) — la
    lentille « livré à mon org / à moi » (#52). Chaque row porte en plus la
    `permission` du meilleur grant. Exclut les archivés."""
    if not principals:
        return []
    ptypes = [p[0] for p in principals]
    pids = [p[1] for p in principals]
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {', '.join('p.' + c.strip() for c in _PROJECT_COLS.split(','))}, "
            "       MAX(g.permission) AS permission "
            "FROM resource_grants g "
            "JOIN projects p ON p.id = g.resource_id::bigint "
            "JOIN unnest(%s::text[], %s::text[]) AS pr(t, i) "
            "  ON g.principal_type = pr.t AND g.principal_id = pr.i "
            f"WHERE g.resource_type = 'project' AND p.archived_at IS NULL AND {PARTAGE_VIVANT_G} "
            f"GROUP BY {', '.join('p.' + c.strip() for c in _PROJECT_COLS.split(','))} "
            "ORDER BY p.updated_at DESC",
            (ptypes, pids),
        ).fetchall()
        return [dict(r) for r in rows]


def list_all_projects(*, include_archived: bool = False) -> list[dict]:
    """Tous les projets (vue opérateur plateforme — gouvernance, pas de contenu)."""
    sql = f"SELECT {_PROJECT_COLS} FROM projects "
    if not include_archived:
        sql += "WHERE archived_at IS NULL "
    sql += "ORDER BY updated_at DESC"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql).fetchall()]


def update_project(project_id: int, *, name: Optional[str] = None,
                   brief_md: Optional[str] = None,
                   is_template: Optional[bool] = None,
                   icon: Optional[str] = None,
                   folder: Optional[str] = None,
                   position: Optional[float] = None,
                   clear_position: bool = False) -> None:
    sets: list[str] = []
    params: list = []
    if name is not None:
        sets.append("name = %s")
        params.append(name)
    if icon is not None:
        # chaîne vide = retirer l'icône (NULL) — on ne stocke pas d'emoji vide
        sets.append("icon = %s")
        params.append(icon or None)
    if folder is not None:
        # chaîne vide = sortir du dossier (NULL) — même règle que l'icône
        sets.append("folder = %s")
        params.append(folder or None)
    if brief_md is not None:
        sets.append("brief_md = %s")
        params.append(brief_md)
        sets.append("embed_dirty = TRUE")   # brief changé → ré-indexation sémantique (#6 C)
    if is_template is not None:
        sets.append("is_template = %s")
        params.append(is_template)
    # Le rang seul ne touche pas `updated_at` : ranger la sidebar n'est pas modifier le
    # projet, et les listes « récemment modifiés » le remonteraient à chaque glisser.
    # Posé APRÈS cette décision : `updated_at` ne prend pas de paramètre, l'ordre des
    # valeurs reste celui des colonnes.
    if sets:
        sets.append("updated_at = NOW()")
    if position is not None:
        sets.append("position = %s")
        params.append(position)
    if clear_position:
        # Retirer le rang (NULL = non rangé) : le même « rangement seul », sans paramètre.
        sets.append("position = NULL")
    if not sets:
        return
    params.append(project_id)
    with _connect() as conn:
        conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id = %s", tuple(params))
        if name is not None or brief_md is not None:
            from .search import stamp_rank_vector
            stamp_rank_vector(conn, "projects", "id = %s", (project_id,))


def _depublier(conn, project_id: int) -> bool:
    """Retire la publication d'un projet, quel que soit son mode : accès, outils et opt-ins.
    LE chemin de la dépublication, de l'archivage, du désarchivage et du changement de
    propriétaire. Rend True s'il y avait une publication à retirer.

    Le NOM reste sur la ligne, donc réservé à ce projet (`slug_taken` pour un autre) ;
    celui d'un lien `secret` s'efface."""
    return conn.execute(
        "UPDATE projects SET mcp_slug = CASE WHEN mcp_access <> 'secret' THEN mcp_slug END, "
        "mcp_access = 'off', mcp_tools = '{}', "
        "mcp_expose_datastore = FALSE, mcp_expose_datastore_write = FALSE, "
        "mcp_expose_docs = FALSE, updated_at = NOW() "
        "WHERE id = %s AND mcp_access <> 'off'", (project_id,)).rowcount == 1


def archive_project(project_id: int) -> bool:
    """Archive un projet et retire sa publication, d'un seul tenant. Rend True s'il
    était publié. Le désarchiver ne le republie pas."""
    with _connect() as conn, conn.transaction():
        conn.execute("UPDATE projects SET archived_at = NOW(), updated_at = NOW() "
                     "WHERE id = %s", (project_id,))
        return _depublier(conn, project_id)


def unarchive_project(project_id: int):
    """Remet un projet EN SERVICE (issue `oto`#38). Rend la date d'archivage qu'il
    portait, ou `None` s'il n'était pas archivé (ou n'existe pas).

    Même forme que `org_store.unarchive_instruction` : la date d'AVANT, lue par une
    CTE dans la même instruction (`RETURNING archived_at` rendrait la valeur neuve,
    donc NULL), pour que le journal dise ce que le geste a annulé.

    Il revient NON PUBLIÉ, toujours."""
    with _connect() as conn, conn.transaction():
        row = conn.execute(
            "WITH avant AS (SELECT id, archived_at FROM projects "
            "               WHERE id = %s AND archived_at IS NOT NULL) "
            "UPDATE projects p SET archived_at = NULL, updated_at = NOW() "
            "FROM avant a WHERE p.id = a.id RETURNING a.archived_at AS avant",
            (project_id,),
        ).fetchone()
        if row is None:
            return None
        _depublier(conn, project_id)
        return row["avant"]


def reparent_project(project_id: int, new_owner_type: str, new_owner_id: str,
                     context_org_id: Optional[int] = None) -> bool:
    """Change le DÉTENTEUR d'un projet, et repose son « rangé chez » (`context_org_id`).
    Rend True si le geste a retiré une publication.

    Les deux vont ensemble : un projet perso (`owner_type='user'`) TRAVAILLE sous son
    org de contexte (clés résolues par l'axe `project=`, org d'origine affichée) ; il se
    LISTE dans l'org perso de son propriétaire (décision du 28/09/2026), quel que soit
    ce contexte. `context_org_id` est NULL pour un projet non-perso (org/group/
    platform), dont le contexte se dérive de l'owner. L'appelant (`ownership`) calcule
    l'org de contexte ; ici on l'écrit.

    Publier est la décision du détenteur : elle ne le suit pas chez un autre. Un projet
    publié qui change de détenteur, entre une équipe et son org compris, n'est plus publié,
    quel que soit le mode, dans la même transaction."""
    if new_owner_type == "user":
        upsert_user(new_owner_id)
    ctx = int(context_org_id) if (new_owner_type == "user" and context_org_id) else None
    with _connect() as conn, conn.transaction():
        change = conn.execute(
            "SELECT (owner_type, owner_id) IS DISTINCT FROM (%s::text, %s::text) AS change "
            "FROM projects WHERE id = %s FOR UPDATE",
            (new_owner_type, new_owner_id, project_id)).fetchone()
        conn.execute("UPDATE projects SET owner_type = %s, owner_id = %s, "
                     "context_org_id = %s, updated_at = NOW() WHERE id = %s",
                     (new_owner_type, new_owner_id, ctx, project_id))
        return bool(change and change["change"]) and _depublier(conn, project_id)


def get_project_by_mcp_slug(slug: str) -> Optional[dict]:
    """Projet publié sur le sous-domaine `<slug>.mcp.oto.cx`, ou None. Ignore les
    projets non publiés (`mcp_access='off'`), ceux d'un mode en pause et les archivés
    (deny-by-default en amont du serveur MCP anonyme → jamais de fuite sur un slug
    retiré)."""
    slug = (slug or "").strip().lower()
    if not slug:
        return None
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_PROJECT_COLS} FROM projects "
            "WHERE mcp_slug = %s AND mcp_access <> ALL(%s) AND archived_at IS NULL",
            (slug, ["off", *MCP_ACCESS_EN_PAUSE]),
        ).fetchone()
        return dict(row) if row else None


def list_published_mcp_projects() -> list[dict]:
    """Projets publiés en endpoint MCP **anonyme ET listé** (annuaire public oto-websites).
    Exclut les endpoints `org` (authentifiés) **et `secret`** (sans login mais non listés,
    par construction hors galerie — le filtre `= 'anonymous'` les écarte) + les archivés
    + ceux d'une org SUSPENDUE (`org_suspension`) : l'endpoint ne les sert plus
    (`subdomain_project`), l'annuaire ne les annonce plus."""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_PROJECT_COLS} FROM projects "
            "WHERE mcp_access = 'anonymous' AND mcp_slug IS NOT NULL AND archived_at IS NULL "
            "  AND NOT EXISTS (SELECT 1 FROM orgs o WHERE projects.owner_type = 'org' "
            "                   AND o.id::text = projects.owner_id "
            "                   AND o.suspended_at IS NOT NULL) "
            "ORDER BY updated_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def set_project_mcp_instructions(project_id: int, instructions_md: Optional[str]) -> None:
    """Prose SERVIE AU DESTINATAIRE d'un endpoint publié (ADR 0032). Distincte du
    `brief_md` : celui-ci est INTERNE (gotchas, arbitrages, noms de contacts, numéros
    de feedback) et ne doit pas partir chez un tiers. Vide/None = pas de prose publiée
    (l'endpoint sert alors un minimum, jamais les instructions de la plateforme)."""
    body = (instructions_md or "").strip() or None
    with _connect() as conn:
        conn.execute(
            "UPDATE projects SET mcp_instructions_md = %s, updated_at = NOW() "
            "WHERE id = %s", (body, project_id))


def set_project_excluded_url_prefixes(project_id: int, prefixes: list[str]) -> None:
    """Périmètre d'URL du projet (#605) : la liste STOCKÉE est la forme canonique
    rendue par `url_perimeter.normalize_prefixes` — jamais la saisie brute, sinon deux
    graphies d'un même motif feraient deux entrées et la vue mentirait sur ce qui est
    en force. `[]` retire l'option. Indépendant de la publication : aucun `mcp_*`
    ne bouge."""
    with _connect() as conn:
        conn.execute(
            "UPDATE projects SET excluded_url_prefixes = %s, updated_at = NOW() "
            "WHERE id = %s", (list(prefixes), project_id))


def set_project_mcp_publication(project_id: int, *, slug: Optional[str],
                                access: str, tools: list[str],
                                expose_datastore: bool = False,
                                expose_datastore_write: bool = False,
                                expose_docs: bool = False) -> None:
    """Publie/dé-publie un projet en endpoint MCP. `access='off'` rend le
    sous-domaine inerte (`_depublier`). Valide le format de slug et l'énumération d'accès —
    la GARDE métier (allowlist credential-safe) est appliquée en amont dans la capacité.

    `expose_datastore` = opt-in pour exposer les tools `data_*` (datastore de l'org
    propriétaire) sur cet endpoint sans login. **Forcé à FALSE hors `secret`** : un
    endpoint `anonymous` est PUBLIC (annuaire) — n'y jamais exposer l'écriture du
    datastore d'une org ; un endpoint `org` a déjà un membre authentifié (sub) qui
    résout `data_*` nativement, l'opt-in y est sans objet.
    Un nom du mode `secret` (celui que porte la ligne, ou sa forme) ne passe jamais à un
    autre mode. Changer de nom ne libère pas l'ancien : il reste à ce projet, qui peut le
    reprendre (`db/noms_de_projet.py`).
    `expose_datastore_write` = opt-in ADDITIONNEL (#193) pour l'écriture ; sans objet
    (forcé FALSE) si la lecture n'est pas exposée."""
    if access not in _MCP_ACCESS:
        raise ValueError(f"mcp_access invalide: {access!r} (attendu {_MCP_ACCESS})")
    expose_datastore = bool(expose_datastore) and access == "secret"
    expose_datastore_write = bool(expose_datastore_write) and expose_datastore
    # Pages : même règle que le datastore — `secret` uniquement (un endpoint
    # `anonymous` est public ; un endpoint `org` a déjà un membre authentifié).
    expose_docs = bool(expose_docs) and access == "secret"
    if access == "off":
        with _connect() as conn:
            _depublier(conn, project_id)
        return
    slug = (slug or "").strip().lower()
    if not _MCP_SLUG_RE.match(slug):
        raise ValueError(
            "mcp_slug invalide: 3+ caractères [a-z0-9-], sans tiret en bordure")
    from . import noms_de_projet
    with _connect() as conn, conn.transaction():
        noms_de_projet.verrouiller(conn)
        if access in ("anonymous", "org"):
            ancien = conn.execute(
                "SELECT 1 FROM projects WHERE id = %s AND mcp_access = 'secret' "
                "AND mcp_slug = %s", (project_id, slug)).fetchone()
            if ancien or _SLUG_SECRET_RE.search(slug):
                raise ValueError(
                    "mcp_slug invalide: c'est un nom du partage par lien secret, qui ne se "
                    "réutilise pas — choisis un nom neuf")
        if noms_de_projet.pris(conn, project_id, slug):
            raise ValueError(f"slug_taken: le sous-domaine « {slug} » est déjà pris")
        noms_de_projet.garder(conn, project_id, slug)
        conn.execute(
            "UPDATE projects SET mcp_slug = %s, mcp_access = %s, mcp_tools = %s, "
            "mcp_expose_datastore = %s, mcp_expose_datastore_write = %s, "
            "mcp_expose_docs = %s, updated_at = NOW() WHERE id = %s",
            (slug, access, list(tools or []), expose_datastore,
             expose_datastore_write, expose_docs, project_id),
        )


# Les champs qu'un re-lien peut RÉÉCRIRE — donc les seuls dont la mise à jour est
# observable, et le vocabulaire exact de `changed` (oto#119), plus `target_ref` quand
# une ancienne écriture de la réf est ramenée à l'id (`rewrite_from`, signal #883).
_LINK_MUTABLES = ("label", "role", "slot", "config")


def add_project_link(project_id: int, target_type: str, target_ref: str,
                     label: Optional[str] = None, role: Optional[str] = None,
                     config: Optional[dict] = None, identity_ref: Optional[str] = None,
                     slot: Optional[str] = None,
                     rewrite_from: Optional[str] = None) -> dict:
    """Lie une entité (tableau/procédure/connecteur/base) au projet. `identity_ref`
    (ADR 0032 §4 amendé, #57) = un BINDING distinct par identité — NULL = binding par
    défaut (un connecteur peut être lié N fois, une identité par binding). `slot`
    (ADR 0035 B2) = nom de slot bindé par ce lien, vocabulaire DU PROJET — unicité
    (project_id, slot) ; un nom déjà bindé par un AUTRE lien lève
    `ValueError('slot_taken: …')` (traduite en 409 actionnable par la capacité).
    Idempotent par binding : un champ OMIS — `label`, `role`, `config`, `slot` — n'est
    jamais écrasé ; il faut en passer une valeur pour le changer. `label` faisait
    exception jusqu'au 11/09/2026 : re-lier en ne passant que `role` le remettait à NULL,
    alors que le texte servi promettait de préserver ce qu'on tait (signal #883).

    `rewrite_from` (signal #883) = une AUTRE écriture stockée de la même entité — le NOM
    d'un tableau, le SLUG d'une procédure, d'avant la normalisation en id — que
    l'appelant a reconnue. Sans elle l'`ON CONFLICT` ne voyait pas le lien existant (sa
    clé porte l'autre écriture) : il en CRÉAIT un second, sans slot, que l'unlink — qui,
    lui, reconnaît les deux écritures — retirait ensuite avec le premier. Le lien est
    RÉÉCRIT en id dans la même transaction que l'upsert, qui le trouve alors et le met à
    jour ; seulement si l'id n'est pas déjà lié (sinon ce serait fondre deux liens, et
    perdre en silence le slot de l'un : c'est à l'appelant d'en décider). Le compte
    rendu le dit : `target_ref` dans `changed`, et `rewritten_from`.

    **Renvoie CE QUI A EU LIEU** (oto#119) : `{"status": "created" | "updated" |
    "unchanged", "changed": [champs]}`. L'idempotence du geste n'était pas en cause,
    son COMPTE RENDU l'était : cette fonction ne rendait RIEN, donc la réponse servie
    était identique que le lien vienne de naître ou qu'il existât depuis des heures.
    Un appelant automatique chargé de « s'assurer qu'une ressource est rattachée, et
    de la rattacher sinon » ne pouvait pas savoir s'il avait agi, et rapportait avoir
    corrigé ce qui n'avait rien à corriger.

    **D'où vient la distinction, et pourquoi elle est fiable** : la CTE `avant` et
    l'`INSERT` vivent dans le MÊME ordre SQL, donc sous le MÊME snapshot — une
    sous-requête `WITH` ne voit jamais l'effet de sa voisine modifiante (documenté).
    `avant` rend donc l'état d'avant l'écriture, y compris son absence (`existait`
    NULL = la ligne n'était pas là), et le `RETURNING` celui d'après : `changed` est
    un delta de VALEURS, jamais une intention (un re-lien qui repose le même label ne
    le déclare pas changé). `status` décrit l'effet de CET appel — d'où « unchanged »
    et non « exists » : deux appels identiques rendent `created` puis `unchanged`."""
    cfg = json.dumps(config) if config is not None else None
    cle = (project_id, target_type, target_ref, identity_ref)
    with _connect() as conn:
        reecrit = False
        if rewrite_from and rewrite_from != target_ref:
            # Même transaction que l'upsert ci-dessous : l'ordre suivant voit la ligne
            # réécrite. Le NOT EXISTS garde la clé unique si l'id est lié entre-temps.
            reecrit = conn.execute(
                "UPDATE project_links SET target_ref = %s "
                " WHERE project_id = %s AND target_type = %s AND target_ref = %s "
                "   AND identity_ref IS NOT DISTINCT FROM %s "
                "   AND NOT EXISTS (SELECT 1 FROM project_links "
                "        WHERE project_id = %s AND target_type = %s AND target_ref = %s "
                "          AND identity_ref IS NOT DISTINCT FROM %s)",
                (target_ref, project_id, target_type, rewrite_from, identity_ref, *cle),
            ).rowcount == 1
        try:
            row = conn.execute(
                "WITH avant AS ("
                "  SELECT TRUE AS existait, label, role, slot, config FROM project_links "
                "   WHERE project_id = %s AND target_type = %s AND target_ref = %s "
                "     AND identity_ref IS NOT DISTINCT FROM %s"
                "), pose AS ("
                "  INSERT INTO project_links (project_id, target_type, target_ref, identity_ref, label, role, slot, config) "
                "  VALUES (%s, %s, %s, %s, %s, %s, %s, COALESCE(%s::jsonb, '{}'::jsonb)) "
                "  ON CONFLICT (project_id, target_type, target_ref, identity_ref) DO UPDATE SET "
                "  label = COALESCE(EXCLUDED.label, project_links.label), "
                "  role = COALESCE(EXCLUDED.role, project_links.role), "
                "  slot = COALESCE(EXCLUDED.slot, project_links.slot), "
                "  config = COALESCE(%s::jsonb, project_links.config) "
                "  RETURNING label, role, slot, config"
                ") "
                "SELECT avant.existait, pose.label, pose.role, pose.slot, pose.config, "
                "       avant.label AS avant_label, avant.role AS avant_role, "
                "       avant.slot AS avant_slot, avant.config AS avant_config "
                "  FROM pose LEFT JOIN avant ON TRUE",
                (project_id, target_type, target_ref, identity_ref,
                 project_id, target_type, target_ref, identity_ref,
                 label, role, slot, cfg, cfg),
            ).fetchone()
        except psycopg.errors.UniqueViolation as e:
            # Seul l'index partiel (project_id, slot) peut violer ICI (la clé de binding
            # est absorbée par ON CONFLICT) → message métier, jamais un 500.
            raise ValueError(
                f"slot_taken: le slot `{slot}` est déjà bindé par un autre lien de ce "
                "projet — délie-le d'abord, ou choisis un autre nom.") from e
        conn.execute("UPDATE projects SET updated_at = NOW() WHERE id = %s", (project_id,))
    if not row["existait"]:
        return {"status": "created", "changed": []}
    changed = [c for c in _LINK_MUTABLES if row[c] != row[f"avant_{c}"]]
    if reecrit:
        return {"status": "updated", "changed": ["target_ref", *changed],
                "rewritten_from": rewrite_from}
    return {"status": "updated" if changed else "unchanged", "changed": changed}


def rank_project_link(project_id: int, target_type: str, target_ref: str, *,
                      identity_ref: Optional[str] = None,
                      position: Optional[float]) -> int:
    """Pose (ou retire, `None`) le rang d'affichage d'UN lien. Ne touche ni le lien
    lui-même (libellé, rôle, slot, config) ni `projects.updated_at` : ranger une liste
    n'est pas modifier le projet. `target_ref` tel que stocké. Rend le nombre de liens
    rangés — 0 = aucun lien de ce nom dans ce projet."""
    with _connect() as conn:
        return conn.execute(
            "UPDATE project_links SET position = %s "
            " WHERE project_id = %s AND target_type = %s AND target_ref = %s "
            "   AND identity_ref IS NOT DISTINCT FROM %s",
            (position, project_id, target_type, str(target_ref), identity_ref),
        ).rowcount


def update_project_link_ref(project_id: int, target_type: str,
                            old_ref: str, new_ref: str) -> int:
    """Re-pointe un lien vers une autre entité (même type). Sert la cascade de
    livraison (#52) : une procédure COPIÉE dans l'org cible re-pointe le lien sur
    la copie. Renvoie le nb de bindings re-pointés."""
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE project_links SET target_ref = %s "
            "WHERE project_id = %s AND target_type = %s AND target_ref = %s",
            (new_ref, project_id, target_type, old_ref),
        )
        return cur.rowcount


def remove_project_link(project_id: int, target_type: str, target_ref: str,
                        identity_ref: Optional[str] = None) -> int:
    """Délie (ADR 0032 §4 amendé, #57). `identity_ref` fourni → CE binding précis ;
    `identity_ref` None → **tous** les bindings de l'entité (délier « le connecteur »
    entièrement, quel que soit le nombre d'identités)."""
    where = "project_id = %s AND target_type = %s AND target_ref = %s"
    params: list = [project_id, target_type, target_ref]
    if identity_ref is not None:
        where += " AND identity_ref IS NOT DISTINCT FROM %s"
        params.append(identity_ref)
    with _connect() as conn:
        cur = conn.execute(f"DELETE FROM project_links WHERE {where}", params)
        return cur.rowcount


def _apply_tableau_names(links: list[dict], name_by_id: dict[int, str]) -> None:
    """Attache le NOM du tableau à chaque lien `tableau` (résolu depuis l'id porté par
    `target_ref`). Pur (mutation en place), testable sans DB. Un ref non numérique / un
    tableau disparu → aucune des deux clés (le lien reste, best-effort).

    ⚠️ **Les DEUX clés, et c'est le sujet.** Jusqu'au 09/09/2026 ce lien servait
    `namespace` **seul** — le dernier endroit du produit où l'ancien nom était servi sans
    son remplaçant à côté. Partout ailleurs la bascule sert les deux et le 08/11/2026
    retirera simplement le doublon ; ici il n'y avait pas de doublon à retirer, donc ce
    lieu serait devenu soit le dernier `namespace` servi, soit une rupture sèche pour ses
    lecteurs. Mesuré au moment du correctif : 322 liens dans 112 projets.

    `datastore` est la clé neuve, `namespace` reste jusqu'à la date de retrait commune
    (`deprecations.REVUE_DATASTORE`, date de revue) — même échéance que les alias REST et que la clé
    doublée des réponses du datastore, pour qu'un seul geste les retire tous."""
    for l in links:
        if l.get("target_type") == "tableau" and str(l.get("target_ref", "")).isdigit():
            nm = name_by_id.get(int(l["target_ref"]))
            if nm is not None:
                l["datastore"] = nm
                # L'identifiant SERVI, même quand il est déjà dans `target_ref` : le
                # lecteur n'a pas à savoir qu'un `target_ref` est tantôt un id, tantôt
                # un nom (oto#160). Une clé qui porte toujours le même sens, ou pas de
                # clé du tout — jamais « à toi de deviner ».
                l["datastore_id"] = int(l["target_ref"])


def _portee_du_projet(proprio: dict) -> dict:
    """Le principal dans la portée duquel se résout un lien posé par NOM : le
    PROPRIÉTAIRE du projet (ADR 0030), jamais celui qui lit.

    Un projet perso résout comme son porteur — plus, s'il en a un, son org de contexte,
    parce qu'un projet perso ouvert dans une org y lie couramment un tableau d'org. Un
    projet d'org résout comme cette org, un projet d'équipe comme cette équipe — plus
    son org PARENTE, où l'équipe range couramment ses tableaux (la même règle que la
    normalisation nom→id à la pose du lien, `capabilities/projects._tableau_owner_candidates`).
    Jamais comme un membre : le lien appartient au projet, pas à qui l'ouvre.

    ⚠️ L'org parente d'une équipe y est entrée le 24/09/2026 (#365) : tant que `slot:`
    rendait le NOM du tableau, un lien d'équipe vers un tableau de l'org se résolvait
    chez l'appelant, qui voyait l'org. Maintenant qu'il rend l'identifiant résolu ICI,
    l'omettre aurait rendu ces liens morts. À nom égal, l'équipe passe devant son org
    (`resolve_datastore_ids_by_name`, rang)."""
    t, oid = proprio["owner_type"], str(proprio["owner_id"])
    ctx = proprio.get("context_org_id")
    if t == "org":
        return {"sub": "", "org_ids": [int(oid)], "group_ids": []}
    if t == "group":
        parente = proprio.get("group_org_id")
        return {"sub": "", "org_ids": [int(parente)] if parente else [],
                "group_ids": [int(oid)]}
    return {"sub": oid, "org_ids": [int(ctx)] if ctx else [], "group_ids": []}


def _paires_et_orgs_du_projet(proprio: dict) -> tuple[list[str], list[int]]:
    """Les principaux `"type:id"` qui portent un projet (son propriétaire, plus l'org de
    contexte d'un projet perso ou l'org parente d'une équipe — la portée de
    `_portee_du_projet`) et les orgs où il se range. Pur."""
    t, oid = str(proprio["owner_type"]), str(proprio["owner_id"])
    paires = [f"{t}:{oid}"]
    if t == "org":
        orgs = [int(oid)]
    else:
        o = proprio.get("group_org_id") if t == "group" else proprio.get("context_org_id")
        orgs = [int(o)] if o else []
    paires += [f"org:{o}" for o in orgs if f"org:{o}" not in paires]
    return paires, orgs


def _portee_sql(target_type: str) -> str:
    """Ce qu'un lien par IDENTIFIANT a le droit de désigner, par type de cible : la table,
    la colonne de l'org où la cible se range, et ses partages VIVANTS (`%(type_partage)s`,
    le type de ressource stocké de la cible). Une fonction, pas une constante de module :
    la garde des partages échus (oto#39) attribue chaque lecture de `resource_grants` à
    la fonction qui la porte."""
    return {
        "tableau": (
            "SELECT t.id FROM user_datastores t "
            "LEFT JOIN org_groups tg ON t.owner_type = 'group' AND tg.id::text = t.owner_id "
            "WHERE t.id = ANY(%(ids)s) AND ("
            "     t.owner_type = 'platform'"
            "  OR (t.owner_type || ':' || t.owner_id) = ANY(%(paires)s)"
            "  OR (t.owner_type = 'org' AND t.owner_id = ANY(%(orgs_txt)s))"
            "  OR (t.owner_type = 'group' AND tg.org_id = ANY(%(orgs)s))"
            "  OR (t.owner_type = 'user' AND t.context_org_id = ANY(%(orgs)s))"
            "  OR EXISTS (SELECT 1 FROM resource_grants g "
            "             WHERE g.resource_type = %(type_partage)s "
            "               AND g.resource_id = t.id::text "
            "               AND (g.principal_type || ':' || g.principal_id) = ANY(%(paires)s) "
            f"              AND {PARTAGE_VIVANT_G}))"),
        "procedure": (
            "SELECT t.id FROM org_instructions t "
            "WHERE t.id = ANY(%(ids)s) AND ("
            "     t.owner_type = 'platform'"
            "  OR (t.owner_type || ':' || t.owner_id) = ANY(%(paires)s)"
            "  OR t.org_id = ANY(%(orgs)s)"
            # Une procédure PERSONNELLE ne se range dans aucune org (`org_id` NULL, ADR
            # 0068) : celle d'un MEMBRE de l'org du projet en relève — c'est ainsi qu'un
            # membre range sa procédure perso dans un projet de son org.
            "  OR (t.owner_type = 'user' AND EXISTS (SELECT 1 FROM org_members om "
            "        WHERE om.sub = t.owner_id AND om.org_id = ANY(%(orgs)s)))"
            "  OR EXISTS (SELECT 1 FROM resource_grants g "
            "             WHERE g.resource_type = %(type_partage)s "
            "               AND g.resource_id = t.id::text "
            "               AND (g.principal_type || ':' || g.principal_id) = ANY(%(paires)s) "
            f"              AND {PARTAGE_VIVANT_G}))"),
    }[target_type]


def _type_partage(target_type: str) -> str:
    """Le type de ressource STOCKÉ d'une cible de lien (`ownership`, seul à le nommer)."""
    from .. import ownership
    return {"tableau": ownership.TYPE_RESSOURCE_DATASTORE,
            "procedure": ownership.TYPE_RESSOURCE_PROCEDURE}[target_type]


def _ids_dans_la_portee(conn, proprio: Optional[dict], target_type: str,
                        ids: list[int]) -> set[int]:
    """Parmi `ids`, ceux qu'un lien `target_type` (tableau, procédure) de ce projet a le
    droit de DÉSIGNER : possédés par son propriétaire ou rangés dans son org (org,
    équipe de l'org, objet perso créé dans l'org), partagés (partage vivant) à l'un de
    ses principaux, ou de la bibliothèque plateforme. Projet introuvable ⇒ aucun."""
    if not ids or proprio is None:
        return set()
    paires, orgs = _paires_et_orgs_du_projet(proprio)
    rows = conn.execute(_portee_sql(target_type), {
        "ids": list(ids), "paires": paires, "orgs": orgs,
        "type_partage": _type_partage(target_type),
        "orgs_txt": [str(o) for o in orgs]}).fetchall()
    return {int(r["id"]) for r in rows}


_TABLE_DE_CIBLE = {"tableau": "user_datastores", "procedure": "org_instructions"}


def _marquer_hors_portee(conn, links: list[dict], target_type: str, ids: set) -> None:
    """Pose `hors_portee: true` sur les liens `target_type` dont l'identifiant EXISTE
    mais hors de la portée du projet — un lien posé avant la garde d'`op=link`. Sans
    cette marque, l'audit le disait « n'existe plus », ce qui envoyait chercher un
    tableau supprimé là où il fallait retirer un lien. Rien d'autre n'est servi : ni
    nom, ni titre, ni identifiant résolu."""
    if not ids:
        return
    rows = conn.execute(f"SELECT id FROM {_TABLE_DE_CIBLE[target_type]} WHERE id = ANY(%s)",
                        (sorted(ids),)).fetchall()
    existants = {int(r["id"]) for r in rows}
    for l in links:
        if (l.get("target_type") == target_type and str(l.get("target_ref", "")).isdigit()
                and int(l["target_ref"]) in existants):
            l["hors_portee"] = True


_PROPRIOS_SQL = ("SELECT p.id, p.owner_type, p.owner_id, p.context_org_id, "
                 "       g.org_id AS group_org_id "
                 "FROM projects p LEFT JOIN org_groups g "
                 "  ON p.owner_type = 'group' AND g.id::text = p.owner_id "
                 "WHERE p.id = ANY(%s)")


def _cle_du_proprio(proprio: Optional[dict]) -> Optional[tuple]:
    """Ce qui fixe la portée d'un projet (`_portee_du_projet`) : deux projets de même clé
    résolvent leurs liens dans la même portée. None : projet introuvable."""
    if proprio is None:
        return None
    return (proprio["owner_type"], str(proprio["owner_id"]), proprio.get("context_org_id"),
            proprio.get("group_org_id"))


def projects_linking(target_type: str, target_ref: str) -> list[int]:
    """Les projets VIVANTS (non archivés) qui lient `target_type`/`target_ref`, sous son
    identifiant. Ce que `cross_project` dit d'un lien, en lecture directe."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT l.project_id FROM project_links l "
            "JOIN projects p ON p.id = l.project_id AND p.archived_at IS NULL "
            "WHERE l.target_type = %s AND l.target_ref = %s",
            (target_type, str(target_ref))).fetchall()
    return [int(r["project_id"]) for r in rows]


def refs_dans_la_portee(project_id: int, target_type: str, refs: list) -> set[int]:
    """Les identifiants de `refs` qu'un lien `target_type` du projet peut désigner — la
    règle de `list_project_links`, pour qui doit trancher AVANT de poser un lien.

    ⚠️ **Un lien par IDENTIFIANT ne prouvait rien.** Le lien par NOM se résout dans la
    portée du propriétaire depuis #365 ; l'identifiant, lui, était stocké tel quel et
    servi tel quel : n'importe quel tableau ou procédure de la plateforme, lié à un
    projet que l'on peut écrire, devenait lisible par ce projet — libellé et titre dans
    les liens, lignes et corps sur la page publiée, lignes recopiées par `op=copy`."""
    ids = [int(r) for r in refs if str(r).isdigit()]
    if not ids:
        return set()
    with _connect() as conn:
        proprio = conn.execute(_PROPRIOS_SQL, ([int(project_id)],)).fetchone()
        return _ids_dans_la_portee(conn, proprio, target_type, ids)


def portee_admet_un_tableau_neuf(project_id: int, owner_type: str, owner_id: str, *,
                                 context_org_id: Optional[int]) -> bool:
    """Un tableau qui N'EXISTE PAS ENCORE, possédé par `(owner_type, owner_id)` et créé
    sous l'org `context_org_id`, tomberait-il dans la portée des liens du projet ?

    La règle de `_portee_sql('tableau')`, jugée AVANT la création
    (`data_create_datastore(project_id=…)`) : un lot qui découvrirait au premier lien que
    le projet ne peut pas désigner ses tableaux les aurait déjà tous créés. Les deux
    branches que le SQL a en plus — bibliothèque plateforme, partage vivant — ne
    concernent pas un tableau neuf : personne ne le possède pour la plateforme, personne
    ne l'a encore partagé. ⚠️ Toute branche ajoutée au SQL doit l'être ici ; le lien
    réel la rejoue de toute façon, ce prédicat ne fait que refuser plus tôt."""
    with _connect() as conn:
        proprio = conn.execute(_PROPRIOS_SQL, ([int(project_id)],)).fetchone()
        if proprio is None:
            return False
        paires, orgs = _paires_et_orgs_du_projet(proprio)
        if f"{owner_type}:{owner_id}" in paires:
            return True
        if owner_type == "org":
            return str(owner_id).isdigit() and int(owner_id) in orgs
        if owner_type == "group":
            g = conn.execute("SELECT org_id FROM org_groups WHERE id::text = %s",
                             (str(owner_id),)).fetchone()
            return g is not None and g["org_id"] is not None and int(g["org_id"]) in orgs
        if owner_type == "user":
            return context_org_id is not None and int(context_org_id) in orgs
        return False


def orgs_du_projet(project_id: int) -> list[int]:
    """Les orgs où un projet se range (`_paires_et_orgs_du_projet`) — celle qu'un refus
    de portée nomme. Vide : projet introuvable, ou personnel sans org de contexte."""
    with _connect() as conn:
        proprio = conn.execute(_PROPRIOS_SQL, ([int(project_id)],)).fetchone()
    return _paires_et_orgs_du_projet(proprio)[1] if proprio else []


def _recettes_de_la_portee(conn, proprio: Optional[dict], slugs: list) -> dict[str, dict]:
    """`{slug: {title, org_id}}` des recettes que les liens `recette` du projet peuvent désigner :
    celles possédées par une ORG de la portée du propriétaire (`_portee_du_projet` — l'org
    d'un projet d'org, l'org parente d'une équipe, l'org de contexte d'un projet perso).
    Une recette se désigne par son SLUG, unique chez son propriétaire ; à slug égal entre
    deux orgs de la portée (n'arrive qu'avec plusieurs orgs), la première de la portée
    gagne. Jamais une recette de la plateforme ni d'un membre : le lien appartient au
    projet, pas à qui l'ouvre."""
    voulus = sorted({str(x).strip() for x in slugs if str(x or "").strip()})
    if proprio is None or not voulus:
        return {}
    orgs = [str(o) for o in _portee_du_projet(proprio)["org_ids"]]
    if not orgs:
        return {}
    rows = conn.execute(
        "SELECT owner_id, slug, title FROM recipes "
        "WHERE owner_type = 'org' AND owner_id = ANY(%s) AND slug = ANY(%s)",
        (orgs, voulus)).fetchall()
    rang = {o: i for i, o in enumerate(orgs)}
    out: dict[str, tuple[int, dict]] = {}
    for r in rows:
        i = rang.get(str(r["owner_id"]), len(orgs))
        if r["slug"] not in out or i < out[r["slug"]][0]:
            out[r["slug"]] = (i, {"title": r["title"], "org_id": int(r["owner_id"])})
    return {k: v[1] for k, v in out.items()}


def recettes_dans_la_portee(project_id: int, slugs: list) -> dict[str, dict]:
    """`{slug: {title, org_id}}` des recettes de `slugs` qu'un lien `recette` du projet peut
    désigner — la règle de `list_project_links`, pour trancher AVANT de poser le lien."""
    with _connect() as conn:
        proprio = conn.execute(_PROPRIOS_SQL, ([int(project_id)],)).fetchone()
        return _recettes_de_la_portee(conn, proprio, slugs)


def _apply_recette_titles(links: list[dict], par_slug: dict[str, dict]) -> None:
    """Attache le TITRE de la recette à chaque lien `recette` qui résout dans la portée
    du projet (`title`, comme une procédure). Pur. Recette disparue ou hors portée →
    pas de `title` : l'audit la rend dans `dead_links`."""
    for l in links:
        if l.get("target_type") == "recette":
            trouvee = par_slug.get(str(l.get("target_ref") or "").strip())
            if trouvee is not None:
                l["title"] = trouvee["title"]


def _apply_tableau_name_ids(links: list[dict], id_by_name: dict[str, int],
                            ambigus: set = frozenset()) -> None:
    """Résout un lien `tableau` dont le `target_ref` est un NOM, dans la portée du
    PROPRIÉTAIRE du projet : il reçoit son IDENTIFIANT (`datastore_id`) et son libellé
    (`datastore`), ou `datastore_ambigu` si ce nom y désigne plusieurs tableaux au même
    rang. Pur (mutation en place).

    ⚠️ **Pourquoi le serveur le résout, et pourquoi dans cette portée-là.** À nom égal,
    la résolution préfère le tableau personnel du demandeur : un écran qui résoudrait
    lui-même le nom du lien le résoudrait chez CHAQUE lecteur, donc vers l'homonyme
    personnel de chacun — un tableau reçu en partage s'affichait sous le bon libellé
    avec les lignes d'un autre (oto#160). Résolu une fois, au nom du propriétaire du
    projet, l'identifiant désigne le même tableau pour tout le monde ; celui qui n'y a
    pas droit reçoit un refus franc, pas une réponse plausible et fausse.

    ⚠️ **Et le libellé ne se pose QUE sur un nom résolu dans cette portée** (#365).
    Il se posait dès qu'un tableau de ce nom existait N'IMPORTE OÙ sur la plateforme
    (#117) : un lien d'une org « vivait » grâce au « vivier » d'une autre, l'audit ne le
    signalait pas mort, et `slot:` rendait ce nom à résoudre chez l'appelant — donc
    chez son homonyme. Nom non résolu dans la portée → aucune des deux clés : le lien
    garde son nom, et rien n'a le droit de prétendre l'ouvrir."""
    for l in links:
        if l.get("target_type") != "tableau" or l.get("datastore_id") is not None:
            continue
        ref = l.get("target_ref")
        if ref in ambigus:
            l["datastore_ambigu"] = True
        elif ref in id_by_name:
            l["datastore"] = ref
            l["datastore_id"] = id_by_name[ref]


def _apply_procedure_titles(links: list[dict], title_by_id: dict[int, str]) -> None:
    """Attache le TITRE du guide à chaque lien `procedure` (résolu depuis l'id
    stable porté par `target_ref`, ADR 0032 « stop using slug ») — sans lui, un lien
    posé sans `label` (agent) s'affiche comme un id nu. Pur (mutation en place). Ref
    non numérique (slug legacy) / guide disparu / hors de la portée du projet → ni
    `title` ni `procedure_id`.

    `procedure_id` est le pendant de `datastore_id` : l'identifiant d'une procédure que
    le projet a le droit de désigner. Un lecteur qui ouvre la procédure d'un lien (page
    publiée, copie, inventaire, audit, schéma cible d'un slot) lit CETTE clé, jamais le
    `target_ref` brut — qui n'est que ce qu'un rédacteur du projet a écrit."""
    for l in links:
        if l.get("target_type") == "procedure" and str(l.get("target_ref", "")).isdigit():
            if int(l["target_ref"]) not in title_by_id:
                continue
            l["procedure_id"] = int(l["target_ref"])
            if title_by_id[int(l["target_ref"])] is not None:
                l["title"] = title_by_id[int(l["target_ref"])]


def list_project_links(project_id: int) -> list[dict]:
    """Liens du projet, rangés d'abord par `position` (leur rang, posé par
    `rank_link` ; NULL après), avec `role` et `cross_project` DÉRIVÉ (ADR 0032 §2) : True si
    le même (target_type, target_ref) est lié par un AUTRE projet → l'agent sait qu'une
    modif de l'entité retombe ailleurs (s'abstenir d'un changement brutal / demander).
    Les liens `tableau` sont enrichis du **nom** de leur tableau, sous `datastore`
    (le doublon `namespace` est retiré depuis le 10/09/2026) : l'agent
    adresse « le tableau de ce projet » (par rôle/label) → nom réel pour `data_*`, sans
    nom en dur (ADR 0032 §6, adressage par rôle après provisioning template→instance).
    Les liens `procedure` sont enrichis du **titre** de leur guide (`title`), même
    logique : `target_ref` est un id stable, un lien sans `label` doit rester lisible."""
    return list_project_links_many([int(project_id)])[int(project_id)]


def _ids_de_type(links: list[dict], target_type: str) -> list[int]:
    return [int(l["target_ref"]) for l in links
            if l.get("target_type") == target_type and str(l.get("target_ref", "")).isdigit()]


def list_project_links_many(project_ids: list[int]) -> dict[int, list[dict]]:
    """Les liens de PLUSIEURS projets (`list_project_links`, mêmes enrichissements), en
    un nombre de requêtes qui ne dépend pas du nombre de projets : `{id: liens}`, une
    entrée par id demandé (liste vide s'il n'a aucun lien).

    ⚠️ **Une liste de projets ne lit pas ses liens projet par projet** (incident du
    13/10/2026). La liste d'une org de vingt projets faisait plus de deux cents requêtes
    et environ 1,1 s par appel à vide ; un écran qui demandait le détail de chaque
    projet en parallèle saturait le serveur. Ici : une requête pour tous les liens, une
    pour les propriétaires, et la PORTÉE se calcule une fois par propriétaire distinct
    — un lien se résout dans la portée du propriétaire de SON projet (`_portee_du_projet`),
    jamais dans celle d'un voisin de liste : les libellés et titres ne se posent que sur
    les identifiants de la portée de chaque groupe."""
    ids_projets = sorted({int(p) for p in project_ids})
    out: dict[int, list[dict]] = {pid: [] for pid in ids_projets}
    if not ids_projets:
        return out
    groupes: dict[Optional[tuple], list[int]] = {}
    proprios: dict[Optional[tuple], Optional[dict]] = {}
    with _connect() as conn:
        rows = conn.execute(
            "SELECT pl.project_id, pl.target_type, pl.target_ref, pl.identity_ref, pl.label, pl.role, pl.slot, pl.config, pl.position, pl.created_at, "
            "       EXISTS(SELECT 1 FROM project_links o "
            "              WHERE o.target_type = pl.target_type "
            "                AND o.target_ref = pl.target_ref "
            "                AND o.project_id <> pl.project_id) AS cross_project "
            "FROM project_links pl WHERE pl.project_id = ANY(%s) "
            # Les liens rangés d'abord, par rang ; les autres comme avant (sans rang
            # posé, l'ordre ne change pas).
            "ORDER BY pl.project_id, pl.target_type, pl.position NULLS LAST, pl.label NULLS LAST, "
            "pl.target_ref, pl.identity_ref NULLS FIRST",
            (ids_projets,),
        ).fetchall()
        for r in rows:
            d = dict(r)
            pid = int(d.pop("project_id"))
            # Mirror back-compat (B3) : l'identité vit dans `identity_ref` (source de vérité),
            # mais les lecteurs legacy (front actuel) lisent encore config.identity_id → on le
            # re-dérive. La résolution (project_pinned_identity) lit identity_ref directement.
            if d.get("target_type") == "connecteur" and d.get("identity_ref"):
                d["config"] = {**(d.get("config") or {}), "identity_id": d["identity_ref"]}
            out[pid].append(d)
        # Le propriétaire de chaque projet : la portée où se résout CHAQUE lien, par nom
        # comme par identifiant — une requête, et seulement s'il y a un lien à résoudre.
        a_resoudre = [pid for pid, links in out.items()
                      if any(l.get("target_type") in ("tableau", "procedure", "recette")
                             for l in links)]
        par_id = ({int(r["id"]): r for r in conn.execute(_PROPRIOS_SQL, (a_resoudre,)).fetchall()}
                  if a_resoudre else {})
        for pid in a_resoudre:
            cle = _cle_du_proprio(par_id.get(pid))
            groupes.setdefault(cle, []).append(pid)
            proprios[cle] = par_id.get(pid)
        # ⚠️ Seuls les identifiants DANS LA PORTÉE du projet (`_ids_dans_la_portee`) :
        # un identifiant pris ailleurs ne reçoit ni libellé ni `datastore_id`/`procedure_id`,
        # donc rien de ce qui les lit (page publiée, copie, `slot:`) ne l'ouvre.
        dans: dict[tuple, set[int]] = {}
        hors: dict[str, list[dict]] = {"tableau": [], "procedure": []}
        for cle, pids in groupes.items():
            links = [l for pid in pids for l in out[pid]]
            for t in ("tableau", "procedure"):
                bruts = _ids_de_type(links, t)
                dans[(cle, t)] = _ids_dans_la_portee(conn, proprios[cle], t, bruts)
                hors[t] += [l for l in links if l.get("target_type") == t
                            and str(l.get("target_ref", "")).isdigit()
                            and int(l["target_ref"]) not in dans[(cle, t)]]
        for t, links in hors.items():
            _marquer_hors_portee(conn, links, t, set(_ids_de_type(links, t)))
        # Libellés des tableaux et titres de guide (ADR 0032, id stable) : une requête
        # chacun pour tous les groupes, posés groupe par groupe sur SA portée.
        ids_t = sorted(set().union(*(v for (c, t), v in dans.items() if t == "tableau")))
        noms = ({r["id"]: r["namespace"] for r in conn.execute(
                    "SELECT id, namespace FROM user_datastores WHERE id = ANY(%s)", (ids_t,),
                ).fetchall()} if ids_t else {})
        ids_p = sorted(set().union(*(v for (c, t), v in dans.items() if t == "procedure")))
        titres = ({r["id"]: r["title"] for r in conn.execute(
                      "SELECT id, title FROM org_instructions WHERE id = ANY(%s)", (ids_p,),
                  ).fetchall()} if ids_p else {})
        for cle, pids in groupes.items():
            links = [l for pid in pids for l in out[pid]]
            _apply_tableau_names(links, {i: noms[i] for i in dans[(cle, "tableau")] if i in noms})
            _apply_procedure_titles(links, {i: titres[i] for i in dans[(cle, "procedure")]
                                            if i in titres})
            # Les recettes : par SLUG, dans la portée du propriétaire — une requête par
            # portée distincte, et seulement s'il y a un lien `recette`.
            slugs = [l["target_ref"] for l in links if l.get("target_type") == "recette"]
            if slugs:
                _apply_recette_titles(links, _recettes_de_la_portee(conn, proprios[cle], slugs))
        # (Le type de lien `doc` — pointeur manuel vers une page — a été RETIRÉ, lot 3
        # chantier 0.4 : relier des pages = les backlinks `[[…]]` de Ship 4, pas un
        # pointeur de rail. Les liens existants ont été purgés en migration.)
    # Un lien tableau peut porter target_ref = NOM (créé par l'agent, #117) et non un id
    # (dashboard). Son IDENTIFIANT se résout dans la portée du PROPRIÉTAIRE du projet
    # (oto#160) — jamais par la simple existence du nom ailleurs (#365) : la résolution
    # est faite ici pour qu'elle soit la MÊME chez tous les lecteurs. Hors de la
    # connexion ci-dessus : le résolveur ouvre la sienne, et deux acquisitions
    # imbriquées sur le pool s'interbloquent quand il est étroit.
    for cle, pids in groupes.items():
        if proprios[cle] is None:
            continue
        links = [l for pid in pids for l in out[pid]]
        name_refs = [l["target_ref"] for l in links
                     if l.get("target_type") == "tableau" and not l.get("datastore")
                     and l.get("target_ref") and not str(l["target_ref"]).isdigit()]
        if name_refs:
            _apply_tableau_name_ids(links, *resolve_datastore_ids_by_name(
                name_refs, **_portee_du_projet(proprios[cle])))
    return out


def projects_pinning_instance(project_ids: list[int], connector: str) -> list[dict]:
    """`[{id, name}]` des projets de `project_ids`, non archivés, qui BINDENT une
    instance `connector` (`project_links.config.instance_ref`, ADR 0038 B5) — en UNE
    requête. Le filtre de visibilité est À L'APPELANT : cette fonction ne lit que les
    ids qu'on lui passe (oto-backend#499, hint « rien ne résout »)."""
    if not project_ids:
        return []
    with _connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT p.id, p.name FROM project_links pl "
            "JOIN projects p ON p.id = pl.project_id "
            "WHERE pl.project_id = ANY(%s) AND pl.target_type = 'connecteur' "
            "  AND pl.target_ref = %s AND COALESCE(pl.config->>'instance_ref', '') <> '' "
            "  AND p.archived_at IS NULL "
            "ORDER BY p.id",
            (list(project_ids), connector),
        ).fetchall()
    return [dict(r) for r in rows]


# --- Les projets d'une procédure (24/10/2026) ---------------------------------
# Un agent travaille dans UN des projets où sa procédure est rangée
# (`capabilities/runner_triggers._projet_de_la_pose`) ; sans projet à lui, dans le
# premier que lit l'identité du run (`capabilities/_projet_de_l_agent`). Ne comptent
# que les projets de l'ORG, non archivés : la réponse ne dépend pas de qui la lit — la
# lisibilité se juge ensuite, pour l'identité du geste — et un projet personnel reste
# l'espace de son membre. Un lien se reconnaît sous ses
# deux écritures (l'id du guide, ou le slug d'avant la normalisation, ADR 0032).

_PROJETS_DES_PROCEDURES_SQL = (
    "SELECT i.slug, pl.project_id FROM org_instructions i "
    "  JOIN project_links pl ON pl.target_type = 'procedure' "
    "   AND pl.target_ref IN (i.id::text, i.slug) "
    "  JOIN projects p ON p.id = pl.project_id "
    " WHERE i.owner_type = 'org' AND i.owner_id = %s AND i.slug = ANY(%s) "
    "   AND p.owner_type = 'org' AND p.owner_id = %s AND p.archived_at IS NULL "
    # Le premier lié d'abord : c'est celui d'un agent qui ne dit pas le sien.
    " ORDER BY i.slug, pl.created_at, pl.project_id")


def projets_des_procedures(org_id: int, slugs: list[str]) -> dict[str, list[int]]:
    """`{slug: [project_id, …]}` — les projets de l'org qui rangent chacune de ces
    procédures de l'org, le premier lié d'abord, en UNE requête. Une procédure rangée
    nulle part n'a pas d'entrée."""
    slugs = sorted({s for s in slugs if s})
    if not slugs:
        return {}
    out: dict[str, list[int]] = {}
    with _connect() as conn:
        for r in conn.execute(_PROJETS_DES_PROCEDURES_SQL,
                              (str(int(org_id)), slugs, str(int(org_id)))).fetchall():
            liste = out.setdefault(r["slug"], [])
            if int(r["project_id"]) not in liste:
                liste.append(int(r["project_id"]))
    return out


# --- Docs (pages markdown arborescentes d'un projet, incrément 3) -------------
# `archived_at`, `verified_at`, `verified_by` : `db/doc_archivage.py` (signal #1087).
# `owner_sub` : la personne à qui s'adresser au sujet de la page (`db/responsables.py`).
# `public_token_enc` : le lien public, chiffré (`db/jetons_de_lien.py`) — rendu sous
# `public_token`, rouvert, par `_page` ; l'enveloppe ne sort pas d'ici.
_DOC_COLS = ("id, project_id, parent_id, title, description, position, body_md, kind, "
             "public_token_enc, "
             "created_by, created_at, updated_at, updated_by, archived_at, verified_at, verified_by, "
             "owner_sub")


def create_doc(project_id: int, title: str, *, parent_id: Optional[int] = None,
               body_md: str = "", kind: str = "doc", created_by: Optional[str] = None,
               description: Optional[str] = None,
               trace: Optional[dict] = None) -> int:
    # `position` : fin de fratrie (MAX+16, même transaction) — l'ordre curé (Ship 2)
    # est posé dès la création, le tri (parent_id, position, title) reste stable.
    with _connect() as conn:
        row = conn.execute(
            "INSERT INTO docs (project_id, parent_id, title, body_md, kind, created_by, updated_by, "
            "description, position) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, "
            "  COALESCE((SELECT MAX(position) FROM docs "
            "            WHERE project_id = %s AND parent_id IS NOT DISTINCT FROM %s), 0) + 16) "
            "RETURNING id",
            (project_id, parent_id, title, body_md, kind, created_by, created_by, description,
             project_id, parent_id),
        ).fetchone()
        conn.execute("UPDATE projects SET updated_at = NOW() WHERE id = %s", (project_id,))
        from .search import stamp_rank_vector
        stamp_rank_vector(conn, "docs", "id = %s", (int(row["id"]),))
        _backlinks.refresh_links(conn, int(row["id"]), project_id, body_md, trace)
        # #6 C : une page créée avec ce titre résout les `[[Titre]]`-souches écrits AVANT
        # elle dans d'autres pages → on re-résout leurs liens.
        _backlinks.reresolve_referrers(conn, project_id, title)
        return int(row["id"])


def _page(row) -> dict:
    """Une ligne de `_DOC_COLS` telle que les lecteurs la lisent : `public_token` = le
    jeton du lien public, rouvert de son enveloppe (None si la page n'est pas publique)."""
    page = dict(row)
    page["public_token"] = _jetons.ouvrir(page.pop("public_token_enc"),
                                          _jetons.aad_page(page["id"]))
    return page


def get_doc_by_id(doc_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(f"SELECT {_DOC_COLS} FROM docs WHERE id = %s", (doc_id,)).fetchone()
        return _page(row) if row else None


def set_doc_public(doc_id: int, public: bool) -> Optional[str]:
    """Active/retire le partage public d'un doc (gap #4a). Renvoie le jeton du lien
    (généré à l'activation, conservé si déjà public ; None si retiré).

    Le jeton est rangé chiffré et par son empreinte (`db/jetons_de_lien.py`), jamais en
    clair : la colonne d'avant `public_token` est vidée à chaque geste."""
    import secrets as _secrets
    with _connect() as conn:
        if not public:
            conn.execute("UPDATE docs SET public_token_enc = NULL, public_token_hash = NULL, "
                         "public_token = NULL WHERE id = %s", (doc_id,))
            return None
        cur = conn.execute("SELECT public_token_enc FROM docs WHERE id = %s FOR UPDATE",
                           (doc_id,)).fetchone()
        aad = _jetons.aad_page(doc_id)
        token = _jetons.ouvrir((cur or {}).get("public_token_enc"), aad)
        if token is None:
            token = _secrets.token_urlsafe(16)
            conn.execute("UPDATE docs SET public_token_enc = %s, public_token_hash = %s, "
                         "public_token = NULL WHERE id = %s",
                         (_jetons.sceller(token, aad), _jetons.empreinte(token), doc_id))
        return token


def pages_ouvertes_par_lien(doc_ids: list[int]) -> set[int]:
    """Celles de ces pages qui portent un lien public, sans l'ouvrir."""
    with _connect() as conn:
        return {r["id"] for r in conn.execute(
            "SELECT id FROM docs WHERE id = ANY(%s) AND public_token_enc IS NOT NULL",
            (doc_ids,)).fetchall()}


def get_doc_by_public_token(token: str) -> Optional[dict]:
    """Lecture publique d'un doc par son token (gap #4a) — son contenu ET son
    PROPRIÉTAIRE.

    La jointure sur `projects` n'est pas un confort : c'est la seule information de
    tenant disponible sur cette surface. Le lecteur d'un lien partagé n'est pas
    authentifié — ni compte, ni session, ni org — et le jeton, seul, ne dit rien de qui
    partage. Sans `owner_type`/`owner_id`, la page retombe sur NOTRE marque et la sert au
    client d'un partenaire (15/09/2026).

    `LEFT JOIN` : un doc dont le projet a disparu reste servi, sans propriétaire — donc
    sous la marque de la plateforme. Perdre le document parce qu'on ne sait plus à qui il
    est serait punir le lecteur d'un défaut d'intégrité qui ne le concerne pas.
    """
    with _connect() as conn:
        row = conn.execute(
            "SELECT d.title, d.body_md, d.updated_at, p.owner_type, p.owner_id "
            "FROM docs d LEFT JOIN projects p ON p.id = d.project_id "
            "WHERE d.public_token_hash = %s",
            (_jetons.empreinte(token),),
        ).fetchone()
        return dict(row) if row else None



def list_docs_for_project(project_id: int) -> list[dict]:
    """Toutes les pages du projet (l'UI/agent reconstruit l'arbre via parent_id)."""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_DOC_COLS} FROM docs WHERE project_id = %s "
            "ORDER BY parent_id NULLS FIRST, position NULLS LAST, title", (project_id,),
        ).fetchall()
        return [_page(r) for r in rows]


# --- Les sources brutes, à part des pages de travail ---------------------------
# `kind='source'` = ce qui est VERSÉ dans un projet (transcription, import), en continu
# et en nombre ; `doc` et `note` = les pages de travail. Un projet peut porter des
# dizaines de milliers de sources pour une centaine de pages : la liste par défaut, la
# recherche par défaut (`db/search.py`) et leurs index les traitent à part. Les deux
# prédicats sont la source unique de leurs index partiels : une requête qui les écrit
# autrement perd l'index.
KIND_SOURCE = "source"
PAGES_DE_TRAVAIL = "kind <> 'source'"
SOURCES_VIVANTES = "kind = 'source' AND archived_at IS NULL"

#: La révision qui pose les index partiels par genre (ceux-ci et ceux de `db/search.py`).
REVISION_DOCS_PAR_GENRE = "20261120_2240_docs_par_genre"
#: Seuil bas, comme les index des valeurs servies : au démarrage, la construction non
#: concurrente bloquerait les écritures de `docs`, que les agents et les versements de
#: sources écrivent en continu. Au-delà, la construction est le geste manuel CONCURRENTLY
#: (`oto-mcp maintenance index-concurrents 20261120_2240_docs_par_genre`).
DOCS_PAR_GENRE_MAX_LIGNES = 10_000

#: Les pages de travail d'un projet, sans lire ses sources (liste par défaut, arbre).
INDEX_TRAVAIL_PAR_PROJET = IndexConcurrent(
    nom="idx_docs_travail_projet", table="docs",
    forme=f"(project_id) WHERE {PAGES_DE_TRAVAIL}", revision=REVISION_DOCS_PAR_GENRE,
    max_lignes=DOCS_PAR_GENRE_MAX_LIGNES)
#: Les sources vivantes d'un projet, les plus récentes d'abord : la page de la liste
#: paginée, son total et la présence que signale la recherche.
INDEX_SOURCES_RECENTES = IndexConcurrent(
    nom="idx_docs_sources_recentes", table="docs",
    forme=f"(project_id, created_at DESC, id DESC) WHERE {SOURCES_VIVANTES}",
    revision=REVISION_DOCS_PAR_GENRE, max_lignes=DOCS_PAR_GENRE_MAX_LIGNES)


def list_working_docs_for_project(project_id: int) -> list[dict]:
    """Les pages de TRAVAIL du projet (`doc`, `note`), et les sources qui en sont les
    ANCÊTRES : une page de travail rangée sous une source garde son chemin dans l'arbre,
    au lieu de disparaître avec son parent. Même ordre que `list_docs_for_project`."""
    with _connect() as conn:
        rows = conn.execute(
            "WITH RECURSIVE gardees AS ("
            f"  SELECT id, parent_id FROM docs WHERE project_id = %s AND {PAGES_DE_TRAVAIL} "
            "  UNION ALL "
            "  SELECT d.id, d.parent_id FROM docs d JOIN gardees g ON d.id = g.parent_id"
            # Une remontée par page de travail, bornée par `CYCLE` comme toute récursion
            # sur l'arbre : un parent en boucle ne la fait pas tourner sans fin.
            ") CYCLE id SET boucle USING chemin "
            f"SELECT {_DOC_COLS} FROM docs WHERE id IN (SELECT id FROM gardees) "
            "ORDER BY parent_id NULLS FIRST, position NULLS LAST, title", (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def count_live_sources(project_id: int) -> int:
    """Le nombre de sources vivantes (non archivées) du projet — par l'index partiel."""
    with _connect() as conn:
        return int(conn.execute(
            f"SELECT count(*) AS n FROM docs WHERE project_id = %s AND {SOURCES_VIVANTES}",
            (project_id,)).fetchone()["n"])


def list_sources_page(project_id: int, *, limit: int,
                      after: Optional[tuple[datetime, int]] = None,
                      since: Optional[datetime] = None, until: Optional[datetime] = None,
                      include_archived: bool = False) -> tuple[list[dict], int]:
    """Une page des sources du projet, les plus récentes d'abord (`created_at`, puis
    `id`), et leur TOTAL sur la période. `after` = la clé `(created_at, id)` de la
    dernière ligne de la page précédente ; `since` inclus, `until` exclu. Rend au plus
    `limit + 1` lignes : la ligne de trop dit qu'une page suit."""
    genre = "kind = 'source'" if include_archived else SOURCES_VIVANTES
    where, params = [f"project_id = %s AND {genre}"], [project_id]
    if since is not None:
        where.append("created_at >= %s")
        params.append(since)
    if until is not None:
        where.append("created_at < %s")
        params.append(until)
    filtre = " AND ".join(where)
    page_where, page_params = filtre, list(params)
    if after is not None:
        page_where += " AND (created_at, id) < (%s, %s)"
        page_params += [after[0], after[1]]
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_DOC_COLS} FROM docs WHERE {page_where} "
            "ORDER BY created_at DESC, id DESC LIMIT %s", (*page_params, limit + 1),
        ).fetchall()
        total = conn.execute(f"SELECT count(*) AS n FROM docs WHERE {filtre}",
                             tuple(params)).fetchone()["n"]
        return [dict(r) for r in rows], int(total)


# Repli d'accents FR SANS extension PG (unaccent non installable sur la base managée) :
# `translate()` est built-in + IMMUTABLE et couvre le jeu FR usuel. Rend la recherche
# Documents insensible aux accents (« decideur » trouve « décideur »), sans DDL.
_ACCENTS = "àâäáãéèêëïîíôöóòõùûüúçñýÿÀÂÄÁÃÉÈÊËÏÎÍÔÖÓÒÕÙÛÜÚÇÑÝŸ"
_PLAIN = "aaaaaeeeeiiiooooouuuucnyyAAAAAEEEEIIIOOOOOUUUUCNYY"


def _fold(expr: str) -> str:
    """Enveloppe une expression SQL texte d'un repli d'accents (translate)."""
    return f"translate({expr}, '{_ACCENTS}', '{_PLAIN}')"


def search_docs_in_project(project_id: int, query: str, *, limit: int = 20) -> list[dict]:
    """Recherche plein-texte dans les pages d'un projet (titre + corps), **insensible aux
    accents** (repli translate). Full-text PG (config `simple`, pas de stemming trompeur)
    ∪ ILIKE (matchs partiels que tsquery rate), matchs de TITRE remontés d'abord. Renvoie
    des lignes compactes {id, title, kind, snippet, updated_at} — pour LOCALISER une page,
    puis `oto_doc(op=get)` pour son contenu. Substrat de recherche de la KB d'org (Documents)."""
    body = "coalesce(body_md,'')"
    title = "coalesce(title,'')"
    fold_body, fold_title = _fold(body), _fold(title)
    fold_q = _fold("%s")                       # translate(<param>, accents, plain)
    fold_both = _fold(title + " || ' ' || " + body)
    sql = (
        "SELECT id, project_id, title, kind, updated_at, "
        f"ts_headline('simple', {fold_body}, plainto_tsquery('simple', {fold_q}), "
        "'MaxWords=30,MinWords=12,ShortWord=2,HighlightAll=false') AS snippet "
        "FROM docs WHERE project_id = %s AND ("
        f"{fold_title} ILIKE '%%' || {fold_q} || '%%' "
        f"OR {fold_body} ILIKE '%%' || {fold_q} || '%%' "
        f"OR to_tsvector('simple', {fold_both}) @@ plainto_tsquery('simple', {fold_q})) "
        f"ORDER BY ({fold_title} ILIKE '%%' || {fold_q} || '%%') DESC, updated_at DESC LIMIT %s"
    )
    with _connect() as conn:
        rows = conn.execute(
            sql, (query, project_id, query, query, query, query, limit),
        ).fetchall()
        return [dict(r) for r in rows]


class DocConflict(Exception):
    """L'édition optimiste a échoué : le doc a changé depuis la lecture du client
    (rev attendue ≠ rev courante). Le caller doit relire et refuser silencieusement
    l'écrasement (oto/#6)."""
    def __init__(self, current_rev: str):
        self.current_rev = current_rev
        super().__init__("doc modifié depuis la lecture")


def doc_rev(title: Optional[str], body_md: Optional[str]) -> str:
    """Jeton de version dérivé du CONTENU (titre+corps) — un ETag. Robuste sans
    colonne de version ni migration ; insensible à la troncature seconde d'`updated_at`
    (le row factory perd les sous-secondes). Deux écritures au même contenu = même rev."""
    h = hashlib.md5(usedforsecurity=False)
    h.update((title or "").encode("utf-8"))
    h.update(b"\x00")
    h.update((body_md or "").encode("utf-8"))
    return h.hexdigest()[:16]


# La porte par laquelle est entrée une écriture de page, gardée sur l'instantané
# qu'elle a remplacé (`doc_revisions.face`). `mcp` = un tool de l'agent
# (`session_org.FACE_MCP`) ; `rest` = les routes `/api/*` (le dashboard, un front tiers).
DOC_FACE_MCP = "mcp"
DOC_FACE_REST = "rest"
_DOC_FACES = frozenset({DOC_FACE_MCP, DOC_FACE_REST})

# oto#274 — une rafale d'enregistrements de l'écran ne fait qu'UNE version. Fenêtre FIXE,
# comptée depuis l'instantané qui a ouvert la rafale (jamais depuis la dernière frappe) :
# une session d'écriture continue produit au plus une version toutes les 5 minutes, jamais
# une seule version pour une heure de travail.
FENETRE_REGROUPEMENT = "5 minutes"


def update_doc(doc_id: int, *, title: Optional[str] = None,
               body_md: Optional[str] = None, kind: Optional[str] = None,
               edited_by: Optional[str] = None,
               description: Optional[str] = None,
               expected_rev: Optional[str] = None,
               face: Optional[str] = None,
               regroupable: bool = False,
               trace: Optional[dict] = None) -> None:
    """Écrit une page et archive l'état qu'elle remplace (`doc_revisions`).

    `face` : la porte de l'appel (`DOC_FACE_MCP` / `DOC_FACE_REST`), gardée sur
    l'instantané ; None = un appel hors des deux portes (script, test).

    `regroupable` (oto#274) : l'appelant accepte que cette écriture rejoigne la rafale
    en cours. L'instantané n'est alors PAS pris si le dernier de la page vient du même
    compte, par la face REST comme celle-ci, et a moins de `FENETRE_REGROUPEMENT` :
    l'état d'avant la rafale reste la version restaurable, et la page porte la dernière
    frappe. Tout le reste crée une version : l'agent (MCP), un autre compte, un auteur
    inconnu, une restauration (`regroupable=False`), une fenêtre dépassée.

    Le regroupement ne supprime ni ne réécrit aucune révision — il saute un `INSERT`.
    Les `id` déjà servis (restauration, liens) restent donc valides, et `expected_rev`,
    haché du contenu de `docs`, n'en dépend pas."""
    if face is not None and face not in _DOC_FACES:
        raise ValueError(f"face de page inconnue : {face!r}")
    sets: list[str] = []
    params: list = []
    if title is not None:
        sets.append("title = %s")
        params.append(title)
    if description is not None:
        # Chapô (Ship 2) — '' efface (retour au fallback dérivé à la lecture).
        sets.append("description = %s")
        params.append(description)
    if body_md is not None:
        sets.append("body_md = %s")
        params.append(body_md)
    if kind is not None:
        sets.append("kind = %s")
        params.append(kind)
    if not sets:
        return
    # Sémantique (lot 3) : titre/corps change ⇒ ré-indexer (outbox).
    if title is not None or body_md is not None:
        sets.append("embed_dirty = TRUE")
    # L'auteur de la dernière modification va avec sa date (oto#274, volet 2) : même
    # instruction, jamais l'une sans l'autre. None = écrivain inconnu, servi tel quel.
    sets.append("updated_at = NOW()")
    sets.append("updated_by = %s")
    params.append(edited_by)
    params.append(doc_id)
    with _connect() as conn:
        # Snapshot de l'état ANTÉRIEUR avant d'écrire (chaîne de versions, ADR 0032 §3 B4c).
        # FOR UPDATE verrouille la ligne → le check de rev + l'UPDATE sont un
        # compare-and-set ATOMIQUE (deux éditions concurrentes ne s'écrasent plus, oto/#6).
        prior = conn.execute("SELECT title, body_md FROM docs WHERE id = %s FOR UPDATE",
                             (doc_id,)).fetchone()
        if prior is not None and expected_rev is not None:
            cur = doc_rev(prior["title"], prior["body_md"])
            if cur != expected_rev:
                raise DocConflict(cur)
        if prior is not None and not _rejoint_la_rafale(conn, doc_id, edited_by, face,
                                                        regroupable):
            conn.execute(
                "INSERT INTO doc_revisions (doc_id, title, body_md, edited_by, face) "
                "VALUES (%s, %s, %s, %s, %s)",
                (doc_id, prior["title"], prior["body_md"], edited_by, face),
            )
        conn.execute(f"UPDATE docs SET {', '.join(sets)} WHERE id = %s", tuple(params))
        from .search import stamp_rank_vector
        stamp_rank_vector(conn, "docs", "id = %s", (doc_id,))
        # Backlinks (Ship 4) : re-extraire les liens sortants quand le corps change.
        pr = None
        if body_md is not None:
            pr = conn.execute("SELECT project_id FROM docs WHERE id = %s",
                              (doc_id,)).fetchone()
            if pr is not None:
                _backlinks.refresh_links(conn, doc_id, pr["project_id"], body_md,
                                         trace)
        # #6 C : RENOMMAGE — re-résout les référents de l'ANCIEN et du NOUVEAU titre (les
        # `[[ancien]]` se délient proprement, les `[[nouveau]]`-souches se lient).
        if title is not None and prior is not None and title != prior["title"]:
            if pr is None:
                pr = conn.execute("SELECT project_id FROM docs WHERE id = %s",
                                  (doc_id,)).fetchone()
            if pr is not None:
                _backlinks.reresolve_referrers(conn, pr["project_id"], prior["title"], title)


def _rejoint_la_rafale(conn, doc_id: int, edited_by: Optional[str],
                       face: Optional[str], regroupable: bool) -> bool:
    """Vrai si cette écriture prolonge la rafale ouverte par le dernier instantané
    (oto#274). Lu sous le `FOR UPDATE` de `update_doc` : deux écritures concurrentes
    ne voient pas le même « dernier instantané ».

    Le dernier instantané dit qui a fait la dernière écriture, et par quelle porte :
    une écriture regroupée n'en crée pas, mais elle ne s'y ajoute que si auteur et
    porte sont les mêmes. Auteur inconnu (None) : jamais regroupé — deux inconnus ne
    sont pas « le même compte »."""
    if not (regroupable and face == DOC_FACE_REST and edited_by):
        return False
    row = conn.execute(
        "SELECT edited_by, face, created_at > NOW() - %s::interval AS recente "
        "FROM doc_revisions WHERE doc_id = %s "
        "ORDER BY created_at DESC, id DESC LIMIT 1",
        (FENETRE_REGROUPEMENT, doc_id)).fetchone()
    return bool(row and row["recente"] and row["edited_by"] == edited_by
                and row["face"] == DOC_FACE_REST)


def list_doc_revisions(doc_id: int, limit: int = 50) -> list[dict]:
    """Versions antérieures d'un doc, plus récentes d'abord (ADR 0032 §3, B4c)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, title, body_md, edited_by, created_at FROM doc_revisions "
            "WHERE doc_id = %s ORDER BY created_at DESC LIMIT %s",
            (doc_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def get_doc_revision(doc_id: int, revision_id: int) -> Optional[dict]:
    """UNE version antérieure, adressée par le `id` que `list_doc_revisions` sert.

    ⚠️ Le `doc_id` est dans le WHERE, pas seulement dans la signature : sans lui, un
    id de révision appartenant à une AUTRE page restaurerait son contenu ici — une
    fuite entre projets, dont l'autz du call-site (qui ne connaît que `doc_id`) ne
    verrait rien passer. Une révision d'un autre doc rend donc None, comme une
    inexistante."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, doc_id, title, body_md, edited_by, created_at FROM doc_revisions "
            "WHERE id = %s AND doc_id = %s", (revision_id, doc_id)).fetchone()
        return dict(row) if row else None


# --- L'arbre des `docs` : mêmes deux gestes que pour les nœuds -----------------
#
# `docs.parent_id` porte une clé étrangère (`REFERENCES docs(id) ON DELETE CASCADE`),
# et ça n'empêche RIEN ici : une FK auto-référente exige que la ligne visée existe,
# pas que l'arbre soit acyclique. `UPDATE docs SET parent_id = <un descendant>` passe.
#
# Donc, comme sur `nodes` (voir le préambule de `db/nodes.py`, qui porte le raisonnement
# complet et la mesure) : les déplacements refusent le cycle, et toute récursion porte
# la clause `CYCLE`. La cascade de la FK, elle, gère les cycles toute seule ; c'est le
# `WITH RECURSIVE … UNION ALL` qui ne terminait pas.


class DocParentCycle(ValueError):
    """Ranger cette page sous ce parent fermerait une boucle dans l'arbre du projet."""

    def __init__(self, doc_id: int, parent_id: int):
        super().__init__(
            f"cycle_de_parente: la page {doc_id} ne peut pas être rangée sous "
            f"{parent_id}, qui descend d'elle")
        self.doc_id = doc_id
        self.parent_id = parent_id


# La descente, bornée par la clause `CYCLE`. Une seule définition pour les trois
# usages : compter, supprimer, déplacer — trois copies, c'était trois occasions d'en
# oublier une.
_SOUS_ARBRE = (
    "WITH RECURSIVE sub AS ("
    "    SELECT id, parent_id FROM docs WHERE id = %s"
    "  UNION ALL"
    "    SELECT d.id, d.parent_id FROM docs d JOIN sub ON d.parent_id = sub.id"
    ") CYCLE id SET boucle USING chemin "
)

# La remontée, pour la garde des déplacements — même arbitrage que sur `nodes` : on
# paie la profondeur, pas le sous-arbre.
_ASCENDANCE_DOC = (
    "WITH RECURSIVE anc AS ("
    "    SELECT id, parent_id FROM docs WHERE id = %s"
    "  UNION ALL"
    "    SELECT d.id, d.parent_id FROM docs d JOIN anc ON d.id = anc.parent_id"
    ") CYCLE id SET boucle USING chemin "
)


def _refuse_le_cycle(conn, doc_id: int, new_parent_id: Optional[int]) -> None:
    """Lève `DocParentCycle` si `new_parent_id` descend de `doc_id` (ou EST `doc_id`)."""
    if new_parent_id is None:
        return
    if conn.execute(_ASCENDANCE_DOC + "SELECT 1 FROM anc WHERE id = %s LIMIT 1",
                    (new_parent_id, doc_id)).fetchone() is not None:
        raise DocParentCycle(doc_id, new_parent_id)


_SUBTREE_SQL = _SOUS_ARBRE + "SELECT count(DISTINCT id) AS n FROM sub"


def count_doc_descendants(doc_id: int) -> int:
    """Combien de pages une suppression de `doc_id` emporterait EN PLUS d'elle-même.

    La cascade vient de la FK auto-référente (`parent_id … ON DELETE CASCADE`) : elle
    est correcte mais MUETTE, et un front ne peut pas annoncer « ceci supprimera N
    pages » sans ce compte (#657). Le sous-arbre ENTIER, pas les seuls enfants directs.

    ⚠️ Le compte EXCLUT la page elle-même. `_SOUS_ARBRE` s'amorce sur `doc_id` (une
    seule définition de la descente pour les trois usages) là où la requête d'origine
    s'amorçait sur ses enfants : d'où le `- 1`. La clause `CYCLE` peut ajouter une
    ligne de répétition si l'arbre boucle — `count(DISTINCT id)` la neutralise."""
    with _connect() as conn:
        return max(0, int(conn.execute(_SUBTREE_SQL, (doc_id,)).fetchone()["n"]) - 1)


def delete_doc(doc_id: int) -> int:
    """Supprime une page ET son sous-arbre. Retourne le nombre de DESCENDANTS partis
    avec elle (#657) — 0 pour une feuille.

    Le sous-arbre est ÉNUMÉRÉ par le DELETE lui-même (`RETURNING`) au lieu d'être
    compté par une requête d'avant : un compte pris à part serait une ESTIMATION, et
    un front qui l'affiche (« 4 pages supprimées ») afficherait un chiffre faux dès
    qu'un pair ajoute une sous-page entre les deux requêtes. Ici, le nombre rendu est
    celui des lignes que CE statement a retirées.

    La FK auto-référente (`parent_id … ON DELETE CASCADE`) reste en place et reste le
    filet : elle emporterait un descendant que l'énumération n'aurait pas vu. Elle
    n'est simplement plus le seul chemin, parce qu'elle est MUETTE — c'était tout le
    problème.

    doc_links (Ship 4) est purgée en CASCADE des deux côtés (`from_doc` ET `to_doc`) :
    supprimer une page retire ses liens sortants ET les mentions vers elle. Les favoris
    d'org des pages retirées partent dans la même transaction (`favoris.purger`), et ce
    que les travaux de transcription gardaient de ces pages aussi
    (`conservation_transcriptions.vider_des_pages`), si l'installation réduit les contenus gardés.
    """
    with _connect() as conn, conn.transaction():
        rows = conn.execute(
            _SOUS_ARBRE
            + "DELETE FROM docs WHERE id IN (SELECT id FROM sub) RETURNING id",
            (doc_id,)).fetchall()
        parties = [r["id"] for r in rows]
        _favoris.purger(conn, "doc", parties)
        _transcriptions.vider_des_pages(conn, parties)
        return max(0, len(rows) - 1)   # la page elle-même n'est pas un descendant


def doc_backlinks(doc_id: int) -> list[dict]:
    """Pages citant `doc_id` (« Cité par », Ship 4) — le filtrage d'accès est au
    call-site (capacité)."""
    with _connect() as conn:
        return _backlinks.backlinks_of(conn, doc_id)


# --- Recherche sémantique : outbox d'embeddings (lot 3) ----------------------

# Le texte indexé d'une page — titre + corps, la même matière que le FTS. Une seule
# écriture : la liste le lit, `finir_doc` en compare l'empreinte.
_DOC_EMBED_TEXT = "coalesce(title,'') || E'\\n' || coalesce(body_md,'')"


def list_dirty_docs(limit: int = 32, *, stable_s: int = 0) -> list[dict]:
    """Pages à (ré)indexer (`embed_dirty`), inchangées depuis `stable_s` secondes, hors
    de celles qu'un autre processus a réservées (`embed_file`) — le worker les draine."""
    from . import embed_file
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT id, {_DOC_EMBED_TEXT} AS text FROM docs "
            f"WHERE embed_dirty AND {embed_file.hors_bail_sql('doc', 'docs.id')} "
            "AND updated_at <= NOW() - make_interval(secs => %s) "
            "ORDER BY id LIMIT %s", (stable_s, limit)).fetchall()
        return [dict(r) for r in rows]


def doc_morceaux_stockes(doc_id: int) -> dict[int, dict]:
    """Les vecteurs posés d'une page, par rang de morceau : `{rang: {sha, embedding}}`
    (le rang 0 dans `doc_embeddings`, les suivants dans `doc_chunk_embeddings`).
    `sha` est l'empreinte du TEXTE du morceau ; `embedding` le littéral halfvec."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT 0 AS rang, content_sha AS sha, embedding::text AS embedding "
            "FROM doc_embeddings WHERE doc_id = %s "
            "UNION ALL SELECT chunk_index, content_sha, embedding::text "
            "FROM doc_chunk_embeddings WHERE doc_id = %s",
            (doc_id, doc_id)).fetchall()
    return {int(r["rang"]): {"sha": r["sha"], "embedding": r["embedding"]} for r in rows}


def poser_morceau_doc(doc_id: int, rang: int, sha: str, embedding_literal: str,
                      model: str) -> None:
    """Pose le vecteur du morceau `rang` d'une page (empreinte `sha` de son texte).
    Ne touche pas au drapeau d'indexation : la page reste à finir (`finir_doc`)."""
    with _connect() as conn:
        if rang == 0:
            conn.execute(
                "INSERT INTO doc_embeddings (doc_id, content_sha, embedding, model) "
                "VALUES (%s, %s, %s::halfvec, %s) "
                "ON CONFLICT (doc_id) DO UPDATE SET content_sha = EXCLUDED.content_sha, "
                "embedding = EXCLUDED.embedding, model = EXCLUDED.model, updated_at = NOW()",
                (doc_id, sha, embedding_literal, model))
            return
        conn.execute(
            "INSERT INTO doc_chunk_embeddings (doc_id, chunk_index, content_sha, embedding, model) "
            "VALUES (%s, %s, %s, %s::halfvec, %s) "
            "ON CONFLICT (doc_id, chunk_index) DO UPDATE SET content_sha = EXCLUDED.content_sha, "
            "embedding = EXCLUDED.embedding, model = EXCLUDED.model, updated_at = NOW()",
            (doc_id, rang, sha, embedding_literal, model))


def finir_doc(doc_id: int, morceaux: int, texte_sha: str) -> None:
    """Clôt l'indexation d'une page de `morceaux` morceaux, en UNE transaction : retire
    les vecteurs de rang au-delà, puis baisse le drapeau SI le texte est encore celui
    qui a été indexé (empreinte `texte_sha`, SHA-256 hex du texte) — une page réécrite
    pendant l'indexation reste à indexer."""
    with _connect() as conn:
        if morceaux == 0:
            conn.execute("DELETE FROM doc_embeddings WHERE doc_id = %s", (doc_id,))
        conn.execute("DELETE FROM doc_chunk_embeddings WHERE doc_id = %s AND chunk_index >= %s",
                     (doc_id, max(morceaux, 1)))
        conn.execute(
            "UPDATE docs SET embed_dirty = FALSE WHERE id = %s AND encode(sha256(convert_to("
            f"{_DOC_EMBED_TEXT}, 'UTF8')), 'hex') = %s", (doc_id, texte_sha))


def clear_embed_dirty(doc_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE docs SET embed_dirty = FALSE WHERE id = %s", (doc_id,))


def move_doc(doc_id: int, new_parent_id: Optional[int],
             *, position: Optional[int] = None) -> None:
    """Reparente ET/OU réordonne (Ship 2). `position` = INDEX cible (0-based) dans la
    fratrie de destination ; None = fin. La fratrie est RÉINDEXÉE atomiquement
    (entiers espacés ×16, même transaction) — aucune collision possible, le
    tie-break `title` du tri ne joue que sur des données pré-backfill.

    Refuse de ranger une page sous sa propre descendance (`DocParentCycle`) : même
    défaut, même correction que `db.nodes.move_page`."""
    with _connect() as conn:
        row = conn.execute("SELECT project_id FROM docs WHERE id = %s", (doc_id,)).fetchone()
        if row is None:
            return
        pid = row["project_id"]
        _refuse_le_cycle(conn, doc_id, new_parent_id)
        # Un déplacement date la page sans en connaître l'auteur ici : `updated_by`
        # repasse à NULL — l'ancien auteur n'est pas reconduit sur un geste qu'il n'a
        # pas fait (oto#274, même règle que `recent_changes`).
        conn.execute("UPDATE docs SET parent_id = %s, updated_at = NOW(), updated_by = NULL "
                     "WHERE id = %s", (new_parent_id, doc_id))
        sibs = conn.execute(
            "SELECT id FROM docs WHERE project_id = %s "
            "AND parent_id IS NOT DISTINCT FROM %s AND id <> %s "
            "ORDER BY position NULLS LAST, title, id",
            (pid, new_parent_id, doc_id)).fetchall()
        ids = [r["id"] for r in sibs]
        idx = len(ids) if position is None else max(0, min(int(position), len(ids)))
        ids.insert(idx, doc_id)
        for i, did in enumerate(ids):
            conn.execute("UPDATE docs SET position = %s WHERE id = %s", ((i + 1) * 16, did))


def move_doc_to_project(doc_id: int, target_project_id: int,
                        new_parent_id: Optional[int] = None,
                        *, position: Optional[int] = None) -> int:
    """Déplace un doc ET SON SOUS-ARBRE vers `target_project_id` (oto/#6 A4). Le doc
    racine devient enfant de `new_parent_id` (dans le projet cible ; None = racine) ;
    les relations internes du sous-arbre sont préservées. Réindexe la fratrie cible et
    RE-RÉSOUT les backlinks de chaque doc déplacé (précédence projet > KB change avec le
    contexte). Retourne le nombre de docs déplacés. Transaction unique (atomique)."""
    with _connect() as conn:
        _refuse_le_cycle(conn, doc_id, new_parent_id)
        subtree = list(dict.fromkeys(
            r["id"] for r in conn.execute(
                _SOUS_ARBRE + "SELECT id FROM sub", (doc_id,)).fetchall()))
        if not subtree:
            return 0
        conn.execute("UPDATE docs SET project_id = %s WHERE id = ANY(%s)",
                     (target_project_id, subtree))
        conn.execute("UPDATE docs SET parent_id = %s, updated_at = NOW(), updated_by = NULL "
                     "WHERE id = %s", (new_parent_id, doc_id))
        # Réindexe la fratrie de destination (mêmes entiers ×16 que move_doc).
        sibs = [r["id"] for r in conn.execute(
            "SELECT id FROM docs WHERE project_id = %s "
            "AND parent_id IS NOT DISTINCT FROM %s AND id <> %s "
            "ORDER BY position NULLS LAST, title, id",
            (target_project_id, new_parent_id, doc_id)).fetchall()]
        idx = len(sibs) if position is None else max(0, min(int(position), len(sibs)))
        sibs.insert(idx, doc_id)
        for i, did in enumerate(sibs):
            conn.execute("UPDATE docs SET position = %s WHERE id = %s", ((i + 1) * 16, did))
        # Backlinks re-résolus dans le NOUVEAU projet (mêmes hook que create/update_doc).
        for did in subtree:
            r = conn.execute("SELECT body_md FROM docs WHERE id = %s", (did,)).fetchone()
            _backlinks.refresh_links(conn, did, target_project_id, (r or {}).get("body_md") or "")
        return len(subtree)


def derive_description(body_md: str, cap: int = 140) -> str:
    """Chapô DÉRIVÉ du corps (fallback à la LECTURE — jamais stocké, on ne duplique
    pas la source) : première ligne de PROSE (headings/code/tables sautés), markdown
    strippé, cap ~140. « Vide plutôt que déchet » : rien de probant ⇒ ''."""
    for line in (body_md or "").splitlines():
        t = line.strip()
        if not t or t.startswith(("#", "```", "|", "---", "===")):
            continue
        t = re.sub(r"`{1,3}([^`]*)`{1,3}", r"\1", t)      # code inline → contenu
        t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)        # image → rien
        t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)    # [texte](url) → texte
        t = re.sub(r"^\s*(?:[-+*]|\d+\.)\s+", "", t)      # puce de liste
        t = re.sub(r"[*_~>]", "", t)                      # emphase / quote
        t = " ".join(t.split())
        if len(t) < 8:
            continue
        return t[:cap] + ("…" if len(t) > cap else "")
    return ""


def project_spine(project_id: int, *, from_doc: Optional[int] = None,
                  depth: int = 2, max_nodes: int = 200) -> dict:
    """L'ÉPINE d'un projet (Ship 2) — l'arbre des pages dans l'ORDRE CURÉ, borné en
    profondeur ET en nombre de nœuds : la carte que l'agent lit pour se repérer
    Chaque nœud = {id, title, description(fallback
    dérivé), children?, more?} ; `more` = nb d'enfants coupés (le DRILL `from_doc`
    descend une branche). Une requête, assemblage Python (arbres petits)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, parent_id, title, description, body_md FROM docs "
            "WHERE project_id = %s "
            "ORDER BY parent_id NULLS FIRST, position NULLS LAST, title",
            (project_id,)).fetchall()
    by_parent: dict = {}
    by_id: dict = {}
    for r in rows:
        by_id[r["id"]] = r
        by_parent.setdefault(r["parent_id"], []).append(r)
    budget = {"n": 0}

    def _node(r: dict, d: int) -> dict:
        budget["n"] += 1
        out = {"id": r["id"], "title": r["title"],
               "description": r["description"] or derive_description(r["body_md"])}
        if not r["description"]:
            # Chapô DÉRIVÉ du corps (jamais stocké) : il SUIT donc le corps à chaque
            # édition. Sans ce drapeau, réécrire le seul `body_md` se lit comme un
            # écrasement silencieux de la description — signalé le 14/08 sur des pages
            # dont les unes gardaient leur chapô (stocké) et les autres non (dérivé),
            # ce qui a fait conclure à un comportement non déterministe.
            out["description_derived"] = True
        kids = by_parent.get(r["id"], [])
        if not kids:
            return out
        if d <= 0 or budget["n"] >= max_nodes:
            out["more"] = _count_subtree(r["id"])
            return out
        shown = []
        for k in kids:
            if budget["n"] >= max_nodes:
                out["more"] = len(kids) - len(shown)
                break
            shown.append(_node(k, d - 1))
        out["children"] = shown
        return out

    def _count_subtree(did) -> int:
        n = 0
        stack = [did]
        while stack:
            for k in by_parent.get(stack.pop(), []):
                n += 1
                stack.append(k["id"])
        return n

    if from_doc is not None:
        root = by_id.get(int(from_doc))
        roots = [root] if root is not None else []
    else:
        roots = by_parent.get(None, [])
    tree = []
    for r in roots:
        if budget["n"] >= max_nodes:
            break
        tree.append(_node(r, max(depth, 1)))
    out = {"pages": len(rows), "root_doc": from_doc, "tree": tree}
    if len(tree) < len(roots):
        out["more_roots"] = len(roots) - len(tree)
    return out


# --- Journal d'activité du projet (incrément 5) ------------------------------
def log_project_activity(project_id: int, sub: Optional[str], action: str,
                         detail: Optional[str] = None) -> None:
    """Best-effort : ne jamais faire échouer la mutation principale sur un log raté."""
    try:
        with _connect() as conn:
            conn.execute(
                "INSERT INTO project_activity (project_id, sub, action, detail) "
                "VALUES (%s, %s, %s, %s)", (project_id, sub, action, detail),
            )
    except Exception:
        logger.warning("log_project_activity échoué (project=%s action=%s)", project_id, action)


def list_project_activity(project_id: int, limit: int = 50) -> list[dict]:
    """Journal du projet, plus récent d'abord. Enrichi de l'IDENTITÉ de l'auteur
    (`actor_name`/`actor_email`, résolus depuis `users` par le `sub` loggé) — l'Historique
    du dashboard affiche « par X » réel plutôt qu'un sub opaque (refonte UX, ADR 0032).
    LEFT JOIN : un sub inconnu (compte supprimé / action système) → actor null, best-effort."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT pa.sub, pa.action, pa.detail, pa.created_at, "
            "       u.name AS actor_name, u.email AS actor_email "
            "FROM project_activity pa LEFT JOIN users u ON u.sub = pa.sub "
            "WHERE pa.project_id = %s ORDER BY pa.created_at DESC LIMIT %s",
            (project_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]


# --- Fichiers bruts d'un projet (carte « Autre document », ADR 0032 §3) -------
_PFILE_COLS = ("id, project_id, s3_key, filename, mime, size_bytes, title, "
               "description, summary, public, public_url, created_by, created_at, "
               "expires_at")

# L'échéance d'un fichier GARDÉ pour un temps (un gros fichier déposé par parties,
# `large_uploads.keep_days`) : passée, la boucle `fichiers_echus` le retire, objet et
# ligne. NULL = gardé tant qu'on ne le supprime pas — tout fichier d'avant, et tout
# fichier déposé autrement. Posée par la révision `20261202_1132_file_expiry` ET par le
# démarrage (`_init`, sous garde de catalogue), même DDL.
COLONNE_EXPIRES_AT = "expires_at"
DDL_COLONNE_EXPIRES_AT = (f"ALTER TABLE project_files ADD COLUMN IF NOT EXISTS "
                          f"{COLONNE_EXPIRES_AT} TIMESTAMPTZ")
DDL_INDEX_EXPIRES_AT = ("CREATE INDEX IF NOT EXISTS idx_project_files_expires "
                        "ON project_files(expires_at) WHERE expires_at IS NOT NULL")


def add_project_file(project_id: int, s3_key: str, filename: str, *,
                     mime: Optional[str] = None, size_bytes: Optional[int] = None,
                     title: Optional[str] = None, description: Optional[str] = None,
                     created_by: Optional[str] = None, expires_at=None) -> dict:
    """Enregistre un fichier brut (déjà uploadé en S3) attaché au projet. Le blob
    durable vit dans Object Storage (`s3_key`) ; cette ligne porte sa métadonnée.
    `expires_at` (datetime) : la date où `fichiers_echus` le retire ; None = gardé."""
    with _connect() as conn:
        row = conn.execute(
            "INSERT INTO project_files (project_id, s3_key, filename, mime, "
            "size_bytes, title, description, created_by, expires_at) "
            f"VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {_PFILE_COLS}",
            (project_id, s3_key, filename, mime, size_bytes, title, description, created_by,
             expires_at),
        ).fetchone()
        conn.execute("UPDATE projects SET updated_at = NOW() WHERE id = %s", (project_id,))
        return dict(row)


def list_project_files(project_id: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_PFILE_COLS} FROM project_files WHERE project_id = %s "
            "ORDER BY created_at DESC",
            (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def project_files_expired(limit: int, pas_avant: datetime) -> list[dict]:
    """Les fichiers dont l'échéance est passée (après `pas_avant`,
    `objets_a_retirer.pas_avant`), les plus anciens d'abord."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, project_id, s3_key, filename, title, expires_at FROM project_files "
            "WHERE expires_at <= NOW() AND expires_at >= %s "
            "ORDER BY expires_at LIMIT %s", (pas_avant, limit),
        ).fetchall()
        return [dict(r) for r in rows]


def gros_fichiers_anciens(vie_s: int, pas_avant: datetime) -> dict[str, int]:
    """Ce que `pas_avant` écarte des deux purges : fichiers échus, dépôts jamais clos."""
    with _connect() as conn:
        return dict(conn.execute(
            "SELECT (SELECT count(*) FROM project_files WHERE expires_at < %(b)s) AS fichiers, "
            "  (SELECT count(*) FROM large_upload_slots "
            "    WHERE opened_at + make_interval(secs => %(v)s) < %(b)s) AS depots",
            {"b": pas_avant, "v": int(vie_s)}).fetchone())


def project_files_large_active(org_id: int) -> list[dict]:
    """Les gros fichiers non échus (`expires_at` à venir) des projets qui PEUVENT vivre
    dans l'org `org_id` : possédés par l'org, par une de ses équipes, ou par un compte
    (l'org d'un projet perso se résout ensuite, `large_uploads._org_du_projet`). Rend
    `project_id` et `size_bytes` — de quoi tenir le plafond de l'org."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT f.project_id, f.size_bytes FROM project_files f "
            "JOIN projects p ON p.id = f.project_id "
            "WHERE f.expires_at IS NOT NULL AND f.expires_at > NOW() AND ("
            "  p.owner_type = 'user'"
            "  OR (p.owner_type = 'org' AND p.owner_id = %(org)s::text)"
            "  OR (p.owner_type = 'group' AND p.owner_id IN ("
            "      SELECT id::text FROM org_groups WHERE org_id = %(org)s)))",
            {"org": int(org_id)}).fetchall()
        return [dict(r) for r in rows]


def cles_de_fichiers_projet(cles: list[str]) -> set[str]:
    """Parmi `cles`, celles qu'une ligne de `project_files` référence."""
    if not cles:
        return set()
    with _connect() as conn:
        rows = conn.execute("SELECT s3_key FROM project_files WHERE s3_key = ANY(%s)",
                            (list(cles),)).fetchall()
        return {r["s3_key"] for r in rows}


class VerrouOccupe(Exception):
    """Le verrou d'un périmètre de gros fichiers n'a pas été obtenu dans le délai."""


#: Le délai d'attente du verrou (ms) : la section qu'il protège ne fait que des
#: lectures et une écriture en base, jamais d'appel au stockage.
VERROU_GROS_FICHIERS_MS = 2000
#: L'attente d'un autre verrou (ms) pour les requêtes faites SOUS ce verrou.
ATTENTE_SOUS_VERROU_MS = 5000


@contextmanager
def verrou_gros_fichiers(perimetre: str) -> Iterator[None]:
    """Le verrou consultatif d'un PÉRIMÈTRE de gros fichiers (une org), pris DANS la
    transaction d'écriture du bloc (`transaction_d_ecriture`) : chaque `_connect()`
    imbriqué — le droit, les octets actifs, le jeton, la ligne — réutilise la même
    connexion, et l'écriture est validée avec le verrou, à la sortie du bloc. Une
    seule connexion du pool par appel. Attente bornée (`VERROU_GROS_FICHIERS_MS`) :
    au-delà, `VerrouOccupe`. Le bloc ne fait AUCUN appel au stockage."""
    with transaction_d_ecriture():
        with _connect() as conn:
            conn.execute(f"SET LOCAL lock_timeout = {int(VERROU_GROS_FICHIERS_MS)}")
            try:
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                             ("large_project_files:" + perimetre,))
            except psycopg.errors.LockNotAvailable:
                raise VerrouOccupe(perimetre) from None
            # Le verrou tenu, les requêtes de la section gardent une attente bornée.
            conn.execute(f"SET LOCAL lock_timeout = {int(ATTENTE_SOUS_VERROU_MS)}")
        yield


def gros_depots_ouverts(perimetre: str, vie_s: int) -> int:
    """Combien de dépôts de gros fichiers ce périmètre a d'ouverts (moins de `vie_s`
    secondes). À lire SOUS `verrou_gros_fichiers`, avec la réservation qu'il autorise."""
    with _connect() as conn:
        return int(conn.execute(
            "SELECT count(*) AS n FROM large_upload_slots WHERE perimetre = %s "
            "AND opened_at > clock_timestamp() - make_interval(secs => %s)",
            (perimetre, int(vie_s))).fetchone()["n"])


def reserver_gros_depot(project_id: int, perimetre: str, s3_key: str) -> int:
    """Pose la ligne d'un dépôt ouvert ; rend son numéro (séquence du serveur)."""
    with _connect() as conn:
        return int(conn.execute(
            "INSERT INTO large_upload_slots (project_id, perimetre, s3_key) "
            "VALUES (%s, %s, %s) RETURNING id",
            (int(project_id), perimetre, s3_key)).fetchone()["id"])


def liberer_gros_depot(s3_key: str) -> None:
    """Retire la ligne du dépôt ouvert sous `s3_key` (clos, abandonné ou refusé)."""
    with _connect() as conn:
        conn.execute("DELETE FROM large_upload_slots WHERE s3_key = %s", (s3_key,))


def gros_depots_echus(vie_s: int, pas_avant: datetime) -> list[str]:
    """Les clés de stockage des dépôts que plus aucun lien ne peut clore (ouverts depuis
    `vie_s` secondes ou plus, échus après `pas_avant`). Leur ligne reste : on la retire une fois l'objet traité
    (`liberer_gros_depot`)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT s3_key FROM large_upload_slots "
            "WHERE opened_at <= clock_timestamp() - make_interval(secs => %(v)s) "
            "  AND opened_at + make_interval(secs => %(v)s) >= %(b)s "
            "ORDER BY opened_at", {"v": int(vie_s), "b": pas_avant}).fetchall()
        return [r["s3_key"] for r in rows]


def _like_litteral(texte: str) -> str:
    """Le texte cherché, ses jokers LIKE neutralisés : `rapport_2026` ne doit pas
    trouver `rapport-2026`, ni `100%` tout le projet."""
    return texte.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def page_project_files(project_id: int, *, name_contains: Optional[str] = None,
                       limit: Optional[int] = None, offset: int = 0) -> tuple[list[dict], int]:
    """Une PAGE des fichiers d'un projet, du plus récent au plus ancien, et le `total`
    du jeu filtré. Filtre et page se font EN BASE : un projet de mille fichiers ne
    se charge pas pour en rendre cinquante.

    `name_contains` : sous-chaîne cherchée dans `filename` et `title`, insensible à la
    casse et aux accents (même repli que la recherche). `limit=None` = tout le jeu
    filtré (la liste du tableau de bord) ; l'appelant borne. Tri stable
    (`created_at DESC, id DESC`) : deux fichiers du même instant ne changent pas de
    page d'un appel à l'autre."""
    where, params = "project_id = %s", [project_id]
    if name_contains:
        texte = _fold("coalesce(filename,'') || ' ' || coalesce(title,'')")
        where += f" AND {texte} ILIKE '%%' || {_fold('%s')} || '%%'"
        params.append(_like_litteral(name_contains))
    with _connect() as conn:
        total = conn.execute(
            f"SELECT count(*) AS n FROM project_files WHERE {where}", params,
        ).fetchone()["n"]
        sql = (f"SELECT {_PFILE_COLS} FROM project_files WHERE {where} "
               "ORDER BY created_at DESC, id DESC")
        page_params = list(params)
        if limit is not None:
            sql += " LIMIT %s"
            page_params.append(limit)
        if offset:
            sql += " OFFSET %s"
            page_params.append(offset)
        rows = conn.execute(sql, page_params).fetchall()
        return [dict(r) for r in rows], int(total)


def get_project_file(file_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_PFILE_COLS} FROM project_files WHERE id = %s", (file_id,),
        ).fetchone()
        return dict(row) if row else None


# ── Texte extrait des fichiers (#298) ────────────────────────────────────────

# Combien de fois on retente un échec IMPRÉVU avant d'abandonner. Les autres statuts
# ne se retentent pas du tout (un fichier chiffré ne changera pas d'avis) ; celui-ci
# peut venir d'un fichier tronqué à l'upload, donc mérite une seconde chance — mais
# pas une file qui se repasse le même fichier pour toujours.
MAX_EXTRACT_ATTEMPTS = 3


def files_pending_extraction(limit: int = 20, sauf: Iterable[int] = ()) -> list[dict]:
    """Les fichiers à extraire, les plus récents d'abord, `sauf` ceux-là (que l'appelant
    n'a pas pu lire cette fois). `created_by` : la personne qui a déposé le fichier.

    **L'absence de ligne EST la file** : un fichier sans texte extrait est un fichier
    à traiter. Pas de drapeau à poser à l'upload, donc pas d'état à réconcilier — et
    un backfill est gratuit, puisque les fichiers déjà déposés sont, par construction,
    déjà dans la file.

    S'y ajoutent les échecs IMPRÉVUS pas encore épuisés. Les autres statuts sont
    terminaux et n'y reviennent jamais.
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT f.id, f.project_id, f.s3_key, f.filename, f.mime, f.size_bytes, "
            "f.created_by FROM project_files f "
            "LEFT JOIN project_file_texts t ON t.file_id = f.id "
            "WHERE (t.file_id IS NULL "
            "   OR (t.status = 'failed' AND t.attempts < %s)) "
            "AND f.id <> ALL(%s::bigint[]) "
            "ORDER BY f.created_at DESC LIMIT %s",
            (MAX_EXTRACT_ATTEMPTS, list(sauf), limit),
        ).fetchall()
        return [dict(r) for r in rows]


def save_extracted_text(file_id: int, *, status: str, text: str = "",
                        pages: Optional[int] = None, detail: str = "") -> None:
    """Enregistre le résultat d'une extraction — succès comme refus.

    ⚠️ **Un refus s'écrit aussi**, et c'est tout l'intérêt : sans ligne, le fichier
    reviendrait dans la file à chaque passage. C'est ce qui distingue « on a regardé,
    ce format n'est pas supporté » de « on n'a pas encore regardé » — pour la file
    comme pour l'interface.

    `attempts` s'incrémente au ré-essai plutôt que de repartir de zéro : c'est le
    compteur qui borne la reprise d'un échec imprévu."""
    with _connect() as conn:
        conn.execute(
            # `embed_dirty` : une extraction RÉUSSIE entre dans la file d'indexation
            # sémantique (premier morceau seul, `aux_embed.list_dirty_files`).
            "INSERT INTO project_file_texts "
            "  (file_id, status, extracted_text, pages, detail, embed_dirty) "
            "VALUES (%s, %s, %s, %s, %s, %s = 'ok') "
            "ON CONFLICT (file_id) DO UPDATE SET "
            "  status = EXCLUDED.status, extracted_text = EXCLUDED.extracted_text, "
            "  pages = EXCLUDED.pages, detail = EXCLUDED.detail, "
            "  attempts = project_file_texts.attempts + 1, extracted_at = NOW(), "
            "  embed_dirty = EXCLUDED.embed_dirty",
            (file_id, status, text, pages, detail, status),
        )
        from .search import stamp_rank_vector
        stamp_rank_vector(conn, "project_file_texts", "file_id = %s", (file_id,))


def get_extracted_text(file_id: int) -> Optional[dict]:
    """L'état d'extraction d'un fichier, ou None s'il n'a pas encore été regardé."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT file_id, status, extracted_text, pages, detail, attempts, "
            "extracted_at FROM project_file_texts WHERE file_id = %s", (file_id,),
        ).fetchone()
        return dict(row) if row else None


def delete_project_file(file_id: int) -> Optional[dict]:
    """Supprime la ligne et met son objet dans la file de retrait, d'un seul geste ; rend
    `{s3_key}` (ou None si inconnu). Un gros fichier (`expires_at`) partira avec toutes ses
    versions. À n'appeler que par `large_uploads.supprimer_fichier_projet`.

    Le texte extrait part avec (CASCADE) : aucune ligne d'extraction ne survit à son
    fichier, donc aucune tâche fantôme ne revient dans la file."""
    cles = objets_a_retirer.deplacer(
        "project_files", [file_id], toutes_versions="expires_at IS NOT NULL",
        project_id="project_id")
    return {"s3_key": cles[0]} if cles else None


def set_project_file_public(file_id: int, public: bool,
                            public_url: Optional[str]) -> Optional[dict]:
    """Bascule l'état public d'un fichier (ADR 0032 §3, B4b) ; renvoie la ligne à jour, ou
    None si elle n'existe plus. L'accès est celui de l'OBJET : les autres lignes qui le
    désignent (deux dépôts identiques d'avant les clés par dépôt) prennent le même état."""
    with _connect() as conn:
        rows = conn.execute(
            f"UPDATE project_files SET public = %s, public_url = %s WHERE s3_key = "
            f"  (SELECT s3_key FROM project_files WHERE id = %s) RETURNING {_PFILE_COLS}",
            (public, public_url, file_id),
        ).fetchall()
        return next((dict(r) for r in rows if r["id"] == file_id), None)


# --- Copie profonde d'un projet (« modèle », ADR 0032 §7 B5a) -----------------
def _provision_tableau(owner_type: str, owner_id: str, src_ref: str, *,
                       seed: bool, context_org_id: Optional[int]) -> Optional[str]:
    """Matérialise un namespace datastore FRAIS pour l'instance de projet (ADR 0032 §6,
    amendement 2026-07-01) : nouveau namespace possédé par `(owner_type, owner_id)`, même
    **schéma** que la source (le vivier repart isolé), nom dérivé du nom source rendu unique.
    `seed=True` copie aussi les **rows** d'amorce (mode `seeded`) ; sinon vivier vide (`empty`).
    Retourne le `target_ref` du nouveau namespace (son id en str), ou `None` si la source est
    introuvable / le ref malformé → l'appelant garde le pointeur d'origine (dégradation sûre).
    `context_org_id` = celle de la copie : un vivier personnel naît dans l'org où la copie
    est rangée (oto#160)."""
    try:
        src_ns_id = int(src_ref)
    except (TypeError, ValueError):
        return None
    src_ns = get_datastore_by_id(src_ns_id)
    if src_ns is None:
        return None
    base = src_ns["datastore"]
    new_id: Optional[int] = None
    candidate = base
    for i in range(1, 100):   # dérive un nom unique chez le nouveau propriétaire
        try:
            new_id = create_datastore(owner_type, owner_id, candidate,
                                      context_org_id=context_org_id)
            break
        except ValueError:
            candidate = f"{base}-{i}"
    if new_id is None:
        return None
    if src_ns.get("schema"):
        set_datastore_schema(new_id, src_ns["schema"])
    if seed:
        for r in datastore_list_rows(src_ns_id, limit=None):
            datastore_insert_row(new_id, r["row_id"], r.get("data") or {})
    return str(new_id)


def duplicate_project(src_id: int, new_name: str, owner_type: str, owner_id: str,
                      copied_by: Optional[str] = None,
                      context_org_id: Optional[int] = None, *,
                      lisible: Callable[[str, str], bool]) -> int:
    """Copie un projet en un NOUVEAU projet possédé par `(owner_type, owner_id)` :
    brief + arbre des docs (hiérarchie préservée) + liens (label/role/config) +
    fichiers bruts (copie S3, repartis PRIVÉS ; un gros fichier temporaire n'est pas
    copié, un avertissement le dit). Un lien `procedure` vers une procédure
    d'une AUTRE org est COPIÉ dans l'org cible (non destructif, slug suffixé) et le lien
    repointé dessus (sinon le lien pendrait sur l'org source, illisible / fuite) ; une
    procédure déjà dans l'org cible garde son pointeur (savoir partagé). Un lien `tableau` est par défaut un
    **pointeur** vers le même namespace (réutilisation par référence, `config.provision`
    absent/`shared`) ; en mode **`empty`/`seeded`** (ADR §6) il est **provisionné** — un
    namespace FRAIS (même schéma, rows optionnelles) pour que chaque instance ait son
    vivier isolé. La copie n'est jamais un modèle elle-même (`is_template=false` par
    défaut). Un lien tableau `shared` vers un namespace d'un AUTRE propriétaire est
    re-provisionné à vide (anti-fuite inter-org) ; un lien dont le namespace ne résout
    plus est ignoré (pas de dead_link répliqué) — oto-backend#112. Retourne
    `(nouvel id, warnings)`."""
    from .. import media_store

    src = get_project_by_id(src_id)
    if src is None:
        raise ValueError(f"projet source #{src_id} introuvable")

    # `context_org_id` = l'org de CONTEXTE d'une copie PERSONNELLE (ADR 0030 amendé,
    # ADR 0068) : la copie est rangée dans l'org où l'on travaille sans y être
    # partagée. NULL pour une copie org/group, dont le contexte se dérive de l'owner.
    new_id = create_project(owner_type, owner_id, new_name,
                            brief_md=src.get("brief_md", ""), created_by=copied_by,
                            context_org_id=context_org_id)

    # Arbre des docs : copie niveau par niveau, en remappant parent_id src→cible.
    docs = list_docs_for_project(src_id)
    id_map: dict[int, int] = {}
    remaining = list(docs)
    # Itère jusqu'à ce que chaque doc ait son parent déjà copié (les racines d'abord).
    while remaining:
        progressed = False
        still: list[dict] = []
        for d in remaining:
            parent = d.get("parent_id")
            if parent is None or parent in id_map:
                new_parent = id_map.get(parent) if parent is not None else None
                id_map[d["id"]] = create_doc(
                    new_id, d["title"], parent_id=new_parent,
                    body_md=d.get("body_md", ""), kind=d.get("kind", "doc"),
                    created_by=copied_by)
                progressed = True
            else:
                still.append(d)
        if not progressed:   # cycle/parent orphelin (ne devrait pas arriver) : rattache à la racine
            for d in still:
                id_map[d["id"]] = create_doc(
                    new_id, d["title"], parent_id=None,
                    body_md=d.get("body_md", ""), kind=d.get("kind", "doc"),
                    created_by=copied_by)
            break
        remaining = still

    # Liens typés : label + role + config préservés (le « pourquoi » suit l'entité).
    # Un lien `tableau` en mode « provisionné » (config.provision ∈ {empty, seeded}, ADR
    # 0032 §6) NE recopie PAS le pointeur : il matérialise un namespace FRAIS (même schéma,
    # rows si seeded) possédé par la copie, et le lien pointe dessus → vivier isolé par
    # instance. `config.provision` reste sur le lien copié : re-copier re-provisionne.
    warnings: list[str] = []
    for link in list_project_links(src_id):
        target_ref = link["target_ref"]
        if link["target_type"] == "tableau":
            mode = (link.get("config") or {}).get("provision")
            # `datastore_id` : posé par `list_project_links` sur un tableau DANS la portée
            # du projet source, et sur lui seul. Un identifiant pris ailleurs (lien posé
            # avant la garde de `op=link`) se traite comme un lien mort : le recopier en
            # mode `seeded` versait les lignes d'un tableau tiers dans la copie.
            src_ns = (get_datastore_by_id(int(target_ref))
                      if str(target_ref).isdigit() and link.get("datastore_id") is not None
                      else None)
            label = link.get("label") or (src_ns or {}).get("datastore") or f"#{target_ref}"
            if src_ns is None:
                # Lien mort dans la source (namespace supprimé/introuvable) : on NE le
                # réplique PAS, sinon la copie hérite d'un dead_link (oto-backend#112).
                warnings.append(f"tableau « {label} » : lien ignoré (la source ne résout plus).")
                continue
            # ⚠️ **Le COPIEUR doit lire la source** (`lisible`, la règle de contenu de
            # l'appelant — la couche `db` ne la connaît pas). Lire le projet n'est pas
            # lire ses tableaux : sans cette garde, `seeded` versait chez le copieur
            # les lignes d'un tableau qu'il ne voit pas, et `empty`/le re-provisionnement
            # son schéma. Le lien est écarté, la copie continue.
            if not lisible(_type_partage("tableau"), str(target_ref)):
                warnings.append(f"tableau « {label} » : lien ignoré (source illisible pour toi).")
                continue
            if mode in ("empty", "seeded"):
                target_ref = _provision_tableau(
                    owner_type, owner_id, target_ref, seed=(mode == "seeded"),
                    context_org_id=context_org_id) or target_ref
            elif not (src_ns.get("owner_type") == owner_type
                      and str(src_ns.get("owner_id")) == str(owner_id)):
                # Pointeur par défaut (`shared`) vers un namespace d'un AUTRE propriétaire =
                # fuite inter-org : la copie exposerait les données privées de la source
                # (oto-backend#112). On matérialise un vivier VIERGE (même schéma, 0 row)
                # possédé par la copie ; l'utilisateur y refait SON travail.
                fresh = _provision_tableau(owner_type, owner_id, target_ref, seed=False,
                                           context_org_id=context_org_id)
                if fresh is None:
                    warnings.append(f"tableau « {label} » : lien ignoré (re-provisionnement impossible).")
                    continue
                target_ref = fresh
                warnings.append(f"tableau « {label} » : re-provisionné à vide "
                                "(la source appartient à une autre org — pas de pointeur vers ses données).")
        elif link["target_type"] == "procedure" and owner_type == "org" and str(target_ref).isdigit():
            # Une procédure est org-scopée. Copier un projet dans une AUTRE org sans copier
            # ses procédures laisserait des liens vers l'org SOURCE (illisibles / fuite) —
            # même problème que les tableaux `shared`. Si la procédure appartient déjà à
            # l'org cible, on garde le pointeur (savoir partagé de l'org) ; sinon on la COPIE
            # dans l'org cible (non destructif, slug suffixé) et on repointe le lien dessus.
            from .. import org_store
            # `procedure_id` : la procédure est dans la portée du projet source. Sinon,
            # lien mort — la copier versait le corps d'une procédure tierce dans l'org cible.
            src_instr = (org_store.get_instruction_by_id(int(target_ref))
                         if link.get("procedure_id") is not None else None)
            label = link.get("label") or (src_instr or {}).get("title") or f"#{target_ref}"
            if src_instr is None:
                warnings.append(f"procédure « {label} » : lien ignoré (la source ne résout plus).")
                continue
            # Comparaison sur le PROPRIÉTAIRE, pas sur l'org parente : une procédure
            # d'ÉQUIPE de l'org cible a le même `org_id` que celle-ci et passait donc
            # pour « déjà chez la cible » — le lien copié pointait alors une procédure
            # que l'org ne possède pas (#681).
            if (str(src_instr["owner_type"]), str(src_instr["owner_id"])) != ("org", str(owner_id)):
                # Même garde que les tableaux : on ne recopie pas le corps d'une
                # procédure que le copieur ne lit pas.
                if not lisible(_type_partage("procedure"), str(target_ref)):
                    warnings.append(f"procédure « {label} » : lien ignoré (source illisible pour toi).")
                    continue
                try:
                    copied = org_store.copy_instruction_to_owner(
                        int(target_ref), "org", owner_id, set_by=copied_by)
                    target_ref = str(copied["id"])
                except Exception:
                    logger.warning("duplicate_project: copie procédure #%s échouée", target_ref)
                    warnings.append(f"procédure « {label} » : copie impossible, lien ignoré.")
                    continue
        elif link["target_type"] == "recette":
            # Une recette appartient à une ORG et se désigne par son slug dans la portée du
            # projet. La copie garde le pointeur seulement si elle peut encore le résoudre
            # (même org, ou une org qui a sa propre recette de ce slug) ; sinon le lien
            # naîtrait mort — et la recette ne se recopie pas : c'est du code, à publier
            # par une personne dans l'org cible (`_code_humain`).
            label = link.get("label") or link.get("title") or str(target_ref)
            if not recettes_dans_la_portee(new_id, [target_ref]):
                warnings.append(f"recette « {label} » : lien ignoré (absente de la portée "
                                "de la copie).")
                continue
        add_project_link(new_id, link["target_type"], target_ref,
                         label=link.get("label"), role=link.get("role"),
                         config=link.get("config") or None,
                         slot=link.get("slot"))

    # Fichiers bruts : copie S3 server-side, la copie repart privée (public=false).
    for f in list_project_files(src_id):
        if f.get("expires_at") is not None:
            # Un gros fichier (`large_uploads`) n'est jamais recopié : il ne vit que par
            # le droit et sous le plafond de son org, jugés au dépôt — une copie les
            # contournerait (et `copy_object` s'arrête à 5 Go).
            warnings.append(f"fichier « {f.get('title') or f['filename']} » : gros "
                            "fichier temporaire, non copié (le redéposer dans la copie).")
            continue
        try:
            new_key = media_store.copy_object(f["s3_key"], "project-files", str(new_id))
        except Exception:
            logger.warning("duplicate_project: copie S3 échouée (file=%s)", f.get("id"))
            continue
        add_project_file(new_id, new_key, f["filename"], mime=f.get("mime"),
                         size_bytes=f.get("size_bytes"), title=f.get("title"),
                         description=f.get("description"), created_by=copied_by)

    log_project_activity(new_id, copied_by, "project.copy", f"from #{src_id}")
    return new_id, warnings
