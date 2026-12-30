"""Les archives FROIDES du journal d'appels, réécrites sans l'org effacée.

Le journal (`tool_calls`) garde trente jours en ligne ; le reste part au froid, un
objet CSV gzip par mois, qui MÊLE tous les propriétaires (`deploy/archive_tool_calls.py`,
registre `journal_archives`). Les arguments d'un appel y portent des données de l'org :
l'effacement ne serait pas complet s'il les y laissait.

Pour chaque mois archivé depuis la création de l'org :
1. relire l'archive en flux et écrire, dans un temporaire, ses lignes SAUF celles de
   l'org (`org_id`) et celles, sans org, des comptes qui partent (`sub`) ;
2. rien à retirer : le mois n'est pas touché ;
3. sinon déposer le temporaire sous une clé NEUVE (`<mois>.effacement-<id>.csv.gz`) —
   une archive n'est JAMAIS écrasée, règle de l'archivage (#1197) —, relire et
   recompter l'objet déposé, repointer `journal_archives` (même transaction, sous
   condition de l'ancienne clé), puis seulement retirer l'ancien objet.

Rejouable : un objet neuf déjà déposé (passage coupé) est relu et adopté s'il porte le
compte attendu, sinon le mois lève sans rien retirer. Un mois dont le registre porte déjà
la clé de CET effacement (suppression de l'ancien objet coupée : refus d'accès, panne
réseau) n'est pas refiltré : son objet d'origine est retiré s'il est encore là.

Retirer un objet, c'est le retirer POUR DE BON (`retrait_seau`) : sur un seau versionné,
un `delete_object` sans versionId ne pose qu'un marqueur et laisse ses versions lisibles ;
chaque version et chaque marqueur est donc supprimé par son versionId.

L'étape n'est faite que si RIEN d'un objet d'origine ne reste : avant de rendre, chaque
clé d'origine des mois réécrits (la chaîne entière, quand plusieurs effacements ont touché
le même mois) est contrôlée — ni objet, ni version (un marqueur sans aucune version ne
porte aucune donnée). Celle de cet effacement est retirée ci-dessus, même quand un
effacement suivant a empilé son suffixe par-dessus ; celle d'un effacement ANTÉRIEUR n'est pas la sienne à retirer :
elle lève, nommée. Elle porte pourtant les lignes de l'org (une archive réécrite ne fait
que retirer) : se dire fait en la laissant serait faux.

`sonder` éprouve, au démarrage de l'effacement et avant tout geste irréversible, les
droits de suppression de la clé du stockage sur le préfixe des archives.

Une inscription sans objet (`cle` vide) est une archive échue, retirée par sa durée de
conservation : il n'y a plus rien à y réécrire.

Le tout tient le verrou consultatif de l'archivage (`LOCK_KEY`) : les deux ne réécrivent
jamais le même mois en même temps — prod et préprod partagent la base.
"""
from __future__ import annotations

import csv
import gzip
import io
import logging
import os
import re
import shutil
import tempfile
from typing import Iterator

from .. import retrait_seau

_log = logging.getLogger("oto_mcp.effacement")

# Le verrou consultatif et le préfixe de `deploy/archive_tool_calls.py` — les MÊMES
# constantes.
LOCK_KEY = 0x07C11
PREFIXE = "journal/tool_calls"
_ESPACE_MIN = 2 * 1024**3


class ArchiveNonReecrite(RuntimeError):
    pass


class DroitManquant(RuntimeError):
    """La clé du stockage n'a pas un droit dont l'effacement a besoin : levé par la sonde,
    avant tout geste irréversible."""


def _lignes(corps) -> Iterator[list[str]]:
    limite = csv.field_size_limit(10_000_000)
    try:
        with gzip.GzipFile(fileobj=corps) as gz:
            yield from csv.reader(io.TextIOWrapper(gz, encoding="utf-8", newline=""))
    finally:
        csv.field_size_limit(limite)


def _compter(s3, seau: str, cle: str) -> int:
    lignes = _lignes(s3.get_object(Bucket=seau, Key=cle)["Body"])
    next(lignes, None)
    return sum(1 for _ in lignes)


_SUFFIXE = re.compile(r"\.effacement-(\d+)\.csv\.gz$")


def cle_neuve(cle: str, id_effacement: int) -> str:
    base = cle[:-len(".csv.gz")] if cle.endswith(".csv.gz") else cle
    return f"{base}.effacement-{id_effacement}.csv.gz"


def origines(cle: str) -> list[tuple[int, str]]:
    """Les clés d'origine d'une archive réécrite, de la plus proche à la plus ancienne,
    chacune avec l'effacement qui l'a remplacée : `<mois>.effacement-5.effacement-9.csv.gz`
    → `[(9, <mois>.effacement-5.csv.gz), (5, <mois>.csv.gz)]`. Une archive jamais
    réécrite n'en a aucune."""
    out = []
    while (m := _SUFFIXE.search(cle)):
        cle = cle[:m.start()] + ".csv.gz"
        out.append((int(m.group(1)), cle))
    return out


def _filtrer(s3, seau: str, cle: str, org_id: int, partants: set[str],
             chemin: str) -> tuple[int, int]:
    """Écrit dans `chemin` l'archive sans l'org ; rend (gardées, retirées).

    Les lignes GARDÉES sont recopiées OCTET POUR OCTET, jamais re-sérialisées : le CSV
    de PostgreSQL distingue NULL (champ vide) de la chaîne vide (`""`), ce que le
    module `csv` confond — réécrire un enregistrement d'une autre org l'altérerait. Le
    lecteur ne sert qu'à DÉCIDER ; le texte brut de chaque enregistrement (qui peut
    tenir sur plusieurs lignes) est capté au passage."""
    limite = csv.field_size_limit(10_000_000)
    brut: list[str] = []

    def lignes_brutes(texte):
        for ligne in texte:
            brut.append(ligne)
            yield ligne

    try:
        corps = s3.get_object(Bucket=seau, Key=cle)["Body"]
        with gzip.GzipFile(fileobj=corps) as gz, \
                gzip.open(chemin, "wt", encoding="utf-8", newline="") as sortie:
            lecteur = csv.reader(lignes_brutes(io.TextIOWrapper(gz, encoding="utf-8",
                                                                newline="")))
            entete = next(lecteur, None)
            if not entete:
                raise ArchiveNonReecrite(f"archive {cle} vide ou illisible")
            sortie.write("".join(brut))
            brut.clear()
            i_org, i_sub = entete.index("org_id"), entete.index("sub")
            org = str(org_id)
            gardees = retirees = 0
            for rec in lecteur:
                texte = "".join(brut)
                brut.clear()
                if rec[i_org] == org or (rec[i_org] == "" and rec[i_sub] in partants):
                    retirees += 1
                    continue
                sortie.write(texte)
                gardees += 1
    finally:
        csv.field_size_limit(limite)
    return gardees, retirees


def reecrire(conn, s3, seau: str, *, id_effacement: int, org_id: int,
             partants: tuple[str, ...], depuis_mois: str) -> dict:
    """Réécrit chaque mois archivé ≥ `depuis_mois` ('YYYY-MM'). `conn` est une connexion
    AUTOCOMMIT qui tient le verrou de l'archivage le temps de l'appel."""
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LOCK_KEY,)).fetchone()["ok"]:
        raise ArchiveNonReecrite("l'archivage du journal tourne : réécriture remise au "
                                 "passage suivant")
    try:
        statut = retrait_seau.statut_versionnement(s3, seau)
        mois = conn.execute(
            "SELECT mois, cle, lignes FROM journal_archives "
            "WHERE mois >= %s AND cle <> '' ORDER BY mois",
            (depuis_mois,)).fetchall()
        reecrits, retirees_total = 0, 0
        for m in mois:
            n = _un_mois(conn, s3, seau, statut, m, id_effacement, org_id, set(partants))
            if n:
                reecrits += 1
                retirees_total += n
        _aucune_origine_restante(conn, s3, seau, statut, depuis_mois)
        return {"mois_lus": len(mois), "mois_reecrits": reecrits, "lignes_retirees": retirees_total}
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))


def _un_mois(conn, s3, seau, statut: str | None, m: dict, id_effacement: int,
             org_id: int, partants: set[str]) -> int:
    ancienne, neuve = m["cle"], cle_neuve(m["cle"], id_effacement)
    a_moi = [cle for id_eff, cle in origines(ancienne) if id_eff == id_effacement]
    if a_moi:
        # Déjà réécrit par CET effacement — un effacement suivant a pu empiler son suffixe
        # depuis : on cherche dans TOUTE la chaîne. La suppression de l'ancien objet a pu
        # être coupée après le repointage du registre : elle se rejoue ici.
        origine = a_moi[0]
        if retrait_seau.reste(s3, seau, statut, origine):
            retrait_seau.retirer(s3, seau, statut, origine)
            _log.info("effacement %s : archive %s, ancien objet %s retiré à la reprise",
                      id_effacement, m["mois"], origine)
        return 0
    libre = shutil.disk_usage(tempfile.gettempdir()).free
    if libre < _ESPACE_MIN:
        raise ArchiveNonReecrite(f"moins de 2 Go libres sur {tempfile.gettempdir()} : "
                                 "réécriture refusée plutôt que remplir le disque")
    fd, chemin = tempfile.mkstemp(prefix=f"effacement-{m['mois']}-", suffix=".csv.gz")
    os.close(fd)
    try:
        gardees, retirees = _filtrer(s3, seau, ancienne, org_id, partants, chemin)
        if retirees == 0:
            return 0
        if gardees + retirees != int(m["lignes"]):
            raise ArchiveNonReecrite(
                f"archive {m['mois']} : {gardees + retirees} lignes relues pour "
                f"{m['lignes']} inscrites — rien n'est réécrit")
        if retrait_seau.present(s3, seau, neuve):
            if _compter(s3, seau, neuve) != gardees:
                raise ArchiveNonReecrite(f"{neuve} existe déjà avec un autre compte : "
                                         "rien n'est réécrit")
        else:
            s3.upload_file(chemin, seau, neuve)  # pas d'ACL : objet privé
            if _compter(s3, seau, neuve) != gardees:
                raise ArchiveNonReecrite(f"{neuve} relu avec un autre compte que {gardees}")
    finally:
        os.unlink(chemin)
    n = conn.execute("UPDATE journal_archives SET cle = %s, lignes = %s "
                     "WHERE mois = %s AND cle = %s",
                     (neuve, gardees, m["mois"], ancienne)).rowcount
    if n != 1:
        raise ArchiveNonReecrite(f"journal_archives {m['mois']} a changé pendant la "
                                 "réécriture : l'ancien objet est gardé")
    retrait_seau.retirer(s3, seau, statut, ancienne)
    _log.info("effacement %s : archive %s réécrite (%s ligne(s) retirée(s))",
              id_effacement, m["mois"], retirees)
    return retirees


def _aucune_origine_restante(conn, s3, seau, statut: str | None, depuis_mois: str) -> None:
    """Lève s'il reste quelque chose d'un objet d'origine d'un mois réécrit (l'objet, ou
    sur un seau versionné une version, même sous un marqueur) : il porte des lignes que la
    réécriture a retirées, cité par aucun registre."""
    restes = []
    for m in conn.execute("SELECT mois, cle FROM journal_archives WHERE mois >= %s "
                          "ORDER BY mois", (depuis_mois,)).fetchall():
        for id_eff, cle in origines(m["cle"]):
            if retrait_seau.reste(s3, seau, statut, cle):
                restes.append(f"{m['mois']} : {cle} (remplacé par l'effacement {id_eff})")
    if restes:
        raise ArchiveNonReecrite(
            f"objet(s) d'origine encore dans le seau (versionnement {statut!r} : objet "
            "ou version), hors registre — l'effacement n'est pas fait tant "
            "qu'ils restent : " + " ; ".join(restes))


def sonder(s3, seau: str, id_effacement: int) -> dict:
    """Éprouve les droits de la clé du stockage dont l'effacement a besoin, AVANT tout
    geste irréversible : un objet témoin est déposé sous le préfixe des archives, relu
    (`_filtrer` lit les archives), supprimé, puis — seau versionné — ses versions et
    marqueurs le sont par leur versionId, et rien ne doit en rester. Sur un seau non
    versionné, ce dernier contrôle est un HEAD sur une clé absente : sans le droit de
    lister, le stockage rend 403 et non 404. Un refus lève `DroitManquant`, qui nomme le droit en cause : sans lui,
    la purge de la base partirait et l'effacement resterait bloqué à mi-chemin, l'org
    effacée en base et ses archives intactes."""
    # Une clé par effacement, la même à chaque passage : une sonde refusée laisse son
    # témoin (vide), le passage suivant le retire.
    temoin = f"{PREFIXE}/sonde-effacement-{id_effacement}"

    def geste(droit: str, faire):
        try:
            return faire()
        except Exception as e:  # noqa: BLE001 — tout refus est nommé, rien n'est tu
            raise DroitManquant(
                f"le stockage refuse {droit} sur s3://{seau}/{temoin} : droit {droit} "
                f"manquant pour la clé de l'application ({type(e).__name__} : {e}) — "
                "l'effacement s'arrête avant la purge de la base") from e

    statut = geste("GetBucketVersioning",
                   lambda: retrait_seau.statut_versionnement(s3, seau))
    geste("PutObject", lambda: s3.put_object(Bucket=seau, Key=temoin, Body=b""))
    geste("GetObject", lambda: s3.get_object(Bucket=seau, Key=temoin)["Body"].read())
    geste("DeleteObject", lambda: s3.delete_object(Bucket=seau, Key=temoin))
    versionne = retrait_seau.versionne(statut)
    if versionne:
        vs, marqueurs = geste("ListBucketVersions",
                              lambda: retrait_seau.versions(s3, seau, temoin))
        for v in vs + marqueurs:
            geste("DeleteObjectVersion", lambda v=v: s3.delete_object(
                Bucket=seau, Key=temoin, VersionId=v["VersionId"]))
    if geste("ListBucketVersions" if versionne else "ListBucket",
             lambda: retrait_seau.reste(s3, seau, statut, temoin)):
        raise DroitManquant(f"s3://{seau}/{temoin} : il en reste quelque chose après "
                            f"suppression (versionnement {statut!r}) — l'effacement "
                            "s'arrête avant la purge de la base")
    return {"versionnement": statut, "seau_versionne": versionne}
