"""Un jeton d'accès sans `email_verified` : l'annuaire confirme la nouvelle adresse.

Vrai PostgreSQL ; l'annuaire, service réseau, est doublé, et le fil se joue dans celui de
l'essai.
"""
from __future__ import annotations

import threading

import pytest
from test_adresse_du_compte_suit_le_jeton_verifie_db import (  # noqa: F401 — le même banc
    _adresse, _naitre, live, monde)
from test_adresse_du_compte_suit_le_jeton_verifie_db import (
    test_les_deux_faces_ne_suivent_que_le_claim as _presenter)

from oto_mcp import tenancy
from oto_mcp.auth import adresse_annuaire, annuaire


@pytest.fixture
def repertoire(monde, monkeypatch):  # noqa: F811
    m = monde
    m.primaire, m.demandes = m.apres, 0

    def primaire(sub, *, strict=False):
        m.demandes += 1
        if isinstance(m.primaire, Exception):
            raise m.primaire
        return m.primaire
    monkeypatch.setattr(annuaire, "logto_user_primary_email", primaire)
    monkeypatch.setattr(adresse_annuaire, "_en_fond", lambda f, *a: f(*a))
    monkeypatch.setattr(adresse_annuaire, "_DEMANDEES", {})
    monkeypatch.setattr(adresse_annuaire, "_PLACES",
                        threading.BoundedSemaphore(adresse_annuaire.FILS_MAX))
    return m


def _jeton(m, adresse):
    """Un jeton d'accès présenté : l'adresse, sans la mention."""
    from oto_mcp import db
    db.upsert_user(m.sub, email=adresse, name="Julie", mention_absente=True)


def test_un_compte_neuf_recoit_son_adresse_sans_demander(repertoire):
    _naitre(repertoire, email_verified=False)
    assert _adresse(repertoire.sub) == repertoire.avant and repertoire.demandes == 0


def test_la_nouvelle_adresse_que_l_annuaire_confirme_remplace(repertoire):
    _naitre(repertoire, "admin", email_verified=False)
    _jeton(repertoire, repertoire.apres)
    assert _adresse(repertoire.sub) == repertoire.apres
    assert [to for to, _ in repertoire.courriels][0] == repertoire.avant


@pytest.mark.parametrize("reponse", ["avant", None, tenancy.ForeignTenantDirectory("x"),
                                     RuntimeError("panne")])
def test_une_adresse_que_l_annuaire_ne_confirme_pas_ne_remplace_pas(repertoire, reponse):
    repertoire.primaire = repertoire.avant if reponse == "avant" else reponse
    _naitre(repertoire, email_verified=False)
    _jeton(repertoire, repertoire.apres)
    assert _adresse(repertoire.sub) == repertoire.avant


def test_le_meme_jeton_ne_redemande_pas_avant_le_silence(repertoire, monkeypatch):
    repertoire.primaire = None
    _naitre(repertoire, email_verified=False)
    for _ in range(3):
        _jeton(repertoire, repertoire.apres)
    assert repertoire.demandes == 1
    monkeypatch.setattr(adresse_annuaire, "SILENCE_S", -1)
    repertoire.primaire = repertoire.apres
    _jeton(repertoire, repertoire.apres)
    assert _adresse(repertoire.sub) == repertoire.apres


def test_la_meme_adresse_ne_se_demande_pas(repertoire):
    _naitre(repertoire, email_verified=False)
    _jeton(repertoire, repertoire.avant.upper())
    assert repertoire.demandes == 0


def test_remplacer_ne_cree_aucun_compte(live):
    from oto_mcp import db
    from oto_mcp.db import users
    users.remplacer_adresse("u-absent", "a@exemple.test")
    assert db.get_user("u-absent") is None


@pytest.mark.parametrize("claims, retenue, demandes", [
    ({}, "apres", 1), ({"email_verified": False}, "avant", 0),
    ({"email_verified": "true"}, "avant", 0)])
@pytest.mark.parametrize("face", ["rest", "mcp"])
def test_seule_la_mention_absente_consulte_l_annuaire(repertoire, monkeypatch, face,
                                                      claims, retenue, demandes):
    _presenter(repertoire, monkeypatch, face, claims, retenue)
    assert repertoire.demandes == demandes


def test_les_lectures_en_cours_sont_bornees(repertoire, monkeypatch):
    lances = []
    monkeypatch.setattr(adresse_annuaire, "_en_fond", lambda f, *a: lances.append((f, a)))
    maxi = adresse_annuaire.FILS_MAX
    for i in range(maxi + 2):
        adresse_annuaire.confirmer(f"u-{i}", "a@exemple.test")
    assert len(lances) == len(adresse_annuaire._DEMANDEES) == maxi
    fonction, args = lances[0]
    fonction(*args)
    adresse_annuaire.confirmer(f"u-{maxi}", "a@exemple.test")
    assert len(lances) == maxi + 1


def test_un_fil_qui_ne_s_ouvre_pas_rend_sa_place(repertoire, monkeypatch):
    def refuse(f, *a):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(adresse_annuaire, "_en_fond", refuse)
    for i in range(adresse_annuaire.FILS_MAX + 1):
        adresse_annuaire.confirmer(f"u-{i}", "a@exemple.test")
    assert adresse_annuaire._DEMANDEES == {}
    assert adresse_annuaire._PLACES.acquire(blocking=False)


def test_la_fiche_se_lit_une_fois_par_appel_et_l_adresse_s_ecrit_a_chaque_fois(repertoire):
    from oto_mcp import db
    from oto_mcp.db import users
    _naitre(repertoire)
    sub, avant, apres = repertoire.sub, repertoire.avant, repertoire.apres
    with db.reuse_connection():
        assert db.get_user(sub)["email"] == avant
        for adresse in (apres, avant, apres):
            users.remplacer_adresse(sub, adresse)
        assert db.get_user(sub)["email"] == avant  # la lecture gardée de l'appel
    assert db.get_user(sub)["email"] == apres
