"""La fusion de deux personnes, côté ABONNEMENTS de modèles : quels comptes restent, et où
vont les prêts et les ouvertures de ceux qui partent.

Appelé par `users.repointer_patrimoine`, dans sa transaction. C'est l'une des deux portes
qui lisent `user_subscriptions.comptes_par_personne` ; l'autre est l'ouverture d'un compte
(`user_subscriptions.ouvrir_compte`).

⚠️ Marche sous les DEUX clés (`(sub, famille)`, avant la révision
`20270101_2200_abo_comptes_pk`, et `id`, après) : le code et la révision ne se jouent pas
au même instant.
"""
from __future__ import annotations

import logging

from .user_subscriptions import comptes_par_personne, verrou_des_comptes

logger = logging.getLogger(__name__)

_LIEES = ("user_model_subscription_loans", "user_model_subscription_orgs")


def _places(conn) -> int:
    """Combien de comptes par famille la personne qui reste peut garder : le réglage de
    l'instance, et un seul tant que la base garde la clé `(sub, famille)`."""
    bascule = conn.execute(
        "SELECT 1 FROM pg_constraint WHERE conname = 'user_model_subscriptions_compte_pkey' "
        "AND conrelid = 'user_model_subscriptions'::regclass").fetchone()
    return comptes_par_personne() if bascule else 1


def reunir(conn, ancien: str, reste: str) -> None:
    """Passe à `reste` les comptes d'abonnement de `ancien`, famille par famille.

    - `reste` n'a aucun compte connecté : il reçoit tous ceux de `ancien` ;
    - sinon, il garde les siens et en reçoit jusqu'au nombre permis (`_places`). À un, le
      réglage par défaut : son compte reste, celui de `ancien` part ;
    - une connexion ouverte et jamais finie (sans bac à sable) ne prend la place de
      personne : elle part devant le compte connecté de l'autre.

    **Un prêt est celui d'un compte**, une ouverture aussi : ils suivent leur compte, et
    aucun ne passe à un compte que la personne n'a pas prêté. Une exception, à un seul
    compte par personne : le compte conservé reprend ceux du compte connecté qui part (la
    personne n'a là qu'UN abonnement, et son choix ne se redemande pas). Une ligne qui ne
    désignait aucun compte vivant, chez l'un ou chez l'autre, part : elle ne servait rien,
    et la fusion ne la réveille pas."""
    familles = [r["famille"] for r in conn.execute(
        "SELECT DISTINCT famille FROM user_model_subscriptions WHERE sub IN (%s, %s) "
        "ORDER BY famille", (ancien, reste)).fetchall()]
    for famille in familles:
        for sub in sorted((ancien, reste)):
            verrou_des_comptes(conn, sub, famille)
    conn.execute(
        "DELETE FROM user_model_subscriptions a WHERE a.sub = %s AND a.sandbox_id IS NULL "
        "AND EXISTS (SELECT 1 FROM user_model_subscriptions b WHERE b.sub = %s "
        "             AND b.famille = a.famille AND b.sandbox_id IS NOT NULL)",
        (reste, ancien))
    conn.execute(
        "DELETE FROM user_model_subscriptions a WHERE a.sub = %s AND a.sandbox_id IS NULL "
        "AND EXISTS (SELECT 1 FROM user_model_subscriptions b WHERE b.sub = %s "
        "             AND b.famille = a.famille)", (ancien, reste))
    # AVANT d'écarter les comptes en trop : ce qui ne désigne rien ici était déjà inerte.
    for table in _LIEES:
        _retirer_les_inertes(conn, table, ancien, reste)
    places = _places(conn)
    partis = [r["id"] for r in conn.execute(
        """DELETE FROM user_model_subscriptions a
            USING (SELECT id, ROW_NUMBER() OVER (PARTITION BY famille
                                 ORDER BY statut = 'disconnected', id) AS rang,
                          (SELECT COUNT(*) FROM user_model_subscriptions b
                            WHERE b.sub = %s AND b.famille = c.famille) AS deja
                     FROM user_model_subscriptions c WHERE c.sub = %s) r
            WHERE a.id = r.id AND r.deja > 0 AND r.rang > %s - r.deja
        RETURNING a.id""", (reste, ancien, places)).fetchall()]
    if partis:
        logger.warning("fusion de deux personnes : %d compte(s) d'abonnement au-delà du "
                       "nombre permis, retiré(s)", len(partis))
        if places == 1:
            for table in _LIEES:
                _passer_au_compte_conserve(conn, table, partis, reste)
    # Le nom d'un compte est unique par personne, sans casse : un nom que `reste` porte
    # déjà prend son identifiant en suffixe, plutôt que de faire échouer la fusion.
    conn.execute(
        "UPDATE user_model_subscriptions a "
        "   SET label = left(a.label, 55) || ' (' || a.id || ')' "
        " WHERE a.sub = %s AND EXISTS (SELECT 1 FROM user_model_subscriptions b "
        "                               WHERE b.sub = %s AND lower(b.label) = lower(a.label))",
        (ancien, reste))
    conn.execute("UPDATE user_model_subscriptions SET sub = %s WHERE sub = %s",
                 (reste, ancien))
    for table in _LIEES:
        conn.execute(f"DELETE FROM {table} WHERE subscription_id = ANY(%s)", (partis,))
        conn.execute(f"UPDATE {table} SET sub = %s WHERE sub = %s", (reste, ancien))


def _retirer_les_inertes(conn, table: str, ancien: str, reste: str) -> None:
    """Les lignes des deux personnes qui ne désignent pas un compte à elles."""
    conn.execute(
        f"DELETE FROM {table} t WHERE t.sub IN (%s, %s) AND NOT EXISTS ("
        "    SELECT 1 FROM user_model_subscriptions c WHERE c.id = t.subscription_id "
        "       AND c.sub = t.sub AND c.famille = t.famille)", (ancien, reste))


def _passer_au_compte_conserve(conn, table: str, partis: list[int], reste: str) -> None:
    """Les lignes des comptes `partis` passent au compte de `reste`, s'il n'en a qu'UN de
    la famille : s'il en a plusieurs (le réglage a baissé), rien ne dit lequel."""
    conn.execute(
        f"INSERT INTO {table} (sub, famille, org_id, subscription_id, created_at) "
        "SELECT g.sub, g.famille, t.org_id, g.id, MIN(t.created_at) "
        f"  FROM {table} t "
        "  JOIN (SELECT sub, famille, MIN(id) AS id FROM user_model_subscriptions "
        "         WHERE sub = %s GROUP BY sub, famille HAVING COUNT(*) = 1) g "
        "    ON g.famille = t.famille "
        " WHERE t.subscription_id = ANY(%s) GROUP BY 1, 2, 3, 4 "
        "ON CONFLICT DO NOTHING", (reste, partis))
