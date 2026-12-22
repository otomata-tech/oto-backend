"""Le registre des images CONNUES (`images_connues`) : écrire ce qu'une écriture a
appris, réserver ce qui reste à copier, conclure (`oto_mcp/images_connues.py` dit la
règle, `images_connues_worker.py` copie).

Une ligne par adresse EXACTE, clé = son empreinte SHA-256. États :
`a_copier` → `copiee` (la copie est sous `app-images/<empreinte>`) ou `refusee`
(terminal : pas une image, trop grosse, adresse interne, 4xx, essais épuisés). Une
adresse copiée ne se recopie jamais — ni à la lecture, ni plus tard.

Chaque adresse est rattachée aux orgs qui l'ont apprise (`images_connues_orgs`,
effacée avec l'org) ; une adresse sans rattachement est retirée, sa copie avec
(`balayer`).
"""
from __future__ import annotations

import logging
from typing import Iterable, Optional

from ._conn import _connect
from ..journal_erreurs import type_de

log = logging.getLogger(__name__)

A_COPIER = "a_copier"
COPIEE = "copiee"
REFUSEE = "refusee"

#: La réservation d'une adresse par un tour de la boucle : au-delà, un tour mort (le
#: processus coupé en plein téléchargement) la rend au suivant.
BAIL_S = 300


def retenir(conn, urls: Iterable[str], origine: str, org_id: Optional[int]) -> None:
    """Pose les adresses au registre, rattachées à `org_id`, dans la transaction de
    `conn`, sous un point de sauvegarde : une adresse déjà connue ne bouge pas
    (`ON CONFLICT DO NOTHING`), et un échec ici est JOURNALISÉ, jamais propagé —
    l'écriture de ligne ou d'app qui a appris l'adresse reste faite. Le pire est une
    image qui ne s'affiche pas.

    Sans org, rien n'est appris : une adresse sans org n'aurait pas de voie
    d'effacement. Au-delà de `MAX_PAR_ORG` rattachements pour l'org, ou de `MAX_TOTAL`
    adresses sur l'instance, les adresses NEUVES ne sont pas apprises (journalisé)."""
    from .. import images_connues as ic
    urls = [u for u in dict.fromkeys(urls) if u]
    if not urls:
        return
    if org_id is None:
        log.info("images_connues: %d adresse(s) %s sans org, non retenue(s)",
                 len(urls), origine)
        return
    empreintes = {ic.empreinte(u): u for u in urls}
    try:
        with conn.transaction():
            deja = {r["empreinte"] for r in conn.execute(
                "SELECT empreinte FROM images_connues_orgs "
                " WHERE org_id = %s AND empreinte = ANY(%s)",
                (org_id, list(empreintes))).fetchall()}
            neuves = [e for e in empreintes if e not in deja]
            if not neuves:
                return
            compte = conn.execute(
                "SELECT (SELECT count(*) FROM images_connues_orgs WHERE org_id = %s) AS org, "
                "       (SELECT count(*) FROM images_connues) AS total",
                (org_id,)).fetchone()
            place = min(ic.MAX_PAR_ORG - compte["org"], ic.MAX_TOTAL - compte["total"])
            if place < len(neuves):
                log.warning("images_connues: plafond atteint (org %s : %d/%d, instance : "
                            "%d/%d), %d adresse(s) %s non retenue(s)",
                            org_id, compte["org"], ic.MAX_PAR_ORG, compte["total"],
                            ic.MAX_TOTAL, len(neuves) - max(place, 0), origine)
                neuves = neuves[:max(place, 0)]
            if not neuves:
                return
            conn.execute(
                "INSERT INTO images_connues (empreinte, url, origine) "
                "SELECT e, u, %s FROM unnest(%s::text[], %s::text[]) AS t(e, u) "
                "ON CONFLICT (empreinte) DO NOTHING",
                (origine, neuves, [empreintes[e] for e in neuves]))
            conn.execute(
                "INSERT INTO images_connues_orgs (empreinte, org_id) "
                "SELECT e, %s FROM unnest(%s::text[]) AS t(e) "
                "ON CONFLICT DO NOTHING",
                (org_id, neuves))
    except Exception as e:  # noqa: BLE001 — journalisé : l'écriture qui apprend reste faite
        log.warning("images_connues: %d adresse(s) %s non retenue(s) : %s",
                    len(urls), origine, type_de(e),
                    exc_info=True)


# Les lectures qui précèdent `retenir` (l'org, le tableau lu par une app) suivent sa
# règle : un échec est JOURNALISÉ et vaut « ne rien apprendre », jamais une écriture
# défaite.

def org_d_un_tableau(ns_id: int) -> Optional[int]:
    """L'org où vit le tableau `ns_id` (`ownership.org_ou_vit`) ; None = aucune."""
    from .. import ownership
    try:
        org, connue = ownership.org_ou_vit(ownership.TYPE_RESSOURCE_DATASTORE, str(ns_id))
    except Exception as e:  # noqa: BLE001 — journalisé : rien n'est appris
        log.warning("images_connues: org du tableau %s illisible : %s", ns_id, type_de(e),
                    exc_info=True)
        return None
    return int(org) if connue and org is not None else None


def org_d_une_app(app: dict) -> Optional[int]:
    """L'org d'une app (`apps_manifeste.org_de_l_app`) : celle de son propriétaire."""
    from ..capabilities.apps_manifeste import org_de_l_app
    try:
        return org_de_l_app(app)
    except Exception as e:  # noqa: BLE001 — journalisé : rien n'est appris
        log.warning("images_connues: org de l'app %s illisible : %s", app.get("id"), type_de(e),
                    exc_info=True)
        return None


def tableau_lu_par_une_app(conn, ns_id: int) -> bool:
    """Une app non archivée déclare-t-elle ce tableau dans son manifeste, vivant ou
    brouillon ? Le manifeste enregistré nomme chaque tableau par son numéro
    (`apps_manifeste.auteur`). Lu dans la transaction de l'écriture, sous un point de
    sauvegarde."""
    try:
        with conn.transaction():
            return bool(conn.execute(
                "SELECT EXISTS (SELECT 1 FROM apps a "
                "  CROSS JOIN LATERAL (VALUES (a.manifest), (a.draft_manifest)) AS v(m) "
                "  CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(v.m->'tables') = "
                "                                 'object' THEN v.m->'tables' "
                "                                 ELSE '{}'::jsonb END) AS t "
                " WHERE a.archived_at IS NULL AND t.value->>'table' = %s) AS lu",
                (str(ns_id),)).fetchone()["lu"])
    except Exception as e:  # noqa: BLE001 — journalisé : rien n'est appris
        log.warning("images_connues: lecture des apps du tableau %s en échec : %s", ns_id,
                    type_de(e), exc_info=True)
        return False


def reserver(limite: int) -> list[dict]:
    """Les adresses à copier, réservées pour `BAIL_S` secondes (`SKIP LOCKED` : deux
    tours concurrents ne prennent pas la même). Rend `[{empreinte, url, essais}]`."""
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "UPDATE images_connues SET reservee_jusqu_a = NOW() + make_interval(secs => %s), "
            "       essais = essais + 1 "
            " WHERE empreinte IN ("
            "   SELECT empreinte FROM images_connues "
            "    WHERE etat = %s AND prochain_essai <= NOW() "
            "      AND (reservee_jusqu_a IS NULL OR reservee_jusqu_a < NOW()) "
            "    ORDER BY prochain_essai LIMIT %s FOR UPDATE SKIP LOCKED) "
            "RETURNING empreinte, url, essais",
            (BAIL_S, A_COPIER, limite)).fetchall()]


def conclure(empreinte: str, etat: str, detail: Optional[str] = None, *,
             octets: Optional[int] = None, type_image: Optional[str] = None,
             reessayer_dans_s: Optional[int] = None) -> None:
    """Écrit l'issue d'une copie. `reessayer_dans_s` : l'adresse reste `a_copier` et
    revient après ce délai (panne passagère) ; sinon `etat` est posé."""
    with _connect() as conn:
        if reessayer_dans_s is not None:
            conn.execute(
                "UPDATE images_connues SET reservee_jusqu_a = NULL, detail = %s, "
                "       prochain_essai = NOW() + make_interval(secs => %s) "
                " WHERE empreinte = %s",
                ((detail or "")[:300], int(reessayer_dans_s), empreinte))
            return
        conn.execute(
            "UPDATE images_connues SET etat = %s, detail = %s, octets = %s, type_image = %s, "
            "       reservee_jusqu_a = NULL, "
            "       copiee_le = CASE WHEN %s = 'copiee' THEN NOW() ELSE copiee_le END "
            " WHERE empreinte = %s",
            (etat, (detail or "")[:300] or None, octets, type_image, etat, empreinte))


def balayer(limite: int = 100) -> int:
    """Retire les adresses qu'aucune org ne rattache plus (son effacement a retiré les
    siens), et leur copie : l'objet est supprimé, toutes versions, DANS la transaction
    qui retire la ligne — un stockage qui refuse annule tout, et le tour suivant
    reprend. Rend le nombre d'adresses retirées."""
    from .. import images_connues as ic
    from .. import media_store
    with _connect() as conn:
        partantes = conn.execute(
            "DELETE FROM images_connues WHERE empreinte IN ("
            "  SELECT i.empreinte FROM images_connues i "
            "   WHERE NOT EXISTS (SELECT 1 FROM images_connues_orgs o "
            "                      WHERE o.empreinte = i.empreinte) "
            "   LIMIT %s FOR UPDATE SKIP LOCKED) "
            "RETURNING empreinte, etat", (limite,)).fetchall()
        for r in partantes:
            if r["etat"] == COPIEE:
                media_store.supprimer_toutes_versions(f"{ic.PREFIXE}/{r['empreinte']}")
    return len(partantes)


def reprendre_les_apps(appliquer: bool) -> dict:
    """La REPRISE des apps enregistrées avant le lot : le HTML et le manifeste, vivants
    et brouillons, de chaque app non archivée, appris comme une écriture d'app les
    apprendrait (`db/apps.apprendre_les_images`), rattachés à l'org de l'app, sous les
    mêmes plafonds. Sûr : ce qui est enregistré l'a été avant toute lecture. Les lignes
    écrites avant le lot ne sont PAS reprises (une ligne posée par un geste d'app ne se
    distingue pas après coup). À blanc, ne fait que compter. Le lot doit être allumé
    (`OTO_IMAGES_CONNUES_ENABLED=1`), sinon `retenir_avec` n'écrirait rien."""
    import json

    from .. import images_connues as ic
    if appliquer and not ic.arme():
        raise RuntimeError(f"{ic.INTERRUPTEUR} n'est pas posé à 1 : la reprise n'apprendrait "
                           "rien")
    rapport = {"apps": 0, "sans_org": 0, "adresses": 0}
    with _connect() as conn:
        apps = conn.execute(
            "SELECT id, owner_type, owner_id, context_org_id, manifest, html, "
            "       draft_manifest, draft_html FROM apps WHERE archived_at IS NULL "
            " ORDER BY id").fetchall()
    for app in apps:
        textes = [app["html"], app["draft_html"]]
        textes += [json.dumps(m, ensure_ascii=False) if m else None
                   for m in (app["manifest"], app["draft_manifest"])]
        urls = ic.urls_du_texte(*textes)
        if not urls:
            continue
        rapport["apps"] += 1
        rapport["adresses"] += len(urls)
        org_id = org_d_une_app(dict(app))
        if org_id is None:
            rapport["sans_org"] += 1
            continue
        if appliquer:
            with _connect() as conn:
                ic.retenir_avec(conn, urls, "app", org_id)
    return rapport


def orgs_de(url: str) -> list[int]:
    """Les orgs qui rattachent une adresse — pour les tests et l'enquête."""
    from .. import images_connues as ic
    with _connect() as conn:
        return [int(r["org_id"]) for r in conn.execute(
            "SELECT org_id FROM images_connues_orgs WHERE empreinte = %s ORDER BY org_id",
            (ic.empreinte(url),)).fetchall()]


def etat_de(url: str) -> Optional[dict]:
    """La ligne d'une adresse (ou None) — pour les tests et l'enquête."""
    from .. import images_connues as ic
    with _connect() as conn:
        r = conn.execute("SELECT * FROM images_connues WHERE empreinte = %s",
                         (ic.empreinte(url),)).fetchone()
    return dict(r) if r else None
