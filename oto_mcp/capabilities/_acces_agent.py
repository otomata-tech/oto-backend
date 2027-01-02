"""Qui peut VOIR, MODIFIER et PARTAGER un agent hébergé (`runner_triggers`).

Avant ce module, tout membre de l'org modifiait ou supprimait l'agent de n'importe
qui — et l'agent continuait de tourner SOUS SON PROPRIÉTAIRE, avec ses connexions.
Désormais un agent est à son propriétaire ; il le PARTAGE nommément :

- `owner`  — celui au nom de qui l'agent tourne (`runner_triggers.sub`) ;
- `admin`  — un admin de l'org de l'agent : tout, comme le propriétaire ;
- `editor` — un partage `write` (personne ou équipe de l'org, ou l'org entière) : le modifie,
  l'allume, l'éteint, le lance (`lancable`), vide sa file. Il ne le supprime pas, ne
  change pas sa porte de webhook et ne le partage pas : ce sont des gestes de propriétaire ;
- `viewer` — un partage `read` : le lit, sans les corps de livraison (des données
  de tiers reçues par le webhook).

Les partages vivent dans `resource_grants`, sous le kind `runner_trigger`
(`ownership.py`). ⚠️ **On ne partage qu'à l'intérieur de l'org de l'agent** : un
agent tient les clés de l'org et les connexions de son propriétaire ; le confier à
quelqu'un du dehors lui ouvrirait les deux. D'où ses propres verbes (`share`,
`unshare`, `shares` sur `runner.triggers`) plutôt qu'`oto_resource`, qui sait
partager hors de l'org et à une adresse sans compte.

⚠️ **Le partage ne change pas l'identité d'exécution** : l'agent tourne toujours
sous son propriétaire, quel que soit celui qui l'a modifié — ou lancé à la main
(`lancable`, 22/12/2026). Partager en écriture, c'est confier son identité — le front le
dit au moment de partager.

⚠️ **Un agent posé sur l'ABONNEMENT personnel de son propriétaire** ne se modifie que
par lui (`_abonnement.peut_agir_pour`), et par ceux à qui IL prête son forfait pour cet
agent (`forfaits_pretes`) — c'est à lui seul de le prêter, agent par agent. Deux prêts :
- NOMMÉ (04/10/2026, inchangé) : un partage en écriture À UNE PERSONNE posé par lui.
  Nommer est le geste ; ni `op=lend`, ni lien au modèle ;
- COLLECTIF (29/10/2026) : un partage en écriture posé par lui à une ÉQUIPE ou à
  l'ORG entière ne prête QUE sous `op=lend`, qui mémorise le modèle du moment — un
  autre modèle le rend caduc (fail-closed), qui emprunte par lui n'y pose pas un autre
  modèle d'abonnement, et le transfert l'efface (`db.reprendre_trigger`). Il ne se pose
  ni ne se retire que par le titulaire (ni admin d'org, ni éditeur, ni admin de
  plateforme), et n'est jamais rétroactif. `op=lend` est le geste.
Ne prêtent jamais : un partage posé par un admin (`granted_by` ≠ propriétaire), ceux
qu'une révision ou un réglage avait posés d'office (marqués), ceux
d'un ancien propriétaire.
⚠️ **Quand son org le sert par son POOL exclusif** (l'org a réglé `mode = pool` pour la
famille où l'agent tourne, `org_subscription_pool`), ses travaux ne tournent que sur des
abonnements PRÊTÉS à l'org, jamais sur celui du propriétaire : un partage en écriture
que le PROPRIÉTAIRE a posé à une équipe ou à l'org le rend modifiable par leurs membres
sans `op=lend` (`db._forfait_prete_par_le_pool`), comme le partage d'org que la révision
0035 a posé d'office (`db.MARQUES_D_ORG_EN_POOL`, gardé le 03/12/2026 : l'existant ne
bouge pour personne), et le partage que le don a laissé à celui qui donne
(`db.MARQUE_GARDE_AU_DON`) le rend modifiable par lui. Ne comptent jamais (admin,
ancien réglage `partage_par_defaut`, partages collectifs d'un ancien propriétaire) : le
pool retire le forfait du jeu, pas l'identité sous laquelle l'agent agit. Lié au modèle comme le prêt
collectif (`collectif` dans `exiger_le_droit_de_modifier`). Le mode non réglé, où le pool
ne fait que COMPLÉTER, garde la règle du prêt. Quitter le pool éteint et liste les
agents qu'un autre que leur propriétaire a changés en dernier
(`db.eteindre_les_retouches_d_autrui`).
⚠️ **`give`** rend l'agent ÉTEINT (22/12/2026) : il agira avec les comptes du destinataire,
c'est à lui de l'allumer (`db.reprendre_trigger(eteindre=True)`). Il ne prête
JAMAIS le forfait du destinataire ni ne partage l'agent à l'org : il le partage et le
prête lui-même (`op=share`, `op=lend`). `keep_previous_owner` (défaut true) garde l'ancien
propriétaire en éditeur nommé, partage MARQUÉ (`db.MARQUE_GARDE_AU_DON`) : il ne prête
rien, et n'ouvre l'écriture qu'en pool exclusif. Un geste de personne (`give_human_only`).
⚠️ Le prêt ne change PAS l'identité d'exécution : l'agent tourne toujours sous son
propriétaire, à l'horloge comme au webhook. POSER un agent sur un abonnement reste au
propriétaire.
"""
from __future__ import annotations

from typing import Callable, Literal, Optional

from .. import db, group_store, ownership, roles, runner_hook, runner_models
from ._types import AuthzDenied, ResolvedCtx

KIND = "runner_trigger"

#: Le refus de tout geste qui réglerait un partage d'agent posé d'office, retiré le
#: 01/12/2026 : `oto_trigger op=default_sharing`, `default_sharing` envoyé à l'outil, la
#: clé `agent` ou `preset_agent` du réglage d'org `partage_par_defaut`. (`private`, lui,
#: passe sans effet : un front l'envoie à chaque création.) Refusé nommément, jamais accepté puis ignoré : un réglage qui
#: semble enregistré mais ne fait rien trompe celui qui le pose.
PARTAGE_D_OFFICE_RETIRE = "agent_default_sharing_removed"
PARTAGE_D_OFFICE_RETIRE_DECLARE = (
    "un partage d'agent posé d'office (`op=default_sharing`, `default_sharing`, clé "
    "`agent` ou `preset_agent` de `partage_par_defaut`) : retiré le "
    "01/12/2026, un agent naît privé et se partage nommément (`op=share`)")


def motif_partage_d_office(geste: str) -> str:
    """Le motif du refus `PARTAGE_D_OFFICE_RETIRE` (410), qui dit quoi faire à la place.
    Chaque appelant lève lui-même `AuthzDenied(410, "agent_default_sharing_removed", …)` :
    le refus déclaré reste atteignable depuis sa capacité."""
    return (f"{geste} : retiré le 01/12/2026. Un agent naît privé, toujours ; son "
            "propriétaire le partage nommément (`oto_trigger op=share`). Rien n'a été "
            "modifié.")

Acces = Literal["owner", "admin", "editor", "viewer"]
ECRIRE: tuple[str, ...] = ("owner", "admin", "editor")
GOUVERNER: tuple[str, ...] = ("owner", "admin")


# --- Le kind d'`ownership` ------------------------------------------------------

def _proprietaire(rid: str) -> Optional[tuple[str, str]]:
    t = db.trigger_sans_org(int(rid)) if str(rid).isdigit() else None
    return ("user", str(t["sub"])) if t else None


def _reparenter(rid: str, new_owner_type: str, new_owner_id: str) -> None:
    """Un agent appartient à une PERSONNE (c'est elle qu'il incarne) : il ne passe
    ni à une équipe ni à une org. Il change de main ÉTEINT, comme par `op=give`."""
    if new_owner_type != "user":
        raise ValueError("un agent appartient à une personne de son org, jamais à "
                         "une équipe ou à une org : il tourne sous son identité.")
    t = db.trigger_sans_org(int(rid))
    if t is None or db.reprendre_trigger(int(rid), int(t["org_id"]), new_owner_id,
                                         eteindre=True) is None:
        raise ValueError(f"agent #{rid} introuvable")


def _org_de(rid: str) -> Optional[int]:
    t = db.trigger_sans_org(int(rid)) if str(rid).isdigit() else None
    return int(t["org_id"]) if t else None


ownership.register_kind(KIND, ownership.ResourceKind(
    owner_getter=_proprietaire, reparent=_reparenter, context_org=_org_de))


# --- Le niveau d'accès ----------------------------------------------------------

#: Lit les partages d'une liste d'objets : (ids, principaux de l'appelant) →
#: {id: 'write' | 'read'}, le meilleur partage vivant de chacun.
LirePartages = Callable[[list[int], list[tuple[str, str]]], dict[int, str]]


def niveaux_d_objets(sub: str, org_id: int, objets: list[dict],
                     lire_partages: Optional[LirePartages]) -> dict[int, Optional[str]]:
    """Le niveau de `sub` sur chacun des `objets` de `org_id` — des lignes qui portent
    `id` et `sub` (leur propriétaire) — None = aucun niveau. Les niveaux des agents,
    servis à tout objet d'org qui appartient à une personne ; seule la lecture des
    partages lui est propre. `lire_partages=None` : un objet qui ne se partage pas —
    ni éditeur ni lecteur, seulement son propriétaire et les admins de son org. Une
    requête de partages pour toute la liste."""
    autrui = [t for t in objets if t.get("sub") != sub]
    # Rien à lire quand l'appelant possède tout ce qu'on lui montre : le cas
    # courant, et celui d'une création — qui ne doit pas payer une lecture de rôle.
    admin = bool(autrui) and roles.is_org_admin(sub, org_id)
    a_lire = [int(t["id"]) for t in autrui if not admin and lire_partages]
    partages = (lire_partages(a_lire,
                              ownership.accessor_scope(sub).principal_pairs())
                if a_lire else {})
    out: dict[int, Optional[str]] = {}
    for t in objets:
        i = int(t["id"])
        if t.get("sub") == sub:
            out[i] = "owner"
        elif admin:
            out[i] = "admin"
        else:
            out[i] = {"write": "editor", "read": "viewer"}.get(partages.get(i, ""))
    return out


def niveaux(sub: str, org_id: int, agents: list[dict]) -> dict[int, Optional[str]]:
    """Le niveau de `sub` sur chacun des `agents` (lignes de `runner_triggers` de
    `org_id`) — None = il ne le voit pas."""
    return niveaux_d_objets(sub, org_id, agents, db.partages_d_agents)


def niveau(sub: str, org_id: int, agent: dict) -> Optional[str]:
    return niveaux(sub, org_id, [agent])[int(agent["id"])]


def sur_le_forfait_d_autrui(sub: str, agent: dict) -> bool:
    """L'agent tourne-t-il sur l'abonnement PERSONNEL d'un autre que `sub` ? Même
    lecture que la garde d'écriture (`db.update_trigger`) : le modèle STOCKÉ."""
    proprietaire = agent.get("sub")
    return (agent.get("model") in runner_models.MODELES_PERSONNELS
            and bool(proprietaire) and proprietaire != sub)


def forfaits_pretes(sub: str, agents: list[dict]) -> set[int]:
    """Parmi `agents`, ceux qui tournent sur le forfait d'un autre ET dont ce
    propriétaire prête le forfait à `sub` (`db._forfait_prete`). Une requête pour toute la liste, aucune
    quand rien ne tourne sur le forfait d'autrui (le cas courant)."""
    a_lire = [int(t["id"]) for t in agents if sur_le_forfait_d_autrui(sub, t)]
    return db.forfaits_pretes(a_lire, sub) if a_lire else set()


def prete(sub: str, agent: dict) -> bool:
    return int(agent["id"]) in forfaits_pretes(sub, [agent])


def prete_nommement(sub: str, agent: dict) -> bool:
    """`sub` emprunte-t-il par le prêt NOMMÉ (le contrat d'avant, sans lien au
    modèle) ? Sinon il n'emprunte que par le prêt collectif, lié au modèle."""
    if not sur_le_forfait_d_autrui(sub, agent):
        return False
    return int(agent["id"]) in db.forfaits_pretes([int(agent["id"])], sub, nomme=True)


def forfait_ferme(sub: str, agent: dict, pretes: Optional[set[int]] = None) -> bool:
    """`sub` ne peut rien changer à cet agent, sauf l'éteindre : il tourne sur le
    forfait d'un autre, qui ne le lui a pas prêté. `pretes` = `forfaits_pretes`
    d'une liste déjà lue ; absent, il se lit pour ce seul agent."""
    if not sur_le_forfait_d_autrui(sub, agent):
        return False
    if pretes is None:
        pretes = forfaits_pretes(sub, [agent])
    return int(agent["id"]) not in pretes


def lancable(agent: dict, acces: Optional[str], *, enchaine: bool = False) -> bool:
    """Qui tient `acces` sur `agent` peut-il le LANCER à la main (`run_now`, `rerun`) ?
    Tout niveau qui le modifie (`ECRIRE`) : son propriétaire, les admins de l'org, et ceux
    avec qui il est partagé en écriture, quel que soit celui qui a posé le partage (le
    propriétaire, un admin, la révision 0035, l'ancien réglage d'org, le don).

    L'agent qui répond dans le Slack de l'org ne se lance que par son propriétaire : il
    tourne d'ordinaire sous chaque membre qui lui écrit.

    Un agent qui attend l'accord de son propriétaire (`awaiting_owner` : donné, ou changé
    par un autre) ne se lance à la main que par lui, et jamais en maillon de chaîne
    (`enchaine`). Un agent simplement mis en pause n'attend personne.

    Le SEUL endroit qui décide : le geste le lit (`runner_triggers._porteur_du_run`),
    `can_run` en est la projection (`avec_acces`)."""
    if agent.get("awaiting_owner") and enchaine:
        return False
    if agent.get("hook_auth") == runner_hook.SLACK or agent.get("awaiting_owner"):
        return acces == "owner"
    return acces in ECRIRE


def avec_acces(t: dict, acces: Optional[str], *, ferme: bool = False) -> dict:
    """Le déclencheur servi, augmenté de ce que l'APPELANT peut en faire — le front
    grise ses boutons sur ces champs plutôt que de re-déduire la règle.

    `ferme` (`forfait_ferme`) : `can_edit` et `can_run` disent alors non, même à un
    éditeur ou à un admin — la retouche ou le lancement serait refusé
    (`subscription_personal_only`). L'éteindre reste ouvert à tout niveau qui écrit, et
    `my_access` le dit."""
    return {**t, "my_access": acces, "can_edit": acces in ECRIRE and not ferme,
            "can_run": lancable(t, acces) and not ferme, "can_share": acces in GOUVERNER}


def avec_visibilites(org_id: int, agents: list[dict]) -> list[dict]:
    """Chaque agent servi avec `visibility` — qui le voit au-delà de son propriétaire
    et des admins. UNE lecture de partages pour toute la liste : l'écran des agents
    l'affiche sur chaque ligne (« Privé » / « Toute l'org »), comme les tableaux."""
    vis = db.visibilites_d_agents([int(t["id"]) for t in agents], org_id)
    return [{**t, "visibility": vis[int(t["id"])]} for t in agents]


def avec_allumage(t: dict) -> dict:
    """`can_enable` : l'appelant peut-il ALLUMER cet agent maintenant ? Qui peut le
    modifier — sauf un agent donné que son propriétaire n'a pas encore allumé
    (`awaiting_owner`), que lui seul allume. Lu sur un agent déjà servi (`avec_acces`)."""
    if "my_access" not in t:
        return t
    return {**t, "can_enable": bool(t["can_edit"] and (
        t["my_access"] == "owner" or not t.get("awaiting_owner")))}


def _inconnu() -> AuthzDenied:
    # Même 404 qu'un agent qui n'existe pas : ne pas voir un agent, c'est ne pas
    # savoir qu'il existe.
    return AuthzDenied(404, "trigger_not_found", "automatisation inconnue")


def exiger(ctx: ResolvedCtx, agent: Optional[dict], requis: tuple[str, ...]) -> str:
    """Le niveau de l'appelant sur `agent`, ou le refus nommé. Invisible → 404 ;
    visible mais insuffisant → 403 `trigger_edit_forbidden`."""
    if not agent:
        raise _inconnu()
    n = niveau(ctx.sub, ctx.org_id, agent)
    if n is None:
        raise _inconnu()
    if n not in requis:
        geste = ("le modifier" if requis == ECRIRE
                 else "le supprimer, le partager ou changer sa porte")
        raise AuthzDenied(
            403, "trigger_edit_forbidden",
            f"tu as accès à cet agent en {n} : {geste} est réservé à "
            + ("son propriétaire, aux personnes avec qui il l'a partagé en écriture, "
               "et aux admins de l'org." if requis == ECRIRE
               else "son propriétaire et aux admins de l'org."))
    return n


# --- Les partages ---------------------------------------------------------------

ROLES = ("viewer", "editor")


def lister(org_id: int, agent_id: int) -> list[dict]:
    """Les partages de l'agent, pour l'écran « Partager ». `everyone` = l'org entière."""
    out = []
    for g in ownership.list_grants(KIND, str(agent_id)):
        if g.get("expired"):
            continue
        ptype, pid = g.get("principal_type"), str(g.get("principal_id") or "")
        if ptype == "org" and pid != str(org_id):
            continue   # un partage hors de l'org ne donne rien ici : on ne le sert pas
        out.append({"principal_type": "everyone" if ptype == "org" else ptype,
                    "sub": pid if ptype == "user" else None,
                    "group_id": int(pid) if ptype == "group" and pid.isdigit() else None,
                    "email": g.get("email"), "role": g.get("role"),
                    "granted_at": g.get("granted_at")})
    return out


def principal(ctx: ResolvedCtx, *, everyone: bool, sub: Optional[str],
              email: Optional[str], group_id: Optional[int] = None,
              strict: bool = True) -> tuple[str, str]:
    """Le bénéficiaire d'un partage : l'org de l'agent entière, UNE équipe de cette org
    (`group_id`), ou UN membre de cette org — par son `sub` ou son adresse.
    `strict=False` (retrait) ne vérifie pas l'appartenance : on doit pouvoir retirer le
    partage d'un membre parti."""
    if sum(map(bool, (everyone, group_id is not None, sub or email))) > 1:
        raise AuthzDenied(400, "share_target_ambiguous",
                          "UN bénéficiaire : `everyone`, `share_with_group` OU "
                          "`share_with_sub`/`share_with_email`.")
    if everyone:
        return "org", str(ctx.org_id)
    if group_id is not None:
        # Une équipe d'une AUTRE org ouvrirait l'agent hors de la sienne. Le retrait
        # ne relit pas l'équipe : on retire le partage d'une équipe supprimée.
        if strict and (group_store.get_group(int(group_id)) or {}).get("org_id") != ctx.org_id:
            raise AuthzDenied(404, "share_group_not_in_org",
                              "cette équipe n'est pas une équipe de l'org de l'agent : un "
                              "agent ne se partage qu'à l'intérieur de son org.")
        return "group", str(int(group_id))
    if bool(sub) == bool(email):
        raise AuthzDenied(400, "share_target_required",
                          "nomme UN bénéficiaire : `share_with_sub` ou "
                          "`share_with_email` (ou `everyone=true`).")
    if email:
        porteurs = [u for u in db.get_users_by_email(email.strip())
                    if not strict or roles.is_org_member(u["sub"], ctx.org_id)]
        # Deux refus littéraux, pas un ternaire : le cliquet des refus déclarés ne
        # lit que `AuthzDenied(<status>, "<code>")` écrit en toutes lettres.
        if not porteurs:
            raise AuthzDenied(404, "share_not_org_member",
                              f"`{email}` n'est pas membre de cette org : un agent ne "
                              "se partage qu'à l'intérieur de son org. Invite d'abord "
                              "la personne dans l'org.")
        if len(porteurs) > 1:
            raise AuthzDenied(400, "ambiguous_email",
                              f"`{email}` désigne plusieurs comptes de l'org : passe "
                              "`share_with_sub`.")
        return "user", porteurs[0]["sub"]
    if strict and not roles.is_org_member(sub, ctx.org_id):
        raise AuthzDenied(404, "share_not_org_member",
                          "un agent ne se partage qu'à un membre de son org.")
    return "user", str(sub)


# --- Les travaux d'un agent qu'on ne peut pas modifier ---------------------------

#: Ce qu'un travail laisse voir de sa charge à qui ne peut pas MODIFIER son agent :
#: de quoi le reconnaître dans une liste (quel agent, quelle procédure, quel modèle),
#: rien de ce qu'il exécute — ni la consigne, ni les outils, ni le corps reçu par un
#: webhook (une donnée de tiers).
_CHARGE_LISIBLE = ("trigger_id", "procedure", "label", "model", "model_family")
#: Ce qu'un travail dit de son DÉROULÉ et qui peut citer des données : le reçu, l'erreur.
_RENDU = ("result", "last_error", "attempt_errors", "run_note")


def _masquer_recettes_d_app(ctx: ResolvedCtx, jobs: list[dict]) -> list[dict]:
    """Un travail lancé par le bouton d'une app (`start_recipe` : `app_recipe` dans la
    charge, aucun agent) porte les paramètres et le reçu de SON lecteur : à lui et aux
    admins de l'org seuls, comme les travaux d'un agent supprimé. Pour les autres, la
    ligne reste, sans ce qu'elle exécute ni ce qu'elle a rendu."""
    def d_un_autre(j: dict) -> bool:
        p = j.get("payload")
        return isinstance(p, dict) and bool(p.get("app_recipe")) and j.get("sub") != ctx.sub

    if not any(d_un_autre(j) for j in jobs) or roles.is_org_admin(ctx.sub, ctx.org_id):
        return jobs
    return [j if not d_un_autre(j) else
            {**j, **{k: None for k in _RENDU if k in j},
             "payload": {**{k: j["payload"][k] for k in _CHARGE_LISIBLE if k in j["payload"]},
                         "payload_redacted": True}}
            for j in jobs]


def masquer_charges(ctx: ResolvedCtx, jobs: list[dict]) -> list[dict]:
    """`runner.jobs` (`list`, `get`) sert la file de TOUTE l'org : un agent privé y
    laissait lire sa consigne et ses corps de livraison. La charge d'un travail
    enfilé par un agent que l'appelant ne peut pas modifier est réduite à
    `_CHARGE_LISIBLE` — la ligne reste (le compte de la file ne ment pas), son
    contenu non. Un travail sans agent (lancé à la main) n'est pas touché : il
    porte l'identité de qui l'a lancé, et sa lecture a ses propres règles — celui d'une
    recette d'app : `_masquer_recettes_d_app`."""
    jobs = _masquer_recettes_d_app(ctx, jobs)
    ids = {int(p["trigger_id"]) for j in jobs
           if isinstance(p := j.get("payload"), dict)
           and str(p.get("trigger_id") or "").isdigit()}
    if not ids:
        return jobs
    # UNE lecture pour la page (le niveau ne lit que l'id et le porteur) : un
    # `get_trigger` par agent empruntait le pool autant de fois (13/11/2026).
    agents = db.porteurs_des_agents(sorted(ids), ctx.org_id)
    n = niveaux(ctx.sub, ctx.org_id, agents)
    # Un agent SUPPRIMÉ n'a plus de partages à lire : ses travaux restent lisibles à
    # qui les portait (son propriétaire d'alors) et aux admins de l'org.
    orphelins = ids - set(n)
    admin = bool(orphelins) and roles.is_org_admin(ctx.sub, ctx.org_id)
    out = []
    for j in jobs:
        p = j.get("payload")
        tid = p.get("trigger_id") if isinstance(p, dict) else None
        if str(tid or "").isdigit():
            lisible = (n[int(tid)] in ECRIRE if int(tid) in n
                       else admin or j.get("sub") == ctx.sub)
            if not lisible:
                # `payload_redacted` : la charge servie n'est PAS celle du travail —
                # un écran ne doit pas proposer de la rejouer.
                j = {**j, "payload": {**{k: p[k] for k in _CHARGE_LISIBLE if k in p},
                                      "payload_redacted": True}}
        out.append(j)
    return out
