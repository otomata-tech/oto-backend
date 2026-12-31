"""L'adresse enregistrée d'un compte ne se remplace que par une adresse que le jeton dit
vérifiée, et ce remplacement est signalé quand le compte administre la plateforme (#1986).

Sur le SQL réel. L'alerte elle-même (rôle, destinataires, textes, suivi) :
`auth/alerte_adresse_admin.py`, jouée ici dans le fil de l'essai (`_en_fond` simulé).
"""
from __future__ import annotations

import asyncio
import os
import uuid
from types import SimpleNamespace

import pytest

from oto_mcp.auth import alerte_adresse_admin as alerte
from oto_mcp.auth import alerte_facteurs_admin as facteurs

EQUIPE = "equipe@exemple.test"


@pytest.fixture(scope="module")
def live(pg_module_dsn):
    avant = {cle: os.environ.get(cle) for cle in ("DATABASE_URL", "OTO_MCP_MASTER_KEY")}
    os.environ["DATABASE_URL"] = pg_module_dsn
    os.environ["OTO_MCP_MASTER_KEY"] = "4" * 64
    try:
        from oto_mcp.db import init_db
        init_db()
        yield pg_module_dsn
    finally:
        for cle, valeur in avant.items():
            if valeur is None:
                os.environ.pop(cle, None)
            else:
                os.environ[cle] = valeur


@pytest.fixture
def monde(live, monkeypatch):
    """Un compte neuf, l'équipe d'une personne, courriels et suivi relevés."""
    from oto_mcp import alertes_equipe, email_templates
    m = SimpleNamespace(sub=f"u-{uuid.uuid4().hex[:8]}", courriels=[], suivis=[],
                        envoi=True)
    m.avant, m.apres = f"{m.sub}@avant.test", f"{m.sub}@apres.test"
    monkeypatch.setattr(alerte, "_en_fond", lambda f, *a: f(*a))
    monkeypatch.setattr(alerte, "_DITES", {})
    # L'adresse du compte lui-même est dans l'équipe : la nouvelle, une fois remplacée.
    monkeypatch.setattr(alertes_equipe, "destinataires",
                        lambda: [EQUIPE, m.avant, m.apres])
    monkeypatch.setattr(
        email_templates, "send_admin_adresse_email",
        lambda to, **kw: m.courriels.append((to, kw)) or m.envoi)
    monkeypatch.setattr(facteurs, "_suivi",
                        lambda message, **kw: m.suivis.append((message, kw)))
    return m


def _adresse(sub):
    from oto_mcp import db
    return db.get_user(sub)["email"]


def _naitre(m, role=None, **kw):
    from oto_mcp import db
    db.upsert_user(m.sub, email=m.avant, name="Julie", **{"email_verified": True, **kw})
    if role:
        db.set_user_role(m.sub, role)


# --- ce qui s'enregistre -------------------------------------------------------------

def test_une_adresse_verifiee_remplace(monde):
    from oto_mcp import db
    _naitre(monde)
    db.upsert_user(monde.sub, email=monde.apres, email_verified=True)
    assert _adresse(monde.sub) == monde.apres


def test_une_adresse_non_verifiee_ne_remplace_pas_mais_le_nom_suit(monde):
    from oto_mcp import db
    _naitre(monde)
    db.upsert_user(monde.sub, email=monde.apres, name="Léa")
    ligne = db.get_user(monde.sub)
    assert (ligne["email"], ligne["name"]) == (monde.avant, "Léa")


@pytest.mark.parametrize("verifiee", [True, False])
def test_une_premiere_connexion_enregistre_l_adresse(monde, verifiee):
    from oto_mcp import org_store
    _naitre(monde, email_verified=verifiee)
    assert _adresse(monde.sub) == monde.avant
    assert org_store.list_orgs_for_user(monde.sub)


def test_une_ligne_sans_adresse_se_remplit_sans_la_mention(monde):
    """Le compte né d'un geste interne (`upsert_user(sub)`), avant tout jeton."""
    from oto_mcp import db
    db.upsert_user(monde.sub)
    db.upsert_user(monde.sub, email=monde.avant)
    assert _adresse(monde.sub) == monde.avant


@pytest.mark.parametrize("claims, retenue", [
    ({"email_verified": True}, "apres"), ({"email_verified": False}, "avant"),
    ({"email_verified": "true"}, "avant"), ({}, "avant")])
@pytest.mark.parametrize("face", ["rest", "mcp"])
def test_les_deux_faces_ne_suivent_que_le_claim(monde, monkeypatch, face, claims, retenue):
    _naitre(monde)
    jeton = SimpleNamespace(client_id="x", claims={"sub": monde.sub, "email": monde.apres,
                                    "iat": 4102444800, **claims})
    if face == "rest":
        from starlette.requests import Request

        from oto_mcp.api import base

        class _V:
            async def verify_token(self, _):
                return jeton
        requete = Request({"type": "http", "method": "GET", "path": "/api/me",
                           "query_string": b"",
                           "headers": [(b"authorization", b"Bearer aaa.bbb.ccc")]})
        servi, erreur = asyncio.run(base._authenticate(requete, _V()))
        assert (servi, erreur) == (monde.sub, None)
    else:
        import fastmcp.server.dependencies as deps

        from oto_mcp.auth import hooks
        monkeypatch.setattr(deps, "get_access_token", lambda: jeton)
        monkeypatch.setattr(hooks, "alias_drain_armed", lambda: True)
        assert hooks.current_user_sub_from_token() == monde.sub
    assert _adresse(monde.sub) == getattr(monde, retenue)


# --- ce qui se signale ---------------------------------------------------------------

@pytest.mark.parametrize("role", ["admin", "super_admin"])
def test_l_adresse_d_un_admin_remplacee_se_signale(monde, role, caplog):
    from oto_mcp import db
    _naitre(monde, role)
    with caplog.at_level("WARNING", logger=alerte.__name__):
        db.upsert_user(monde.sub, email=monde.apres, email_verified=True)
    # L'ancienne adresse puis l'équipe ; jamais la nouvelle.
    assert [(to, kw["titulaire"]) for to, kw in monde.courriels] == [
        (monde.avant, True), (EQUIPE, False)]
    assert {(kw["ancienne"], kw["nouvelle"], kw["role"]) for _, kw in monde.courriels} == {
        (monde.avant, monde.apres, role)}
    [(message, kw)] = monde.suivis
    assert monde.sub in message and role in message and "@" not in message
    assert kw["tag"] == facteurs.TAG_ADRESSE
    assert "@" not in caplog.text


def test_celle_d_un_membre_ne_se_signale_pas(monde):
    from oto_mcp import db
    _naitre(monde)
    db.upsert_user(monde.sub, email=monde.apres, email_verified=True)
    assert monde.courriels == [] and monde.suivis == []


def test_ni_la_naissance_ni_le_nom_ni_la_casse_ne_se_signalent(monde):
    from oto_mcp import db
    _naitre(monde, "admin")
    db.upsert_user(monde.sub, email=monde.avant, name="Léa", email_verified=True)
    db.upsert_user(monde.sub, email=monde.avant.upper(), email_verified=True)
    assert monde.courriels == [] and monde.suivis == []


def test_deux_jetons_qui_alternent_ne_signalent_qu_une_fois(monde, monkeypatch):
    from oto_mcp import db
    _naitre(monde, "admin")
    for _ in range(3):
        db.upsert_user(monde.sub, email=monde.apres, email_verified=True)
        db.upsert_user(monde.sub, email=monde.avant, email_verified=True)
    assert len(monde.courriels) == 2
    # Une autre adresse est un autre remplacement.
    db.upsert_user(monde.sub, email=f"{monde.sub}@tierce.test", email_verified=True)
    assert len(monde.courriels) == 5         # l'équipe porte ici les deux premières
    # Et le silence se lève.
    monkeypatch.setattr(alerte, "SILENCE_S", -1)
    db.upsert_user(monde.sub, email=monde.avant, email_verified=True)
    assert len(monde.courriels) > 5


@pytest.mark.parametrize("panne", ["refus", "leve", "role", "equipe"])
def test_un_echec_se_dit_et_l_appel_aboutit(monde, monkeypatch, panne):
    from oto_mcp import alertes_equipe, db, email_templates

    def _leve(*a, **k):
        raise RuntimeError("panne")
    _naitre(monde, "admin")
    if panne == "refus":
        monde.envoi = False
    elif panne == "leve":
        monkeypatch.setattr(email_templates, "send_admin_adresse_email", _leve)
    elif panne == "role":
        monkeypatch.setattr(facteurs, "_role_plateforme", _leve)
    else:
        monkeypatch.setattr(alertes_equipe, "destinataires", _leve)
    db.upsert_user(monde.sub, email=monde.apres, email_verified=True)
    assert _adresse(monde.sub) == monde.apres
    echecs = [m for m, kw in monde.suivis if kw["tag"] == facteurs.TAG_ADRESSE_COURRIEL]
    assert len(echecs) == {"refus": 2, "leve": 2, "role": 1, "equipe": 1}[panne]
    assert all("@" not in m for m in echecs)
    if panne == "equipe":
        assert [to for to, _ in monde.courriels] == [monde.avant]


def test_l_alerte_part_hors_de_la_requete(monkeypatch):
    """`signaler` rend la main sans avoir lu le rôle ni envoyé."""
    import threading
    vus, suite = [], threading.Event()
    monkeypatch.setattr(alerte, "_DITES", {})
    monkeypatch.setattr(alerte, "_alerter",
                        lambda *a: (vus.append(threading.current_thread()), suite.set()))
    alerte.signaler("u-1", "a@exemple.test", "b@exemple.test")
    assert suite.wait(5)
    assert vus[0] is not threading.current_thread()


def test_le_suivi_ne_garde_que_les_tags_des_alertes():
    garde = facteurs._seulement_l_alerte(
        {"message": "m", "request": {"data": "corps"},
         "tags": {facteurs.TAG_ADRESSE: "adresse", "autre": "x"}}, None)
    assert garde == {"message": "m", "tags": {facteurs.TAG_ADRESSE: "adresse"}}


# --- les textes ----------------------------------------------------------------------

@pytest.mark.parametrize("titulaire, locale, attendu", [
    (True, None, "si ce n'est pas vous"), (True, "en", "if this was not you"),
    (False, None, "oto_admin_user op=set_role")])
def test_le_courriel(monkeypatch, titulaire, locale, attendu):
    from oto_mcp import email as mailer
    from oto_mcp import email_templates
    partis = []
    monkeypatch.setattr(mailer, "_send", lambda to, subject, html, **kw:
                        partis.append((to, subject, html)) or True)
    assert email_templates.send_admin_adresse_email(
        "dest@exemple.test", ancienne="avant@exemple.test", nouvelle="apres@exemple.test",
        role="admin", quand="2026-12-31T10:00:00+00:00", titulaire=titulaire, locale=locale)
    [(to, _, html)] = partis
    assert to == "dest@exemple.test" and attendu in html
    assert "avant@exemple.test" in html and "2026-12-31T10:00:00" in html
    # La nouvelle adresse ne se dit qu'à l'équipe.
    assert ("apres@exemple.test" in html) is (not titulaire)
