"""Partager une app qui prête déjà, ou dont le prêt est coupé, suspendu ou perdu ; ce que
deviennent les données ensuite ; et les courses entre le partage et une écriture
(`capabilities/apps_pret.py`, `db.apps.set_acts_as`), contre un PostgreSQL réel. Le
premier partage et ses empêchements : `test_apps_partage_prete_db.py`."""
from __future__ import annotations

import threading
import time

import pytest

import _apps_partage as P

TOUS = ("fiches", "factures")


@pytest.fixture
def m(live, monkeypatch):
    return P.creer_monde(monkeypatch)


def _editer(m, sub, **kw):
    from oto_mcp import db
    db.apps.update(m["app"], by=sub, **(kw or {"html": "<p>v2</p>"}))


# ── 409 already_lent : un prêt vivant ne se remplace pas ────────────────────

def test_un_pret_vivant_ne_se_remplace_pas(m):
    P.partager(m)
    P.gerant(m, m["marc"], TOUS)
    assert P.refus(P.preter, m, m["marc"]) == "already_lent"
    data = P.partager(m, m["marc"], expected_rev=P.rev(m))["data"]
    assert data["status"] == "shared" and data["lender"]["sub"] == m["julie"]
    # La personne qui prête, elle, prête à nouveau.
    assert P.preter(m, m["julie"])["data"]["status"] == "shared"


def test_un_pret_suspendu_ne_se_renouvelle_que_d_un_geste_explicite(m):
    P.partager(m)
    P.gerant(m, m["marc"], TOUS)
    _editer(m, m["marc"])
    # Ni celui qui a écrit la version, ni la personne qui prête : partager n'approuve pas.
    for sub in (m["marc"], m["julie"]):
        data = P.partager(m, sub, expected_rev=P.rev(m))["data"]
        assert (data["status"], data["reason"]) == ("hidden", "not_approved")
        assert set(P.caches(data).values()) == {"not_approved"}
        assert data["can_fix"] is True and data["lender"]["current"] is False
    assert P.refus(P.lire, m) == "app_author_not_lending"
    # Suspendu, un autre gérant peut le remplacer, comme avant.
    data = P.preter(m, m["marc"])["data"]
    assert data["status"] == "shared" and data["lender"]["sub"] == m["marc"]
    assert P.lire(m) == ["fiches"]


def _sort_de_l_org(m):
    from oto_mcp import org_store
    org_store.remove_org_member(m["org"], m["julie"])


def _ne_gere_plus(m):
    from oto_mcp import db
    db.apps.reparent(m["app"], "org", str(m["org"]))


@pytest.mark.parametrize("perdre, raison", [(_sort_de_l_org, "not_member"),
                                            (_ne_gere_plus, "not_manager")])
@pytest.mark.parametrize("suspendu", [False, True])
def test_d6_un_pret_mort_se_reprend_par_un_partage_ou_d_un_geste(m, perdre, raison,
                                                                 suspendu):
    P.partager(m)
    P.gerant(m, m["marc"], TOUS)
    if suspendu:
        _editer(m, m["marc"])
    perdre(m)
    assert P.refus(P.lire, m) == "app_author_not_lending"
    data = P.app_op(m, m["marc"], op="get")["data"]
    assert data["status"] == "hidden" and data["can_fix"] is True
    if not suspendu:
        assert data["reason"] == raison
        # Sans avoir lu la version, le partage ne reprend rien.
        assert P.partager(m, m["marc"])["data"]["reason"] == "version_not_seen"
    data = P.partager(m, m["marc"], expected_rev=P.rev(m))["data"]
    assert data["lender"]["sub"] == m["marc"] and data["status"] != "hidden"
    assert P.ligne(m)["acts_as_current"] is True


def test_un_pret_mort_se_remplace_d_un_geste_explicite(m):
    P.partager(m)
    P.gerant(m, m["marc"], TOUS)
    _sort_de_l_org(m)
    assert P.preter(m, m["marc"])["data"]["lender"]["sub"] == m["marc"]


# ── La coupure volontaire ───────────────────────────────────────────────────

def test_d8_coupe_puis_partage_reste_coupe(m):
    P.partager(m)
    P.preter(m, m["julie"], enabled=False)
    assert P.refus(P.lire, m) == "app_author_not_lending"
    data = P.partager(m, role="contributor")["data"]
    assert (data["status"], data["reason"], data["can_fix"]) == ("hidden", "turned_off", True)
    assert P.ligne(m)["acts_as"] is None
    # Seul un geste explicite le rallume, et lève la coupure.
    assert P.preter(m, m["julie"])["data"]["status"] == "shared"
    assert P.ligne(m)["acts_as_off"] is False and P.lire(m) == ["fiches"]


def test_couper_sans_pret_en_place_se_retient_aussi(m):
    P.preter(m, m["julie"], enabled=False)
    assert P.ligne(m)["acts_as_off"] is True
    assert P.partager(m)["data"]["reason"] == "turned_off"
    P.gerant(m, m["marc"], TOUS)
    data = P.partager(m, m["marc"], expected_rev=P.rev(m))["data"]
    assert data["reason"] == "turned_off" and P.ligne(m)["acts_as"] is None


def test_couper_reste_a_qui_le_pouvait(m):
    P.partager(m, role="editor")
    assert P.refus(P.preter, m, m["paul"], enabled=False) == "forbidden"
    assert P.ligne(m)["acts_as_off"] is not True and P.lire(m) == ["fiches"]


def test_une_ecriture_ne_leve_pas_la_coupure(m):
    P.preter(m, m["julie"], enabled=False)
    _editer(m, m["julie"])
    assert P.partager(m)["data"]["reason"] == "turned_off"


# ── D : ce que deviennent les données ensuite ───────────────────────────────

def test_d1_de_utiliser_a_voir(m):
    P.partager(m, role="contributor")
    P.app_op(m, m["julie"], op="set_role", role="member", principal_type="user",
             principal_id=m["paul"])
    P.partager(m, role="viewer")
    assert P.lire(m) == ["fiches"] and P.refus(P.ecrire, m) == "app_view_only"


def test_d2_d3_partage_retire_ou_echu_puis_refait(m):
    from oto_mcp import db
    P.partager(m)
    P.ressource(m, m["julie"], op="unshare", audience="person",
                email=f"{m['paul']}@example.test")
    assert P.refus(P.lire, m) == "unknown_app"
    assert P.partager(m, ttl_days=1)["data"]["status"] == "shared"
    assert P.lire(m) == ["fiches"]
    with db._connect() as c:
        c.execute("UPDATE resource_grants SET expires_at = NOW() - interval '1 day' "
                  "WHERE resource_type = 'app' AND resource_id = %s", (str(m["app"]),))
    assert P.refus(P.lire, m) == "unknown_app"
    assert P.partager(m)["data"]["status"] == "shared" and P.lire(m) == ["fiches"]


def test_d4_un_autre_gerant_partage_le_meme_pret_couvre(m):
    P.partager(m, a=f"{m['chef']}@example.test")
    P.gerant(m, m["marc"], TOUS)     # il reçoit le prêt, et peut partager chaque tableau
    data = P.partager(m, m["marc"])["data"]
    assert data["status"] == "shared" and data["lender"]["sub"] == m["julie"]
    assert P.lire(m) == ["fiches"]


def test_d5_le_preteur_perd_un_tableau(m):
    from oto_mcp import db
    P.partager(m)
    db.reparent_datastore(m["ns"]["fiches"], "user", m["chef"])
    # L'auteur (la même personne) le perd aussi : la garde de l'auteur ferme d'abord.
    assert P.refus(P.lire, m) == "app_author_lost_access"
    assert P.lire(m, table="factures") == ["factures"]
    data = P.app_op(m, m["julie"], op="get")["data"]
    assert P.caches(data) == {"fiches": "cannot_share_table"}


def test_d7_l_org_coupe_puis_rallume(m):
    from oto_mcp import db
    P.partager(m)
    db.apps.poser_apps_act_as(m["org"], False)
    assert P.refus(P.lire, m) == "app_author_not_lending"
    data = P.app_op(m, m["julie"], op="get")["data"]
    assert (data["reason"], data["can_fix"]) == ("org_off", False)
    db.apps.poser_apps_act_as(m["org"], True)
    assert P.lire(m) == ["fiches"]


def test_d10_archiver_puis_desarchiver(m):
    P.partager(m)
    P.app_op(m, m["julie"], op="archive")
    P.app_op(m, m["julie"], op="unarchive")
    assert P.lire(m) == ["fiches"]


# ── `can_fix` dit exactement ce que ferait `op=act_as` ──────────────────────

def _rien(m):
    P.gerant(m, m["marc"], TOUS)


def _un_seul_tableau(m):
    P.gerant(m, m["marc"], ("fiches",))


def _aucun_tableau(m):
    P.gerant(m, m["marc"])


def _simple_editeur(m):
    from oto_mcp import db
    db.grant_resource("app", str(m["app"]), "user", m["marc"], role="editor",
                      granted_by=m["julie"])


def _vivant(m):
    _rien(m)
    P.partager(m)


def _vivant_partiel(m):
    """Le prêteur ne peut pas partager `factures` ; marc, si — mais le prêt est vivant."""
    from oto_mcp import db
    _rien(m)
    db.reparent_datastore(m["ns"]["factures"], "user", m["chef"])
    P.partager(m)


def _suspendu(m):
    _vivant(m)
    _editer(m, m["marc"])


def _perdu(m):
    _vivant(m)
    _ne_gere_plus(m)


def _coupe(m):
    _rien(m)
    P.preter(m, m["julie"], enabled=False)


def _org_off(m):
    from oto_mcp import db
    _rien(m)
    db.apps.poser_apps_act_as(m["org"], False)


@pytest.mark.parametrize("qui", ["julie", "marc"])
@pytest.mark.parametrize("etat", [_rien, _un_seul_tableau, _aucun_tableau,
                                  _simple_editeur, _vivant, _vivant_partiel, _suspendu,
                                  _perdu, _coupe, _org_off])
def test_can_fix_egale_ce_que_ferait_act_as(m, etat, qui):
    from oto_mcp.capabilities._types import AuthzDenied
    etat(m)
    avant = P.app_op(m, m[qui], op="get")["data"]
    try:
        apres = P.preter(m, m[qui])["data"]
    except AuthzDenied:
        gagne = False
    else:
        gagne = bool(set(apres["tables_lent"]) - set(avant["tables_lent"]))
    assert avant["can_fix"] is gagne


# ── Courses : jamais un prêt sur une version que personne n'a lue ───────────

def _juste_avant_d_ecrire(monkeypatch, geste):
    """`geste` se joue entre le jugement du prêt et son écriture, une fois."""
    from oto_mcp import db
    vrai, reste = db.apps.set_acts_as, [geste]

    def ecrire(*a, **k):
        if reste:
            reste.pop()()
        return vrai(*a, **k)
    monkeypatch.setattr(db.apps, "set_acts_as", ecrire)


def test_b6_l_app_change_pendant_le_partage(m, monkeypatch):
    P.gerant(m, m["marc"], TOUS)
    _juste_avant_d_ecrire(monkeypatch, lambda: _editer(m, m["marc"]))
    data = P.partager(m, expected_rev=P.rev(m))["data"]
    assert (data["status"], data["reason"]) == ("hidden", "version_not_seen")
    assert P.ligne(m)["acts_as"] is None and P.refus(P.lire, m) == "app_author_not_lending"


def test_le_partage_d_abord_puis_l_ecriture_suspend(m):
    P.gerant(m, m["marc"], TOUS)
    P.partager(m)
    _editer(m, m["marc"])
    ligne = P.ligne(m)
    assert ligne["acts_as"] == m["julie"] and ligne["acts_as_current"] is not True
    assert P.refus(P.lire, m) == "app_author_not_lending"


def test_l_ecriture_tient_la_ligne_le_partage_l_attend_et_ne_prete_pas(m):
    """L'autre ordre, sur de vraies transactions : l'écriture de marc a verrouillé la
    ligne et n'est pas validée ; julie juge l'ancienne version, attend la ligne, puis
    trouve la nouvelle."""
    from oto_mcp import db
    from oto_mcp.capabilities import apps_pret
    rendu: list = []
    t = threading.Thread(target=lambda: rendu.append(
        apps_pret.au_partage(m["julie"], m["app"], ("user", m["paul"]), P.rev(m))))
    with db._connect() as c:
        c.execute("UPDATE apps SET html = '<p>v2</p>', updated_by = %s, edited_by = %s "
                  "WHERE id = %s", (m["marc"], m["marc"], m["app"]))
        t.start()
        fin = time.monotonic() + 20
        while True:
            with db._connect() as c2:
                if c2.execute("SELECT 1 FROM pg_stat_activity WHERE datname = "
                              "current_database() AND wait_event_type = 'Lock' "
                              "AND query LIKE '%%FROM apps%%FOR UPDATE%%'").fetchone():
                    break
            assert time.monotonic() < fin and t.is_alive(), "le partage n'attend pas"
            time.sleep(0.02)
    t.join(20)
    assert rendu == ["version_not_seen"] and P.ligne(m)["acts_as"] is None


def test_coupe_pendant_le_partage(m, monkeypatch):
    from oto_mcp import db
    vrai = db.apps.set_acts_as
    _juste_avant_d_ecrire(monkeypatch, lambda: vrai(m["app"], None))
    assert P.partager(m)["data"]["reason"] == "turned_off"
    assert P.ligne(m)["acts_as"] is None


def test_un_autre_prete_pendant_le_partage(m, monkeypatch):
    from oto_mcp import db
    P.gerant(m, m["marc"], TOUS)
    vrai = db.apps.set_acts_as
    _juste_avant_d_ecrire(monkeypatch, lambda: vrai(m["app"], m["marc"]))
    assert P.partager(m)["data"]["lender"]["sub"] == m["marc"]


def test_un_autre_prete_pendant_act_as(m, monkeypatch):
    from oto_mcp import db
    P.gerant(m, m["marc"], TOUS)
    vrai = db.apps.set_acts_as
    _juste_avant_d_ecrire(monkeypatch, lambda: vrai(m["app"], m["marc"]))
    assert P.refus(P.preter, m, m["julie"]) == "conflict"
    assert P.ligne(m)["acts_as"] == m["marc"]


def test_l_app_cedee_pendant_le_partage(m, monkeypatch):
    _juste_avant_d_ecrire(monkeypatch, lambda: _ne_gere_plus(m))
    assert P.partager(m)["data"]["reason"] == "not_manager"
    assert P.ligne(m)["acts_as"] is None


def test_une_app_qui_bouge_sans_cesse_n_est_pas_pretee(m, monkeypatch):
    from oto_mcp import db

    def bouge(*a, **k):
        raise db.apps.PretChange()
    monkeypatch.setattr(db.apps, "set_acts_as", bouge)
    assert P.partager(m)["data"]["reason"] == "version_not_seen"


def test_l_app_tenue_par_un_autre_geste_n_est_pas_pretee(m, monkeypatch):
    """Le verrou perdu ou occupé (409 `conflict`) après le partage écrit."""
    from oto_mcp.capabilities import apps_verrou
    from oto_mcp.capabilities._types import AuthzDenied

    def perdu():
        raise AuthzDenied(409, "conflict", "occupée")
    monkeypatch.setattr(apps_verrou, "confirmer", perdu)
    out = P.partager(m, role="viewer")
    assert out["ok"] is True and out["data"]["reason"] == "version_not_seen"
    assert P.ligne(m)["acts_as"] is None


@pytest.mark.parametrize("colonne, valeur", [
    ("title", "Autre"), ("updated_by", "autre"), ("edited_by", "autre"),
    ("acts_as_off", True), ("owner_type", "org"), ("owner_id", "autre"),
    ("context_org_id", None)])
def test_chaque_fait_de_la_ligne_est_relu_sous_son_verrou(m, colonne, valeur):
    from oto_mcp import db
    juge = P.ligne(m)
    with db._connect() as c:
        c.execute(f"UPDATE apps SET {colonne} = %s WHERE id = %s", (valeur, m["app"]))
    with pytest.raises(db.apps.PretChange):
        db.apps.set_acts_as(m["app"], m["julie"], juge=juge)
    assert P.ligne(m)["acts_as_current"] is not True


def test_le_preteur_change_sous_le_verrou_meme_si_les_deux_prets_valent(m):
    from oto_mcp import db
    db.apps.set_acts_as(m["app"], m["marc"])
    juge = P.ligne(m)
    db.apps.set_acts_as(m["app"], m["chef"])
    with pytest.raises(db.apps.PretChange):
        db.apps.set_acts_as(m["app"], m["julie"], juge=juge)
    assert P.ligne(m)["acts_as"] == m["chef"]
