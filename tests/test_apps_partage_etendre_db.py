"""Qui peut montrer à quelqu'un de plus les données qu'une app prête (`apps_pret.qui_manque`),
et ce que gardent les partages faits sans elles quand le prêt est renouvelé, sur base réelle.

Le monde : `_apps_partage.py`. Hors de l'organisation de l'app, la personne qui prête, ou un
gérant membre de l'organisation qui peut partager chaque tableau ; jamais qui ne reçoit pas
le prêt."""
from __future__ import annotations

import types

import pytest

import _apps_partage as P

SANS = "app_author_not_lending"
REFUS = "cannot_extend_lending"
TOUS = ("fiches", "factures")


@pytest.fixture
def m(live, monkeypatch):
    return P.creer_monde(monkeypatch)


@pytest.fixture
def jeton(monkeypatch):
    """Pose un jeton `oto_` au bord MCP quand le test le demande."""
    import fastmcp.server.dependencies as deps
    return lambda: monkeypatch.setattr(deps, "get_access_token", lambda: types.SimpleNamespace(
        client_id="oto_api_token", claims={"token_id": 7, "token_kind": "user"}))


def _adresse(sub):
    return f"{sub}@example.test"


def _personne(m, nom, org=None):
    from oto_mcp import db, org_store
    sub = f"{nom}_{m['u']}"
    db.upsert_user(sub, email=_adresse(sub))
    if org:
        org_store.add_org_member(org, sub, "org_member")
    return sub


def _partage(m, sub):
    from oto_mcp import db
    return db.get_resource_grant("app", str(m["app"]), "user", sub)


def _message(fn, *a, **kw):
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as e:
        fn(*a, **kw)
    return e.value.message


# ── Un prêt en place ────────────────────────────────────────────────────────

def test_un_gerant_exterieur_sans_les_donnees_ne_se_les_donne_pas(m):
    P.partager(m, a=_adresse(m["marc"]), lend_data=None)            # julie prête
    P.partager(m, role="manager", lend_data=None)                   # paul, sans les données
    assert P.refus(P.lire, m) == SANS
    for role in ("manager", "viewer"):
        assert P.refus(P.partager, m, m["paul"], role=role) == REFUS
    assert P.refus(P.lire, m) == SANS and _partage(m, m["paul"])["role"] == "manager"
    data = P.partager(m, m["paul"], role="manager", lend_data=None)["data"]
    assert (data["recipient_lent"], data["recipient_reason"], data["ask"]) \
        == (False, "ask_lender", _adresse(m["julie"]))
    assert P.refus(P.lire, m) == SANS


@pytest.mark.parametrize("vers", ["tiers", "org", "collegue"])
def test_un_gerant_exterieur_sans_les_donnees_ne_les_donne_a_personne(m, vers):
    P.partager(m, a=_adresse(m["marc"]), lend_data=None)
    P.partager(m, role="manager", lend_data=None)
    lecteur = _personne(m, "zoe", {"tiers": None, "org": m["autre"],
                                   "collegue": m["org"]}[vers])
    a = {"org_id": m["autre"]} if vers == "org" else {"a": _adresse(lecteur)}
    assert P.refus(P.partager, m, m["paul"], **{"lend_data": True, **a}) == REFUS
    assert P.refus(P.lire, m, lecteur) in (SANS, "unknown_app")
    data = P.partager(m, m["paul"], **{"lend_data": None, **a})["data"]
    assert (data["recipient_lent"], data["recipient_reason"]) == (False, "ask_lender")
    assert P.refus(P.lire, m, lecteur) == SANS


def test_un_gerant_exterieur_qui_recoit_les_donnees_ne_les_sort_pas(m):
    P.partager(m, role="manager")
    tiers = _personne(m, "tiers")
    assert P.lire(m) == ["fiches"]
    assert P.refus(P.partager, m, m["paul"], a=_adresse(tiers)) == REFUS
    P.gerant(m, m["paul"], TOUS)        # même s'il peut partager chaque tableau
    assert P.refus(P.partager, m, m["paul"], a=_adresse(tiers)) == REFUS
    assert _partage(m, tiers) is None


def test_un_gerant_interne_sans_les_donnees_ne_les_recupere_pas(m):
    P.partager(m)                                                   # julie prête
    P.partager(m, a=_adresse(m["marc"]), role="manager", lend_data=False)
    data = P.partager(m, m["marc"], a=_adresse(m["marc"]), role="manager",
                      lend_data=None)["data"]
    assert (data["recipient_lent"], data["recipient_reason"]) == (False, "ask_lender")
    assert P.refus(P.lire, m, m["marc"]) == SANS
    assert P.refus(P.partager, m, m["marc"], a=_adresse(m["marc"]), role="manager") == REFUS
    zoe = _personne(m, "zoe", m["org"])
    P.partager(m, m["marc"], a=_adresse(zoe), lend_data=None)
    assert P.refus(P.lire, m, zoe) == SANS


@pytest.mark.parametrize("tableaux,refuse", [((), True), (("fiches",), True), (TOUS, False)])
def test_hors_de_l_organisation_il_faut_pouvoir_partager_chaque_tableau(m, tableaux, refuse):
    P.partager(m, a=_adresse(m["chef"]), lend_data=None)
    P.gerant(m, m["marc"], tableaux)                                # il reçoit le prêt
    if refuse:
        assert P.refus(P.partager, m, m["marc"]) == REFUS
        assert _partage(m, m["paul"]) is None
        data = P.partager(m, m["marc"], lend_data=None)["data"]
        assert data["recipient_reason"] == "ask_lender" and P.refus(P.lire, m) == SANS
    else:
        assert P.partager(m, m["marc"])["data"]["recipient_lent"] is True
        assert P.lire(m) == ["fiches"]
    # Dans l'organisation, recevoir le prêt suffit.
    zoe = _personne(m, "zoe", m["org"])
    assert P.partager(m, m["marc"], a=_adresse(zoe), lend_data=None)["data"]["recipient_lent"]
    assert P.lire(m, zoe) == ["fiches"]


def test_partager_chaque_tableau_ne_suffit_pas_sans_recevoir_le_pret(m):
    from oto_mcp import db
    P.partager(m, a=_adresse(m["chef"]), lend_data=None)
    P.partager(m, a=_adresse(m["marc"]), role="manager", lend_data=False)
    for a in TOUS:
        db.grant_resource("datastore_namespace", str(m["ns"][a]), "user", m["marc"],
                          role="manager", granted_by=m["julie"])
    assert P.refus(P.partager, m, m["marc"]) == REFUS


def test_un_pret_suspendu_ne_s_etend_pas_davantage(m):
    P.partager(m, a=_adresse(m["chef"]), lend_data=None)
    P.gerant(m, m["marc"])
    P.app_op(m, m["marc"], op="patch", edits=[{"find": "v1", "replace": "v2"}])
    assert not P.ligne(m)["acts_as_current"]
    assert P.refus(P.partager, m, m["marc"]) == REFUS


def test_personne_ne_prete_et_le_gerant_ne_le_peut_pas(m):
    P.preter(m, m["julie"], False)                                  # coupé exprès
    P.gerant(m, m["marc"], ("fiches",))
    assert P.refus(P.partager, m, m["marc"]) == REFUS
    assert _partage(m, m["paul"]) is None
    assert P.partager(m)["data"]["reason"] == "turned_off"          # julie, elle, le peut


def test_le_refus_dit_a_qui_s_adresser(m):
    P.partager(m, a=_adresse(m["marc"]), lend_data=None)
    P.partager(m, role="manager", lend_data=None)
    texte = _message(P.partager, m, m["paul"], role="manager")
    assert _adresse(m["julie"]) in texte and "Rien n'a été partagé" in texte


# ── Une adresse en attente ──────────────────────────────────────────────────

def _s_inscrire(m, nom):
    from oto_mcp import partage_en_attente
    sub = _personne(m, nom)
    partage_en_attente.honorer_au_signup(sub, _adresse(sub))
    return sub


def test_une_adresse_en_attente_suit_la_meme_regle(m):
    from oto_mcp import partage_en_attente
    P.partager(m, a=_adresse(m["marc"]), lend_data=None)
    P.partager(m, role="manager", lend_data=None)
    a = f"futur_{m['u']}@example.test"
    assert P.refus(P.partager, m, m["paul"], a=a) == REFUS
    assert partage_en_attente.lister("app", str(m["app"])) == []
    data = P.partager(m, m["paul"], a=a, lend_data=None)["data"]
    assert (data["recipient_lent"], data["recipient_reason"]) == (False, "ask_lender")
    assert P.refus(P.partager, m, m["paul"], a=a) == REFUS          # déjà en attente
    assert P.refus(P.lire, m, _s_inscrire(m, "futur")) == SANS


def test_a_l_inscription_le_droit_de_qui_a_partage_est_rejuge(m):
    from oto_mcp import db
    P.partager(m, a=_adresse(m["chef"]), lend_data=None)
    P.gerant(m, m["marc"], TOUS)
    for nom in ("garde", "perdu"):
        if nom == "perdu":
            db.revoke_resource_grant("datastore_namespace", str(m["ns"]["factures"]), "user",
                               m["marc"])
        else:
            for n in ("garde", "perdu"):
                P.partager(m, m["marc"], a=f"{n}_{m['u']}@example.test")
        lecteur = _s_inscrire(m, nom)
        if nom == "garde":
            assert P.lire(m, lecteur) == ["fiches"]
        else:
            assert _partage(m, lecteur) and P.refus(P.lire, m, lecteur) == SANS


def test_les_donnees_ajoutees_a_une_attente_le_sont_au_nom_de_qui_les_ajoute(m):
    P.partager(m, a=_adresse(m["marc"]), lend_data=None)
    P.partager(m, role="manager", lend_data=None)
    a = f"futur_{m['u']}@example.test"
    P.partager(m, m["paul"], a=a, lend_data=None)
    assert P.partager(m, a=a)["data"]["recipient_lent"] is True     # julie, qui prête
    assert P.lire(m, _s_inscrire(m, "futur")) == ["fiches"]


# ── Renouveler le prêt ──────────────────────────────────────────────────────

def test_renouveler_le_pret_laisse_dehors_qui_n_avait_pas_les_donnees(m):
    tiers = _personne(m, "tiers")
    P.partager(m)
    P.partager(m, a=_adresse(tiers), lend_data=None)
    P.partager(m, a=f"futur_{m['u']}@example.test", lend_data=None)
    P.partager(m, a=_adresse(m["marc"]), lend_data=False)
    P.gerant(m, m["chef"])
    P.app_op(m, m["chef"], op="patch", edits=[{"find": "v1", "replace": "v2"}])
    # Annoncé avant : deux personnes dehors n'ont pas les données.
    assert P.app_op(m, m["julie"], op="get")["data"]["people_outside_without"] == 2
    out = P.preter(m, m["julie"])
    assert out["data"]["people_outside_without"] == 2
    assert any("2 outside" in w and "lend_to_all" in w for w in out["warnings"])
    assert P.lire(m) == ["fiches"] and P.refus(P.lire, m, tiers) == SANS
    assert P.lire(m, m["marc"]) == ["fiches"]           # l'organisation, elle, est servie
    out = P.app_op(m, m["julie"], op="act_as", enabled=True, lend_to_all=True,
                   expected_rev=P.rev(m))
    assert out["data"]["people_outside_without"] == 0 and "warnings" not in out
    assert P.lire(m, tiers) == ["fiches"] and P.lire(m, _s_inscrire(m, "futur")) == ["fiches"]


def test_une_equipe_de_l_organisation_n_est_pas_dehors_une_autre_org_si(m):
    from oto_mcp import group_store, ownership
    eq = group_store.create_group(m["org"], f"eq_{m['u']}", created_by=m["chef"])
    group_store.add_group_member(eq, m["marc"], "group_member")
    P.partager(m, a=_adresse(m["chef"]), lend_data=None)
    P.partager(m, org_id=m["autre"], lend_data=None)
    ownership.grant("app", str(m["app"]), "group", str(eq), role="viewer",
                    granted_by=m["julie"], app_sans_pret=True)
    P.preter(m, m["julie"])
    assert P.lire(m, m["marc"]) == ["fiches"] and P.refus(P.lire, m) == SANS


def test_lend_to_all_ne_va_qu_avec_enabled(m):
    assert P.refus(P.app_op, m, m["julie"], op="act_as", enabled=False,
                   lend_to_all=True) == "lend_to_all_needs_enabled"


# ── Une écriture sous un jeton ──────────────────────────────────────────────

@pytest.mark.parametrize("ecriture", ["update", "publish", "restore"])
def test_sous_un_jeton_un_manifeste_elargi_suspend_le_pret(m, jeton, ecriture):
    etroit = P.manifeste(m, factures=None)
    if ecriture == "restore":       # la première version ouvre davantage que la vivante
        P.app_op(m, m["julie"], op="update", manifest=etroit, expected_rev=P.rev(m))
    else:
        m["app"] = P.creer_app(m, etroit)
    P.partager(m)
    assert P.lire(m) == ["fiches"]
    jeton()
    if ecriture == "update":
        out = P.app_op(m, m["julie"], op="update", manifest=P.manifeste(m),
                       expected_rev=P.rev(m))
    elif ecriture == "restore":
        rid = P.app_op(m, m["julie"], op="revisions")["revisions"][0]["id"]
        out = P.app_op(m, m["julie"], op="restore", revision_id=rid, expected_rev=P.rev(m))
    else:
        P.app_op(m, m["julie"], op="set_drafts", enabled=True)
        d = P.app_op(m, m["julie"], op="update", manifest=P.manifeste(m),
                     expected_rev=P.rev(m))
        out = P.app_op(m, m["julie"], op="publish", expected_rev=d["draft"]["rev"])
    assert any("opens more" in w for w in out["warnings"])
    assert not P.ligne(m)["acts_as_current"] and P.refus(P.lire, m) == SANS


def test_sous_un_jeton_une_ecriture_qui_n_ouvre_rien_garde_le_pret(m, jeton):
    P.app_op(m, m["julie"], op="update", manifest=P.manifeste(m), expected_rev=P.rev(m))
    P.partager(m)
    jeton()
    out = P.app_op(m, m["julie"], op="update", manifest=P.manifeste(m, factures=None),
                   expected_rev=P.rev(m))
    assert not any("no longer lends" in w for w in out.get("warnings", []))
    assert P.lire(m) == ["fiches"]


def test_en_session_sa_propre_ecriture_garde_le_pret(m):
    m["app"] = P.creer_app(m, P.manifeste(m, factures=None))
    P.partager(m)
    P.app_op(m, m["julie"], op="update", manifest=P.manifeste(m), expected_rev=P.rev(m))
    assert P.lire(m, table="factures") == ["factures"]


BASE = {"table": "1", "fields": ["a"], "set": {"a": ["x"]}, "add": ["a"]}


@pytest.mark.parametrize("apres,oui", [
    ({}, False), ({"set": {}, "add": []}, False), ({"fields": []}, False),
    ({"table": "2"}, True), ({"fields": ["a", "b"]}, True), ({"fields": None}, True),
    ({"set": {"a": ["x", "y"]}}, True), ({"set": {"a": "text"}}, True),
    ({"set": {"a": ["x"], "b": ["z"]}}, True), ({"add": ["a", "b"]}, True),
    ({"remove": True}, True), ({"files": True}, True),
])
def test_ce_qui_elargit_un_manifeste(apres, oui):
    from oto_mcp.db.app_elargi import elargit
    assert elargit({"tables": {"t": BASE}}, {"tables": {"u": {**BASE, **apres}}}) is oui


def test_un_role_change_compte_un_titre_non():
    from oto_mcp.db.app_elargi import elargit
    avant = {"title": "A", "tables": {"t": BASE}, "roles": {"r": {"tables": {}}}}
    assert elargit(avant, {**avant, "title": "B", "height": 9}) is False
    assert elargit(avant, {**avant, "roles": {}}) is True


# ── Avant un retour au code d'avant ─────────────────────────────────────────

def test_la_requete_d_avant_retour_compte_les_partages_marques(m):
    """Celle de `docs/apps.md`, telle quelle : des nombres, des seules apps qui prêtent."""
    from pathlib import Path

    from oto_mcp import db
    texte = (Path(__file__).parents[1] / "docs/apps.md").read_text()
    sql = "WITH sans AS (" + texte.split("WITH sans AS (", 1)[1].split("```", 1)[0]

    def compte():
        with db._connect() as c:
            r = c.execute(sql).fetchone()
        return r["apps"], int(r["partages"]), int(r["en_attente"])
    avant = compte()
    P.partager(m, lend_data=None)
    assert compte() == avant                                        # personne ne prête
    P.partager(m, a=_adresse(m["marc"]), lend_data=None)
    P.partager(m, a=f"futur_{m['u']}@example.test", lend_data=None)
    assert tuple(b - a for a, b in zip(avant, compte())) == (1, 1, 1)
    P.preter(m, m["julie"], False)
    assert compte() == avant
