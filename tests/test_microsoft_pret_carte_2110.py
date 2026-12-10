"""La carte d'un EMPRUNTEUR (#2110) : ses comptes d'abord, les prêts en dernier, et un
prêt ne parle jamais pour sa carte.

Mesuré en prod : un membre avec son propre compte Microsoft et un compte prêté par une
collègue voyait sa carte (SharePoint, Outlook, Agenda, Teams) passer « à reconnecter »
avec « Sign-in expired for <compte de la prêteuse> — reconnect » — un compte qu'il ne
peut pas réparer ; sans compte propre, le prêt seul affichait la carte « connectée »
alors qu'il ne sert que nommé (`_account=`). La règle commune (`access/prets.py`,
règle 3 : `sert_sans_nom`, `ordre_d_affichage`). Même banc que `test_microsoft_oauth.py`.
"""
from __future__ import annotations

import asyncio

import pytest

from test_microsoft_oauth import (  # noqa: F401 — fixtures et doublures du banc Microsoft
    CHEZ_PRETEUSE, EMPRUNTEUSE, ORG, PORTEUR, SCOPE_COURRIER, env, pret)

EQUIPE = 49
CHEZ_MOI = f"{ORG}:{EMPRUNTEUSE}"
PRET = "jane@contoso.example"
BOITE_EQUIPE = "ventes@contoso.example"
BOITE_ORG = "accueil@contoso.example"
MORT = {"health_ko": True, "health_reason": "AADSTS50173"}


def _a_moi(env, compte, **meta):
    env.coffre.lignes[("member", CHEZ_MOI, compte)] = {
        "secret": f"RT-{compte}", "meta": {"scopes": SCOPE_COURRIER, **meta},
        "set_by": EMPRUNTEUSE, "set_at": "2026-10-05T00:00:00Z"}


def _au_palier(env, palier, cible, compte, **meta):
    env.coffre.lignes[(palier, str(cible), compte)] = {
        "secret": f"RT-{compte}", "meta": {"scopes": SCOPE_COURRIER, **meta},
        "set_by": "admin", "set_at": "2026-10-05T00:00:00Z"}


def _prete(env, compte=PRET, **meta):
    env.coffre.poser_chez(CHEZ_PRETEUSE, compte, f"RT-{compte}",
                          {"scopes": SCOPE_COURRIER, **meta}, prete_a=[EMPRUNTEUSE])


@pytest.fixture
def equipe(pret, monkeypatch):
    """L'équipe EQUIPE, active, et l'org ORG nommées : leurs comptes servent sans nom."""
    from oto_mcp import access, group_store, org_store
    monkeypatch.setattr(access, "current_group", lambda sub: EQUIPE)
    monkeypatch.setattr(group_store, "get_group", lambda gid: (
        {"id": gid, "org_id": ORG, "name": "Ventes"} if gid == EQUIPE else None))
    monkeypatch.setattr(org_store, "get_org", lambda oid: {"id": oid, "name": "Contoso"})
    monkeypatch.setattr(org_store, "nom_d_org", lambda oid: "Contoso")
    return pret


def _carte(env, service):
    from oto_mcp import connectors
    return (connectors.link.state(service, EMPRUNTEUSE),
            env.auth._etape_manquante_for(None if service == PORTEUR else service)(
                EMPRUNTEUSE, None, None, {}))


# ── L'ordre : les siens (défaut en tête), l'équipe, l'org, les prêts ─────────────────

def test_ordre_propres_defaut_en_tete_puis_equipe_org_et_prets(equipe, monkeypatch):
    from fastmcp import FastMCP

    from oto_mcp import access
    from oto_mcp.capabilities.connectors.identities import ConnectorIdentities
    from oto_mcp.connectors import identities
    from oto_mcp.tools import microsoft as outils

    # Le défaut vient APRÈS dans l'ordre alphabétique du coffre, le prêt AVANT.
    _a_moi(equipe, "aa@fabrikam.example")
    _a_moi(equipe, "zz@fabrikam.example", is_default=True)
    _au_palier(equipe, "group", EQUIPE, BOITE_EQUIPE)
    _au_palier(equipe, "org", ORG, BOITE_ORG)
    _prete(equipe, "a-pret@contoso.example")
    attendu = ["zz@fabrikam.example", "aa@fabrikam.example", BOITE_EQUIPE, BOITE_ORG,
               "a-pret@contoso.example"]

    assert [c["account"] for c in equipe.auth.accounts_for(EMPRUNTEUSE)] == attendu
    assert [c["account"] for c in equipe.auth.accounts_for(EMPRUNTEUSE, "outlook")] == attendu
    for carte in (PORTEUR, "outlook"):
        servi = ConnectorIdentities(
            connector=carte, supported=True,
            identities=identities.list_identities(EMPRUNTEUSE, carte)).model_dump(mode="json")
        assert [(i["id"], i["is_default"], i["shared_scope"], bool(i["granted"]))
                for i in servi["identities"]] == [
            ("zz@fabrikam.example", True, None, False),
            ("aa@fabrikam.example", False, None, False),
            (BOITE_EQUIPE, False, "team", False),
            (BOITE_ORG, False, "org", False),
            ("a-pret@contoso.example", False, None, True)], carte
        # Le prêt est marqué de sa prêteuse, nommée par son adresse.
        assert servi["identities"][-1]["owner"]["email"] == "preteuse@contoso.example"

    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: EMPRUNTEUSE)
    m = FastMCP("t")
    outils.register(m)
    comptes = asyncio.run(m.get_tool("microsoft_accounts")).fn()["accounts"]
    assert [c["account"] for c in comptes] == attendu
    assert comptes[-1]["lent_by"] == "preteuse@contoso.example"
    assert not any("lent_by" in c for c in comptes[:-1])


# ── Un prêt en panne n'alerte pas l'emprunteur ───────────────────────────────────────

@pytest.mark.parametrize("service", ["outlook", PORTEUR])
def test_pret_en_panne_et_compte_propre_sain_la_carte_reste_saine(pret, service):
    _a_moi(pret, "moi@fabrikam.example", is_default=True)
    _prete(pret, **MORT)
    etat, indice = _carte(pret, service)
    assert etat.linked is True and etat.accounts == 1
    assert etat.health_ko is None and etat.health_reason is None
    assert indice is None


def test_la_ligne_du_pret_en_panne_dit_a_qui_il_est(pret):
    """La ligne garde son état (`reauth_required`) et dit qui l'a prêté (`granted`,
    `owner`) : c'est à sa prêteuse de le reconnecter, l'écran ne propose pas « Reconnecter »
    à l'emprunteur."""
    from oto_mcp.connectors import identities

    _a_moi(pret, "moi@fabrikam.example", is_default=True)
    _prete(pret, **MORT)
    moi, jane = identities.list_identities(EMPRUNTEUSE, "outlook")
    assert (moi["id"], moi["status"], moi.get("granted")) == (
        "moi@fabrikam.example", "ok", None)
    assert (jane["id"], jane["status"], jane["granted"]) == (PRET, "reauth_required", True)
    assert jane["owner"]["email"] == "preteuse@contoso.example"


def test_pret_en_panne_et_compte_d_equipe_sain_pas_d_alerte(equipe):
    _au_palier(equipe, "group", EQUIPE, BOITE_EQUIPE)
    _prete(equipe, **MORT)
    etat, indice = _carte(equipe, "outlook")
    assert etat.linked is True and etat.accounts == 1 and etat.health_ko is None
    assert indice is None


def test_son_propre_compte_en_panne_alerte_toujours_et_seul_lui_est_nomme(pret):
    _a_moi(pret, "moi@fabrikam.example", is_default=True, **MORT)
    _prete(pret, **MORT)
    etat, indice = _carte(pret, "outlook")
    assert etat.linked is True and etat.health_ko is True
    assert etat.health_reason == "moi@fabrikam.example: AADSTS50173"
    assert indice == "Sign-in expired for moi@fabrikam.example — reconnect"


# ── Un prêt seul ne relie pas la carte ───────────────────────────────────────────────

@pytest.mark.parametrize("service", ["outlook", PORTEUR])
def test_pret_seul_la_carte_demande_son_compte_et_dit_le_pret(pret, service):
    _prete(pret)
    etat, indice = _carte(pret, service)
    assert etat.linked is False
    assert indice == ("Sign in with Microsoft — 1 account lent to you, used only when a "
                      "call names it (`_account=`)")


def test_pret_seul_en_panne_ni_reliee_ni_a_reconnecter(pret):
    _prete(pret, **MORT)
    etat, indice = _carte(pret, "outlook")
    assert etat.linked is False and etat.health_ko is None
    assert indice.startswith("Sign in with Microsoft")
    assert PRET not in indice


def test_pret_qui_n_a_pas_autorise_le_service_n_est_pas_annonce(pret):
    _prete(pret)
    etat, indice = _carte(pret, "sharepoint")
    assert etat.linked is False
    assert indice == "Sign in with Microsoft"


def test_un_compte_propre_sans_le_service_et_un_pret_qui_l_a(pret):
    """Le sien n'a pas autorisé SharePoint, le prêt si : la carte demande d'autoriser
    SharePoint sur le sien — le prêt ne la relie pas."""
    from test_microsoft_oauth import SCOPE_FICHIERS
    _a_moi(pret, "moi@fabrikam.example", is_default=True)
    _prete(pret, scopes=SCOPE_FICHIERS)
    etat, indice = _carte(pret, "sharepoint")
    assert etat.linked is False
    assert indice == "Authorize SharePoint & OneDrive"


# ── Le générique : le défaut en tête, les prêts à l'équipe en dernier ────────────────

def test_liste_generique_defaut_en_tete_prets_en_dernier(monkeypatch):
    from oto_mcp import access, credentials_store, group_store
    from oto_mcp.connectors import identities as ci

    monkeypatch.setattr(access, "current_org", lambda sub: 1)
    monkeypatch.setattr(access, "current_group", lambda sub: 7)
    monkeypatch.setattr(credentials_store, "member_id", lambda org, sub: f"{org}:{sub}")
    monkeypatch.setattr(credentials_store, "list_accounts", lambda et, eid, con: [
        {"account": "zoho-de", "meta": {}},
        {"account": "zoho-fr", "meta": {"is_default": True}}])
    assert [i["id"] for i in ci.list_identities("u1", "zoho")] == ["zoho-fr", "zoho-de"]
    monkeypatch.setattr(group_store, "list_group_accounts", lambda gid, con: [
        {"account": "a-prete", "meta": {"lent_by": "u2"}},
        {"account": "zoho-de", "meta": {}},
        {"account": "zoho-fr", "meta": {"is_default": True}}])
    assert [(i["id"], bool(i.get("granted")))
            for i in ci.list_identities("u1", "zoho", "group")] == [
        ("zoho-fr", False), ("zoho-de", False), ("a-prete", True)]


def test_regle_commune_pure():
    from oto_mcp import access
    assert access.sert_sans_nom({"account": "a"}) is True
    assert access.sert_sans_nom({"account": "a", "shared": "org"}) is True
    assert access.sert_sans_nom({"account": "a", "lent_by": "u2"}) is False
    assert access.sert_sans_nom({"account": "a", "meta": {"lent_by": "u2"}}) is False
    comptes = [{"account": "pret", "lent_by": "u2"},
               {"account": "org", "shared": "org"},
               {"account": "equipe", "shared": "group"},
               {"account": "moi"},
               {"account": "defaut", "meta": {"is_default": True}}]
    assert [c["account"] for c in sorted(comptes, key=access.ordre_d_affichage)] == [
        "defaut", "moi", "org", "equipe", "pret"]
