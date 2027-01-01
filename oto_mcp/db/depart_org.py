"""Le DÉPART d'une org : ce que la personne y avait branché part avec elle.

Décision du 30/12/2026 : quitter une org (ou en être retiré) retire de CETTE org son
abonnement de modèles, ses clés, ses comptes de messagerie hébergée, et les prêts de
compte qui liaient la personne à l'org ; ses agents s'éteignent. Avant, l'appartenance
partait seule et chaque lecture refusait ensuite le reste — sauf les prêts de comptes de
messagerie, que rien ne jugeait.

**Une seule sélection, deux usages.** `lire` dit ce que le départ emporte ; l'aperçu
(`capabilities/orgs/_depart`) l'affiche et `nettoyer` l'exécute, dans la transaction de
`org_store.remove_org_member`. Ce qu'on annonce est donc ce qu'on coupe.

Ce qui reste : l'abonnement lui-même et ses autres orgs, les clés personnelles (`user`),
celles de l'org et des équipes, les comptes branchés dans une autre org, les agents (à
reprendre par un admin, `take_over`), les prêts de clé du coffre REÇUS à titre personnel.

**La règle des prêts de messagerie nommés.** Un prêt ne porte pas d'org
(`connector_account_grants`). Entre deux membres de l'org quittée, il tombe, sauf s'ils
partagent une AUTRE org vivante où le compte prêté est branché : c'est alors de là qu'il
tient. Un prêt vers (ou reçu de) quelqu'un qui n'est pas membre de l'org quittée est un
partage voulu vers l'extérieur : il reste. Le même critère dans les deux sens.

Rien ici ne sort de la base : le siège se rend chez le fournisseur APRÈS la transaction
(`capabilities/orgs/_depart`). Les restes des départs d'avant ne sont pas touchés ; les
gardes à la lecture (`lender_left_org`, `PRET_VIVANT`…) les tiennent toujours.
"""
from __future__ import annotations

from typing import Optional

from ._conn import dans_la_transaction

# Le prêt nommé `g` est né de l'org quittée : ses deux parties en sont, et aucune autre
# org commune ne porte le compte prêté. `autre` = la partie qui RESTE.
_NOMME_DE_L_ORG = """
    EXISTS (SELECT 1 FROM org_members m WHERE m.org_id = %(org)s AND m.sub = g.{autre})
    AND NOT EXISTS (
        SELECT 1 FROM unipile_accounts ua
          JOIN orgs o ON o.id = ua.org_id AND o.archived_at IS NULL
          JOIN org_members mo ON mo.org_id = ua.org_id AND mo.sub = g.owner_sub
          JOIN org_members me ON me.org_id = ua.org_id AND me.sub = g.grantee_sub
         WHERE ua.sub = g.owner_sub AND ua.provider = g.provider AND ua.slot = g.slot
           AND ua.disconnected_at IS NULL AND ua.org_id <> %(org)s)"""

_COMPTES = """
SELECT ua.provider, ua.account_id, ua.account_name, ua.slot, ua.platform_seat,
       (ua.platform_seat AND NOT EXISTS (
           SELECT 1 FROM unipile_accounts x
            WHERE x.account_id = ua.account_id AND x.disconnected_at IS NULL
              AND NOT (x.sub = ua.sub AND x.org_id = ua.org_id))) AS siege_a_rendre,
       (EXISTS (SELECT 1 FROM connector_account_grants g WHERE g.owner_sub = ua.sub
                   AND g.provider = ua.provider AND g.slot = ua.slot)
        OR EXISTS (SELECT 1 FROM connector_account_group_grants g WHERE g.owner_sub = ua.sub
                   AND g.provider = ua.provider AND g.slot = ua.slot)) AS prete
  FROM unipile_accounts ua
 WHERE ua.sub = %(sub)s AND ua.org_id = %(org)s AND ua.disconnected_at IS NULL
 ORDER BY ua.provider, (ua.slot <> ''), ua.connected_at
"""

# Tout ce que la personne peut opérer du compte d'un autre, et ce que le départ coupe.
_PRETS_RECUS = f"""
SELECT g.owner_sub, g.provider, g.slot, NULL::bigint AS equipe,
       ({_NOMME_DE_L_ORG.format(autre='owner_sub')}) AS coupe
  FROM connector_account_grants g WHERE g.grantee_sub = %(sub)s
UNION ALL
SELECT gg.owner_sub, gg.provider, gg.slot, gg.grantee_group_id, gr.org_id = %(org)s
  FROM connector_account_group_grants gg
  JOIN org_group_members m ON m.group_id = gg.grantee_group_id AND m.sub = %(sub)s
  JOIN org_groups gr ON gr.id = gg.grantee_group_id
"""

_NOM_DU_COMPTE = """
SELECT ua.account_name, u.name FROM unipile_accounts ua JOIN users u ON u.sub = ua.sub
 WHERE ua.sub = %s AND ua.provider = %s AND ua.slot = %s AND ua.disconnected_at IS NULL
 ORDER BY ua.connected_at DESC LIMIT 1
"""

# Un pointeur « j'opère ce compte » ne tombe que si plus AUCUN prêt vivant ne le porte.
_RETIRER_POINTEUR = """
DELETE FROM unipile_operated_accounts p
 WHERE p.sub = %(sub)s AND p.provider = %(provider)s AND p.owner_sub = %(owner)s
   AND NOT EXISTS (
       SELECT 1 FROM connector_account_grants g
         JOIN unipile_accounts ua ON ua.sub = g.owner_sub AND ua.provider = g.provider
              AND ua.slot = g.slot AND ua.disconnected_at IS NULL
        WHERE g.owner_sub = p.owner_sub AND g.provider = p.provider
          AND g.grantee_sub = p.sub AND ua.account_id = p.account_id)
   AND NOT EXISTS (
       SELECT 1 FROM connector_account_group_grants gg
         JOIN org_group_members m ON m.group_id = gg.grantee_group_id AND m.sub = p.sub
         JOIN unipile_accounts ua ON ua.sub = gg.owner_sub AND ua.provider = gg.provider
              AND ua.slot = gg.slot AND ua.disconnected_at IS NULL
        WHERE gg.owner_sub = p.owner_sub AND gg.provider = p.provider
          AND ua.account_id = p.account_id)
"""


def lire(conn, org_id: int, sub: str) -> dict:
    """Ce que le départ de `sub` emporte de `org_id`, sans rien écrire. À lire AVANT le
    retrait de ses équipes : un prêt reçu par une équipe se lit sur son appartenance."""
    from .. import credentials_store
    p = {"org": int(org_id), "sub": sub}

    def lignes(sql: str) -> list[dict]:
        return [dict(r) for r in conn.execute(sql, p).fetchall()]

    recus = lignes(_PRETS_RECUS)
    gardes = {(r["owner_sub"], r["provider"], r["slot"]) for r in recus if not r["coupe"]}
    empruntes = []
    for cle in sorted({(r["owner_sub"], r["provider"], r["slot"])
                       for r in recus if r["coupe"]} - gardes):
        vivant = conn.execute(_NOM_DU_COMPTE, cle).fetchone()
        if vivant:      # un prêt sur un compte déjà déconnecté ne servait plus personne
            empruntes.append({"provider": cle[1], "account_name": vivant["account_name"],
                              "owner_name": vivant["name"]})
    return {
        "abonnement_prete": bool(lignes(
            "SELECT 1 AS un FROM user_model_subscription_loans "
            "WHERE sub = %(sub)s AND org_id = %(org)s LIMIT 1")),
        "abonnement_sert": bool(lignes(
            "SELECT 1 AS un FROM user_model_subscription_orgs "
            "WHERE sub = %(sub)s AND org_id = %(org)s LIMIT 1")),
        "cles": [dict(r) for r in conn.execute(
            "SELECT connector, account, share_side FROM connector_credentials "
            "WHERE entity_type = %s AND entity_id = %s ORDER BY connector, account",
            (credentials_store.MEMBER, credentials_store.member_id(org_id, sub))).fetchall()],
        "comptes": lignes(_COMPTES),
        "prets_nommes": lignes(
            "SELECT g.provider, g.grantee_sub FROM connector_account_grants g "
            f"WHERE g.owner_sub = %(sub)s AND {_NOMME_DE_L_ORG.format(autre='grantee_sub')}"),
        "prets_equipe": lignes(
            "SELECT gg.provider, gg.grantee_group_id FROM connector_account_group_grants gg "
            "JOIN org_groups gr ON gr.id = gg.grantee_group_id "
            "WHERE gg.owner_sub = %(sub)s AND gr.org_id = %(org)s"),
        "prets_recus": [r for r in recus if r["coupe"]],
        "empruntes": empruntes,
        "agents": lignes(
            "SELECT id, COALESCE(NULLIF(label, ''), procedure) AS name FROM runner_triggers "
            "WHERE org_id = %(org)s AND sub = %(sub)s AND enabled ORDER BY id"),
    }


def apercu(org_id: int, sub: str) -> dict:
    """`lire`, sur sa propre connexion."""
    from ._conn import _connect
    with _connect() as conn:
        return lire(conn, org_id, sub)


def nettoyer(conn, org_id: int, sub: str, actor: Optional[str], part: dict) -> None:
    """Retire `part` (rendu par `lire` dans la MÊME transaction), après la sortie de
    l'org et de ses équipes. `actor` = qui agit, la personne elle-même par défaut."""
    _abonnement(conn, org_id, sub)
    _cles(conn, org_id, sub, actor or sub, part["cles"])
    _messagerie(conn, org_id, sub, part)
    _agents(conn, org_id, actor, part["agents"])


def _abonnement(conn, org_id: int, sub: str) -> None:
    for table in ("user_model_subscription_loans", "user_model_subscription_orgs"):
        conn.execute(f"DELETE FROM {table} WHERE sub = %s AND org_id = %s", (sub, org_id))


def _cles(conn, org_id: int, sub: str, actor: str, cles: list[dict]) -> None:
    """Par la primitive du coffre, une ligne à la fois : elle archive l'instance de
    chaque clé, et ne touche pas aux sous-instances de messagerie, qui survivent à une
    déconnexion. Le prêt qui part avec sa clé laisse sa ligne au journal des prêts."""
    from .. import credentials_store
    from . import loan_events
    entite = (credentials_store.MEMBER, credentials_store.member_id(org_id, sub))
    for c in cles:
        for cible in c["share_side"] or []:
            loan_events.noter(conn, actor_sub=actor, org_id=org_id, entity_type=entite[0],
                              entity_id=entite[1], connector=c["connector"],
                              account=c["account"], target=cible, action=loan_events.REVOKE)
        credentials_store.clear_credential(*entite, c["connector"], conn=conn,
                                           account=c["account"])


def _messagerie(conn, org_id: int, sub: str, part: dict) -> None:
    # Déconnexion DOUCE, comme `unipile.clear_unipile_account` : la ligne reste la preuve
    # de propriété, et une ligne déjà déconnectée garde sa date (la facturation la lit).
    conn.execute("UPDATE unipile_accounts SET disconnected_at = NOW() "
                 "WHERE sub = %s AND org_id = %s AND disconnected_at IS NULL", (sub, org_id))
    pointeurs = set()       # (qui opère, canal, propriétaire)
    for p in part["prets_nommes"]:
        conn.execute("DELETE FROM connector_account_grants WHERE owner_sub = %s "
                     "AND provider = %s AND grantee_sub = %s",
                     (sub, p["provider"], p["grantee_sub"]))
        pointeurs.add((p["grantee_sub"], p["provider"], sub))
    for p in part["prets_equipe"]:
        conn.execute("DELETE FROM connector_account_group_grants WHERE owner_sub = %s "
                     "AND provider = %s AND grantee_group_id = %s",
                     (sub, p["provider"], p["grantee_group_id"]))
        for m in conn.execute("SELECT sub FROM org_group_members WHERE group_id = %s",
                              (p["grantee_group_id"],)).fetchall():
            pointeurs.add((m["sub"], p["provider"], sub))
    for p in part["prets_recus"]:
        if p["equipe"] is None:     # par une équipe : le prêt reste à l'équipe
            conn.execute("DELETE FROM connector_account_grants WHERE owner_sub = %s "
                         "AND provider = %s AND grantee_sub = %s",
                         (p["owner_sub"], p["provider"], sub))
        pointeurs.add((sub, p["provider"], p["owner_sub"]))
    for qui, canal, proprietaire in sorted(pointeurs):
        conn.execute(_RETIRER_POINTEUR,
                     {"sub": qui, "provider": canal, "owner": proprietaire})
    # Son propre choix par défaut, s'il visait un compte qui ne vit plus nulle part.
    conn.execute(
        "DELETE FROM unipile_operated_accounts p WHERE p.sub = %s AND p.owner_sub = %s "
        "AND p.account_id = ANY(%s) AND NOT EXISTS (SELECT 1 FROM unipile_accounts ua "
        "WHERE ua.sub = p.sub AND ua.provider = p.provider "
        "AND ua.account_id = p.account_id AND ua.disconnected_at IS NULL)",
        (sub, sub, [c["account_id"] for c in part["comptes"]]))


def _agents(conn, org_id: int, actor: Optional[str], agents: list[dict]) -> None:
    """Éteints par l'écriture ordinaire d'une pause : `updated_by` dit qui, une file de
    webhook est gelée et une occurrence programmée périmée. Le propriétaire ne change
    pas ; un admin reprend l'agent (`take_over`), puis le rallume."""
    if not agents:
        return
    from .runner_triggers import update_trigger
    # `update_trigger` ne confie rien à `apres_commit` : aucune suite à jouer.
    with dans_la_transaction(conn, []):
        for a in agents:
            update_trigger(int(a["id"]), org_id, {"enabled": False}, par=actor)
