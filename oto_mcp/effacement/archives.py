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
   une archive n'est JAMAIS écrasée, règle de l'archivage (#1197) —, faire la preuve
   ci-dessous, repointer `journal_archives` (même transaction, sous condition de
   l'ancienne clé), puis seulement retirer l'ancien objet.

**La preuve** (`_prouver`) est celle de la purge d'un tenant (`export_perimetre.
purge_archives` : `relever`, `Releve`), et la seule autorisation de retirer une origine :
l'objet neuf et CHAQUE version de l'origine sont relus du stockage, et le neuf doit porter
exactement ce qu'on garde de l'origine — aucune ligne de l'org, même nombre, même empreinte
(sha256 de l'en-tête et des lignes gardées, dans l'ordre). Preuve impossible (objet absent,
illisible, contenu différent) : le mois lève, rien n'est retiré.

Rejouable : un objet neuf déjà déposé (passage coupé) est adopté s'il passe la preuve,
sinon le mois lève sans rien retirer. Un mois dont le registre porte déjà la clé de CET
effacement (suppression de l'ancien objet coupée : refus d'accès, panne réseau) n'est pas
refiltré : la preuve est REFAITE, puis son objet d'origine est retiré s'il est encore là.

Retirer un objet, c'est le retirer POUR DE BON (`retrait_seau`) : sur un seau versionné,
un `delete_object` sans versionId ne pose qu'un marqueur et laisse ses versions lisibles ;
chaque version et chaque marqueur est donc supprimé par son versionId.

L'étape n'est faite que si le registre cite TOUT ce que porte le préfixe des archives
(`refuser_hors_registre`, un relevé du seau, qui ne supprime rien). Un objet qu'il ne cite pas
porte peut-être des lignes de l'org, et rien ne le réécrira : se dire fait en le laissant serait
faux. Le relevé est joué trois fois, sous le verrou :
- au DÉPART de l'effacement (`verifier_au_depart`), avant tout geste irréversible, avec la même
  exception que le suivant ;
- AVANT toute réécriture, en laissant de côté ce que ce passage va traiter lui-même (son
  origine à retirer, sa neuve à adopter). L'origine ou la neuve d'un AUTRE effacement coupé
  arrête celui-ci : réécrire le mois par-dessus changerait l'archive à laquelle elles se
  comparent, et leur effacement ne pourrait plus ni les adopter ni refaire sa preuve ;
- APRÈS, sans exception.
Au départ et après, une archive inscrite qui a plus d'une version arrête aussi l'effacement
(`ArchivesAPlusieursVersions`) : l'ancienne peut porter des lignes de l'org.
Sur un seau versionné, une version compte, même sous un marqueur ; un marqueur sans version ne
porte aucune donnée.

`sonder` éprouve, au démarrage de l'effacement et avant tout geste irréversible, les
droits de suppression de la clé du stockage sur le préfixe des archives.

Une inscription sans objet (`cle` vide) est une archive échue, retirée par sa durée de
conservation : il n'y a plus rien à y réécrire.

Le tout tient le verrou consultatif de l'archivage (`LOCK_KEY`) : les deux ne réécrivent
jamais le même mois en même temps — prod et préprod partagent la base.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from typing import NamedTuple

from .. import retrait_seau
from ..export_perimetre import purge_archives
from ..export_perimetre.purge_archives import Releve, Tenant
from ..journal_verrou import CLE as LOCK_KEY

_log = logging.getLogger("oto_mcp.effacement")

# Le préfixe de `deploy/archive_tool_calls.py` — la MÊME constante.
PREFIXE = "journal/tool_calls"
_ESPACE_MIN = 2 * 1024**3


class ArchiveNonReecrite(RuntimeError):
    pass


class ObjetsHorsRegistre(ArchiveNonReecrite):
    """Des objets du préfixe des archives que `journal_archives` ne cite pas. Le message les
    nomme par leur clé ; aucun n'est lu ni retiré."""


class ArchivesAPlusieursVersions(ArchiveNonReecrite):
    """Des archives inscrites ont, sur le seau, plus d'une version. Le message les nomme par
    leur clé ; aucune n'est lue ni retirée."""


class EtatDuSeau(NamedTuple):
    """Ce que dit un relevé du préfixe des archives, une ligne par clé."""

    hors_registre: list[str]        # une donnée que le registre ne cite pas
    plusieurs_versions: list[str]   # citée, avec plus d'une version : zéro attendu


class DroitManquant(RuntimeError):
    """La clé du stockage n'a pas un droit dont l'effacement a besoin : levé par la sonde,
    avant tout geste irréversible."""


def _regle(org_id: int, partants: set[str]) -> Tenant:
    """Les lignes à retirer : celles de l'org, et celles, sans org, des comptes qui partent."""
    org = str(org_id)
    return Tenant(("org_id", "sub"), lambda e: e["org_id"] == org or (
        e["org_id"] == "" and e["sub"] in partants))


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


def _versions(s3, seau: str, statut: str | None, cle: str) -> list[str | None]:
    """Les versions de `cle`, à relire une par une ; `[None]`, l'objet, sans gestion de
    versions. Les marqueurs ne portent rien."""
    if not retrait_seau.versionne(statut):
        return [None]
    return [v["VersionId"] for v in retrait_seau.versions(s3, seau, cle)[0]]


def _prouver(s3, seau: str, statut: str | None, origine: str, neuve: str,
             regle: Tenant) -> tuple[list[str | None], Releve]:
    """(versions de `origine` qu'on peut retirer, relevé de `neuve`) : `neuve` porte
    exactement ce qu'on garde de chacune. Lève sinon ; ne modifie rien."""
    cle = neuve
    try:
        relue = purge_archives.relever(s3, seau, neuve, None, regle)
        cle, versions = origine, _versions(s3, seau, statut, origine)
        for v in versions:
            attendu = purge_archives.relever(s3, seau, origine, v, regle).reecrite
            if relue != attendu:
                raise ArchiveNonReecrite(
                    f"{neuve} ne porte pas exactement ce qu'on garde de {origine} (version "
                    f"{v}) : {relue} relu, {attendu} attendu — rien n'est retiré, les examiner")
    except purge_archives.ArchiveDiscordante as e:
        raise ArchiveNonReecrite(f"{cle} : {e} — sans preuve, rien n'est retiré") from e
    if not versions:
        raise ArchiveNonReecrite(f"{origine} : aucune version à comparer — rien n'est retiré")
    return versions, relue


def _retirer_prouvee(conn, s3, seau: str, statut: str | None, mois: str, origine: str,
                     neuve: str, preuve: tuple[list[str | None], Releve]) -> None:
    """Seul retrait d'une origine, sur la `preuve` de `_prouver`. Relit d'abord le registre
    sur la connexion qui tient le verrou de l'archivage (perdue, elle l'a rendu, et la
    lecture lève), puis les versions : on ne retire que ce qui a été comparé."""
    versions, relue = preuve
    if conn.execute("SELECT 1 FROM journal_archives WHERE mois = %s AND cle = %s "
                    "AND lignes = %s", (mois, neuve, relue.total)).fetchone() is None:
        raise ArchiveNonReecrite(f"journal_archives {mois} n'inscrit pas les {relue.total} "
                                 f"lignes de {neuve} : {origine} est gardé")
    if _versions(s3, seau, statut, origine) != versions:
        raise ArchiveNonReecrite(f"{origine} : ses versions ont changé depuis la preuve — "
                                 "rien n'est retiré")
    retrait_seau.retirer(s3, seau, statut, origine)


@contextmanager
def _sous_le_verrou(conn, geste: str):
    """Tient le verrou de l'archivage, ou lève : `geste` est remis au passage suivant."""
    if not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LOCK_KEY,)).fetchone()["ok"]:
        raise ArchiveNonReecrite(f"l'archivage du journal tourne : {geste} au passage suivant")
    try:
        yield
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))


def reecrire(conn, s3, seau: str, *, id_effacement: int, org_id: int,
             partants: tuple[str, ...], depuis_mois: str) -> dict:
    """Réécrit chaque mois archivé ≥ `depuis_mois` ('YYYY-MM'). `conn` est une connexion
    AUTOCOMMIT qui tient le verrou de l'archivage le temps de l'appel."""
    with _sous_le_verrou(conn, "réécriture remise"):
        statut = retrait_seau.statut_versionnement(s3, seau)
        refuser_hors_registre(conn, s3, seau, statut, sauf=id_effacement)
        regle = _regle(org_id, set(partants))
        mois = conn.execute(
            "SELECT mois, cle, lignes FROM journal_archives "
            "WHERE mois >= %s AND cle <> '' ORDER BY mois",
            (depuis_mois,)).fetchall()
        reecrits, retirees_total = 0, 0
        for m in mois:
            n = _un_mois(conn, s3, seau, statut, m, id_effacement, regle)
            if n:
                reecrits += 1
                retirees_total += n
        _refuser_versions_en_trop(refuser_hors_registre(conn, s3, seau, statut))
        return {"mois_lus": len(mois), "mois_reecrits": reecrits, "lignes_retirees": retirees_total}


def _un_mois(conn, s3, seau, statut: str | None, m: dict, id_effacement: int,
             regle: Tenant) -> int:
    ancienne, neuve = m["cle"], cle_neuve(m["cle"], id_effacement)
    a_moi = [cle for id_eff, cle in origines(ancienne) if id_eff == id_effacement]
    if a_moi:
        # Déjà réécrit par CET effacement — un effacement suivant a pu empiler son suffixe
        # depuis : on cherche dans TOUTE la chaîne. La suppression de l'ancien objet a pu
        # être coupée après le repointage du registre : elle se rejoue ici, preuve refaite.
        origine = a_moi[0]
        if retrait_seau.reste(s3, seau, statut, origine):
            if cle_neuve(origine, id_effacement) != ancienne:
                raise ArchiveNonReecrite(
                    f"{origine} : l'archive {ancienne} a été réécrite depuis par un autre "
                    "effacement, elle ne se compare plus à cette origine — rien n'est retiré, "
                    "à examiner")
            preuve = _prouver(s3, seau, statut, origine, ancienne, regle)
            _retirer_prouvee(conn, s3, seau, statut, m["mois"], origine, ancienne, preuve)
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
        lue = purge_archives.filtrer(s3, seau, ancienne, None, regle, chemin)
        if lue.tenant == 0:
            return 0
        if lue.total != int(m["lignes"]):
            raise ArchiveNonReecrite(
                f"archive {m['mois']} : {lue.total} lignes relues pour "
                f"{m['lignes']} inscrites — rien n'est réécrit")
        if purge_archives.compter_fichier(chemin, regle) != lue.reecrite:
            raise ArchiveNonReecrite(f"archive {m['mois']} : la réécriture locale ne porte pas "
                                     "exactement les lignes gardées — rien n'est déposé")
        if not retrait_seau.present(s3, seau, neuve):
            s3.upload_file(chemin, seau, neuve)  # pas d'ACL : objet privé
    except purge_archives.ArchiveDiscordante as e:
        raise ArchiveNonReecrite(f"archive {m['mois']} : {e} — rien n'est réécrit") from e
    finally:
        os.unlink(chemin)
    preuve = _prouver(s3, seau, statut, ancienne, neuve, regle)
    n = conn.execute("UPDATE journal_archives SET cle = %s, lignes = %s "
                     "WHERE mois = %s AND cle = %s",
                     (neuve, lue.reecrite.total, m["mois"], ancienne)).rowcount
    if n != 1:
        raise ArchiveNonReecrite(f"journal_archives {m['mois']} a changé pendant la "
                                 "réécriture : l'ancien objet est gardé")
    _retirer_prouvee(conn, s3, seau, statut, m["mois"], ancienne, neuve, preuve)
    _log.info("effacement %s : archive %s réécrite (%s ligne(s) retirée(s))",
              id_effacement, m["mois"], lue.tenant)
    return lue.tenant


def _temoin(id_effacement: int | str) -> str:
    """La clé de l'objet témoin de `sonder`, toujours vide."""
    return f"{PREFIXE}/sonde-effacement-{id_effacement}"


def relever_seau(conn, s3, seau: str, statut: str | None,
                 sauf: int | None = None) -> EtatDuSeau:
    """Ce que le préfixe des archives porte et que le registre ne cite pas, avec ce qu'on en
    sait, et ce qu'il cite en plusieurs versions. Ne lève pas pour ce qu'il trouve, ne supprime
    rien. `sauf` : l'effacement en cours, dont le passage retire l'origine et adopte la neuve.

    Une archive inscrite n'a qu'UNE version : l'archivage et l'effacement n'écrasent jamais une
    clé, et la purge d'un tenant, qui réécrit sous la même, retire l'ancienne aussitôt.

    Sous le verrou de l'archivage, un objet que l'archivage vient de déposer et n'a pas encore
    inscrit ne se voit pas ici, sauf d'un passage coupé, que le suivant reprend ; SANS le
    verrou, il peut y paraître. Le registre se lit APRÈS le seau, sur la connexion du verrou :
    perdue, elle lève."""
    presentes = retrait_seau.cles(s3, seau, statut, f"{PREFIXE}/")
    citees = {r["cle"] for r in conn.execute(
        "SELECT cle FROM journal_archives WHERE cle <> ''").fetchall()}
    remplacees = {cle: id_eff for c in citees for id_eff, cle in origines(c)}
    temoin = re.compile(re.escape(_temoin("")) + r"\d+")
    restes = []
    for cle in sorted(presentes.keys() - citees):
        if temoin.fullmatch(cle):       # vide, laissé par une sonde refusée qui le retirera
            continue
        id_eff, etat, a_reprendre = None, "jamais inscrit", False
        if cle in remplacees:
            id_eff, etat, a_reprendre = remplacees[cle], "remplacé par l'effacement", True
        elif chaine := origines(cle):
            # Une neuve n'est adoptée que si son mois pointe encore ce qu'elle remplace.
            id_eff, etat = chaine[0][0], "déposé et jamais inscrit par l'effacement"
            a_reprendre = chaine[0][1] in citees
        if not (a_reprendre and id_eff == sauf):
            restes.append(f"{cle} ({etat}{'' if id_eff is None else f' {id_eff}'})")
    return EtatDuSeau(restes, [f"{cle} ({presentes[cle]} versions)"
                               for cle in sorted(citees) if presentes[cle] > 1])


def refuser_hors_registre(conn, s3, seau: str, statut: str | None,
                          sauf: int | None = None) -> EtatDuSeau:
    """Lève `ObjetsHorsRegistre` si le relevé (`relever_seau`) trouve une donnée hors
    registre ; le rend sinon. L'appelant tient le verrou de l'archivage."""
    etat = relever_seau(conn, s3, seau, statut, sauf)
    restes = etat.hors_registre
    if restes:
        raise ObjetsHorsRegistre(
            f"{len(restes)} objet(s) sous {PREFIXE}/ que le registre ne cite pas "
            f"(versionnement {statut!r} : objet ou version) — aucun n'est retiré ici, l'étape "
            "n'est pas faite tant qu'ils restent : " + " ; ".join(restes)
            + (f" — et {len(etat.plusieurs_versions)} archive(s) inscrite(s) à plusieurs versions"
               if etat.plusieurs_versions else ""))
    return etat


def _refuser_versions_en_trop(etat: EtatDuSeau) -> None:
    doubles = etat.plusieurs_versions
    if doubles:
        raise ArchivesAPlusieursVersions(
            f"{len(doubles)} archive(s) que le registre cite ont plus d'une version (aucune "
            "attendue) — aucune n'est retirée ici, l'étape n'est pas faite tant qu'elles "
            "restent : " + " ; ".join(doubles))


def verifier_au_depart(conn, s3, seau: str, id_effacement: int) -> dict:
    """Le relevé d'avant la réécriture, joué au DÉPART de l'effacement : découvert à l'étape
    `archives`, un objet hors registre arrêterait un effacement dont la base est déjà purgée.
    Lève `ObjetsHorsRegistre`. `conn` : une connexion AUTOCOMMIT, qui tient le verrou.

    Lève aussi `ArchivesAPlusieursVersions`. Refuser, et non seulement le dire : l'ancienne
    version peut porter des lignes de l'org. Si la courante n'en porte pas, le mois n'est pas
    réécrit et l'ancienne resterait, l'effacement se disant fait ; si elle en porte, la preuve
    compare chaque version et lèverait, base purgée, si leurs lignes gardées diffèrent. Ici, le
    refus ne coûte qu'un délai."""
    with _sous_le_verrou(conn, "relevé du stockage remis"):
        statut = retrait_seau.statut_versionnement(s3, seau)
        _refuser_versions_en_trop(
            refuser_hors_registre(conn, s3, seau, statut, sauf=id_effacement))
    return {"hors_registre": 0, "plusieurs_versions": 0}


def sonder(s3, seau: str, id_effacement: int) -> dict:
    """Éprouve les droits de la clé du stockage dont l'effacement a besoin, AVANT tout
    geste irréversible : un objet témoin est déposé sous le préfixe des archives, relu
    (la réécriture lit les archives), supprimé, puis — seau versionné — ses versions et
    marqueurs le sont par leur versionId, et rien ne doit en rester. Sur un seau non
    versionné, ce dernier contrôle est un HEAD sur une clé absente : sans le droit de
    lister, le stockage rend 403 et non 404. Un refus lève `DroitManquant`, qui nomme le droit en cause : sans lui,
    la purge de la base partirait et l'effacement resterait bloqué à mi-chemin, l'org
    effacée en base et ses archives intactes."""
    # Une clé par effacement, la même à chaque passage : une sonde refusée laisse son
    # témoin (vide), le passage suivant le retire.
    temoin = _temoin(id_effacement)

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
