"""Rendre un contenu lisible SANS LOGIN ne sort pas d'une conversation (04/09/2026).

Décision d'Alexis, après l'inventaire des chemins d'élargissement de portée : « org =
explicite, public = interdit à l'agent ». Élargir vers l'org reste possible à un agent,
mais jamais par défaut ; ouvrir au web ne lui est plus possible du tout.

**Pourquoi cette asymétrie.** Un contenu d'org reste dans une population nommée, dont
les membres ont un compte, un contrat et un administrateur : l'élargissement se répare.
Un contenu servi sans login est indexable, recopiable, et ne se reprend pas — le
retirer n'efface pas ce qui a été lu. Le geste n'a pas la même réversibilité, il n'a
donc pas le même régime.

**Deux gardes.** `reserver_a_une_personne` est un contrôle : la session d'une personne
dans le tableau de bord, reconnue positivement (`session_tableau_de_bord`), ou un refus.
C'est celle des projets publiés sans compte. `refuser_si_agent` refuse une conversation
d'agent, sur le canal que pose l'adaptateur ; `tests/test_canal_d_appel.py` lit ce canal
sur le montage réel des deux faces.
"""
from __future__ import annotations

from typing import Optional

from .. import config, ownership, session_tableau_de_bord
from ..db import projects as db_projects
from ._types import AuthzDenied, DeclaredError, ResolvedCtx

#: Le refus de `exiger_appartenance` — déclaré tel quel par chaque capacité qui publie.
REFUS_HORS_ORG = DeclaredError(
    403, "publish_requires_membership",
    "publier (endpoint MCP sans login, page ou fichier public) exige d'être membre de "
    "l'org propriétaire du projet — de l'org parente pour un projet d'équipe, le "
    "propriétaire lui-même pour un projet personnel ; un gérant extérieur ne publie pas")

#: Le refus de `refuser_mode_en_pause`, déclaré de même.
REFUS_MODE_EN_PAUSE = DeclaredError(
    403, "secret_link_paused",
    "publier un projet par lien secret (`mcp_access=secret`, audience `secret`) : ce "
    "partage est arrêté pour l'instant — rien n'est publié ; partager à des personnes "
    "nommées, ou publier en mode `org`")


def en_pause(access_mode: Optional[str]) -> bool:
    """Ce mode de publication est-il en pause (`db.projects.MCP_ACCESS_EN_PAUSE`) ?"""
    return access_mode in db_projects.MCP_ACCESS_EN_PAUSE


#: Un projet publié qui change de propriétaire n'est plus publié (`db.reparent_project`) :
#: dit avant le geste (fiche `op=get`, demande de confirmation), puis après.
AVIS_DE_TRANSFERT = ("Ce projet est publié : le transférer arrête sa publication, à refaire "
                     "ensuite depuis le tableau de bord.")
PUBLICATION_ARRETEE = ("La publication de ce projet est arrêtée. Pour le publier de nouveau, "
                       "refais-le depuis le tableau de bord.")


def avis_de_transfert(projet: Optional[dict]) -> Optional[str]:
    """Ce qu'un transfert de ce projet arrêterait, ou None s'il n'est pas publié."""
    publie = (projet or {}).get("mcp_access", "off") != "off"
    return AVIS_DE_TRANSFERT if publie else None


def refuser_mode_en_pause(access_mode: str) -> None:
    """Refuse de publier dans un mode en pause (`db.projects.MCP_ACCESS_EN_PAUSE`), pour
    tout appelant et sans se rabattre sur un autre mode. Dépublier n'est pas concerné."""
    if en_pause(access_mode):
        raise AuthzDenied(
            403, "secret_link_paused",
            "Le partage par lien secret est arrêté pour l'instant : rien n'a été publié. "
            "Partage le projet à des personnes nommées, qui se connectent avec leur "
            "compte (`oto_resource op=share audience=person`), ou publie-le en mode "
            "`org`, pour les membres de l'org.")


#: Le refus de `reserver_a_une_personne`, déclaré de même.
REFUS_SANS_PERSONNE = DeclaredError(
    403, "publication_reservee_a_l_humain",
    "publier un projet lisible sans compte autrement que depuis la session d'une personne "
    "(tableau de bord) : appel MCP, jeton d'API, service, autre application OAuth, "
    "consultation « en tant que », origine inconnue, ou serveur qui ne déclare pas son "
    "tableau de bord (OTO_DASHBOARD_CLIENT_IDS) — rien n'est publié ; publier pour l'org "
    "reste ouvert")


#: Ce que lit la personne, selon ce qui écarte sa requête du tableau de bord ;
#: `{tableau}` : l'adresse servie à son compte.
_ECARTS = {
    session_tableau_de_bord.PORTEUR:
        "Rendre un contenu lisible sans compte se fait depuis le tableau de bord, par une "
        "personne connectée : ni un jeton d'API ni un service ne publie. Ouvrez {tableau}.",
    session_tableau_de_bord.CLIENT:
        "Rendre un contenu lisible sans compte se fait depuis le tableau de bord, pas "
        "depuis une autre application : connectez-vous à {tableau} pour le faire.",
    session_tableau_de_bord.VUE:
        "Rendre un contenu lisible sans compte se fait sous son propre compte, jamais "
        "« en tant que » un autre.",
    session_tableau_de_bord.REGLAGE:
        "Ce serveur ne déclare pas l'application de son tableau de bord : c'est un réglage "
        "du serveur (OTO_DASHBOARD_CLIENT_IDS), à poser par qui l'administre. Votre compte "
        "et vos droits ne sont pas en cause.",
}


def reserver_a_une_personne(ctx: ResolvedCtx, quoi: str, ou_le_faire: str) -> None:
    """Ouvrir un contenu SANS COMPTE demande la session d'une personne sur la face REST.

    Elle se reconnaît POSITIVEMENT : le canal posé par l'adaptateur (`ctx.channel`) et la
    session du tableau de bord (`session_tableau_de_bord.ecart`). Tout le reste est refusé,
    origine inconnue comprise.
    À appeler dans la fonction qui écrit l'ouverture, avant toute écriture
    (`tests/test_ouvertures_sans_compte.py` le vérifie sur le source). Refermer n'est
    jamais concerné. `quoi` et `ou_le_faire` : voir `refuser_si_agent`."""
    refuser_si_agent(ctx, quoi, ou_le_faire)
    ecart = (session_tableau_de_bord.ecart() if ctx.channel == "rest"
             else session_tableau_de_bord.PORTEUR)
    if ecart is None:
        return
    raise AuthzDenied(403, "publication_reservee_a_l_humain",
                      _ECARTS[ecart].format(tableau=config.dashboard_url_for(ctx.sub))
                      + " Rien n'a été publié. Publier pour l'org reste possible.")


#: Le refus d'`exiger_publiable` sur un projet archivé, déclaré par les mêmes.
REFUS_PROJET_ARCHIVE = DeclaredError(
    409, "project_archived",
    "publier l'endpoint d'un projet archivé, quel que soit le mode : le désarchiver "
    "d'abord — rien n'est publié")


def refuser_si_agent(ctx: ResolvedCtx, quoi: str, ou_le_faire: str) -> None:
    """Refuse une ouverture SANS LOGIN demandée depuis une conversation d'agent.

    `quoi` = ce qui deviendrait lisible, en clair et au concret (« this page »,
    « this project and the tables linked to it ») — pas le nom de l'op. Texte lu par
    l'agent seul (face MCP) : en anglais (docs/conventions.md).
    `ou_le_faire` = le geste humain équivalent. Un refus qui ne dit pas par où passer
    n'arrête pas la demande, il la déplace : l'agent réessaie autrement, et c'est là
    qu'on perd le contrôle qu'on croyait poser.
    """
    if ctx.channel != "mcp":
        return
    raise AuthzDenied(
        403, "publication_reservee_a_l_humain",
        f"An agent cannot make {quoi} readable WITHOUT LOGIN. What is served "
        "without an account can be indexed and copied: withdrawing it does not erase "
        f"what was read, so the gesture needs a person. {ou_le_faire} "
        "Tell whoever you are talking to rather than looking for another path — "
        "widening to the org is still possible, opening to the web is not.")


def exiger_publiable(row: dict) -> None:
    """Ce projet peut-il être publié en endpoint MCP, quel que soit le mode ? Appelée par
    `publish_project_mcp`, et avant lui par chaque capacité qui déclare le refus."""
    if row.get("archived_at") is not None:
        raise AuthzDenied(
            409, "project_archived",
            "Ce projet est archivé : désarchive-le avant de le publier. Rien n'a été "
            "publié.")


def exiger_appartenance(sub: str, project_id: int) -> None:
    """Publier exige d'appartenir au propriétaire du projet (#1176) — LE point de décision
    de toute publication : endpoint MCP (`oto_project op=publish_mcp`, `oto_resource`
    audience public/secret, les deux faces), page publique (`oto_doc op=set_public`),
    fichier public (`me.project_file.set_public`). La règle elle-même est
    `ownership.can_publish` ; ce qui s'ajoute ici, c'est le refus NOMMÉ.

    Elle s'ajoute au droit du geste, elle ne le remplace pas : le caller a déjà gaté
    `can_govern` (endpoint) ou `write` (page, fichier).

    **Ce qu'elle tient, à la différence de `refuser_si_agent`.** C'est un contrôle
    d'accès, sur les deux faces et pour tout appelant : l'endpoint publié résout clés et
    quota SOUS L'ORG PROPRIÉTAIRE, et un gérant (`manager`, grantable à quiconque) qui
    n'en est pas membre ouvrait au public l'usage de clés qui ne sont pas les siennes.

    Seule l'OUVERTURE est gardée : dépublier, refermer une page ou un fichier réduit la
    portée et reste ouvert à qui gouverne."""
    if not ownership.can_publish(sub, "project", str(project_id)):
        raise AuthzDenied(
            403, "publish_requires_membership",
            "Publier ce projet (endpoint sans login, page ou fichier public) est réservé "
            "aux membres de l'org qui le possède — de l'org parente pour un projet "
            "d'équipe, à son propriétaire pour un projet personnel. Tu le gouvernes sans "
            "en être membre : tu peux le modifier et le partager à des personnes, pas "
            "l'ouvrir au web sous les clés et le quota de cette org. Demande à l'un de "
            "ses membres de publier.")
