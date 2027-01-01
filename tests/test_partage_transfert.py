"""Un projet publié qui change de propriétaire n'est plus publié.

Sur une vraie base, par le chemin servi (autz déclarée puis handler) et par l'aiguillage
des sous-domaines (`subdomain_project.HostDispatch`).
"""
from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from oto_mcp import config, db, group_store, org_store
from oto_mcp import subdomain_project as sp
from oto_mcp.capabilities import resources as R
from oto_mcp.capabilities import resources_v2 as R2
from oto_mcp.capabilities._authz import RESOURCE_GOVERN
from oto_mcp.capabilities._types import AuthzDenied, RawCtx
from oto_mcp.capabilities.registry import CAPABILITIES

pytestmark = pytest.mark.usefixtures("sans_mode_en_pause", "session_de_personne")

SUB, TIERS = "u-transfert-p", "u-transfert-t"
SLUG = "banc-transfert"
MODES = pytest.mark.parametrize("mode", ["secret", "anonymous", "org"])


@pytest.fixture(scope="module")
def monde(live):
    for sub in (SUB, TIERS):
        db.upsert_user(sub, email=f"{sub}@exemple.test", name=sub)
    depart = org_store.create_org("Départ", created_by=SUB)
    arrivee = org_store.create_org("Arrivée", created_by=SUB)
    for org in (depart, arrivee):
        org_store.add_org_member(org, SUB, "org_admin")
    return {"depart": depart, "arrivee": arrivee,
            "equipe": group_store.create_group(depart, "Équipe", created_by=SUB)}


def _projet(owner_type, owner_id, mode="anonymous", **kw) -> int:
    pid = int(db.create_project(owner_type, str(owner_id), "Projet", created_by=SUB, **kw))
    if mode:
        _publier(pid, mode)
    return pid


def _publier(pid, mode):
    secret = mode == "secret"
    db.set_project_mcp_publication(pid, slug=f"{SLUG}-{pid}", access=mode,
                                   tools=["lemlist_campaign"], expose_datastore=secret,
                                   expose_datastore_write=secret, expose_docs=secret)


def _ressource(pid, op="transfer", module=R, **args):
    entree = {R: R.ResourceInput, R2: R2.ResourceInputV2}[module]
    inp = entree(op=op, resource_type="project", resource_id=str(pid), **args)
    ctx = replace(RESOURCE_GOVERN()(RawCtx(sub=SUB), inp), channel="rest")
    return R._resources(ctx, inp)


def _publication(pid) -> dict:
    row = db.get_project_by_id(pid)
    return {k: row[k] for k in ("mcp_slug", "mcp_access", "mcp_tools", "mcp_expose_datastore",
                                "mcp_expose_datastore_write", "mcp_expose_docs")}


def _coupee(pid, mode) -> dict:
    return {"mcp_slug": None if mode == "secret" else f"{SLUG}-{pid}", "mcp_access": "off",
            "mcp_tools": [], "mcp_expose_datastore": False,
            "mcp_expose_datastore_write": False, "mcp_expose_docs": False}


def _appeler(pid) -> dict:
    """Une requête sans compte sur l'adresse du projet : le refus rendu, ou l'organisation
    au nom de laquelle elle est servie."""
    vu: dict = {}

    async def servie(scope, receive, send):
        vu["org"] = sp.current_anon_org()

    async def _send(message):
        if message["type"] == "http.response.start":
            vu["status"] = message["status"]

    async def _aller():
        hote = f"{SLUG}-{pid}.mcp.{config.project_domain()}".encode()
        await sp.HostDispatch(servie, servie)(
            {"type": "http", "method": "POST", "path": "/", "query_string": b"",
             "headers": [(b"host", hote)], "client": ("192.0.2.1", 1)}, None, _send)
    asyncio.run(_aller())
    return vu


# ── L'adresse ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("module", [R, R2], ids=["v1", "v2"])
def test_l_adresse_n_est_plus_servie(monde, module):
    pid = _projet("org", monde["depart"])
    assert _appeler(pid) == {"org": monde["depart"]}
    _ressource(pid, module=module, new_owner_org=monde["arrivee"])
    assert _appeler(pid) == {"status": 404}


def test_republie_par_l_arrivee_elle_sert_sous_elle(monde):
    pid = _projet("org", monde["depart"])
    _ressource(pid, new_owner_org=monde["arrivee"])
    _publier(pid, "anonymous")
    assert _appeler(pid) == {"org": monde["arrivee"]}


# ── Tout changement de propriétaire, dans tous les modes ─────────────────────

def _vers(monde, cible):
    return {"org": {"new_owner_org": monde["arrivee"]},
            "equipe": {"new_owner_group": monde["equipe"]},
            "org-parente": {"new_owner_org": monde["depart"]},
            "personne": {"new_owner_email": f"{TIERS}@exemple.test",
                         "confirm_transfer": True}}[cible]


@MODES
@pytest.mark.parametrize("de,cible", [("org", "org"), ("org", "equipe"), ("org", "personne"),
                                      ("equipe", "org-parente"), ("equipe", "org"),
                                      ("personne", "org"), ("personne", "personne")])
def test_changer_de_proprietaire_retire_la_publication(monde, mode, de, cible):
    pid = _projet(*{"org": ("org", monde["depart"]), "equipe": ("group", monde["equipe"]),
                    "personne": ("user", SUB)}[de], mode,
                  **({"context_org_id": monde["depart"]} if de == "personne" else {}))
    assert db.get_project_by_mcp_slug(f"{SLUG}-{pid}")
    out = _ressource(pid, **_vers(monde, cible))
    assert out["unpublished"] is True and "tableau de bord" in out["publication_note"]
    assert _publication(pid) == _coupee(pid, mode)
    assert db.get_project_by_mcp_slug(f"{SLUG}-{pid}") is None
    assert [a["action"] for a in db.list_project_activity(pid)].count(
        "project.unpublish_mcp") == 1


@MODES
def test_transferer_au_proprietaire_en_place_ne_retire_rien(monde, mode):
    pid = _projet("org", monde["depart"], mode)
    avant = _publication(pid)
    out = _ressource(pid, new_owner_org=monde["depart"])
    assert _publication(pid) == avant
    assert "unpublished" not in out and "publication_note" not in out


def test_un_projet_non_publie_se_transfere_sans_en_parler(monde):
    pid = _projet("org", monde["depart"], None)
    assert "transfer_notice" not in _ressource(pid, op="get")
    out = _ressource(pid, new_owner_org=monde["arrivee"])
    assert out == {"ok": True, "resource_id": str(pid), "new_owner": "Arrivée"}
    assert db.get_project_by_id(pid)["owner_id"] == str(monde["arrivee"])


@MODES
def test_un_transfert_qui_echoue_ne_retire_rien(monde, mode):
    """Une seule transaction : le propriétaire et la publication, ou ni l'un ni l'autre."""
    pid = _projet("org", monde["depart"], mode)
    avant = _publication(pid)
    with pytest.raises(RuntimeError), db.transaction_d_ecriture():
        assert db.reparent_project(pid, "org", str(monde["arrivee"])) is True
        raise RuntimeError
    assert _publication(pid) == avant
    assert db.get_project_by_id(pid)["owner_id"] == str(monde["depart"])


# ── Dit avant l'accord ───────────────────────────────────────────────────────

@MODES
def test_la_fiche_et_la_demande_de_confirmation_le_disent(monde, mode):
    pid = _projet("org", monde["depart"], mode)
    avis = _ressource(pid, op="get")["transfer_notice"]
    assert "arrête sa publication" in avis
    with pytest.raises(AuthzDenied) as e:
        _ressource(pid, new_owner_email=f"{TIERS}@exemple.test")
    assert e.value.code == "confirm_loss_of_control" and avis in e.value.message
    assert _publication(pid)["mcp_access"] == mode


@pytest.mark.parametrize("cle", ["resources.govern", "resources.govern.v2"])
def test_la_description_le_dit(cle):
    cap = next(c for c in CAPABILITIES if c.key == cle)
    assert "STOPS its publication" in cap.description


def test_les_formes_servies_portent_les_champs():
    from oto_mcp.capabilities.resources_contract import (ProjectResourceDetail,
                                                         ResourceTransferred)
    assert {"unpublished", "publication_note"} <= set(ResourceTransferred.model_fields)
    assert "transfer_notice" in ProjectResourceDetail.model_fields


# ── La fusion de deux comptes n'est pas un changement de propriétaire ────────

def test_fusionner_deux_comptes_garde_la_publication(monde):
    """La même personne, sous un autre identifiant."""
    ancien, neuf = "u-transfert-ancien", "u-transfert-neuf"
    for sub in (ancien, neuf):
        db.upsert_user(sub, email=f"{sub}@exemple.test", name=sub)
    pid = _projet("user", ancien, context_org_id=monde["depart"])
    db.migrate_sub(ancien, neuf)
    row = db.get_project_by_id(pid)
    assert (row["owner_id"], row["mcp_access"]) == (neuf, "anonymous")
