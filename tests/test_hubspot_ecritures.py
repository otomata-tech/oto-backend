"""HubSpot : les identifiants jugés avant la première écriture, et ce que rend un appel
interrompu après une écriture (fait, échoué, non tenté)."""
from __future__ import annotations

import json

import pytest
import requests

from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import hubspot_associate
from tests._refus_de_segment import refus, sans_reseau  # noqa: F401
from tests.test_hubspot_merge import FakeHub, _http, _rec, hub  # noqa: F401
from tests.test_hubspot_push_rows import _MAPPING, _ligne, _table, banc  # noqa: F401

pytestmark = pytest.mark.usefixtures("sans_reseau")
FICHE = "https://app.hubspot.com/contacts/77/record/0-1/12"
#: Une adresse n'est jamais lue, celle d'une fiche du bon type comprise.
ADRESSES = [FICHE, f" {FICHE}/ ", f"{FICHE}?a=1#b", FICHE.removeprefix("https://"), FICHE.replace("app.", "app-eu1."),
            FICHE.replace("0-1", "0-2")]
MAL_FORMES = ["a/b", "..", "a b", "1?x=1", "1%2F2", "é", "", *ADRESSES]
#: Un type d'objet, lui, ne perd pas ses espaces.
MAL_FORMES_DU_TYPE = [*MAL_FORMES, "1\n"]
COLLES = [" 12", "12\n", "\t12\u00a0"]
QUOI_FAIRE = "the number alone, the one after the object type in it, of a record of the connected account"
COUPURE = requests.ConnectionError("reset")


def _cle_interdite(monkeypatch):
    def non(*a, **k):
        raise AssertionError("la clé n'est pas à résoudre pour un appel mal formé")
    monkeypatch.setattr("oto_mcp.auth.hubspot.bearer", non)
    monkeypatch.setattr("oto_mcp.auth.hubspot.bearer_for_lists", non)


# --- fusion --------------------------------------------------------------------------

@pytest.mark.parametrize("mal_forme", [m for m in MAL_FORMES if m])
@pytest.mark.parametrize("primaire", [True, False])
def test_fusion_un_identifiant_mal_forme_arrete_tout_avant_la_cle(
        hub, monkeypatch, mal_forme, primaire):
    _cle_interdite(monkeypatch)
    c = FakeHub({"1": _rec("1"), "2": _rec("2")})
    ids = (mal_forme, ["2"]) if primaire else ("1", ["2", mal_forme])
    with pytest.raises(McpError) as e:
        hub(c, op="merge", object_type="companies", object_id=ids[0], merge_ids=ids[1])
    assert f"`{'object_id' if primaire else 'merge_ids'}`" in str(e.value)
    assert mal_forme not in str(e.value) and c.posts == [] and QUOI_FAIRE in str(e.value)


@pytest.mark.parametrize("colle", COLLES)
def test_fusion_les_espaces_autour_d_un_identifiant_tombent(hub, colle):
    for primaire, perdant in ((colle, "2"), ("2", colle)):
        out = hub(FakeHub({"12": _rec("12"), "2": _rec("2")}), op="merge", object_type="companies",
                  object_id=primaire, merge_ids=[perdant], dry_run=True)
        assert {out["primary"]["id"], out["results"][0]["id"]} == {"12", "2"}


def test_fusion_interrompue_pendant_un_envoi_rend_le_recu(hub):
    c = FakeHub({i: _rec(i) for i in "1234"}, merges={"3": COUPURE})
    out = hub(c, op="merge", object_type="companies", object_id="1",
              merge_ids=["2", "3", "4"])
    assert [r["status"] for r in out["results"]] == ["merged", "unconfirmed", "not_attempted"]
    assert out["stopped"] == "upstream_unreachable" and out["stopped_because"]
    assert len(c.posts) == 2


def test_fusion_interrompue_pendant_une_lecture_rend_le_recu(hub):
    c = FakeHub({"1": _rec("1"), "2": _rec("2"), "3": refus(), "4": _rec("4")})
    out = hub(c, op="merge", object_type="companies", object_id="1",
              merge_ids=["2", "3", "4"])
    assert [r["status"] for r in out["results"]] == ["merged", "error", "not_attempted"]
    assert out["stopped"] == "invalid_input"
    assert out["results"][1]["message"].startswith("object_id must not hold a slash.")


def test_fusion_dont_le_premier_envoi_est_coupe_le_dit_non_confirme(hub):
    c = FakeHub({"1": _rec("1"), "2": _rec("2")}, merges={"2": COUPURE})
    out = hub(c, op="merge", object_type="companies", object_id="1", merge_ids=["2"])
    assert out["results"][0]["status"] == "unconfirmed"


def test_fusion_coupee_avant_toute_ecriture_leve(hub):
    c = FakeHub({"1": _rec("1"), "2": COUPURE})
    with pytest.raises(requests.ConnectionError):
        hub(c, op="merge", object_type="companies", object_id="1", merge_ids=["2"])


# --- associations d'un enregistrement existant ------------------------------------------

class Fiches:
    def __init__(self, echecs=None):
        self.echecs, self.puts, self.patchs = echecs or {}, [], []

    def update_object(self, otype, oid, props):
        self.patchs.append((otype, oid, props))
        return {"id": oid}

    def _request(self, method, path, json=None):
        self.puts.append(path)
        e = self.echecs.get(path.rsplit("/", 1)[1])
        if e:
            raise e
        return {}


def _vers(*ids):
    return [{"to": {"id": i}} for i in ids]


@pytest.mark.parametrize("argument, mal_forme", [
    *((a, m) for a in ("object_type", "to_object_type") for m in MAL_FORMES_DU_TYPE),
    ("object_id", " "), ("associations.to.id", " "),
    *((a, m) for a in ("object_id", "associations.to.id") for m in MAL_FORMES if m)])
def test_association_mal_formee_refusee_avant_la_cle_et_avant_la_mise_a_jour(
        hub, monkeypatch, argument, mal_forme):
    _cle_interdite(monkeypatch)
    c = Fiches()
    appel = {"object_type": "contacts", "object_id": "1", "to_object_type": "companies"}
    ids = ["2", mal_forme] if argument == "associations.to.id" else ["2"]
    if argument in appel:
        appel[argument] = mal_forme
    with pytest.raises(McpError) as e:
        hub(c, op="update", properties={"a": "b"}, associations=_vers(*ids), **appel)
    assert f"`{argument}`" in str(e.value)
    assert not mal_forme.strip() or mal_forme not in str(e.value)
    assert (QUOI_FAIRE in str(e.value)) == argument.endswith("id")
    assert c.puts == c.patchs == []


@pytest.mark.parametrize("otype", ["contacts", "0-1", "2-1234567", "p123_mon-objet"])
def test_association_bien_formee_part_au_meme_chemin(hub, otype):
    c = Fiches()
    out = hub(c, op="update", object_type=otype, object_id=12, to_object_type="companies",
              associations=_vers("34"))
    assert c.puts == [f"/crm/v4/objects/{otype}/12/associations/default/companies/34"]
    assert out["associations"] == {"to_object_type": "companies", "failed": [],
                                   "applied": [{"to_id": "34", "types": "default"}]}


@pytest.mark.parametrize("colle", COLLES)
def test_association_les_espaces_autour_d_un_identifiant_tombent(hub, colle):
    c = Fiches()
    hub(c, op="update", object_type="contacts", object_id=colle, properties={"a": "b"},
        to_object_type="companies", associations=_vers(colle))
    assert c.patchs == [("contacts", "12", {"a": "b"})]
    assert c.puts == ["/crm/v4/objects/contacts/12/associations/default/companies/12"]


# --- l'adresse d'une fiche --------------------------------------------------------------

#: Chaque geste qui vise une fiche, `{}` à la place de son identifiant.
GESTES = {
    "lire": {"op": "get", "object_id": "{}"},
    "lire ses associations": {"op": "associations", "object_id": "{}", "to_object_type": "companies"},
    "modifier": {"op": "update", "object_id": "{}", "properties": {"a": "b"}},
    "associer": {"op": "update", "object_id": "{}", "to_object_type": "companies", "associations": _vers("2")},
    "associer à": {"op": "update", "object_id": "1", "to_object_type": "contacts", "associations": _vers("{}")},
    "annoter": {"op": "add_note", "object_id": "{}", "body": "n"},
    "supprimer": {"op": "delete", "object_id": "{}"},
    "fusionner": {"op": "merge", "object_id": "{}", "merge_ids": ["2"]},
    "fusionner, à blanc": {"op": "merge", "object_id": "{}", "merge_ids": ["2"], "dry_run": True},
    "fusionner, le perdant": {"op": "merge", "object_id": "1", "merge_ids": ["2", "{}"]},
}


def _avec(geste: str, identifiant: str) -> dict:
    remplir = {"{}": identifiant}
    return {k: ([{"to": {"id": remplir.get(i["to"]["id"], i["to"]["id"])}} for i in v] if k == "associations"
                else [remplir.get(i, i) for i in v] if k == "merge_ids"
                else remplir.get(v, v) if isinstance(v, str) else v) for k, v in GESTES[geste].items()}


def _chemin(url: str) -> str:
    return url.partition("?")[0]


@pytest.fixture
def partis(monkeypatch):
    """`hubspot_object` avec le VRAI client, et les adresses qu'il envoie."""
    import asyncio

    from fastmcp import FastMCP

    from oto_mcp.tools import hubspot as H
    partis = []

    def envoyer(self, demande, **kw):
        partis.append(demande.url)
        r = requests.Response()
        r.status_code, r.url, r.request = 200, demande.url, demande
        # La fiche demandée, sous son propre numéro : une fusion le relit.
        r._content = json.dumps({"id": _chemin(demande.url).rsplit("/", 1)[-1]}).encode()
        return r
    monkeypatch.undo()
    monkeypatch.setattr(requests.Session, "send", envoyer)
    monkeypatch.setattr("oto_mcp.auth.hubspot.bearer", lambda *a, **k: "k")
    m = FastMCP("t")
    H.register(m)
    return partis, asyncio.run(m.get_tool("hubspot_object")).fn


@pytest.mark.parametrize("adresse", ADRESSES)
@pytest.mark.parametrize("geste", GESTES)
def test_l_adresse_d_une_fiche_n_atteint_jamais_le_reseau(partis, geste, adresse):
    envoyees, fn = partis
    with pytest.raises(McpError) as e:
        fn(object_type="contacts", **_avec(geste, adresse))
    assert QUOI_FAIRE in str(e.value) and "hubspot.com" not in str(e.value)
    assert envoyees == []


@pytest.mark.parametrize("geste", GESTES)
def test_le_numero_seul_part_sans_ses_espaces(partis, geste):
    envoyees, fn = partis
    fn(object_type="contacts", **_avec(geste, " 12\n"))
    chemins = [_chemin(a) for a in envoyees]
    assert chemins and not any("%" in c or " " in c for c in chemins)
    # Une note se crée, et porte sa fiche dans le corps.
    assert geste == "annoter" or any("12" in c.split("/") for c in chemins)


def test_un_identifiant_dont_l_operation_ne_se_sert_pas_ne_la_refuse_pas(partis):
    envoyees, fn = partis
    fn(op="list", object_type="contacts", object_id="")
    assert len(envoyees) == 1


def test_association_interrompue_rend_fait_echoue_non_tente(hub):
    c = Fiches({"3": COUPURE})
    out = hub(c, op="update", object_type="contacts", object_id="1",
              to_object_type="companies", associations=_vers("2", "3", "4", "5"))
    liens = out["associations"]
    assert [a["to_id"] for a in liens["applied"]] == ["2"]
    assert [(f["to_id"], f["unconfirmed"]) for f in liens["failed"]] == [("3", True)]
    assert liens["not_attempted"] == ["4", "5"] and liens["stopped"] == "upstream_unreachable"


def test_association_coupee_apres_la_mise_a_jour_rend_le_recu(hub):
    c = Fiches({"2": refus()})
    out = hub(c, op="update", object_type="contacts", object_id="1", properties={"a": "b"},
              to_object_type="companies", associations=_vers("2", "3"))
    assert c.patchs and out["id"] == "1"
    assert out["associations"]["failed"][0].get("unconfirmed") is None
    assert out["associations"]["not_attempted"] == ["3"]


def test_association_coupee_sans_rien_d_ecrit_leve():
    with pytest.raises(requests.ConnectionError):
        hubspot_associate.associate(Fiches({"2": COUPURE}), "contacts", "1", "companies",
                                    [("2", None)])


# --- liste : nom puis critères ------------------------------------------------------------

@pytest.fixture
def liste(monkeypatch):
    import asyncio
    from unittest.mock import MagicMock

    import oto.tools.hubspot.client as hs
    from fastmcp import FastMCP

    from oto_mcp.tools import hubspot as H
    c = MagicMock()
    c.update_list_name.return_value = {"ok": 1}
    monkeypatch.setattr(hs, "HubSpotClient", lambda *a, **k: c)
    monkeypatch.setattr("oto_mcp.auth.hubspot.bearer_for_lists", lambda *a, **k: "k")
    m = FastMCP("t")
    H.register(m)
    return asyncio.run(m.get_tool("hubspot_list")).fn, c


def test_liste_renommee_puis_criteres_refuses_dit_les_deux(liste):
    fn, c = liste
    c.update_list_filters.side_effect = _http(400, "bad filter")
    out = fn(op="update", list_id="9", name="N", filter_branch={"x": 1})
    assert out["renamed"] == {"ok": 1} and "filters" not in out
    assert out["failed"][0]["part"] == "filters" and out["stopped"] == "upstream_4xx"


def test_liste_sans_renommage_leve_comme_avant(liste):
    from oto.tools.common.errors import UpstreamHTTPError
    fn, c = liste
    c.update_list_filters.side_effect = _http(400, "bad filter")
    with pytest.raises(UpstreamHTTPError):
        fn(op="update", list_id="9", filter_branch={"x": 1})


# --- lignes d'un tableau --------------------------------------------------------------------

_LIGNES = [{"email": "a@acme.test", "prenom": "A"}, {"email": "b@acme.test", "prenom": "B"},
           {"email": "c@acme.test", "prenom": "C"}]


def _pousser(fn, lignes, **kw):
    ns, ids = _table(lignes)
    return fn(datastore=ns, object_type="contacts", field_mapping=_MAPPING, row_ids=ids,
              **kw), ns, ids


@pytest.mark.parametrize("mal_forme", ["4/2", FICHE, ".."])
@pytest.mark.parametrize("colonne,code", [
    ("hubspot_id", "hubspot_id_malformed"), ("societe_id", "hubspot_association_id_malformed")])
def test_une_ligne_mal_formee_echoue_seule_et_rien_ne_part_pour_elle(
        banc, colonne, code, mal_forme):
    fn, client = banc
    client.search_objects.return_value = {"results": []}
    out, ns, ids = _pousser(
        fn, [_LIGNES[0], {**_LIGNES[1], colonne: mal_forme}, _LIGNES[2]],
        on_existing="update", list_id="9",
        associate_with="companies", associate_id_column="societe_id")
    assert out["created"] == 2 and out["failed"] == 1 and out["added_to_list"] == 2
    assert out["errors"] == [{"row_id": ids[1], "code": code}] and out["stopped"] is None
    assert out["remaining"] == 0 and QUOI_FAIRE in out["malformed_ids"]
    assert not client.update_object.called and not client._request.called
    ligne = _ligne(ns, ids[1])
    assert (ligne["hubspot_status"], ligne["hubspot_status.comment"]) == ("failed", code)


def test_une_ligne_et_une_liste_perdent_les_espaces_autour_de_leur_identifiant(banc):
    fn, client = banc
    out, ns, ids = _pousser(
        fn, [{**_LIGNES[0], "hubspot_id": " 42\n", "societe_id": "\t900 "}], on_existing="update",
        list_id=" 9\n", associate_with="companies", associate_id_column="societe_id")
    assert out["errors"] == [] and "malformed_ids" not in out
    assert client.update_object.call_args[0][1] == "42"
    assert client._request.call_args[0][1].endswith("/42/associations/default/companies/900")
    assert client.add_list_memberships.call_args[0][0] == "9"


def test_une_ligne_mal_formee_se_dit_a_blanc_sans_rien_ecrire(banc):
    fn, client = banc
    out, ns, ids = _pousser(fn, [{**_LIGNES[0], "hubspot_id": "4/2"}], dry_run=True)
    assert out["errors"] == [{"row_id": ids[0], "code": "hubspot_id_malformed"}]
    assert QUOI_FAIRE in out["malformed_ids"]
    assert _ligne(ns, ids[0]).get("hubspot_status") is None


def test_une_liste_mal_formee_est_refusee_avant_la_cle(banc, monkeypatch):
    _cle_interdite(monkeypatch)
    fn, client = banc
    with pytest.raises(McpError, match="`list_id`"):
        _pousser(fn, _LIGNES, list_id="9/1")
    assert not client.method_calls


def test_un_refus_de_la_bibliotheque_echoue_la_ligne_et_les_autres_passent(banc):
    fn, client = banc
    client.search_objects.return_value = {"results": []}
    client.update_object.side_effect = refus()
    out, ns, ids = _pousser(
        fn, [_LIGNES[0], {**_LIGNES[1], "hubspot_id": "42"}, _LIGNES[2]], on_existing="update")
    assert out["created"] == 2 and out["stopped"] is None
    assert out["errors"] == [{"row_id": ids[1], "code": "hubspot_id_malformed"}]


def test_une_coupure_rend_le_recu_et_nomme_la_ligne_en_vol(banc):
    fn, client = banc
    client.search_objects.return_value = {"results": []}
    client.create_object.side_effect = [{"id": "71"}, COUPURE]
    out, ns, ids = _pousser(fn, _LIGNES, list_id="9")
    assert out["created"] == 1 and out["remaining"] == 1
    assert out["stopped"] == "upstream_unreachable"
    assert out["errors"] == [{"row_id": ids[1], "code": "hubspot_unconfirmed"}]
    assert out["not_added_to_list"] == 1 and not client.add_list_memberships.called
    assert [_ligne(ns, i).get("hubspot_status") for i in ids] == ["created", "failed", None]


@pytest.mark.parametrize("erreur,code,arret", [
    (_http(404), "hubspot_http_404", None), (_http(429), "hubspot_http_429", "rate_limited"),
    (COUPURE, "hubspot_unconfirmed", "upstream_unreachable")])
def test_cree_puis_association_en_echec_la_ligne_garde_son_identifiant(
        banc, erreur, code, arret):
    fn, client = banc
    client.search_objects.return_value = {"results": []}
    client._request.side_effect = erreur
    out, ns, ids = _pousser(fn, [{**_LIGNES[0], "societe_id": "900"}],
                            associate_with="companies", associate_id_column="societe_id")
    assert out["created"] == 1 and out["errors"] == [{"row_id": ids[0], "code": code}]
    assert out["stopped"] == arret and out["remaining"] == 0
    ligne = _ligne(ns, ids[0])
    assert ligne["hubspot_id"] == "71" and ligne["hubspot_status"] == "failed"


def test_un_refus_partage_par_toutes_les_lignes_laisse_la_ligne_a_faire(banc):
    fn, client = banc
    client.search_objects.return_value = {"results": []}
    client.create_object.side_effect = [{"id": "71"}, _http(429)]
    out, ns, ids = _pousser(fn, _LIGNES)
    assert out["stopped"] == "rate_limited" and out["errors"] == []
    assert out["remaining"] == 2


def test_un_rangement_coupe_se_dit_et_garde_le_recu(banc):
    fn, client = banc
    client.search_objects.return_value = {"results": []}
    client.add_list_memberships.side_effect = COUPURE
    out, _, _ = _pousser(fn, _LIGNES, list_id="9")
    assert out["created"] == 3 and out["not_added_to_list"] == 3
    assert out["stopped"] == "hubspot_list_upstream_unreachable"
