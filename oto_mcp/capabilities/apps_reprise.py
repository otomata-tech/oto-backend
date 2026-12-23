"""La REPRISE d'un partage d'app échu : ce qu'elle ranime, comment elle se juge, comment
elle se dit (`docs/apps.md` § Rôles d'une app, « Qui tient quel rôle »).

Reposer un partage sur un principal qui en tient un ÉCHU reprend la même ligne
(`db.grant_resource`) : le rôle d'app et le périmètre de lignes qu'elle porte redeviennent
vivants. Deux gestes le font — `oto_resource op=share` et l'acceptation d'un partage en
attente (`partage_en_attente.honorer`) — et tous deux passent par ici : une reprise se
juge et se dit de la même façon, quel que soit le chemin."""
from __future__ import annotations

from typing import Optional

from .. import db

APP = "app"


def ranime(kind: str, rid, principal: Optional[tuple[str, str]]) -> Optional[dict]:
    """Ce que reposer le partage de `principal` RANIME : `{app_role, app_scope}` de son
    partage échu. None = rien à reprendre (autre ressource, partage vivant, ou aucun)."""
    if kind != APP or principal is None:
        return None
    return next(({"app_role": g["app_role"], "app_scope": g["app_scope"]}
                 for g in db.apps.expired_app_grants(str(rid))
                 if (g["principal_type"], str(g["principal_id"])) == principal), None)


def juger(kind: str, rid, role: Optional[str], principal: Optional[tuple[str, str]],
          reprise: Optional[dict]) -> None:
    """Le standard de sécurité des apps sur le partage `role` à `principal` (None = une
    adresse sans compte), AVANT de l'écrire : 400 `app_security_standard` sinon, quand
    l'instance l'exige.

    - Utiliser EXPOSE l'app (on écrit par elle sans la modifier) : jugée entière, sur les
      périmètres vivants et celui que la `reprise` (`ranime`) retrouve. Voir n'écrit rien
      par l'app (`app_view_only`) ; Modifier / Gérer réécrit le manifeste ; un partage à
      qui possède déjà l'app n'expose rien de plus.
    - Tout autre partage qui ranime un périmètre se juge comme `oto_apps op=set_scope`
      le poserait (`apps.juger_un_perimetre`)."""
    from . import apps
    if kind != APP:
        return
    utiliser = role in apps.ROLES_QUI_ECRIVENT_PAR_L_APP
    perimetre = (reprise or {}).get("app_scope")
    if not utiliser and not perimetre:
        return
    row = db.apps.get(int(rid))
    if row is None:
        return
    proprietaire = (row.get("owner_type"), str(row.get("owner_id")))
    if utiliser and principal != proprietaire:
        apps.exiger_le_standard_de_l_app(
            row, "op=share", f"would be shared as Use ({role})",
            scopes=apps.portees(row) + ([perimetre] if perimetre else []))
    elif perimetre:
        apps.juger_un_perimetre(row, "op=share", principal, {}, perimetre)


def dite_a_qui_partage(rid, reprise: Optional[dict]) -> dict:
    """La reprise, dite à qui gouverne l'app : `reopened`, le rôle d'app et le périmètre
    retrouvés, comme `oto_apps op=roles` les sert. Vide sans reprise."""
    if reprise is None:
        return {}
    from .apps import perimetre_servi
    return {"reopened": True, "app_role": reprise["app_role"],
            "scope": perimetre_servi((db.apps.get(int(rid)) or {}).get("manifest"),
                                     reprise["app_scope"])}


def dite_au_beneficiaire(rid, sub: str, reprise: Optional[dict]) -> dict:
    """La reprise, dite à la personne qui la reçoit (partage déjà écrit) : `reopened`, son
    rôle d'app, et les tableaux dont le périmètre borne ses lignes — parmi ceux que l'app
    lui montre (`apps_roles.resserrer`). Les colonnes et les valeurs du périmètre ne se
    servent qu'à qui gouverne l'app (`op=roles`). Vide sans reprise."""
    if reprise is None:
        return {}
    from . import apps_roles
    bornes: list[str] = []
    row = db.apps.get(int(rid)) if reprise["app_scope"] else None
    if row is not None:
        choix = apps_roles.choix_du_lecteur(sub, row)
        # Un périmètre ne borne que sous un partage RETENU : jamais qui modifie l'app.
        if ("user", sub) in choix["partages"]:
            vus = apps_roles.resserrer(row.get("manifest") or {}, choix["role"])["tables"]
            bornes = sorted(a for a, t in vus.items()
                            if str(t.get("table")) in reprise["app_scope"])
    return {"reopened": True, "app_role": reprise["app_role"],
            "scoped_tables": bornes or None}
