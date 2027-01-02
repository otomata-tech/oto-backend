"""À QUI une app partagée montre ses données (`capabilities/apps_pret.py`, `docs/apps.md`
§ Partager prête les données) : hors de l'organisation, en approuvant une demande et sous
un jeton, jamais sans le geste ; et au seul destinataire du partage. Contre un PostgreSQL
réel."""
from __future__ import annotations

import types

import pytest

import _apps_partage as P

SANS = "app_author_not_lending"


@pytest.fixture
def m(live, monkeypatch):
    return P.creer_monde(monkeypatch)


@pytest.fixture
def jeton(monkeypatch):
    """L'appel est porté par un jeton `oto_` au bord MCP."""
    import fastmcp.server.dependencies as deps
    monkeypatch.setattr(deps, "get_access_token", lambda: types.SimpleNamespace(
        client_id="oto_api_token", claims={"token_id": 7, "token_kind": "user"}))


def _dit(data):
    return data["status"], data["recipient_lent"], data["recipient_reason"]


def _nouveau(m, nom, org=None):
    from oto_mcp import db, org_store
    sub = f"{nom}_{m['u']}"
    db.upsert_user(sub, email=f"{sub}@example.test")
    if org:
        org_store.add_org_member(org, sub, "org_member")
    return sub


@pytest.mark.parametrize("cible", ["personne", "org", "adresse"])
def test_hors_de_l_organisation_rien_ne_part_sans_le_geste(m, cible):
    from oto_mcp import partage_en_attente
    adresse = f"futur_{m['u']}@example.test"
    a = {"personne": {"lend_data": None}, "org": {"org_id": m["autre"]},
         "adresse": {"a": adresse, "lend_data": None}}[cible]
    out = P.partager(m, **a)
    assert _dit(out["data"]) == ("hidden", False, "outside_org")
    assert out["data"]["reason"] == "outside_org" and P.ligne(m)["acts_as"] is None
    lecteur = m["paul"]
    if cible == "adresse":
        lecteur = _nouveau(m, "futur")
        partage_en_attente.honorer_au_signup(lecteur, adresse)
    # L'app est bien partagée, et un prêt fait ensuite à un collègue ne l'y fait pas entrer.
    assert P.refus(P.lire, m, lecteur) == SANS
    assert P.partager(m, a=f"{m['marc']}@example.test", lend_data=None)["data"][
        "recipient_lent"] is True
    assert P.lire(m, m["marc"]) == ["fiches"] and P.refus(P.lire, m, lecteur) == SANS
    # Le geste, ensuite, les lui donne.
    if cible == "org":
        P.partager(m, org_id=m["autre"], lend_data=True)
    else:
        P.partager(m, a=f"{lecteur}@example.test")
    assert P.lire(m, lecteur) == ["fiches"]


def test_le_partage_en_attente_porte_le_geste_jusqu_a_l_inscription(m):
    from oto_mcp import partage_en_attente
    adresse = f"futur_{m['u']}@example.test"
    P.partager(m, a=adresse, lend_data=None)
    data = P.partager(m, a=adresse, lend_data=True)["data"]     # le même, déjà en attente
    assert _dit(data) == ("shared", True, None)
    # Le repartager sans rien dire ne lui retire pas ce qu'il portait.
    assert P.partager(m, a=adresse, lend_data=None)["data"]["recipient_lent"] is True
    futur = _nouveau(m, "futur")
    partage_en_attente.honorer_au_signup(futur, adresse)
    assert P.lire(m, futur) == ["fiches"]


def test_un_partage_en_attente_sans_les_donnees_ne_recoit_pas_le_pret_deja_en_place(m):
    from oto_mcp import partage_en_attente
    P.partager(m)                                               # l'app prête déjà
    adresse = f"futur_{m['u']}@example.test"
    data = P.partager(m, a=adresse, lend_data=None)["data"]
    assert (data["recipient_lent"], data["recipient_reason"]) == (False, "outside_org")
    futur = _nouveau(m, "futur")
    partage_en_attente.honorer_au_signup(futur, adresse)
    assert P.refus(P.lire, m, futur) == SANS and P.lire(m) == ["fiches"]


def test_lend_data_faux_partage_sans_les_donnees_meme_dans_l_organisation(m):
    data = P.partager(m, a=f"{m['marc']}@example.test", lend_data=False)["data"]
    assert _dit(data) == ("hidden", False, "not_asked")
    assert P.refus(P.lire, m, m["marc"]) == SANS


def test_changer_le_role_d_un_partage_garde_ce_qu_il_montrait(m):
    P.partager(m)
    data = P.partager(m, role="editor", lend_data=None)["data"]
    assert data["recipient_lent"] is True and P.lire(m) == ["fiches"]


def test_lend_data_ne_vaut_que_pour_une_app(m):
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    with pytest.raises(Exception) as e:
        R._resources(P.ctx(m, m["julie"]), ResourceInputV2(
            resource_type="datastore_namespace", resource_id=str(m["ns"]["fiches"]),
            op="share", audience="person", email=f"{m['marc']}@example.test",
            role="viewer", lend_data=True))
    assert e.value.code == "lend_data_app_share_only"


# ── Le prêt posé par un partage ne sert que son destinataire ────────────────

def test_repartager_ne_donne_les_donnees_qu_a_la_personne_ajoutee(m):
    zoe = _nouveau(m, "zoe", m["org"])
    P.partager(m, a=f"{m['marc']}@example.test", lend_data=False)
    data = P.partager(m, a=f"{zoe}@example.test", lend_data=None)["data"]
    assert (data["people"], data["people_outside"]) == (1, 0)
    assert P.lire(m, zoe) == ["fiches"] and P.refus(P.lire, m, m["marc"]) == SANS
    data = P.partager(m)["data"]                # paul, hors de l'organisation, sur demande
    assert (data["people"], data["people_outside"]) == (2, 1)
    assert P.refus(P.lire, m, m["marc"]) == SANS
    # `act_as`, lui, sert tous ceux à qui l'app est partagée, et le compte le dit.
    P.preter(m, m["julie"], False)
    data = P.preter(m, m["julie"])["data"]
    assert (data["people"], data["people_outside"]) == (3, 1)
    assert P.lire(m, m["marc"]) == ["fiches"]


def test_un_partage_d_avant_la_colonne_garde_ce_qu_il_montrait(m):
    from oto_mcp import db
    P.partager(m)
    with db._connect() as c:
        c.execute("UPDATE resource_grants SET app_sans_pret = NULL WHERE resource_type = 'app' "
                  "AND resource_id = %s", (str(m["app"]),))
    assert P.lire(m) == ["fiches"]
    P.partager(m, a=f"{m['marc']}@example.test", lend_data=None)
    assert P.lire(m) == ["fiches"]


def test_qui_possede_l_app_recoit_toujours_le_pret_et_il_est_compte(m):
    """Le modèle ne marque que des partages : une org propriétaire n'en a pas."""
    from oto_mcp import org_store
    org_store.add_org_member(m["org"], m["julie"], "org_admin")
    P.ressource(m, m["julie"], op="transfer", new_owner_org=m["org"])
    data = P.partager(m)["data"]
    assert P.lire(m, m["marc"]) == ["fiches"]
    assert (data["people"], data["people_outside"]) == (3, 1)   # chef, marc, paul


# ── Approuver une demande ───────────────────────────────────────────────────

def test_une_app_ne_se_demande_pas_donc_approuver_ne_prete_rien():
    """Ajouter `app` ici ferait prêter l'accès de qui approuve sans qu'il le dise :
    l'approbation doit alors passer `lend_data=False`, sauf geste explicite."""
    from oto_mcp.capabilities import demandes_acces as D
    with pytest.raises(ValueError, match="resource_type"):
        D.CreateRequestInput(kind="resource_access", resource_type="app", resource_id="1")


# ── Un jeton ne prête par aucune voie ───────────────────────────────────────

def test_sous_un_jeton_le_partage_passe_sans_preter(m, jeton):
    data = P.partager(m, a=f"{m['marc']}@example.test", lend_data=None)["data"]
    assert _dit(data) == ("hidden", False, "session_required")
    assert data["can_fix"] is False and P.ligne(m)["acts_as"] is None


def test_sous_un_jeton_demander_le_pret_est_refuse_avant_d_ecrire(m, jeton):
    from oto_mcp import ownership
    assert P.refus(P.partager, m) == "api_token_forbidden"
    assert not ownership.can_access(m["paul"], "app", str(m["app"]), "read")
    assert P.refus(P.preter, m, m["julie"]) == "api_token_forbidden"


def test_sous_un_jeton_la_creation_partagee_par_defaut_ne_prete_pas(m, jeton):
    from oto_mcp.capabilities.orgs import partage_par_defaut
    partage_par_defaut.poser(m["org"], {"app": "lecture"})
    out = P.app_op(m, m["julie"], op="create", app_id=None, title="Neuve",
                   manifest=P.manifeste(m), html="<p>1</p>")
    assert out["data"]["reason"] == "session_required"
    assert "acts_as" not in out["app"]


def test_sous_un_jeton_un_pret_en_place_ne_gagne_pas_de_destinataire(m, request):
    P.partager(m)
    request.getfixturevalue("jeton")
    P.partager(m, a=f"{m['marc']}@example.test", lend_data=None)
    assert P.refus(P.lire, m, m["marc"]) == SANS
