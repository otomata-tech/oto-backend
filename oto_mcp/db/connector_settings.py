"""Propriétés de connecteur SURCHARGEABLES en base — SQL seul (L6 pièce 2 c2).

La table `connector_settings` est posée par `db/schema/connectors.py` ; ce module est
son unique lecteur/écrivain. Il ne porte AUCUNE politique : qui a le droit de poser une
surcharge est une affaire d'autorisation (`capabilities/`), et ce qu'une surcharge
SIGNIFIE est une affaire de `connectors.cardinality`. Ici, des requêtes.

⚠️ **Cette table ne se lit pas sur le chemin CHAUD d'un appel d'outil** — c'est la
propriété à tenir, et elle a un motif chiffré : la cardinalité est consultée jusqu'à
quatre fois par appel, sur un serveur mono-loop, contre une base managée distante. Une
lecture par consultation serait le mode de panne que `docs/event-loop-perf.md`
documente ; d'où son instantané en mémoire (`connectors.cardinality`), chargé au boot
et sur rechargement explicite.

Un lecteur FROID et HORS BOUCLE satisfait la même propriété sans instantané :
`tools/planity_session.py` lit les coordonnées de l'application Planity à la
construction d'un client — au plus une fois par credential et par TTL de pool
(30 min), via `asyncio.to_thread` — et jamais par appel. Il y gagne ce que
l'instantané ne donne pas : une écriture que toutes les couleurs déployées voient au
client suivant, sans que chacune ait à recharger.

La question à poser en ajoutant un lecteur n'est donc pas « boot ou appel ? » mais
**« à quelle fréquence, et dans la boucle ? »** — un lecteur chaud prend l'instantané,
un lecteur froid hors boucle peut lire la table.

La politique « clé perso interdite » d'une org (`connectors.cle_perso`, #1239) se lit à
l'APPEL, dans la traversée des clés (`org_settings_for_key`) — une lecture indexée par
org, seulement quand une clé perso existe, mémorisée pour tout l'appel (`status_for`
traverse chaque connecteur), sur le chemin de résolution qui lit déjà le coffre. Sans instantané, exprès : une politique de sécurité posée sur une couleur doit
valoir sur toutes dès l'appel suivant, ce que l'instantané par process ne donne pas.

Le NIVEAU D'ACCÈS d'un connecteur (`connectors.access_levels`, scopes `org` et `group`)
suit la même règle, pour la même raison : une lecture par appel d'un outil d'un connecteur
à niveaux (org et équipe en une requête, `scoped_settings_for_key`), hors boucle,
mémorisée pour l'appel — et rien pour les autres connecteurs.
"""
from __future__ import annotations

from typing import Optional

from ._conn import _connect
from .lecture_d_appel import lecture_d_appel

# Le scope « toute la plateforme ». Convention maison — `platform` n'a pas d'id, comme
# `guides.owner_id` et `grants.grantor_id`.
PLATFORM_SCOPE_ID = "platform"

# ── Aucun secret dans cette table ─────────────────────────────────────────────────
# `value` est un TEXT en clair. Un secret (le `client_secret` d'une application OAuth de
# l'instance, un secret de signature…) se range au coffre, chiffré par la clé maître :
# `credentials_store.set_app_secret`, et la route d'administration y range d'elle-même les
# clés de cette forme (`capabilities/platform_connectors`). Ici, la garde : une clé dont le NOM a
# la forme d'un secret est refusée, sur une liste FERMÉE de motifs — l'écrivain unique
# de la table ne la pose pas, quel que soit l'appelant. Figé par
# `tests/test_connector_settings_sans_secret.py`.

#: Les motifs qui font d'un nom de clé un secret (sous-chaîne, casse ignorée).
MOTIFS_SECRET = ("secret", "password", "passwd", "token", "api_key", "apikey",
                 "private_key", "privatekey", "credential")

#: Les seules exceptions, nommées. Chacune dit pourquoi sa valeur n'est pas un secret.
EXCEPTIONS_PUBLIQUES: dict[tuple[str, str], str] = {
    # La clé d'API Firebase de l'application web Planity est PUBLIQUE par conception :
    # Planity la sert à chaque navigateur qui ouvre son site (`tools/planity_session`).
    ("planity", "firebase_api_key"): "clé publique servie au navigateur",
}


class ReglageSecretRefuse(ValueError):
    """Une clé de forme secret présentée à `connector_settings` : elle va au coffre."""


def a_la_forme_d_un_secret(connector: str, key: str) -> bool:
    """La clé `key` du connecteur `connector` est-elle un secret (donc interdite ici) ?"""
    if (connector, key) in EXCEPTIONS_PUBLIQUES:
        return False
    k = (key or "").lower()
    return any(m in k for m in MOTIFS_SECRET)


def refuser_un_secret(connector: str, key: str) -> None:
    """Lève `ReglageSecretRefuse` si `key` a la forme d'un secret — le refus nommé."""
    if a_la_forme_d_un_secret(connector, key):
        raise ReglageSecretRefuse(
            f"connector_settings refuse la clé {connector}.{key} : son nom a la forme "
            f"d'un secret, qui se range au coffre (credentials_store.set_app_secret, ou "
            f"POST /api/admin/connectors/settings, qui l'y route).")


@lecture_d_appel
def list_connector_settings(key: Optional[str] = None, conn=None) -> list[dict]:
    """Toutes les surcharges (ou celles d'une `key`). La table se lit ENTIÈREMENT :
    elle porte une poignée de lignes, et son seul lecteur en veut l'intégralité pour
    en faire un dictionnaire en mémoire."""
    sql = ("SELECT scope_type, scope_id, connector, key, value, set_by, set_at "
           "FROM connector_settings")
    params: tuple = ()
    if key is not None:
        sql += " WHERE key = %s"
        params = (key,)
    sql += " ORDER BY scope_type, scope_id, connector, key"
    if conn is not None:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    else:
        with _connect() as c:
            rows = [dict(r) for r in c.execute(sql, params).fetchall()]
    _signaler_orphelins(r["connector"] for r in rows)
    return rows


def _signaler_orphelins(noms) -> None:
    """Un réglage qui nomme un connecteur absent du catalogue servi ne règle plus rien :
    journalisé en erreur, jamais écarté en silence (#905). Les lignes restent telles
    quelles."""
    from ..connectors import orphelins

    orphelins.signaler("connector_settings", noms)


def set_connector_setting(scope_type: str, scope_id: str, connector: str, key: str,
                          value: str, set_by: Optional[str] = None) -> None:
    """Pose ou remplace une surcharge. Ne valide NI le scope NI la valeur : le CHECK
    de la table ferme le vocabulaire de scope, et le sens de `value` appartient au
    module qui la lit — la valider ici en ferait un second domicile.

    Une seule exception à cette neutralité : une clé de forme secret est REFUSÉE
    (`ReglageSecretRefuse`) — la table est en clair, un secret va au coffre."""
    refuser_un_secret(connector, key)
    with _connect() as conn:
        conn.execute(
            "INSERT INTO connector_settings "
            "(scope_type, scope_id, connector, key, value, set_by) "
            "VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (scope_type, scope_id, connector, key) DO UPDATE SET "
            "value = EXCLUDED.value, set_by = EXCLUDED.set_by, set_at = NOW()",
            (scope_type, str(scope_id), connector, key, value, set_by))


def copy_platform_settings(old: str, new: str, keys: tuple[str, ...]) -> int:
    """Copies the PLATFORM settings `keys` of connector `old` to connector `new` — when a
    card hands its application's coordinates over to a carrier (`sharepoint` →
    `microsoft`). Additive: `old`'s stay for the code still served on the shared base.

    Only to a `new` that has NONE of these keys: once the operator manages them under
    `new` (sets, changes, clears one), a boot never rewrites them from `old`. Returns
    the number of rows copied. A secret-shaped key is refused (`ReglageSecretRefuse`):
    secrets move with the vault, never through this table."""
    for k in keys:
        refuser_un_secret(new, k)
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO connector_settings (scope_type, scope_id, connector, key, value, set_by) "
            "SELECT scope_type, scope_id, %s, key, value, set_by FROM connector_settings "
            "WHERE scope_type = 'platform' AND connector = %s AND key = ANY(%s) "
            "AND NOT EXISTS (SELECT 1 FROM connector_settings t WHERE t.scope_type = 'platform' "
            "                AND t.connector = %s AND t.key = ANY(%s)) "
            "ON CONFLICT (scope_type, scope_id, connector, key) DO NOTHING",
            (new, old, list(keys), new, list(keys)))
        return cur.rowcount or 0


def clear_connector_setting(scope_type: str, scope_id: str, connector: str,
                            key: str) -> bool:
    """Retire une surcharge — la propriété retombe sur le défaut du registre.

    Un vrai DELETE, et c'est la seule table de ce lot où c'en est un : une surcharge
    n'est pas un objet qu'on désigne (aucun binding, aucune arête ne la nomme), c'est
    un réglage. L'archiver ne servirait qu'à garder un réglage mort dans les lectures."""
    with _connect() as conn:
        cur = conn.execute(
            "DELETE FROM connector_settings WHERE scope_type = %s AND scope_id = %s "
            "AND connector = %s AND key = %s",
            (scope_type, str(scope_id), connector, key))
    return (cur.rowcount or 0) > 0


@lecture_d_appel
def org_settings_for_key(org_id: str, key: str) -> dict:
    """`{connecteur: valeur}` des surcharges `key` posées par UNE org — une requête pour
    tous ses connecteurs. Mémorisée par appel (`lecture_d_appel`) : `status_for` traverse
    la cascade de chaque connecteur, et la politique de clé perso (#1239) ne doit pas y
    coûter une requête par connecteur."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT connector, value FROM connector_settings WHERE scope_type = 'org' "
            "AND scope_id = %s AND key = %s", (str(org_id), key)).fetchall()
    _signaler_orphelins(r["connector"] for r in rows)
    return {r["connector"]: r["value"] for r in rows}


@lecture_d_appel
def scoped_settings_for_key(key: str, org_id: Optional[str],
                            group_id: Optional[str]) -> dict:
    """`{connecteur: {"org": valeur, "group": valeur}}` des surcharges `key` posées par UNE
    org et/ou UNE équipe — une requête pour tous leurs connecteurs, mémorisée par appel.
    Premier lecteur : le niveau d'accès (`connectors.access_levels`), lu à l'APPEL d'un
    outil d'un connecteur à niveaux, à la visibilité et au schéma servi — hors boucle."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT scope_type, connector, value FROM connector_settings WHERE key = %s "
            "AND ((scope_type = 'org' AND scope_id = %s) "
            "     OR (scope_type = 'group' AND scope_id = %s))",
            (key, org_id, group_id)).fetchall()
    _signaler_orphelins(r["connector"] for r in rows)
    out: dict = {}
    for r in rows:
        out.setdefault(r["connector"], {})[r["scope_type"]] = r["value"]
    return out


def get_connector_setting(scope_type: str, scope_id: str, connector: str,
                          key: str) -> Optional[str]:
    """La valeur d'UNE surcharge, ou None si elle n'est pas posée.

    Lecteur FROID (cf. l'en-tête) : son premier appelant est la garde de clé des
    travaux hébergés (`capabilities/_cle_exigee.py`), qui ne le consulte qu'au moment
    où un worker a effectivement RÉSERVÉ un travail — jamais sur un sondage à vide,
    jamais par appel d'outil. Quelques lectures par minute, hors de toute boucle
    d'appel."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT value FROM connector_settings WHERE scope_type = %s AND "
            "scope_id = %s AND connector = %s AND key = %s",
            (scope_type, str(scope_id), connector, key)).fetchone()
    return row["value"] if row else None
