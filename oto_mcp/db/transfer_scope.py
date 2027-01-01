"""Ce qu'un jeton de lecture d'org laisse derrière lui, compté — jamais nommé.

Des nombres par genre, sans titre, nom ni identifiant : les objets personnels des membres
rangés dans l'org, ceux qu'un autre propriétaire lui a partagés, ses nœuds natifs, ses
connexions. La règle de rangement est celle des listes (`ownership.mes_objets_ici`) : un
objet personnel vit dans l'org où il a été créé, sinon dans la maison de son propriétaire.
"""
from __future__ import annotations

from ._conn import _connect
from ._partage_vivant import PARTAGE_VIVANT_G


def _types() -> dict[str, str]:
    """Les genres comptés, et leur valeur en base dans `resource_grants.resource_type`."""
    from .. import ownership    # paresseux : `ownership` importe `db`
    return {"projects": "project", "datastores": "datastore_namespace",
            "procedures": ownership.TYPE_RESSOURCE_PROCEDURE, "apps": "app",
            "pages": "doc"}


_OBJETS = """
WITH equipes AS (SELECT id::text AS id FROM org_groups WHERE org_id = %(org)s),
     maison AS (SELECT sub FROM org_members WHERE org_id = %(org)s AND is_active),
     objets AS (
        SELECT 'project' AS type, id::text AS id, owner_type, owner_id::text AS owner_id,
               context_org_id FROM projects
        UNION ALL SELECT 'datastore_namespace', id::text, owner_type, owner_id::text,
               context_org_id FROM user_datastores
        UNION ALL SELECT 'app', id::text, owner_type, owner_id::text, context_org_id
               FROM apps
        UNION ALL SELECT %(procedure)s, id::text, owner_type, owner_id::text, NULL
               FROM org_instructions
        UNION ALL SELECT 'doc', d.id::text, p.owner_type, p.owner_id::text,
               p.context_org_id FROM docs d JOIN projects p ON p.id = d.project_id),
     situes AS (
        SELECT type, id,
               (owner_type = 'org' AND owner_id = %(org)s::text)
               OR (owner_type = 'group' AND owner_id IN (SELECT id FROM equipes)) AS a_l_org,
               owner_type = 'user' AND (context_org_id = %(org)s OR (context_org_id IS NULL
                   AND owner_id IN (SELECT sub FROM maison))) AS personnel
        FROM objets)
"""


def _par_genre(org_id: int, requete: str) -> dict[str, int]:
    types = _types()
    with _connect() as conn:
        lignes = conn.execute(_OBJETS + requete, {"org": org_id,
                                                  "procedure": types["procedures"]}).fetchall()
    lus = {r["type"]: int(r["n"]) for r in lignes}
    return {genre: lus.get(type_, 0) for genre, type_ in types.items()}


def personnels(org_id: int) -> dict[str, int]:
    """Les objets personnels rangés dans l'org, par genre. Une page suit son projet : elle
    ne se compte pas à part."""
    lus = _par_genre(org_id, "SELECT type, count(*) AS n FROM situes "
                             "WHERE personnel AND type <> 'doc' GROUP BY type")
    lus.pop("pages")
    return lus


def recus(org_id: int) -> dict[str, int]:
    """Les objets d'un autre propriétaire partagés à l'org ou à l'une de ses équipes, par
    genre — hors objets personnels rangés ici, comptés par `personnels`."""
    return _par_genre(
        org_id,
        "SELECT s.type, count(DISTINCT s.id) AS n FROM resource_grants g "
        "JOIN situes s ON s.type = g.resource_type AND s.id = g.resource_id "
        "WHERE NOT s.a_l_org AND NOT s.personnel "
        "AND ((g.principal_type = 'org' AND g.principal_id = %(org)s::text) "
        "  OR (g.principal_type = 'group' AND g.principal_id IN (SELECT id FROM equipes))) "
        f"AND {PARTAGE_VIVANT_G} GROUP BY s.type")


def noeuds_natifs(org_id: int) -> int:
    """Les nœuds de l'org et de ses équipes qui ne sont ni un guide (`delivery`), ni la
    conversion d'un projet, tableau ou procédure — ceux-là se lisent par leur route."""
    with _connect() as conn:
        return int(conn.execute(
            "SELECT count(*) AS n FROM nodes n WHERE n.kind <> 'ligne' "
            "AND n.props->>'legacy' IS NULL AND n.props->>'delivery' IS NULL "
            "AND ((n.owner_type = 'org' AND n.owner_id = %(org)s::text) "
            "  OR (n.owner_type = 'group' AND n.owner_id IN "
            "      (SELECT id::text FROM org_groups WHERE org_id = %(org)s)))",
            {"org": org_id}).fetchone()["n"])


def connexions(org_id: int) -> list[dict]:
    """`[{level, connector, count}]` : les connexions de l'org, de ses équipes et de ses
    membres en elle. Ni compte, ni propriétaire, ni secret."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT entity_type AS level, connector, count(*) AS n FROM connector_credentials "
            "WHERE (entity_type = 'org' AND entity_id = %(org)s::text) "
            "   OR (entity_type = 'group' AND entity_id IN "
            "       (SELECT id::text FROM org_groups WHERE org_id = %(org)s)) "
            "   OR (entity_type = 'member' AND split_part(entity_id, ':', 1) = %(org)s::text) "
            "GROUP BY entity_type, connector ORDER BY entity_type, connector",
            {"org": org_id}).fetchall()
    return [{"level": r["level"], "connector": r["connector"], "count": int(r["n"])}
            for r in rows]
