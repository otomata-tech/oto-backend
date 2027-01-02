"""Le PARTAGE EN ATTENTE : partager un objet avec une adresse qui n'a pas encore de compte.

Jusqu'au 29/09/2026, `oto_resource op=share` vers une adresse inconnue rendait un 404
`unknown_user`. La seule issue restait d'inviter la personne dans l'ORG entière — ce
qui lui ouvre tout ce que l'org possède, pour partager UN projet. C'est arrivé.

Un partage en attente est une ligne d'`org_invitations` qui porte un OBJET au lieu
d'une org (`org_id` NULL, colonnes `resource_*`, schéma `INVITATIONS_RESSOURCE`) :
même jeton long (seul son hash est persisté, masqué au journal comme tout `{token}`),
même lien `/invitation/<token>`, même échéance, même refus par l'invité. Ce qui
change est ce qu'on obtient : **l'accès à CET objet, par `ownership.grant`, et
jamais une adhésion** — ni à l'inscription par l'adresse vérifiée, ni en cliquant le
lien.

Au moment d'honorer, l'émetteur doit toujours GOUVERNER l'objet : un partage émis
par quelqu'un qui a perdu la main depuis, ou vers un objet supprimé, ne donne rien.
"""
from __future__ import annotations

import logging
import secrets
import threading
import time
from typing import Optional

from .db import _connect, _hash_token
from . import config, org_store
from .org_store import _PENDING

logger = logging.getLogger(__name__)

SOURCE = "resource_share"

_COLONNES = ("resource_type, resource_kind, resource_id, resource_role, "
             "resource_ttl_days, resource_name, resource_sans_pret")


def _norm(email: Optional[str]) -> str:
    return (email or "").strip().lower()


def creer(*, resource_type: str, kind: str, resource_id: str, email: str, role: str,
          ttl_days: Optional[int], invited_by: str, nom: Optional[str],
          sans_pret: Optional[bool] = None) -> dict:
    """Pose le partage en attente de l'objet vers `email`. Rend `{id, token,
    expires_at, nouveau}` — `token` en clair (à mettre dans le lien, jamais
    persisté) seulement quand la ligne est NEUVE : un partage déjà en attente pour
    le même objet et la même adresse est rendu tel quel (`nouveau=False`, `token`
    None), sans second secret porteur. Le lien vit autant que toute invitation de l'instance
    (`config.invitation_ttl_hours`) ; `ttl_days` est la durée de l'ACCÈS une fois
    accepté, une autre chose. `sans_pret` (une app) : son partage ne montrera pas les
    données que l'app prête ; faux les donne aussi au partage déjà en attente, au nom de qui
    le demande, vrai ne les lui retire pas."""
    email = _norm(email)
    if "@" not in email:
        raise ValueError("email invalide")
    duree = str(config.invitation_ttl_hours())
    token = "inv_" + secrets.token_urlsafe(32)
    with _connect() as conn:
        # Une ligne ÉCHUE garde sa place dans l'index unique (l'échéance n'est pas dans
        # son prédicat) : on la retire avant d'en poser une neuve.
        conn.execute(
            "DELETE FROM org_invitations WHERE resource_kind = %s AND resource_id = %s "
            "AND lower(email) = %s AND accepted_at IS NULL AND declined_at IS NULL "
            "AND expires_at <= NOW()", (kind, resource_id, email))
        row = conn.execute(
            f"""
            INSERT INTO org_invitations
                (org_id, email, token_hash, invited_by, source, expires_at, {_COLONNES})
            VALUES (NULL, %s, %s, %s, %s, NOW() + (%s || ' hours')::interval,
                    %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            RETURNING id, expires_at
            """,
            (email, _hash_token(token), invited_by, SOURCE, duree,
             resource_type, kind, resource_id, role, ttl_days, nom, sans_pret),
        ).fetchone()
        if row:
            return {"id": int(row["id"]), "token": token,
                    "expires_at": row["expires_at"], "nouveau": True,
                    "sans_pret": bool(sans_pret)}
        if sans_pret is False:
            conn.execute(
                f"UPDATE org_invitations SET resource_sans_pret = FALSE, invited_by = %s WHERE "
                f"resource_kind = %s AND resource_id = %s AND lower(email) = %s AND {_PENDING}",
                (invited_by, kind, resource_id, email))
        row = conn.execute(
            f"SELECT id, expires_at, resource_sans_pret FROM org_invitations WHERE resource_kind = %s "
            f"AND resource_id = %s AND lower(email) = %s AND {_PENDING}",
            (kind, resource_id, email)).fetchone()
    if not row:  # la ligne concurrente a été acceptée ou refusée entre-temps
        raise RuntimeError("partage en attente introuvable après un conflit")
    return {"id": int(row["id"]), "token": None, "expires_at": row["expires_at"],
            "nouveau": False, "sans_pret": bool(row["resource_sans_pret"])}


def lister(kind: str, resource_id: str) -> list[dict]:
    """Les partages EN ATTENTE de cet objet (non acceptés, non refusés, non échus)."""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT id, email, resource_role, created_at, expires_at, invited_by "
            f"FROM org_invitations WHERE resource_kind = %s AND resource_id = %s "
            f"AND {_PENDING} ORDER BY created_at",
            (kind, resource_id)).fetchall()
    return [dict(r) for r in rows]


def retirer(kind: str, resource_id: str, email: str) -> bool:
    """Retire le partage en attente de cet objet vers `email` (geste de l'émetteur,
    comme la révocation d'une invitation : la ligne est SUPPRIMÉE)."""
    with _connect() as conn:
        cur = conn.execute(
            "DELETE FROM org_invitations WHERE resource_kind = %s AND resource_id = %s "
            "AND lower(email) = %s AND accepted_at IS NULL",
            (kind, resource_id, _norm(email)))
        return (cur.rowcount or 0) > 0


def _hors_standard(inv: dict, sub: str, reprise: Optional[dict]) -> bool:
    """Donner ce partage d'app à `sub` serait-il refusé par le standard de sécurité, quand
    l'instance l'EXIGE ? Le jugement d'`oto_resource op=share` (`apps_reprise.juger`), sur
    l'app en ligne et sur le périmètre que l'acceptation reprend. Il reste alors EN ATTENTE
    (ni consommé, ni accordé) et s'honore à la prochaine acceptation, une fois l'app
    corrigée."""
    from .capabilities import apps, apps_garde_fous, apps_reprise
    from .capabilities._types import AuthzDenied
    if not apps.standard_exige():
        return False
    try:
        apps_reprise.juger(inv.get("resource_kind") or "", inv.get("resource_id"),
                           inv.get("resource_role"), ("user", sub), reprise)
    except AuthzDenied as e:
        if e.code != apps_garde_fous.CODE:
            raise
        return True
    return False


def _reprise(inv: dict, sub: str) -> Optional[dict]:
    """Ce que l'acceptation par `sub` ranime (`apps_reprise.ranime`)."""
    from .capabilities import apps_reprise
    return apps_reprise.ranime(inv.get("resource_kind") or "", inv.get("resource_id"),
                               ("user", sub))


def retenu(inv: dict, sub: str) -> bool:
    """Ce partage en attente, accepté par `sub`, est-il RETENU (`_hors_standard`) ? Alors
    on le dit à l'émetteur — au journal, et par courriel (`prevenir_l_emetteur`)."""
    return _retenir(inv, sub, _reprise(inv, sub))


def _retenir(inv: dict, sub: str, reprise: Optional[dict]) -> bool:
    if not _hors_standard(inv, sub, reprise):
        return False
    # Le partage neuf passerait : c'est le périmètre repris qui le retient.
    par_la_reprise = reprise is not None and not _hors_standard(inv, sub, None)
    logger.warning("partage en attente #%s retenu : l'app %s est hors du standard de "
                   "sécurité exigé%s ; son émetteur doit la corriger", inv.get("id"),
                   inv.get("resource_id"),
                   " avec le périmètre du partage échu repris" if par_la_reprise else "")
    prevenir_l_emetteur(inv, reprise=par_la_reprise)
    return True


# Un courriel par partage retenu et par jour, dans un processus : l'invité peut rouvrir
# le lien plusieurs fois, l'émetteur n'a pas à l'apprendre à chaque fois.
PREVENU_TOUS_LES_S = 24 * 3600
_prevenus: dict = {}
_prevenus_garde = threading.Lock()


def prevenir_l_emetteur(inv: dict, *, reprise: bool = False) -> bool:
    """Prévient par courriel l'émetteur d'un partage retenu
    (`email.send_app_share_on_hold_email`), au plus une fois par jour pour ce partage,
    s'il gouverne toujours l'app : qui a perdu ses droits n'apprend plus rien d'elle.
    `reprise` = le périmètre d'un partage échu, que l'acceptation reprendrait, le retient.
    Best-effort : un échec ne change rien au partage."""
    emetteur, rid, cle = inv.get("invited_by"), str(inv.get("resource_id")), inv.get("id")
    if not emetteur:
        return False
    try:
        from . import db, email, ownership
        from .capabilities.resources import _lien_d_app
        if not ownership.can_govern(emetteur, inv.get("resource_kind") or "app", rid):
            return False
        maintenant = time.monotonic()
        with _prevenus_garde:
            if cle in _prevenus and maintenant - _prevenus[cle] < PREVENU_TOUS_LES_S:
                return False
            _prevenus[cle] = maintenant
            for k in [k for k, t in _prevenus.items()
                      if maintenant - t >= PREVENU_TOUS_LES_S]:
                del _prevenus[k]
        to = db.emails_by_subs([emetteur]).get(emetteur)
        if not to:
            return False
        row = db.apps.get(int(rid)) or {}
        locale = (db.get_user(emetteur) or {}).get("locale")
        base, marque = config.front_for(emetteur)
        lien = _lien_d_app(emetteur, rid) or base or config.dashboard_url()
        return email.send_app_share_on_hold_email(
            to, name=row.get("title") or inv.get("resource_name"),
            invitee=inv.get("email"), app_url=lien, reopens=reprise, brand=marque,
            locale=locale)
    except Exception as e:  # best-effort
        logger.warning("prévenir l'émetteur du partage en attente #%s a échoué : %s",
                       cle, type(e).__name__, exc_info=True)
        return False


def honorer(inv: dict, sub: str) -> Optional[dict]:
    """Marque ce partage en attente consommé par `sub` et lui donne l'accès qu'il porte.

    None — et RIEN n'est accordé — quand l'émetteur ne gouverne plus l'objet (droits
    retirés, objet supprimé) : le partage est caduc, on ne le rend pas vivant ; None
    aussi quand un autre appel l'a consommé entre-temps. Une app partagée AVEC ses données
    arrive sans elles si l'émetteur ne peut plus les montrer
    (`apps_pret.sans_a_l_inscription`). Accepté par un compte dont le
    partage de l'app a échu, il le REPREND : la réponse le dit (`reopened`,
    `apps_reprise.dite_au_beneficiaire`). Import
    paresseux d'`ownership` : il dépend d'`org_store`, qui nous appelle."""
    from . import ownership
    from .capabilities import apps_pret, apps_reprise
    kind, rid = inv["resource_kind"], str(inv["resource_id"])
    if not ownership.can_govern(inv.get("invited_by") or "", kind, rid):
        logger.warning("partage en attente #%s caduc : l'émetteur ne gouverne plus "
                       "%s %s — rien n'est accordé", inv.get("id"), kind, rid)
        return None
    reprise = _reprise(inv, sub)
    if _retenir(inv, sub, reprise):     # rien n'est accordé ni consommé
        return None
    sans = inv["resource_sans_pret"]
    if kind == apps_pret.APP_RTYPE and not sans \
            and apps_pret.sans_a_l_inscription(inv.get("invited_by"), rid, sub):
        sans = True
    # La consommation D'ABORD, dans une transaction tenue ouverte pendant l'accès : de
    # deux porteurs simultanés du même jeton, un seul obtient la ligne (l'autre attend
    # son verrou, puis n'a plus rien à consommer) ; un accès qui échoue annule la
    # consommation. `ownership.grant` écrit sur sa propre connexion : seul un échec du
    # COMMIT, après lui, laisserait l'accès donné sans le partage consommé.
    with _connect() as conn:
        with conn.transaction():
            if not org_store._consommer(conn, inv["id"], sub):
                return None
            ownership.grant(kind, rid, "user", sub, role=inv.get("resource_role"),
                            granted_by=inv.get("invited_by"),
                            ttl_days=inv.get("resource_ttl_days"),
                            app_sans_pret=sans)
    return {"resource_type": inv.get("resource_type"), "resource_id": rid,
            "resource_role": inv.get("resource_role"),
            "resource_name": inv.get("resource_name"),
            **apps_reprise.dite_au_beneficiaire(rid, sub, reprise)}


def ouvre_un_compte(inv: dict, sub: str, *, adresse_garantie: bool) -> bool:
    """Ce partage en attente fait-il naître le compte `sub`, quand les inscriptions sont
    fermées (`inscriptions.admettre`) ? Oui s'il s'honore, ici, dans la transaction de la
    naissance. Oui aussi s'il est retenu (`retenu`) et que l'annuaire garantit l'adresse
    invitée (`adresse_garantie`) : l'invité entre, son partage l'attend ; l'émetteur est
    prévenu par `honorer_au_signup`, une fois le compte né."""
    from . import ownership
    if not ownership.can_govern(inv.get("invited_by") or "", inv["resource_kind"],
                                str(inv["resource_id"])):
        return False
    if _hors_standard(inv, sub, _reprise(inv, sub)):
        return adresse_garantie
    return honorer(inv, sub) is not None


def honorer_au_signup(sub: str, email: str) -> list[dict]:
    """À la première inscription, par l'adresse VÉRIFIÉE selon le jeton (l'appelant,
    `upsert_user`, n'appelle pas sinon) : honore TOUS les partages en attente adressés
    à cette adresse et relevant du tenant du compte — un par objet, et une personne
    peut en avoir reçu plusieurs avant de créer son compte."""
    email = _norm(email)
    if "@" not in email:
        return []
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT id, invited_by, {_COLONNES} FROM org_invitations "
            f"WHERE resource_kind IS NOT NULL AND lower(email) = %s AND {_PENDING} "
            f"ORDER BY created_at", (email,)).fetchall()
    from . import db  # la façade (le nom n'est pas lié à l'import)
    return [r for r in (honorer(dict(row), sub) for row in rows
                        if db.invitation_du_tenant_de(dict(row), sub)) if r]
