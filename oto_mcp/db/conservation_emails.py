"""Durée de conservation des emails planifiés (`scheduled_emails`).

Un email attend son heure avec tout ce qu'il faut pour partir. Une fois fini, il garde
destinataire, copies, objet, corps, adresse de réponse et détail de l'erreur `JOURS[statut]`
jours, le temps d'une reprise ; ensuite il ne reste que son résultat, ses dates, son
expéditeur et son transport.

**La marque.** Un email fini sous cette règle porte en fin d'`error` l'instant de sa fin
(`MARQUE`), que la liste servie retire. Un email fini AVANT n'en a pas : il est compté
(`compter_anciens`), et n'entre dans la règle que par `reprendre_anciens`, que la maintenance
ne joue que sur un réglage explicite.

**Le réglage d'installation `OTO_CONTENUS_REDUITS`** (`contenus_reduits`). Éteint, un email
fini ne reçoit pas de marque et n'est jamais réduit : pour la règle, il est de ceux d'avant.
"""
from __future__ import annotations

from .. import contenus_reduits
from ._conn import _connect

#: Les durées, par statut final, en jours. Un email annulé suit la durée d'un échec : il
#: n'est pas parti non plus.
JOURS = {"sent": 7, "failed": 30, "cancelled": 30}

#: Ce que lit l'appelant d'un échec dont le détail n'est plus gardé.
DETAIL_ECHU = "détail effacé"

#: Lignes par écriture : des transactions courtes, qui ne tiennent pas la file.
LOT = 200


def _marque(instant: str) -> str:
    return f"to_char({instant} AT TIME ZONE 'UTC', '\" [fini : \"YYYY-MM-DD HH24:MI\" UTC]\"')"


#: La marque d'un email qui finit maintenant (SQL).
MARQUE = _marque("NOW()")


def erreur_de_fin(erreur: str) -> str:
    """Ce que devient `error` (SQL) quand l'email finit sur `erreur` (SQL) : la même, marquée
    de l'instant de sa fin si l'installation réduit les contenus gardés."""
    return f"COALESCE({erreur}, '') || {MARQUE}" if contenus_reduits.actif() else erreur


_DATE = r"\d{4}-\d\d-\d\d \d\d:\d\d UTC"
_FORME = rf" \[fini : ({_DATE})\]$"
#: `error` sans la marque (SQL), pour la liste servie ; tel quel s'il n'en porte pas.
ERREUR_SERVIE = (f"CASE WHEN error ~ '{_FORME}' "
                 f"THEN NULLIF(regexp_replace(error, '{_FORME}', ''), '') ELSE error END")

_FINI_LE = f"substring(error FROM '{_FORME}')::timestamptz"
_FINI = "status IN (" + ", ".join(f"'{s}'" for s in JOURS) + ")"
_ANCIEN = f"{_FINI} AND {_FINI_LE} IS NULL"
# L'adresse est obligatoire à la création : vide, l'email est déjà réduit.
_A_TERME = (f"{_FINI} AND to_email <> '' AND {_FINI_LE} < NOW() - CASE status "
            + " ".join(f"WHEN '{s}' THEN interval '{j} days'" for s, j in JOURS.items())
            + " END")
_REDUIRE = ("to_email = '', cc = NULL, subject = '', body_html = '', reply_to = NULL, "
            f"error = CASE WHEN status = 'failed' THEN '{DETAIL_ECHU}' ELSE '' END "
            rf"|| substring(error FROM ' \[fini : {_DATE}\]$')")


def _compter(condition: str) -> int:
    with _connect() as conn:
        return int(conn.execute(f"SELECT count(*) AS n FROM scheduled_emails WHERE {condition}"
                                ).fetchone()["n"])


def _ecrire(condition: str, colonnes: str) -> int:
    """Par lots, chacun sa transaction ; une ligne tenue ailleurs attend le passage suivant."""
    total = 0
    while True:
        with _connect() as conn:
            n = conn.execute(
                f"UPDATE scheduled_emails SET {colonnes} WHERE id IN (SELECT id FROM "
                f"scheduled_emails WHERE {condition} ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED)",
                (LOT,)).rowcount
        total += n
        if n < LOT:
            return total


def compter_a_terme() -> int:
    return _compter(_A_TERME)


def reduire_a_terme() -> int:
    """Les emails finis sous la règle depuis plus de `JOURS[statut]` jours."""
    return _ecrire(_A_TERME, _REDUIRE)


def compter_anciens() -> int:
    """Les emails finis avant la règle."""
    return _compter(_ANCIEN)


def reprendre_anciens() -> int:
    """Fait entrer les emails finis avant la règle dedans. L'instant d'un échec ou d'une
    annulation n'était pas gardé : l'heure prévue de l'envoi en tient lieu."""
    return _ecrire(_ANCIEN, "error = COALESCE(error, '') || "
                            + _marque("COALESCE(sent_at, scheduled_at)"))
