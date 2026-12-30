"""Durée de conservation des travaux de transcription (`transcription_jobs`).

La PAGE est le domicile d'une transcription ; le travail n'est que le chemin qui y mène.
Ce qu'il garde, et combien de temps :

- **la clé et le vocabulaire** : jusqu'à la fin du travail (`db/transcription.py`) ;
- **le texte** : rien, dès que la page le porte mot pour mot (`PAGE` : le travail ne garde
  que les repères, qui et de quand à quand, et l'API relit les mots dans la page). Si la
  page ne le porte pas en entier (`COPIE`), le travail garde le sien : c'est alors le
  seul complet ;
- **le nom du fichier, les mots de vocabulaire écartés, le détail d'un échec** :
  `RETENTION_JOURS` après la fin, le temps que l'appelant relise son travail ;
- **l'ancienne version de l'audio d'un échec** : autant (`AUDIO_ECHOUE`) ;
- **tout ce qui précède** : jusqu'à la suppression de la page au plus tard, dans la même
  transaction qu'elle.

**La marque.** `result` porte `CONSERVATION` pour tout travail fini sous cette règle ; elle
n'est jamais servie. Un travail fini AVANT n'en a pas : les vidages d'ici ne le voient pas,
il se compte (`compter_anciens`) et n'entre dans la règle que par `reprendre_anciens`, que
la maintenance ne joue que sur un réglage explicite. Seule la suppression de sa page, un
geste de la personne, le vide sans attendre.

**Le réglage d'installation `OTO_CONTENUS_REDUITS`** (`contenus_reduits`). Éteint, un travail
garde tout, vocabulaire compris, et la suppression de sa page n'y touche pas. Sa marque est
`ENTIERE` : les vidages d'ici le tiennent pour un travail d'avant la règle, mais son AUDIO
s'efface comme celui de tout travail fini (`sort_des_audios`), réglage allumé ou non.

`updated_at` ne bouge dans aucun de ces vidages : il date la fin du travail.
"""
from __future__ import annotations

import json
from typing import Iterable

from .. import contenus_reduits, transcript
from ._conn import _connect, transaction_d_ecriture

#: Combien de jours un travail fini garde de quoi être relu en détail.
RETENTION_JOURS = 7

#: La clé de `result` qui dit où est le texte, et ses valeurs. `ENTIERE` : le travail a fini
#: réglage éteint, réussi ou non, et garde tout ; seul son audio suit la règle.
CONSERVATION = "conservation"
PAGE, COPIE, ECHEC, ENTIERE = "page", "copie", "echec", "entiere"

#: Une seconde clé de `result`, posée par le seul échec d'un travail
#: (`resultat_d_un_echec`) : l'audio effacé garde une ancienne version, à retirer
#: au terme. `reprendre_anciens` ne la pose pas : l'audio d'un travail d'avant n'est jamais
#: atteint. Elle part quand le retrait est demandé.
AUDIO_ECHOUE = "audio_echoue"

#: Ce que lit l'appelant d'un travail échoué dont le détail n'est plus gardé.
ERREUR_ECHUE = "Échec ; son détail n'est plus gardé."

#: Lignes par écriture : des transactions courtes, qui ne tiennent pas la file.
LOT = 200

_FINI = "j.status IN ('done', 'failed')"
# Fini sous la règle ; et, pour l'audio seul, fini depuis qu'elle existe, réglage éteint compris.
_MARQUE = f"COALESCE(j.result->>'{CONSERVATION}' <> '{ENTIERE}', false)"
_AUDIO_SUIVI = f"COALESCE(j.result ? '{CONSERVATION}', false)"
_ECHU = "j.updated_at < NOW() - make_interval(days => %(jours)s)"
# Il reste un détail à vider : le nom du fichier est obligatoire à la création, il tombe
# avec les autres.
_DETAIL = "j.filename <> ''"
_SANS_PAGE = ("j.status = 'done' AND NOT EXISTS "
              "(SELECT 1 FROM docs d WHERE d.id = j.page_id)")

_ERREUR_SQL = ERREUR_ECHUE.replace("'", "''")
_VIDER_DETAIL = (
    "filename = '', vocabulary = NULL, "
    f"error = CASE WHEN j.error IS NOT NULL THEN '{_ERREUR_SQL}' END, "
    "result = (COALESCE(j.result, '{}'::jsonb) - 'vocabulary_dropped') "
    "  #- '{page,title}' #- '{page,url}'")


def resultat_d_un_echec() -> str:
    """Un travail échoué n'a pas de résultat : seulement les marques de sa conservation."""
    marque = ECHEC if contenus_reduits.actif() else ENTIERE
    return json.dumps({CONSERVATION: marque, AUDIO_ECHOUE: True})


def vider_des_pages(conn, page_ids: list[int]) -> int:
    """Les pages `page_ids` disparaissent : rien de leur transcription ne reste sur les
    travaux qui les ont écrites, marqués ou non ; ils le sont tous ensuite. Dans la
    transaction de l'appelant. Sans effet si l'installation garde les contenus entiers."""
    if not page_ids or not contenus_reduits.actif():
        return 0
    return conn.execute(
        f"UPDATE transcription_jobs j SET transcript = NULL, {_VIDER_DETAIL} "
        "    || jsonb_build_object(%s::text, %s::text) "
        "WHERE j.page_id = ANY(%s)", (CONSERVATION, PAGE, page_ids)).rowcount


def _compter(condition: str, params: dict | None = None) -> int:
    with _connect() as conn:
        return int(conn.execute(
            f"SELECT count(*) AS n FROM transcription_jobs j WHERE {condition}",
            params or {}).fetchone()["n"])


def _vider_les_travaux(condition: str, colonnes: str, params: dict | None = None) -> int:
    """Vide par lots de `LOT`, chacun sa transaction. Une ligne tenue par une autre
    écriture est laissée au passage suivant (`SKIP LOCKED`)."""
    total = 0
    while True:
        with _connect() as conn:
            n = conn.execute(
                "WITH lot AS (SELECT j.id FROM transcription_jobs j "
                f"  WHERE {condition} ORDER BY j.id LIMIT %(lot)s FOR UPDATE SKIP LOCKED) "
                f"UPDATE transcription_jobs j SET {colonnes} FROM lot WHERE j.id = lot.id",
                {**(params or {}), "lot": LOT}).rowcount
        total += n
        if n < LOT:
            return total


_A_TERME = f"{_FINI} AND {_MARQUE} AND {_DETAIL} AND {_ECHU}"
# La page a pu partir entre son écriture et la fin du travail : `vider_des_pages` n'a
# alors vu aucun travail à vider.
_ORPHELIN = f"{_MARQUE} AND {_SANS_PAGE} AND (j.transcript IS NOT NULL OR {_DETAIL})"


def compter_a_terme() -> int:
    return _compter(_A_TERME, {"jours": RETENTION_JOURS})


def vider_a_terme() -> int:
    """Le détail des travaux finis depuis plus de `RETENTION_JOURS` jours."""
    return _vider_les_travaux(_A_TERME, _VIDER_DETAIL, {"jours": RETENTION_JOURS})


def compter_sans_page() -> int:
    return _compter(_ORPHELIN)


def vider_sans_page() -> int:
    """Ce que gardent encore les travaux dont la page n'existe plus."""
    return _vider_les_travaux(_ORPHELIN, f"transcript = NULL, {_VIDER_DETAIL}")


# ── Les travaux d'avant la règle ─────────────────────────────────────────────────


def compter_anciens() -> int:
    """Travaux finis avant la règle : la file seule, aucune page lue."""
    return _compter(f"{_FINI} AND NOT {_MARQUE}")


def _juger(ligne: dict) -> tuple[str, str, list | None]:
    """(ce qu'on en dit, sa marque, le texte gardé) d'un travail d'avant la règle."""
    tours = ligne["transcript"]
    if ligne["status"] == "failed":
        return "echecs", ECHEC, None
    if ligne["corps"] is None:
        return "page_supprimee", PAGE, None
    if not tours:
        return "sans_texte", PAGE, tours
    if transcript.recomposer(ligne["corps"], tours) == tours:
        return "texte_dans_la_page", PAGE, transcript.reperes(tours)
    return "copie_gardee", COPIE, tours


def reprendre_anciens(*, dry_run: bool = False) -> dict[str, int]:
    """Fait entrer dans la règle les travaux finis avant elle, par lots, et rend leur
    compte par sort. Le texte d'un travail n'est retiré que si sa page le porte encore mot
    pour mot, ou n'existe plus ; une page retouchée depuis lui laisse sa copie
    (`copie_gardee`). Le détail part ensuite à terme, comme pour les autres. `dry_run`
    juge et compte, n'écrit rien."""
    compte = {"echecs": 0, "page_supprimee": 0, "sans_texte": 0, "texte_dans_la_page": 0,
              "copie_gardee": 0}
    curseur = 0
    while True:
        with _connect() as conn, conn.transaction():
            lignes = conn.execute(
                "SELECT j.id, j.status, j.transcript, "
                "       CASE WHEN d.id IS NOT NULL THEN COALESCE(d.body_md, '') END AS corps "
                "  FROM transcription_jobs j LEFT JOIN docs d ON d.id = j.page_id "
                f" WHERE {_FINI} AND NOT {_MARQUE} AND j.id > %s ORDER BY j.id LIMIT %s"
                + ("" if dry_run else " FOR UPDATE OF j SKIP LOCKED"),
                (curseur, LOT)).fetchall()
            for ligne in lignes:
                sort, marque, garde = _juger(ligne)
                compte[sort] += 1
                if not dry_run:
                    conn.execute(
                        "UPDATE transcription_jobs SET vocabulary = NULL, "
                        "  transcript = %s::jsonb, "
                        "  result = COALESCE(result, '{}'::jsonb) || %s::jsonb WHERE id = %s",
                        (None if garde is None else json.dumps(garde),
                         json.dumps({CONSERVATION: marque}), ligne["id"]))
        if len(lignes) < LOT:
            return compte
        curseur = lignes[-1]["id"]


# ── L'audio de travail ───────────────────────────────────────────────────────────


def un_travail_existe() -> bool:
    with _connect() as conn:
        return conn.execute("SELECT 1 FROM transcription_jobs LIMIT 1").fetchone() is not None


_AUDIO_A_TERME = (f"j.status = 'failed' AND COALESCE(j.result ? '{AUDIO_ECHOUE}', false) "
                  f"AND {_ECHU}")


def compter_audios_echoues() -> int:
    return _compter(_AUDIO_A_TERME, {"jours": RETENTION_JOURS})


def deposer_audios_echoues() -> list[str]:
    """L'audio des travaux échoués depuis plus de `RETENTION_JOURS` jours entre dans la file
    des objets à retirer, toutes versions, et n'est plus marqué, d'une seule transaction par
    lot. Rend ses clés."""
    from . import objets_a_retirer
    cles: list[str] = []
    while True:
        with transaction_d_ecriture(), _connect() as conn:
            lignes = conn.execute(
                "WITH lot AS (SELECT j.id FROM transcription_jobs j "
                f"  WHERE {_AUDIO_A_TERME} ORDER BY j.id LIMIT %(lot)s FOR UPDATE SKIP LOCKED) "
                "UPDATE transcription_jobs j SET result = j.result - %(cle)s::text "
                "  FROM lot WHERE j.id = lot.id RETURNING j.audio_key, j.sub, j.project_id",
                {"jours": RETENTION_JOURS, "lot": LOT, "cle": AUDIO_ECHOUE}).fetchall()
            for ligne in lignes:
                objets_a_retirer.noter([ligne["audio_key"]], toutes_versions=True,
                                       sub=ligne["sub"], project_id=ligne["project_id"])
        cles += [ligne["audio_key"] for ligne in lignes]
        if len(lignes) < LOT:
            return cles


def sort_des_audios(cles: Iterable[str]) -> dict[str, list[str]]:
    """Range des clés d'audio par l'état de leur travail : `vivant` (en file ou en cours),
    `fini`, `ancien` (fini avant la règle), `sans_travail` (aucune ligne ne la porte)."""
    cles = list(cles)
    with _connect() as conn:
        etats = {r["audio_key"]: r["etat"] for r in conn.execute(
            f"SELECT j.audio_key, CASE WHEN NOT {_FINI} THEN 'vivant' "
            f"       WHEN {_AUDIO_SUIVI} THEN 'fini' ELSE 'ancien' END AS etat "
            "  FROM transcription_jobs j WHERE j.audio_key = ANY(%s)", (cles,)).fetchall()}
    out: dict[str, list[str]] = {"vivant": [], "fini": [], "ancien": [], "sans_travail": []}
    for cle in cles:
        out[etats.get(cle, "sans_travail")].append(cle)
    return out
