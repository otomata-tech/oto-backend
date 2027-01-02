"""Les noms publics de projet (`<nom>.mcp.<domaine>`) qui restent réservés.

Un nom est à UN projet tant que sa ligne le porte, publié ou non (`projects.mcp_slug`,
unique). Il lui reste après :

- **un changement de nom** : `garder` écrit l'ancien au journal du projet
  (`ACTION_NOM_GARDE`), dans la transaction qui pose le nouveau. Le journal dit aussi les
  noms publiés auparavant (`project.publish_mcp`, `<mode>:<nom>`) : ils comptent de même.
  Quand plusieurs projets ont porté un nom, il est au dernier qui l'a eu ;
- **l'effacement de l'org** : la ligne et son journal partent, l'EMPREINTE du nom reste au
  reçu de la demande (`org_erasures.receipt`, `RECU`), sans propriétaire : personne ne le
  reprend.

Les noms du mode `secret` ne sont pas concernés : générés, ils ne se republient jamais.
"""
from __future__ import annotations

import hashlib
from typing import Iterable

#: L'événement du journal d'un projet qui garde le nom qu'il vient de quitter (`detail`).
ACTION_NOM_GARDE = "project.mcp_name_kept"
ACTION_PUBLICATION = "project.publish_mcp"
#: Les modes dont le nom est choisi, donc réservé.
_MODES_A_NOM_CHOISI = ("anonymous", "org")
#: La clé du reçu d'effacement qui porte les empreintes.
RECU = "noms_publics"


def empreinte(nom: str) -> str:
    """L'empreinte d'un nom, telle que le reçu d'un effacement la garde."""
    return hashlib.sha256(f"projects.mcp_slug:{nom}".encode()).hexdigest()


def verrouiller(conn) -> None:
    """Un seul changement de nom à la fois, jusqu'à la fin de la transaction : la lecture
    de `pris` et l'écriture qui la suit ne se croisent pas."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('projects.mcp_slug'))")


def pris(conn, project_id: int, nom: str) -> bool:
    """`nom` est-il réservé à un autre que ce projet ?"""
    porteur = conn.execute("SELECT id FROM projects WHERE mcp_slug = %s", (nom,)).fetchone()
    if porteur:
        return int(porteur["id"]) != int(project_id)
    dernier = conn.execute(
        "SELECT project_id FROM project_activity "
        "WHERE (action = %s AND detail = %s) OR (action = %s AND detail = ANY(%s)) "
        "ORDER BY id DESC LIMIT 1",
        (ACTION_NOM_GARDE, nom, ACTION_PUBLICATION,
         [f"{mode}:{nom}" for mode in _MODES_A_NOM_CHOISI])).fetchone()
    if dernier:
        return int(dernier["project_id"]) != int(project_id)
    return conn.execute(
        "SELECT 1 FROM org_erasures WHERE receipt -> %s @> to_jsonb(%s::text) LIMIT 1",
        (RECU, empreinte(nom))).fetchone() is not None


def garder(conn, project_id: int, nouveau: str) -> None:
    """Réserve à ce projet le nom qu'il porte, s'il en prend un autre. À appeler dans la
    transaction qui pose `nouveau`, avant elle."""
    conn.execute(
        "INSERT INTO project_activity (project_id, action, detail) "
        "SELECT id, %s, mcp_slug FROM projects "
        "WHERE id = %s AND mcp_slug IS NOT NULL AND mcp_slug <> %s AND mcp_access <> 'secret'",
        (ACTION_NOM_GARDE, project_id, nouveau))


def empreintes(conn, condition: str, params: dict) -> list[str]:
    """Les empreintes de tous les noms réservés aux projets de `condition` (un prédicat
    sur `projects`), portés ou quittés."""
    noms: Iterable[str] = {r["nom"] for r in conn.execute(
        f"WITH partants AS (SELECT id, mcp_slug, mcp_access FROM projects WHERE {condition}) "
        "SELECT mcp_slug AS nom FROM partants "
        " WHERE mcp_slug IS NOT NULL AND mcp_access <> 'secret' "
        "UNION SELECT a.detail FROM project_activity a JOIN partants p ON p.id = a.project_id "
        "       WHERE a.action = %(garde)s AND a.detail IS NOT NULL "
        "UNION SELECT split_part(a.detail, ':', 2) FROM project_activity a "
        "       JOIN partants p ON p.id = a.project_id "
        "       WHERE a.action = %(publie)s AND split_part(a.detail, ':', 1) = ANY(%(modes)s)",
        {**params, "garde": ACTION_NOM_GARDE, "publie": ACTION_PUBLICATION,
         "modes": list(_MODES_A_NOM_CHOISI)}).fetchall()}
    return sorted(empreinte(n) for n in noms if n)
