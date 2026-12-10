"""Le partage par défaut d'une org : ce qu'un objet NEUF reçoit d'office, par type.

**Privé par défaut, toujours.** Le code ne partage jamais d'office un objet neuf : seul
ce réglage, posé par un admin de l'org, le fait pour tous. Une valeur par type d'objet,
`{"app": "aucun" | "lecture" | "ecriture"}` ; lu par `oto_apps op=create`. Sans
réglage : `aucun` pour chaque type.

⚠️ **Un agent n'a pas de partage par défaut** (01/12/2026) : ce qui se partage, ce sont
les connecteurs de quelqu'un, et partager un agent, c'est laisser d'autres agir avec les
siens. Aucun réglage, ni d'org ni personnel, ne le partage à sa naissance : il naît
privé, et son propriétaire le partage nommément (`oto_trigger op=share`). Poser la clé
`agent` (ou `preset_agent`) est refusé nommément (`agent_default_sharing_removed`) ; une
telle clé encore stockée est ignorée à la lecture, et la révision
`20261201_1720_agents_sans_office` les retire. Les partages qu'un réglage avait posés
d'office restent tels quels, en écriture et marqués (décision du 03/12/2026) : leur sort
se règle avec celui du réglage.

Une app accepte `ecriture` : elle n'a pas d'identité à elle — chaque geste d'une app
ouverte agit au nom de son LECTEUR, borné par les droits de son AUTEUR (le dernier à
l'avoir écrite, `apps_appel.py`), et le manifeste se rejuge contre qui la modifie.
`lecture` pose un partage `viewer` : l'org OUVRE l'app neuve sans en cliquer les
boutons (View ; un geste exige Use, `contributor`). C'est le sens du mot — « lecture » —
et celui du défaut : privé, puis le moins qui serve. Ouvrir les boutons à l'org est un
partage Use nommé (`oto_resource_v2 op=share role=contributor`), ou `ecriture`.

**Une valeur stockée illisible LÈVE** (`default_sharing_unreadable`) : un réglage qu'on ne
sait pas lire n'est ni `aucun` ni autre chose — le deviner ouvrirait ou fermerait en
silence. L'admin le repose.

Le partage né du réglage est MARQUÉ (`db.MARQUE_PARTAGE_PAR_DEFAUT` en `granted_by`) : il
se retire sans toucher aux partages faits à la main.

MCP seul, par la console `oto_org_settings domain=partage_par_defaut` (`org_console.py`) :
`get` membre, `set` admin de l'org.
"""
from __future__ import annotations

from typing import Optional

from ... import db
from .. import _acces_agent
from .._types import AuthzDenied

AUCUN, LECTURE, ECRITURE = "aucun", "lecture", "ecriture"

#: Par type d'objet : les valeurs qu'il accepte.
TYPES: dict[str, tuple[str, ...]] = {"app": (AUCUN, LECTURE, ECRITURE)}

#: Les clés d'agent retirées le 01/12/2026 : les poser est refusé NOMMÉMENT
#: (`agent_default_sharing_removed`), pas comme un type inconnu.
RETIRES = ("agent", "preset_agent")

#: Ce que vaut un type non posé. Égal à son défaut, il ne se stocke pas.
DEFAUTS: dict[str, str] = {"app": AUCUN}

#: Le rôle du partage posé à la naissance, par valeur.
ROLES = {LECTURE: "viewer", ECRITURE: "editor"}


def _illisible(org_id: int, stocke) -> AuthzDenied:
    return AuthzDenied(
        409, "default_sharing_unreadable",
        f"Le partage par défaut stocké pour l'org #{org_id} est illisible ({stocke!r}) : "
        "un admin de l'org le repose (`oto_org_settings domain=partage_par_defaut "
        "op=set`). Rien n'a été partagé.")


def lire(org_id: int) -> dict[str, str]:
    """Le réglage de l'org, une valeur par clé connue (`DEFAUTS` quand rien n'est posé).
    Ignore les clés d'agent retirées (`RETIRES`) ; lève `default_sharing_unreadable` sur
    toute autre valeur stockée qu'on ne sait pas lire."""
    stocke = db.partage_par_defaut_stocke(org_id)
    reglage = dict(DEFAUTS)
    if stocke is None:
        return reglage
    if not isinstance(stocke, dict):
        raise _illisible(org_id, stocke)
    for t, v in stocke.items():
        # Une clé d'agent retirée encore stockée (l'ancien code a pu la reposer entre la
        # révision et la montée) ne règle plus rien : ignorée, jamais un refus qui
        # bloquerait l'org. Le prochain `poser` la fait disparaître.
        if t in RETIRES:
            continue
        if t not in TYPES or v not in TYPES[t]:
            raise _illisible(org_id, stocke)
        reglage[t] = v
    return reglage


def role_a_la_naissance(org_id: int, type_objet: str) -> Optional[str]:
    """Le rôle du partage à toute l'org qu'un objet NEUF de ce type reçoit, ou None."""
    return ROLES.get(lire(org_id)[type_objet])


def poser(org_id: int, partage: Optional[dict]) -> dict[str, str]:
    """Pose les types nommés dans `partage` (les autres gardent leur valeur) et rend le
    réglage appliqué. Rien n'est écrit si une seule valeur est refusée."""
    if not partage:
        raise AuthzDenied(400, "missing_default_sharing",
                          "`partage` requis pour set : {type: valeur}, "
                          f"types : {', '.join(TYPES)}.")
    for t, v in partage.items():
        if t in RETIRES:
            raise AuthzDenied(410, "agent_default_sharing_removed",
                              _acces_agent.motif_partage_d_office(
                                  f"La clé `{t}` du partage par défaut"))
        if t not in TYPES:
            raise AuthzDenied(400, "unknown_type",
                              f"Type inconnu : {t} — connus : {', '.join(TYPES)}. "
                              "Rien n'a été modifié.")
        if v not in TYPES[t]:
            raise AuthzDenied(400, "invalid_default_sharing",
                              f"`{t}` vaut {' | '.join(TYPES[t])} (reçu {v!r}). "
                              "Rien n'a été modifié.")
    reglage = {**lire(org_id), **partage}
    a_stocker = {t: v for t, v in reglage.items() if v != DEFAUTS[t]}
    if not db.poser_partage_par_defaut(org_id, a_stocker or None):
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    return reglage


def servi(org_id: int, reglage: dict[str, str]) -> dict:
    return {"org_id": org_id, "partage_par_defaut": reglage,
            "values": {t: list(v) for t, v in TYPES.items()}}
