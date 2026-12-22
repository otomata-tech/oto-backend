"""Retirer une donnée d'un seau S3 POUR DE BON — la mécanique commune des gestes qui le
promettent : la purge d'un tenant (`export_perimetre.purge_archives`), l'effacement d'une
org (`effacement`), les gros fichiers (`media_store.supprimer_toutes_versions`).

Sur un seau à gestion de versions (`Enabled`, ou `Suspended` après l'avoir été), un
`delete_object` sans versionId ne pose qu'un marqueur de suppression : la clé ne se lit
plus (`head_object` rend 404), mais chaque version reste lisible par son versionId.
Retirer, c'est alors supprimer chaque version ET chaque marqueur par son versionId ; et
vérifier qu'il n'en reste rien, c'est lister les versions, pas interroger la clé. Un
marqueur seul (aucune version sous lui) ne porte aucune donnée : il ne compte pas comme
un reste.

Le client et le seau sont toujours fournis par l'appelant : ce module ne lit aucune
configuration.
"""
from __future__ import annotations

STATUTS_AVEC_FILET = ("Enabled", "Suspended")


def statut_versionnement(s3, seau: str) -> str | None:
    """`Enabled`, `Suspended`, ou `None` : la gestion de versions n'a jamais été activée."""
    return s3.get_bucket_versioning(Bucket=seau).get("Status")


def versionne(statut: str | None) -> bool:
    return statut in STATUTS_AVEC_FILET


def versions(s3, seau: str, cle: str) -> tuple[list[dict], list[dict]]:
    """(versions, marqueurs de suppression) de la clé EXACTE (le préfixe en ramène
    d'autres)."""
    vs: list[dict] = []
    marqueurs: list[dict] = []
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=seau, Prefix=cle):
        vs += [v for v in page.get("Versions") or () if v["Key"] == cle]
        marqueurs += [v for v in page.get("DeleteMarkers") or () if v["Key"] == cle]
    return vs, marqueurs


def supprimer_toutes_versions(s3, seau: str, cle: str) -> int:
    """Supprime chaque version et chaque marqueur de `cle` par son versionId ; rend leur
    nombre. Le refus du stockage remonte tel quel."""
    vs, marqueurs = versions(s3, seau, cle)
    for v in vs + marqueurs:
        s3.delete_object(Bucket=seau, Key=cle, VersionId=v["VersionId"])
    return len(vs) + len(marqueurs)


def present(s3, seau: str, cle: str) -> bool:
    """La clé se lit-elle ? Seul un « introuvable » vaut absence : un refus d'accès ou une
    panne réseau remonte."""
    try:
        s3.head_object(Bucket=seau, Key=cle)
        return True
    except Exception as e:  # noqa: BLE001 — 404 attendu ; le reste remonte
        code = str(getattr(e, "response", {}).get("Error", {}).get("Code", ""))
        if code in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def retirer(s3, seau: str, statut: str | None, cle: str) -> None:
    """Retire `cle` pour de bon selon le `statut` de versionnement du seau."""
    if versionne(statut):
        supprimer_toutes_versions(s3, seau, cle)
    else:
        s3.delete_object(Bucket=seau, Key=cle)


def reste(s3, seau: str, statut: str | None, cle: str) -> bool:
    """Reste-t-il une DONNÉE de `cle` : sur un seau versionné, une version (lisible par
    son versionId, même sous un marqueur) ; sinon, l'objet. Un marqueur sans aucune
    version ne porte rien : il ne compte pas."""
    if versionne(statut):
        return bool(versions(s3, seau, cle)[0])
    return present(s3, seau, cle)
