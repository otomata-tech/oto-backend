"""Un faux client S3 qui suit la gestion de versions de S3 — partagé par les bancs de la
purge d'un tenant et de l'effacement d'une org. Ce module n'est pas collecté (pas de
préfixe `test_`) : `from _seau_versionne import FauxS3Versionne`.
"""
from __future__ import annotations

import io

from botocore.exceptions import ClientError


class FauxS3Versionne:
    """Ce que la purge demande à boto3, avec la gestion de versions de S3 : `Enabled`
    (chaque écriture a son versionId), `Suspended` (une écriture crée la version `null` et
    ne remplace qu'une version `null`), `None` (jamais activée : tout est `null`). Une
    suppression sans versionId pose un marqueur (`None` dans la liste) sauf si jamais
    activée."""

    def __init__(self, statut: str | None = "Enabled"):
        self.versions: dict[str, list[tuple[str, bytes | None]]] = {}
        self.n = 0
        self.statut = statut
        self.panne_apres_depot = False
        self.depot_rate = False
        # Refus du stockage, par droit (`DeleteObject` : suppression sans versionId ;
        # `DeleteObjectVersion` : par versionId ; `GetObject` ; `HeadObject` : le 403
        # d'un HEAD sans droit de lister) : le nombre de refus à venir.
        self.refus: dict[str, int] = {}
        # Les versions lisibles sans connexion : l'accès appartient à la VERSION.
        self.publiques: set[tuple[str, str]] = set()
        # Entrées par page de `list_object_versions` (`None` : une seule page).
        self.par_page: int | None = None

    def _refuser(self, droit: str) -> None:
        if self.refus.get(droit):
            self.refus[droit] -= 1
            raise ClientError({"Error": {"Code": "AccessDenied"}}, droit)

    def get_bucket_versioning(self, Bucket):  # noqa: N803
        return {"Status": self.statut} if self.statut else {}

    def poser(self, cle: str, donnees: bytes | None) -> str:
        if self.statut == "Enabled":
            self.n += 1
            vid = f"v{self.n}"
        else:
            vid = "null"
        garde = [v for v in self.versions.get(cle, []) if v[0] != vid]
        self.versions[cle] = [*garde, (vid, donnees)]
        return vid

    def put_object(self, Bucket, Key, Body):  # noqa: N803
        lu = Body if isinstance(Body, bytes) else Body.read()
        donnees = b"pas du gzip" if self.depot_rate else lu
        vid = self.poser(Key, donnees)
        if self.panne_apres_depot:
            self.panne_apres_depot = False
            raise RuntimeError("panne entre le dépôt et le registre")
        return {"VersionId": vid} if self.statut else {}

    def upload_file(self, chemin, Bucket, Key):  # noqa: N803
        with open(chemin, "rb") as f:
            self.poser(Key, f.read())

    def _version(self, Key, VersionId):  # noqa: N803
        vs = self.versions.get(Key) or []
        if VersionId is None:
            if not vs or vs[-1][1] is None:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
            return vs[-1][1]
        for vid, donnees in vs:
            if vid == VersionId and donnees is not None:
                return donnees
        raise ClientError({"Error": {"Code": "NoSuchVersion"}}, "GetObject")

    def get_object(self, Bucket, Key, VersionId=None):  # noqa: N803
        self._refuser("GetObject")
        return {"Body": io.BytesIO(self._version(Key, VersionId))}

    def head_object(self, Bucket, Key, VersionId=None):  # noqa: N803
        self._refuser("HeadObject")
        return {"ContentLength": len(self._version(Key, VersionId))}

    def delete_object(self, Bucket, Key, VersionId=None):  # noqa: N803
        self._refuser("DeleteObject" if VersionId is None else "DeleteObjectVersion")
        if VersionId is None:
            if self.statut:
                self.poser(Key, None)                      # un marqueur, données gardées
            else:
                self.versions.pop(Key, None)
            return
        vs = [v for v in self.versions.get(Key, []) if v[0] != VersionId]
        if vs:
            self.versions[Key] = vs
        else:
            self.versions.pop(Key, None)

    def _designee(self, Key, VersionId):  # noqa: N803
        self._version(Key, VersionId)
        return (Key, VersionId or self.versions[Key][-1][0])

    def get_object_acl(self, Bucket, Key, VersionId=None):  # noqa: N803
        self._refuser("GetObjectAcl")
        qui = {"URI": "http://acs.amazonaws.com/groups/global/AllUsers"}
        publique = self._designee(Key, VersionId) in self.publiques
        return {"Grants": [{"Grantee": {"ID": "nous"}, "Permission": "FULL_CONTROL"},
                           *([{"Grantee": qui, "Permission": "READ"}] if publique else [])]}

    def put_object_acl(self, Bucket, Key, ACL, VersionId=None):  # noqa: N803
        self._refuser("PutObjectAcl")
        designee = self._designee(Key, VersionId)
        (self.publiques.add if ACL == "public-read" else self.publiques.discard)(designee)

    def lisibles_sans_compte(self, cle: str) -> list[str]:
        """Les versions de `cle` encore gardées qu'un inconnu peut lire."""
        return [v for v, d in self.versions.get(cle, []) if d is not None
                and (cle, v) in self.publiques]

    def get_paginator(self, nom):
        """`list_object_versions` : versions et marqueurs. `list_objects_v2` : les objets
        courants, sans ceux que cache un marqueur."""
        droit, vue = {"list_object_versions": ("ListBucketVersions", self._page_de_versions),
                      "list_objects_v2": ("ListBucket", self._page_d_objets)}[nom]
        self._refuser(droit)
        faux = self

        class _P:
            def paginate(self, Bucket, Prefix):  # noqa: N803
                tout = [({"Key": k, "VersionId": vid, "IsLatest": i == len(l) - 1}, d)
                        for k, l in sorted(faux.versions.items()) if k.startswith(Prefix)
                        for i, (vid, d) in enumerate(l)]
                if nom == "list_objects_v2":
                    tout = [(v, d) for v, d in tout if v["IsLatest"] and d is not None]
                n = faux.par_page or max(len(tout), 1)
                return [vue(tout[i:i + n]) for i in range(0, max(len(tout), 1), n)]
        return _P()

    @staticmethod
    def _page_de_versions(page) -> dict:
        return {"Versions": [{**v, "Size": len(d)} for v, d in page if d is not None],
                "DeleteMarkers": [v for v, d in page if d is None]}

    @staticmethod
    def _page_d_objets(page) -> dict:
        contenu = [{"Key": v["Key"], "Size": len(d)} for v, d in page]
        return {"Contents": contenu} if contenu else {}      # boto omet le champ vide
