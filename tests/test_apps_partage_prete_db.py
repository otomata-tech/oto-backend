"""Partager une app prête ses données (`capabilities/apps_pret.py`, `docs/apps.md`
§ Partager prête les données), de bout en bout contre un PostgreSQL réel : à qui, avec
l'accès de qui, ce que la réponse en dit, et ce qui empêche. Les prêts en place, la
coupure et les courses : `test_apps_partage_pret_en_place_db.py`."""
from __future__ import annotations

import uuid

import pytest

import _apps_partage as P


@pytest.fixture
def m(live, monkeypatch):
    return P.creer_monde(monkeypatch)


def _role_member(m, principal=None):
    P.app_op(m, m["julie"], op="set_role", role="member",
             **(principal or {"principal_type": "user", "principal_id": m["paul"]}))


# ── A : partager montre les données ─────────────────────────────────────────

def test_a1_voir_montre_les_donnees_et_ne_modifie_rien(m):
    from oto_mcp.capabilities.apps_pret_contract import AppData
    data = P.partager(m, role="viewer")["data"]
    assert data == {"status": "shared", "reason": None,
                    "lender": {"sub": m["julie"], "email": f"{m['julie']}@example.test",
                               "at": P.ligne(m)["acts_as_at"], "current": True},
                    "tables_lent": ["factures", "fiches"], "tables_hidden": [],
                    "can_fix": False, "people": 1, "people_outside": 1, "people_outside_without": 0,
                    "recipient_lent": True, "recipient_reason": None, "ask": None}
    assert set(data) == set(AppData.model_fields)
    assert P.lire(m) == ["fiches"] and P.lire(m, table="factures") == ["factures"]
    assert P.refus(P.ecrire, m) == "app_view_only"


def test_a2_e3_utiliser_modifie_ce_que_l_app_permet_au_nom_du_lecteur(m):
    from oto_mcp import db
    assert P.partager(m, role="contributor")["data"]["status"] == "shared"
    _role_member(m)
    assert P.lire(m) == ["fiches"]
    assert P.ecrire(m)["row"]["status"] == "won"
    with db._connect() as c:
        dernier = c.execute(
            "SELECT acteur FROM datastore_row_revisions WHERE ns_id = %s ORDER BY id DESC "
            "LIMIT 1", (m["ns"]["fiches"],)).fetchone()
    assert dernier["acteur"] == m["paul"]


def test_a3_modifier_l_app(m):
    assert P.partager(m, role="editor")["data"]["status"] == "shared"
    assert P.lire(m) == ["fiches"] and P.ecrire(m)["row"]["status"] == "won"


@pytest.mark.parametrize("audience", ["team", "org"])
def test_a4_une_equipe_ou_l_org_membres_arrives_apres_compris(m, audience):
    from oto_mcp import db, group_store, org_store
    if audience == "org":
        cible = {"org_id": m["org"]}
    else:
        gid = group_store.create_group(m["org"], f"g_{m['u']}", created_by=m["julie"])
        cible = {"group_id": gid}
    assert P.partager(m, audience=audience, **cible)["data"]["status"] == "shared"
    nouveau = f"nouveau_{m['u']}"
    db.upsert_user(nouveau, email=f"{nouveau}@example.test")
    org_store.add_org_member(m["org"], nouveau, "org_member")
    if audience == "team":
        assert P.refus(P.lire, m, nouveau) == "unknown_app"
        group_store.add_group_member(cible["group_id"], nouveau)
    assert P.lire(m, nouveau) == ["fiches"]


def test_a5_e4_rien_hors_de_l_app(m):
    from oto_mcp import ownership, roles
    from oto_mcp.datastore.core import make_store
    P.partager(m)
    assert P.lire(m) == ["fiches"]
    assert not roles.is_org_member(m["paul"], m["org"])
    assert not ownership.can_access(m["paul"], ownership.TYPE_RESSOURCE_DATASTORE,
                                    str(m["ns"]["fiches"]), "read")
    with pytest.raises(Exception) as e:
        make_store(m["paul"]).list_rows(str(m["ns"]["fiches"]))
    assert "not" in type(e.value).__name__.lower()


def test_a6_une_adresse_sans_compte_prete_tout_de_suite(m):
    from oto_mcp import db
    adresse = f"futur_{m['u']}@example.test"
    out = P.partager(m, a=adresse)
    assert out["pending"] is True and out["data"]["status"] == "shared"
    avant = P.ligne(m)
    futur = f"futur_{m['u']}"
    db.upsert_user(futur, email=adresse, email_verified=True)
    from oto_mcp import partage_en_attente
    partage_en_attente.honorer_au_signup(futur, adresse)
    assert P.lire(m, futur) == ["fiches"]
    # L'inscription ne prête rien de plus : le prêt est celui du partage.
    assert P.ligne(m)["acts_as_at"] == avant["acts_as_at"]


def test_a7_qui_a_son_propre_acces_lit_par_lui(m):
    """Le journal dit par où chaque lecture est passée : `own`, `lent`, `app`."""
    from oto_mcp import db
    P.partager(m)
    P.lire(m)
    db.grant_resource("datastore_namespace", str(m["ns"]["factures"]), "user", m["paul"],
                      role="viewer", granted_by=m["julie"])
    P.lire(m, table="factures")
    assert _journal(m) == {("fiches", "lent"): 1, ("factures", "own"): 1}
    # L'accès par l'app passe avant le prêt.
    P.app_op(m, m["julie"], op="grant_through_app", principal_type="user",
             principal_id=m["paul"], tables=["fiches"])
    P.lire(m)
    assert _journal(m) == {("fiches", "lent"): 1, ("fiches", "app"): 1,
                           ("factures", "own"): 1}
    servi = P.app_op(m, m["julie"], op="reads")["reads"]
    assert sorted(r["access"] for r in servi) == ["app", "lent", "own"]


def test_le_journal_d_un_lot_dit_l_acces_de_chaque_lecture(m):
    P.partager(m)
    from oto_mcp import db
    db.grant_resource("datastore_namespace", str(m["ns"]["factures"]), "user", m["paul"],
                      role="viewer", granted_by=m["julie"])
    P.appeler(m, m["paul"], action="batch", reads=[
        {"id": str(i), "action": "read_rows", "table": t}
        for i, t in enumerate(("fiches", "factures", "fiches"))])
    assert _journal(m) == {("fiches", "lent"): 2, ("factures", "own"): 1}


def _journal(m) -> dict:
    from oto_mcp import db
    alias = {n: a for a, n in m["ns"].items()}
    with db._connect() as c:
        return {(alias[r["ns_id"]], r["access"]): r["row_reads"] for r in c.execute(
            "SELECT * FROM app_reads WHERE app_id = %s AND sub = %s",
            (m["app"], m["paul"])).fetchall()}


def test_a8_une_app_sans_tableau(m):
    m["app"] = P.creer_app(m, {"tables": {}})
    data = P.partager(m)["data"]
    assert data["status"] == "none" and data["reason"] is None and not data["can_fix"]
    assert P.ligne(m)["acts_as"] is None


def test_a9_sans_avoir_ecrit_la_version_il_faut_la_dire_lue(m):
    P.gerant(m, m["marc"], ("fiches", "factures"))
    data = P.partager(m, m["marc"])["data"]
    assert (data["status"], data["reason"]) == ("hidden", "version_not_seen")
    # Il a tout ce qu'il faut pour prêter d'un geste explicite.
    assert data["can_fix"] is True and P.refus(P.lire, m) == "app_author_not_lending"
    data = P.partager(m, m["marc"], expected_rev="perimee")["data"]
    assert data["reason"] == "version_not_seen"
    data = P.partager(m, m["marc"], expected_rev=P.rev(m))["data"]
    assert data["status"] == "shared" and data["lender"]["sub"] == m["marc"]
    assert P.lire(m) == ["fiches"]


def test_a9_la_surface_heritee_prete_aussi(m):
    from oto_mcp.capabilities import resources as R
    out = R._resources(P.ctx(m, m["julie"]), R.ResourceInput(
        op="share", resource_type="app", resource_id=str(m["app"]), role="viewer",
        lend_data=True,
        email=f"{m['paul']}@example.test"))
    assert out["data"]["status"] == "shared" and P.lire(m) == ["fiches"]


def test_n_avoir_change_que_le_titre_n_est_pas_avoir_ecrit_la_version(m):
    """L'auteur gardé seul, ou l'écrivain seul, ne suffit pas : les deux à la fois."""
    from oto_mcp import db
    P.gerant(m, m["marc"], ("fiches", "factures"))
    # Marc ne change que le titre : il en devient l'auteur, le contenu reste de julie.
    db.apps.update(m["app"], by=m["marc"], title="Autre titre", expected_rev=None)
    ligne = P.ligne(m)
    assert (ligne["updated_by"], ligne["edited_by"]) == (m["marc"], m["julie"])
    assert P.partager(m, m["marc"])["data"]["reason"] == "version_not_seen"
    # Julie, écrivaine du contenu, n'a pas vu le titre.
    assert P.partager(m, m["julie"])["data"]["reason"] == "version_not_seen"
    # Marc réécrit le HTML en gardant julie pour auteur : elle ne l'a pas lu.
    db.apps.update(m["app"], by=m["julie"], edited_by=m["marc"], html="<p>x</p>",
                   expected_rev=None)
    assert P.ligne(m)["updated_by"] == m["julie"]
    assert P.partager(m, m["julie"])["data"]["reason"] == "version_not_seen"


@pytest.mark.parametrize("valeur", ["lecture", "ecriture"])
def test_a10_le_partage_par_defaut_a_la_creation_prete(m, valeur):
    from oto_mcp.capabilities.orgs import partage_par_defaut
    partage_par_defaut.poser(m["org"], {"app": valeur})
    out = P.app_op(m, m["julie"], op="create", app_id=None, title="Neuve",
                   manifest=P.manifeste(m), html="<p>1</p>")
    assert out["data"]["status"] == "shared"
    assert out["app"]["acts_as"]["sub"] == m["julie"]
    m["app"] = out["app"]["id"]
    assert P.lire(m, m["marc"]) == ["fiches"]


def test_a10_sans_partage_par_defaut_la_creation_ne_prete_rien(m):
    out = P.app_op(m, m["julie"], op="create", app_id=None, title="Neuve",
                   manifest=P.manifeste(m), html="<p>1</p>")
    assert "data" not in out and "acts_as" not in out["app"]


def test_a11_donner_l_app_a_l_org_fait_tomber_le_pret_et_le_dit(m):
    P.partager(m)
    data = P.ressource(m, m["julie"], op="transfer", new_owner_org=m["org"],
                       confirm_transfer=True)["data"]
    assert (data["status"], data["reason"]) == ("hidden", "not_manager")
    assert data["can_fix"] is False and data["lender"]["sub"] == m["julie"]
    assert P.refus(P.lire, m) == "app_author_not_lending"
    # Un admin prend le relais : ici sur les seuls tableaux qu'il peut partager.
    from oto_mcp import db
    db.grant_resource("datastore_namespace", str(m["ns"]["fiches"]), "user", m["chef"],
                      role="manager", granted_by=m["julie"])
    data = P.preter(m, m["chef"])["data"]
    assert data["status"] == "partial" and P.lire(m) == ["fiches"]


def test_a11_l_admin_de_l_org_garde_son_pret(m):
    from oto_mcp import org_store
    org_store.add_org_member(m["org"], m["julie"], "org_admin")
    P.partager(m)
    data = P.ressource(m, m["julie"], op="transfer", new_owner_org=m["org"])["data"]
    assert data["status"] == "shared" and P.lire(m) == ["fiches"]


def test_un_transfert_ne_pose_pas_de_pret(m):
    from oto_mcp import org_store
    org_store.add_org_member(m["org"], m["julie"], "org_admin")
    data = P.ressource(m, m["julie"], op="transfer", new_owner_org=m["org"])["data"]
    assert (data["status"], data["reason"]) == ("hidden", "not_approved")
    assert data["can_fix"] is True and P.ligne(m)["acts_as"] is None


def test_e5_un_agent_ne_se_prete_jamais(m):
    from oto_mcp import db
    agent = db.create_trigger(m["org"], m["julie"], procedure="tri", tz="UTC", tools=[],
                              kind="webhook")["id"]
    manifest = {**P.manifeste(m), "agents": {"tri": {"id": str(agent), "run": True}}}
    m["app"] = P.creer_app(m, manifest)
    assert P.partager(m, role="editor")["data"]["status"] == "shared"
    assert P.lire(m) == ["fiches"]
    assert P.refus(P.appeler, m, m["paul"], action="agent_runs", agent="tri") \
        == "unknown_agent"
    assert P.appeler(m, m["julie"], action="agent_runs", agent="tri")


# ── B : ce qui empêche, sans jamais empêcher le partage ─────────────────────

def _partage_fait(m) -> bool:
    from oto_mcp import ownership
    return ownership.can_access(m["paul"], "app", str(m["app"]), "read")


def test_b1_un_tableau_qu_on_ne_peut_pas_partager(m):
    from oto_mcp import db
    ns = db.create_datastore("user", m["chef"], f"paie_{m['u']}", context_org_id=m["org"])
    db.grant_resource("datastore_namespace", str(ns), "user", m["julie"], role="editor",
                      granted_by=m["chef"])
    m["app"] = P.creer_app(m, P.manifeste(m, paie={"table": str(ns), "fields": ["name"]}))
    data = P.partager(m)["data"]
    assert data["status"] == "partial" and data["reason"] is None
    assert data["tables_lent"] == ["factures", "fiches"]
    assert P.caches(data) == {"paie": "cannot_share_table"} and data["can_fix"] is False
    assert P.lire(m) == ["fiches"]


def test_b2_un_tableau_sans_liste_de_champs_meme_si_un_role_en_donne_une(m):
    manifest = P.manifeste(m, factures={"table": str(m["ns"]["factures"])})
    manifest["roles"]["viewer"]["tables"]["factures"] = {"fields": ["name"]}
    m["app"] = P.creer_app(m, manifest)
    data = P.partager(m)["data"]
    assert P.caches(data) == {"factures": "no_field_list"}
    assert data["status"] == "partial" and data["can_fix"] is False


@pytest.mark.parametrize("reglage", [False, None])
def test_b3_l_org_interdit(m, reglage):
    from oto_mcp import db
    db.apps.poser_apps_act_as(m["org"], reglage)
    data = P.partager(m)["data"]
    assert (data["status"], data["reason"], data["can_fix"]) == ("hidden", "org_off", False)
    assert P.caches(data) == {"fiches": "org_off", "factures": "org_off"}
    assert _partage_fait(m) and P.ligne(m)["acts_as"] is None


def test_b3_une_org_suspendue_ne_prete_pas(m):
    """`op=act_as` y est fermé : le partage n'ouvre pas ce qu'il refuserait."""
    from oto_mcp import org_store, org_suspension
    from oto_mcp.capabilities import apps_pret
    org_store.suspend_org(m["org"], by=m["chef"], reason="test")
    org_suspension.invalider()
    try:
        assert apps_pret.au_partage(m["julie"], m["app"], ("user", m["paul"])) == "org_off"
        assert P.refus(P.preter, m, m["julie"]) == "org_suspended"
    finally:
        org_store.resume_org(m["org"])
        org_suspension.invalider()
    assert P.ligne(m)["acts_as"] is None


def test_b4_un_gerant_hors_de_l_org(m):
    from oto_mcp import db
    P.gerant(m, m["paul"], ("fiches", "factures"))
    tiers = f"tiers_{m['u']}"
    db.upsert_user(tiers, email=f"{tiers}@example.test")
    assert P.refus(P.partager, m, m["paul"], a=f"{tiers}@example.test",
                   expected_rev=P.rev(m)) == "cannot_extend_lending"
    assert db.get_resource_grant("app", str(m["app"]), "user", tiers) is None
    data = P.partager(m, m["paul"], a=f"{tiers}@example.test", lend_data=None,
                      expected_rev=P.rev(m))["data"]
    assert data["recipient_reason"] == "not_member"
    assert (data["status"], data["reason"], data["can_fix"]) \
        == ("hidden", "not_member", False)
    assert P.ligne(m)["acts_as"] is None


def test_b5_standard_exige(m, monkeypatch):
    from oto_mcp.capabilities import apps as A
    hors = P.manifeste(m)
    hors.pop("roles"), hors.pop("default_role")
    m["app"] = P.creer_app(m, hors)
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    assert P.refus(P.partager, m, role="contributor") == "app_security_standard"
    assert not _partage_fait(m)
    data = P.partager(m, role="viewer")["data"]
    assert (data["status"], data["reason"], data["can_fix"]) \
        == ("hidden", "security_standard", False)
    assert _partage_fait(m) and P.ligne(m)["acts_as"] is None
    assert P.refus(P.preter, m, m["julie"]) == "app_security_standard"


def test_b5_standard_exige_et_respecte(m, monkeypatch):
    from oto_mcp.capabilities import apps as A
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    assert P.partager(m, role="contributor")["data"]["status"] == "shared"


def test_qui_gouverne_sans_lire_ne_prete_pas_et_n_apprend_pas_les_tableaux(m):
    """Un admin plateforme gouverne l'app perso d'un membre sans la lire : `op=act_as` la
    lui refuse, partager ne lui en donne pas le moyen."""
    from oto_mcp import db, ownership
    db.set_user_role(m["chef"], "super_admin")
    assert ownership.can_govern(m["chef"], "app", str(m["app"]))
    assert not ownership.can_access(m["chef"], "app", str(m["app"]), "read")
    data = P.partager(m, m["chef"], lend_data=None, expected_rev=P.rev(m))["data"]
    assert data == {"status": "hidden", "reason": "not_manager", "lender": None,
                    "tables_lent": [], "tables_hidden": [], "can_fix": False, "people": 0,
                    "people_outside": 0, "people_outside_without": 1, "recipient_lent": False,
                    "recipient_reason": "not_manager", "ask": None}
    assert P.refus(P.preter, m, m["chef"]) == "unknown_app"
    assert P.ligne(m)["acts_as"] is None


def test_un_pret_qui_echoue_ne_casse_pas_le_partage(m, monkeypatch):
    from oto_mcp import db

    def panne(*a, **k):
        raise RuntimeError("base indisponible")
    monkeypatch.setattr(db.apps, "set_acts_as", panne)
    out = P.partager(m)
    assert out["ok"] is True and _partage_fait(m)
    assert out["data"]["status"] == "hidden"


# ── `data` sur `op=get` : aux éditeurs seuls ────────────────────────────────

def test_get_le_dit_aux_editeurs_seuls(m):
    from oto_mcp import db
    data = {**P.partager(m)["data"], "recipient_lent": None}     # dit au partage seul
    assert P.app_op(m, m["julie"], op="get")["data"] == data
    for role in ("viewer", "contributor"):
        P.partager(m, role=role)
        assert "data" not in P.app_op(m, m["paul"], op="get")
    P.partager(m, role="editor")
    assert P.app_op(m, m["paul"], op="get")["data"] == data
    cartes = P.app_op(m, m["julie"], op="list", app_id=None)["apps"]
    assert cartes and all("data" not in c for c in cartes)
    # Un tableau retiré du prêteur : dit au tableau près, sans nouveau geste.
    db.reparent_datastore(m["ns"]["factures"], "user", m["chef"])
    data = P.app_op(m, m["julie"], op="get")["data"]
    assert P.caches(data) == {"factures": "cannot_share_table"}


def test_get_d_un_brouillon_le_dit_aussi(m):
    P.app_op(m, m["julie"], op="set_drafts", enabled=True)
    P.app_op(m, m["julie"], op="update", html="<p>2</p>", expected_rev=P.rev(m))
    out = P.app_op(m, m["julie"], op="get", draft=True)
    assert out["target"] == "draft" and out["data"]["status"] == "hidden"


def test_un_autre_type_de_ressource_n_a_pas_data(m):
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    out = R._resources(P.ctx(m, m["julie"]), ResourceInputV2(
        op="share", resource_type="datastore_namespace", audience="person", role="viewer",
        resource_id=str(m["ns"]["fiches"]), email=f"{uuid.uuid4().hex[:8]}@example.test"))
    assert "data" not in out
