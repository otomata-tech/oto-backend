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

from collections import Counter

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


def cles(s3, seau: str, statut: str | None, prefixe: str) -> Counter[str]:
    """Les clés sous `prefixe` dont il reste une DONNÉE, au sens de `reste`, et le nombre de
    versions de chacune (1 sans gestion de versions), toutes pages lues. Un refus du
    stockage remonte : une liste tronquée se lirait comme complète."""
    geste, champ = (("list_object_versions", "Versions") if versionne(statut)
                    else ("list_objects_v2", "Contents"))
    return Counter(
        o["Key"] for page in s3.get_paginator(geste).paginate(Bucket=seau, Prefix=prefixe)
        for o in page.get(champ) or ())


def supprimer_toutes_versions(s3, seau: str, cle: str) -> int:
    """Supprime chaque version et chaque marqueur de `cle` par son versionId ; rend leur
    nombre. Une version déjà partie n'est pas un refus ; un refus du stockage remonte tel
    quel."""
    vs, marqueurs = versions(s3, seau, cle)
    for v in vs + marqueurs:
        try:
            s3.delete_object(Bucket=seau, Key=cle, VersionId=v["VersionId"])
        except Exception as e:  # noqa: BLE001 — seul « introuvable » passe
            if not introuvable(e):
                raise
    return len(vs) + len(marqueurs)


def code_d_erreur(e: Exception) -> str:
    """Le code S3 d'une erreur de boto, vide si elle n'en porte pas."""
    return str((getattr(e, "response", None) or {}).get("Error", {}).get("Code") or "")


def introuvable(e: Exception) -> bool:
    """L'objet, ou la version, n'existe pas. Un SEAU introuvable n'en est pas un cas."""
    return code_d_erreur(e) in ("404", "NoSuchKey", "NotFound", "NoSuchVersion")


_LISIBLE_SANS_COMPTE_DU_SEAU = (
    "http://acs.amazonaws.com/groups/global/AllUsers",
    "http://acs.amazonaws.com/groups/global/AuthenticatedUsers")


def _publique(s3, seau: str, cle: str, version: dict) -> bool:
    try:
        acl = s3.get_object_acl(Bucket=seau, Key=cle, **version)
    except Exception as e:  # noqa: BLE001 — partie entre-temps : plus rien de lisible
        if introuvable(e):
            return False
        raise
    return any((g.get("Grantee") or {}).get("URI") in _LISIBLE_SANS_COMPTE_DU_SEAU
               for g in acl.get("Grants") or ())


def refermer(s3, seau: str, cle: str) -> int:
    """Remet en privé CHAQUE version de `cle` qui se lit sans connexion, puis relit son accès ;
    rend combien. L'accès appartient à la version, pas à la clé. Lève l'erreur du stockage, ou `ResteePublique` si une
    version l'est encore après coup. La version courante se désigne sans numéro : un seau
    jamais versionné n'en a pas."""
    n = 0
    for v in versions(s3, seau, cle)[0]:
        version = {} if v.get("IsLatest") else {"VersionId": v["VersionId"]}
        if not _publique(s3, seau, cle, version):
            continue
        try:
            s3.put_object_acl(Bucket=seau, Key=cle, ACL="private", **version)
        except Exception as e:  # noqa: BLE001 — on SAIT que cette version est publique
            if introuvable(e):
                continue
            raise ResteePublique(code_d_erreur(e) or type(e).__name__) from None
        if _publique(s3, seau, cle, version):
            raise ResteePublique("StillPublic")
        n += 1
    return n


class ResteePublique(Exception):
    """Une version se lit encore sans connexion ; porte le code du refus."""


def present(s3, seau: str, cle: str) -> bool:
    """La clé se lit-elle ? Seul un « introuvable » vaut absence : un refus d'accès ou une
    panne réseau remonte."""
    try:
        s3.head_object(Bucket=seau, Key=cle)
        return True
    except Exception as e:  # noqa: BLE001 — 404 attendu ; le reste remonte
        if introuvable(e):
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
