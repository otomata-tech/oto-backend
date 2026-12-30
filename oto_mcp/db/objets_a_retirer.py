"""La file des objets du stockage à retirer (DDL : `schema/stockage.py`) — SQL seul. Le geste
sur le stockage est dans `oto_mcp/objets_a_retirer.py`.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
from urllib.parse import quote

from ._conn import _connect

#: Le temps qu'un essai garde la ligne pour lui.
BAIL_S = 900
#: L'attente entre deux essais double, d'une heure à un jour : un refus permanent coûte un
#: essai par jour, et ne tient pas la tête de la file.
_ATTENTE = "LEAST(INTERVAL '1 day', INTERVAL '1 hour' * power(2, LEAST(essais, 6) - 1))"

_ECRIRE = (
    "INSERT INTO objets_a_retirer (s3_key, toutes_versions, sub, org_id, project_id) {source} "
    "ON CONFLICT (s3_key) DO UPDATE SET demande_le = clock_timestamp(), "
    "  prochain_essai = clock_timestamp(), "
    "  toutes_versions = objets_a_retirer.toutes_versions OR EXCLUDED.toutes_versions")


def noter(cles: Iterable[str], *, toutes_versions: bool = False, sub: Optional[str] = None,
          org_id: Optional[int] = None, project_id: Optional[int] = None) -> None:
    """Met des objets dans la file. À appeler dans la transaction qui retire leur dernière
    référence (`transaction_d_ecriture`)."""
    with _connect() as conn:
        for cle in cles:
            conn.execute(_ECRIRE.format(source="VALUES (%s, %s, %s, %s, %s)"),
                         (cle, toutes_versions, sub, org_id, project_id))


def deplacer(table: str, ids: Iterable, *, toutes_versions: str = "FALSE", sub: str = "NULL",
             org_id: str = "NULL", project_id: str = "NULL") -> list[str]:
    """Supprime les lignes `ids` de `table` et met leur objet (`s3_key`) dans la file, d'un
    seul geste ; rend les clés. Les autres arguments sont des expressions SQL du code sur la
    ligne supprimée, jamais une entrée."""
    ids = list(ids)
    if not ids:
        return []
    with _connect() as conn, conn.transaction():
        lignes = conn.execute(
            f"DELETE FROM {table} WHERE id = ANY(%s) RETURNING s3_key, "
            f"({toutes_versions})::boolean AS toutes_versions, ({sub})::text AS sub, "
            f"({org_id})::bigint AS org_id, ({project_id})::bigint AS project_id",
            (ids,)).fetchall()
        for r in lignes:
            conn.execute(_ECRIRE.format(source="VALUES (%s, %s, %s, %s, %s)"),
                         (r["s3_key"], r["toutes_versions"], r["sub"], r["org_id"],
                          r["project_id"]))
    return [r["s3_key"] for r in lignes]


def image_en_place(quoi: str, de) -> Optional[str]:
    """L'adresse de l'avatar d'un compte ou du logo d'une org, sa ligne VERROUILLÉE jusqu'à la
    fin de la transaction : deux remplacements croisés se suivent, et le second voit l'image
    que le premier vient de poser."""
    requete = {"avatar": "SELECT avatar_url AS url FROM users WHERE sub = %s FOR UPDATE",
               "logo": "SELECT logo_url AS url FROM orgs WHERE id = %s FOR UPDATE"}[quoi]
    with _connect() as conn:
        r = conn.execute(requete, (de,)).fetchone()
    return r["url"] if r else None


#: Avant tout : un seuil qui n'écarte rien.
TOUJOURS = datetime(1, 1, 2, tzinfo=timezone.utc)


def anciens_ouverts() -> bool:
    """`OTO_EFFACEMENTS_ANCIENS` : l'ancien stock part lui aussi."""
    from ..interrupteurs import oui_non
    return bool(oui_non("OTO_EFFACEMENTS_ANCIENS", os.environ.get("OTO_EFFACEMENTS_ANCIENS")))


def arriver() -> None:
    """Date l'arrivée de la file sur cette base, une seule fois, et met de côté dans la même
    transaction ce qu'aucune date ne dit ancien (`images_connues.mettre_de_cote`)."""
    from . import images_connues
    with _connect() as conn, conn.transaction():
        if conn.execute("INSERT INTO objets_a_retirer_debut DEFAULT VALUES "
                        "ON CONFLICT DO NOTHING").rowcount:
            images_connues.mettre_de_cote(conn)


def depuis() -> Optional[str]:
    """La date d'arrivée de la file sur cette base (ISO, UTC) ; None tant qu'aucun passage ne
    l'a écrite."""
    with _connect() as conn:
        r = conn.execute("SELECT EXTRACT(EPOCH FROM depuis)::float8 AS t "
                         "FROM objets_a_retirer_debut").fetchone()
    return r and datetime.fromtimestamp(r["t"], timezone.utc).isoformat(timespec="seconds")


def pas_avant(marge: timedelta, *, a_blanc: bool = False) -> datetime:
    """La plus ancienne échéance qu'une purge traite. Ce qui était échu depuis plus de
    `marge` quand la file est arrivée sur cette base s'est accumulé parce que le stockage
    refusait ou que rien ne purgeait : le jour où le droit d'effacer est donné, ce stock ne
    part pas de lui-même. Il est compté, jusqu'à `OTO_EFFACEMENTS_ANCIENS`. `marge` couvre ce
    qu'une purge à l'heure n'a pas encore traité entre deux passages : une base sans retard
    n'a rien d'ancien, et sa purge ordinaire ne demande aucun réglage. `a_blanc` : n'écrit pas
    la date d'arrivée si elle manque, et lit maintenant."""
    if not a_blanc:
        arriver()
    if anciens_ouverts():
        return TOUJOURS
    with _connect() as conn:
        depuis = conn.execute(
            "SELECT EXTRACT(EPOCH FROM COALESCE((SELECT depuis FROM objets_a_retirer_debut), "
            "  clock_timestamp()))::float8 AS t").fetchone()["t"]
    return datetime.fromtimestamp(depuis, timezone.utc) - marge


def dues(limite: int) -> list[str]:
    with _connect() as conn:
        return [r["s3_key"] for r in conn.execute(
            "SELECT s3_key FROM objets_a_retirer WHERE prochain_essai <= clock_timestamp() "
            "ORDER BY prochain_essai LIMIT %s", (int(limite),)).fetchall()]


def prendre(cle: str) -> Optional[dict]:
    """Réserve un essai ; None si la ligne est partie ou tenue par un autre essai."""
    with _connect() as conn:
        r = conn.execute(
            "UPDATE objets_a_retirer SET essais = essais + 1, "
            "  prochain_essai = clock_timestamp() + make_interval(secs => %s) "
            "WHERE s3_key = %s AND prochain_essai <= clock_timestamp() "
            "RETURNING id, s3_key, toutes_versions, demande_le::text AS demande_le", (BAIL_S, cle)).fetchone()
        return dict(r) if r else None


def conclure(prise: dict) -> None:
    """L'objet est traité : la ligne part, sauf si une autre demande est arrivée entre-temps."""
    with _connect() as conn:
        conn.execute("DELETE FROM objets_a_retirer WHERE id = %s AND demande_le = %s",
                     (prise["id"], prise["demande_le"]))


def refuser(prise: dict, refus: str, encore_public: Optional[bool]) -> None:
    with _connect() as conn:
        conn.execute(
            f"UPDATE objets_a_retirer SET refus = %s, encore_public = %s, "
            f"  prochain_essai = clock_timestamp() + {_ATTENTE} "
            "WHERE id = %s AND demande_le = %s",
            (refus[:100], encore_public, prise["id"], prise["demande_le"]))


def etat(cle: str) -> Optional[dict]:
    with _connect() as conn:
        r = conn.execute("SELECT refus, encore_public FROM objets_a_retirer WHERE s3_key = %s",
                         (cle,)).fetchone()
        return dict(r) if r else None


def compter() -> dict[str, int]:
    with _connect() as conn:
        return dict(conn.execute(
            "SELECT count(*) AS en_attente, "
            "  count(*) FILTER (WHERE refus IS NOT NULL) AS deja_refuses, "
            "  count(*) FILTER (WHERE encore_public) AS encore_publics "
            "FROM objets_a_retirer").fetchone())


def dans_24_h(*, echus: datetime, purges: datetime, vie_depot_s: int, jours_apps: int,
              jours_pieces: int) -> dict[str, int]:
    """Ce qui partira de soi-même d'ici un jour, par origine, sans rien écrire. `echus` et
    `purges` : les seuils (`pas_avant`) des boucles et des purges de nuit. Les refus de la
    file y sont : ils sont réessayés au moins une fois par jour."""
    from . import images_connues
    with _connect() as conn:
        r = conn.execute(
            "SELECT "
            "(SELECT count(*) FROM project_files WHERE expires_at >= %(e)s "
            "   AND expires_at < now() + interval '1 day') AS gros_fichiers, "
            "(SELECT count(*) FROM large_upload_slots "
            "  WHERE opened_at + make_interval(secs => %(v)s) >= %(e)s "
            "    AND opened_at + make_interval(secs => %(v)s) < now() + interval '1 day') "
            "  AS depots_abandonnes, "
            "(SELECT count(*) FROM app_files WHERE created_at + make_interval(days => %(a)s) "
            "   >= %(p)s AND (app_id IS NULL OR created_at + make_interval(days => %(a)s) "
            "                 < now() + interval '1 day')) AS fichiers_d_app, "
            "(SELECT count(*) FROM copilot_attachments "
            "  WHERE created_at + make_interval(days => %(c)s) >= %(p)s "
            "    AND created_at + make_interval(days => %(c)s) < now() + interval '1 day') "
            "  AS pieces_de_l_agent, "
            "(SELECT count(*) FROM objets_a_retirer "
            "  WHERE prochain_essai < now() + interval '1 day') AS file",
            {"e": echus, "p": purges, "v": int(vie_depot_s), "a": int(jours_apps),
             "c": int(jours_pieces)}).fetchone()
    return {**r, "copies_d_images": images_connues.sans_org()["a_retirer"]}


def references(cle: str) -> list[bool]:
    """Ce qui désigne encore cet objet, une valeur par ligne : la ligne le dit-elle public ?
    Deux fichiers d'un projet au même contenu et au même nom ont pu partager une clé, et une
    image de profil reprise retrouve la sienne."""
    prefixe = cle.split("/", 1)[0]
    with _connect() as conn:
        if prefixe == "project-files":
            return [r["public"] for r in conn.execute(
                "SELECT public FROM project_files WHERE s3_key = %s", (cle,)).fetchall()]
        if prefixe in ("avatars", "org-logos"):
            from .. import media_store
            urls = [media_store.public_url(cle), media_store.public_url(quote(cle, safe="/"))]
            return [True for _ in conn.execute(
                "SELECT 1 FROM users WHERE avatar_url = ANY(%s) "
                "UNION ALL SELECT 1 FROM orgs WHERE logo_url = ANY(%s)",
                (urls, urls)).fetchall()]
        # Les autres dossiers ont une clé par dépôt : rien d'autre ne peut les désigner.
    return []
