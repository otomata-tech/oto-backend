"""Le partage par défaut d'une org (`capabilities/orgs/partage_par_defaut.py`).

Privé par défaut, toujours : seul ce réglage, posé par un admin de l'org, ouvre d'office
un objet neuf — `{app: aucun|lecture|ecriture}`. Un agent n'en a plus (01/12/2026) : la
clé `agent` et la porte des préréglages personnels (`preset_agent`) sont refusées
nommément (`agent_default_sharing_removed`, 410), et ignorées si elles sont encore
stockées. Une autre valeur stockée illisible lève, et un membre qui n'est pas admin ne
le pose pas. La naissance d'une app sous ce réglage : `test_apps.py` ; en base :
`test_agents_org_default_db.py`.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from oto_mcp import access, detenteurs, roles
from oto_mcp.capabilities import org_console as OC
from oto_mcp.capabilities.orgs import partage_par_defaut as P
from oto_mcp.capabilities._types import AuthzDenied, RawCtx, ResolvedCtx

ORG = 7


@pytest.fixture
def stockage(monkeypatch):
    """La colonne `orgs.default_sharing` en mémoire : `{"v": stocké}`."""
    etat = {"v": None, "ecrit": 0}

    def _poser(org, valeur):
        etat["v"], etat["ecrit"] = valeur, etat["ecrit"] + 1
        return org == ORG
    monkeypatch.setattr(P.db, "partage_par_defaut_stocke",
                        lambda org: etat["v"] if org == ORG else None)
    monkeypatch.setattr(P.db, "poser_partage_par_defaut", _poser)
    return etat


def _console(op, **kw):
    return OC._org_settings(ResolvedCtx(sub="admin", org_id=ORG), OC.OrgSettingsInput(
        op=op, domain="partage_par_defaut", org_id=ORG, **kw))


def test_sans_reglage_tout_type_vaut_aucun(stockage):
    assert _console("get") == {"org_id": ORG,
                               "partage_par_defaut": {"app": "aucun"},
                               "values": {"app": ["aucun", "lecture", "ecriture"]}}
    assert P.role_a_la_naissance(ORG, "app") is None


def test_lecture_se_pose_et_aucun_le_retire(stockage):
    assert _console("set", partage={"app": "lecture"})["partage_par_defaut"] == {
        "app": "lecture"}
    assert stockage["v"] == {"app": "lecture"}
    assert P.role_a_la_naissance(ORG, "app") == "viewer"
    _console("set", partage={"app": "aucun"})
    assert stockage["v"] is None, "`aucun` partout = rien de stocké, comme avant"


def test_une_app_peut_naitre_partagee_en_ecriture(stockage):
    """Une app n'a pas d'identité à elle : chaque geste agit au nom de son lecteur,
    borné par son auteur — l'écriture d'office n'y prête l'identité de personne."""
    _console("set", partage={"app": "ecriture"})
    assert stockage["v"] == {"app": "ecriture"}
    assert P.role_a_la_naissance(ORG, "app") == "editor"


@pytest.mark.parametrize("partage,statut,code", [
    ({"agent": "lecture"}, 410, "agent_default_sharing_removed"),
    ({"agent": "aucun", "app": "lecture"}, 410, "agent_default_sharing_removed"),
    ({"preset_agent": "refuse"}, 410, "agent_default_sharing_removed"),
    ({"tableau": "lecture"}, 400, "unknown_type"),
    ({"app": "tous"}, 400, "invalid_default_sharing"),
    ({}, 400, "missing_default_sharing"),
    (None, 400, "missing_default_sharing"),
])
def test_set_refuse_avant_toute_ecriture(stockage, partage, statut, code):
    with pytest.raises(AuthzDenied) as e:
        _console("set", partage=partage)
    assert (e.value.status, e.value.code) == (statut, code)
    assert stockage["ecrit"] == 0, "rien n'est écrit sur un refus"


def test_la_cle_d_agent_retiree_est_declaree_au_contrat():
    from oto_mcp.capabilities import org_console
    cap = next(c for c in org_console.CAPABILITIES if c.key == "org.settings.console")
    assert ("agent_default_sharing_removed", 410) in {(e.code, e.status) for e in cap.errors}


@pytest.mark.parametrize("stocke,lu", [
    ({"agent": "lecture"}, {"app": "aucun"}),
    ({"preset_agent": "refuse"}, {"app": "aucun"}),
    ({"agent": "lecture", "preset_agent": "refuse", "app": "lecture"}, {"app": "lecture"}),
])
def test_une_cle_d_agent_encore_stockee_est_ignoree_et_ne_bloque_pas_l_org(
        stockage, stocke, lu):
    """L'ancien code a pu reposer la clé `agent` entre la révision et la montée : elle ne
    règle plus rien. La lire n'est pas un refus (ni la console, ni la naissance d'une
    app), et la prochaine pose la fait disparaître."""
    stockage["v"] = stocke
    assert _console("get")["partage_par_defaut"] == lu
    assert P.role_a_la_naissance(ORG, "app") == P.ROLES.get(lu["app"])
    _console("set", partage={"app": "ecriture"})
    assert stockage["v"] == {"app": "ecriture"}, "la clé retirée part à la pose suivante"


@pytest.mark.parametrize("stocke", [{"app": "tous"}, {"tableau": "lecture"}, ["app"],
                                    "lecture", 3])
def test_une_valeur_stockee_illisible_leve_sans_repli(stockage, stocke):
    """Hors des clés d'agent retirées, une valeur stockée qu'on ne sait pas lire lève."""
    stockage["v"] = stocke
    for geste in (lambda: _console("get"), lambda: P.role_a_la_naissance(ORG, "app")):
        with pytest.raises(AuthzDenied) as e:
            geste()
        assert (e.value.status, e.value.code) == (409, "default_sharing_unreadable")


# ── qui le pose : l'admin de l'org, et lui seul ──────────────────────────────

@pytest.fixture
def membre_seul(monkeypatch):
    monkeypatch.setattr(access, "current_org", lambda sub: ORG)
    monkeypatch.setattr(access, "get_user_role", lambda sub: "member")
    monkeypatch.setattr(access, "is_platform_operator", lambda sub: False)
    monkeypatch.setattr(access, "is_super_admin", lambda sub: False)
    monkeypatch.setattr(roles, "is_org_admin", lambda sub, org: sub == "admin")
    monkeypatch.setattr(roles, "is_org_member", lambda sub, org: org == ORG)
    # Le refus nomme les admins de l'org : ce banc n'a pas de base.
    monkeypatch.setattr(detenteurs, "admins_de_l_org", lambda sub, org: [])


def _autz(sub, op):
    cap = next(c for c in OC.CAPABILITIES if c.key == "org.settings.console")
    return cap.authz(RawCtx(sub=sub), SimpleNamespace(
        op=op, domain="partage_par_defaut", org_id=ORG))


def test_un_membre_lit_le_reglage_mais_ne_le_pose_pas(membre_seul):
    assert _autz("membre", "get").org_id == ORG
    with pytest.raises(AuthzDenied) as e:
        _autz("membre", "set")
    assert e.value.status == 403
    assert _autz("admin", "set").org_id == ORG
