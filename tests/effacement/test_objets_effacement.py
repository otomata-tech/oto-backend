"""Les objets du stockage que l'org désigne, retirés POUR DE BON (`externes.supprimer_objets`).

Sur un seau versionné, un `delete_object` sans versionId ne pose qu'un marqueur : le reçu
compterait « supprimé » un objet dont toutes les versions restent lisibles. Le seau est
un faux qui suit la gestion de versions de S3.
"""
from __future__ import annotations

import pytest

from _seau_versionne import FauxS3Versionne
from oto_mcp import media_store
from oto_mcp.effacement import externes

CLES = {"project-files/7/a.pdf", "org-logos/7.png"}


def _seau(monkeypatch, seau: FauxS3Versionne) -> FauxS3Versionne:
    monkeypatch.setattr(media_store, "client_et_seau", lambda: (seau, "seau"))
    return seau


@pytest.mark.parametrize("statut", ["Enabled", "Suspended", None])
def test_chaque_objet_part_avec_toutes_ses_versions(monkeypatch, statut):
    seau = _seau(monkeypatch, FauxS3Versionne(statut))
    for cle in CLES:
        seau.poser(cle, b"v1")
        seau.poser(cle, b"v2")
    seau.poser("project-files/7/a.pdf.bak", b"autre")     # même préfixe, autre clé : reste
    assert externes.supprimer_objets(CLES) == 2
    assert sorted(seau.versions) == ["project-files/7/a.pdf.bak"]


def test_une_version_qui_reste_n_est_pas_comptee_supprimee(monkeypatch):
    class Sourd(FauxS3Versionne):
        def delete_object(self, Bucket, Key, VersionId=None):  # noqa: N803
            if VersionId is None:
                super().delete_object(Bucket, Key)

    seau = _seau(monkeypatch, Sourd("Enabled"))
    seau.poser("org-logos/7.png", b"v1")
    with pytest.raises(externes.EtapeExterneEchouee, match="encore dans le stockage"):
        externes.supprimer_objets({"org-logos/7.png"})


def test_un_refus_est_nomme(monkeypatch):
    seau = _seau(monkeypatch, FauxS3Versionne("Enabled"))
    seau.poser("org-logos/7.png", b"v1")
    seau.refus["DeleteObjectVersion"] = 1
    with pytest.raises(externes.EtapeExterneEchouee, match="suppression refusée"):
        externes.supprimer_objets({"org-logos/7.png"})
