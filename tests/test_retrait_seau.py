"""Retirer une donnée d'un seau S3 pour de bon (`retrait_seau`), sur un faux qui suit la
gestion de versions de S3 et pagine `list_object_versions`."""
from __future__ import annotations

from _seau_versionne import FauxS3Versionne
from oto_mcp import retrait_seau

CLE = "journal/tool_calls/2026-08.csv.gz"
VOISINE = "journal/tool_calls/2026-08.csv.gz.partiel"     # même préfixe, autre clé


def _seau(par_page: int | None = None) -> FauxS3Versionne:
    seau = FauxS3Versionne("Enabled")
    seau.par_page = par_page
    for donnees in (b"v1", b"v2", None, b"v3"):    # trois versions et un marqueur
        seau.poser(CLE, donnees)
    seau.poser(VOISINE, b"autre")
    return seau


def test_les_versions_se_lisent_sur_plusieurs_pages_pour_la_seule_cle_exacte():
    seau = _seau(par_page=1)
    pages = seau.get_paginator("list_object_versions").paginate(Bucket="s", Prefix=CLE)
    assert len(pages) == 5
    vs, marqueurs = retrait_seau.versions(seau, "s", CLE)
    assert [v["VersionId"] for v in vs] == ["v1", "v2", "v4"]
    assert [m["VersionId"] for m in marqueurs] == ["v3"]


def test_supprimer_toutes_versions_traverse_les_pages_et_epargne_la_voisine():
    seau = _seau(par_page=2)
    assert retrait_seau.supprimer_toutes_versions(seau, "s", CLE) == 4
    assert list(seau.versions) == [VOISINE]
    assert not retrait_seau.reste(seau, "s", "Enabled", CLE)
    assert retrait_seau.reste(seau, "s", "Enabled", VOISINE)


def test_un_marqueur_sans_version_ne_reste_pas_un_marqueur_sur_version_si():
    seau = FauxS3Versionne("Enabled")
    seau.poser(CLE, None)                                   # marqueur seul
    assert not retrait_seau.reste(seau, "s", "Enabled", CLE)
    seau.poser(CLE, b"v")
    seau.poser(CLE, None)                                   # marqueur sur une version
    assert not retrait_seau.present(seau, "s", CLE)         # la clé ne se lit plus…
    assert retrait_seau.reste(seau, "s", "Enabled", CLE)    # … sa version, si
