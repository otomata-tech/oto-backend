"""DEUX comptes d'une même personne : chacun sa borne, chacun son prêt, EN BASE.

Ces bancs permettent trois comptes par personne (`OTO_ABONNEMENT_COMPTES_PAR_PERSONNE`).
La borne d'un compte (`OTO_ABONNEMENT_RUNS_PAR_COMPTE`) ne déborde pas sur l'autre ; le
prêt de l'un ne ramène pas l'autre à un.
"""
from __future__ import annotations

import pytest

from test_abonnement_runs_par_compte_db import _ensemble
from test_pool_abonnements_db import (_F, _claim, _org, _travail,
                                      live)  # noqa: F401 — `live` est une fixture

_VAR = "OTO_ABONNEMENT_RUNS_PAR_COMPTE"


@pytest.fixture
def plusieurs_permis(live, monkeypatch):
    monkeypatch.setenv("OTO_ABONNEMENT_COMPTES_PAR_PERSONNE", "3")


@pytest.fixture(params=[1, 2])
def borne(request, monkeypatch):
    monkeypatch.setenv(_VAR, str(request.param))
    return request.param


def _deux_comptes(nom, orgs):
    """Deux comptes connectés de `nom`, ouverts dans `orgs`."""
    from oto_mcp.db import user_subscriptions as US
    ids = []
    for n in (1, 2):
        cid = US.ouvrir_compte(nom, _F)["id"]
        US.upsert_sandbox(nom, _F, f"sb-{nom}-{n}", compte_id=cid)
        US.marquer_statut(nom, _F, US.CONNECTE, ok=True, compte_id=cid)
        US.poser_orgs_servies(nom, _F, orgs, compte_id=cid)
        ids.append(cid)
    return ids


def _comptes_servis(prises):
    return sorted(p["payload"]["_plateforme"]["abonnement_id"] for p in prises)


def _prendre_tout(org):
    pris = []
    while (j := _claim(org)):
        pris.append(j)
    return pris


def test_chaque_compte_a_SA_borne(plusieurs_permis, borne):
    nom = f"dc-borne{borne}"
    oid = _org(nom, nom, mode="personnel")
    un, deux = _deux_comptes(nom, [oid])
    for _ in range(6):
        _travail(oid, nom)
    assert _comptes_servis(_prendre_tout(oid)) == sorted([un, deux] * borne)


def test_des_prises_SIMULTANEES_ne_depassent_aucune_borne(plusieurs_permis, borne):
    nom = f"dc-course{borne}"
    oid = _org(nom, nom, mode="personnel")
    comptes = _deux_comptes(nom, [oid])
    for _ in range(8):
        _travail(oid, nom)
    pris = _ensemble(6, lambda i: _claim(oid, worker=f"w-{i}"))
    servis = _comptes_servis(pris + _prendre_tout(oid))
    assert servis == sorted(comptes * borne)


def test_le_pret_d_un_compte_ne_borne_que_LUI(plusieurs_permis, borne):
    from oto_mcp.db import org_subscription_pool as P
    nom = f"dc-pret{borne}"
    oid = _org(nom, nom, mode="personnel")
    pool = _org(f"{nom}-pool", f"{nom}-dem", nom)
    prete, libre = _deux_comptes(nom, [oid])
    P.poser_prets(nom, _F, [pool], compte_id=prete)
    for _ in range(6):
        _travail(oid, nom)
    assert _comptes_servis(_prendre_tout(oid)) == sorted([prete] + [libre] * borne)


def test_un_travail_du_pool_n_occupe_que_le_compte_PRETE(plusieurs_permis, borne):
    from oto_mcp.db import org_subscription_pool as P
    nom = f"dc-pool{borne}"
    oid = _org(nom, nom, mode="personnel")
    pool = _org(f"{nom}-pool", f"{nom}-dem", nom)
    libre, prete = _deux_comptes(nom, [oid])
    P.poser_prets(nom, _F, [pool], compte_id=prete)
    _travail(pool, f"{nom}-dem")
    assert _comptes_servis([_claim(pool)]) == [prete]
    for _ in range(4):
        _travail(oid, nom)
    assert _comptes_servis(_prendre_tout(oid)) == [libre] * borne


def test_deux_comptes_ne_portent_pas_le_meme_nom(plusieurs_permis):
    from oto_mcp.db import user_subscriptions as US
    _org("dc-nom", "dc-nom")
    un, deux = _deux_comptes("dc-nom", [])
    assert US.poser_label("dc-nom", _F, "Pro", compte_id=un)["label"] == "Pro"
    with pytest.raises(US.NomDejaPris):
        US.poser_label("dc-nom", _F, "pRO", compte_id=deux)
    with pytest.raises(US.NomDejaPris):
        US.ouvrir_compte("dc-nom", _F, label="PRO")
    assert US.poser_label("dc-nom", _F, "pro", compte_id=un)["label"] == "pro", \
        "un compte peut garder son propre nom"
    assert US.poser_label("dc-nom", _F, None, compte_id=un)["label"] is None
    assert US.poser_label("dc-nom", _F, "PRO", compte_id=deux)["label"] == "PRO"
