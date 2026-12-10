"""`nextmotion_patient` — l'identité d'un patient, lecture sensible RÉSERVÉE (décision du 01/12/2026,
après la lecture journalisée du 29/11).

Ce que ce fichier verrouille :
- la déclaration : réservée (un membre de l'org, en appel direct), `nature` par op,
  filtres de recherche et charge d'une écriture empreintés ;
- `servis` : une entrée par patient rendu (page, fiche, réponse d'une écriture, fiche
  courante d'un aperçu), aucune pour un aperçu de création ou un 204, une erreur pour
  une autre forme ;
- la clé détenue dans l'org de l'appel (membre de cette org, équipe de cette org, org),
  toute autre refusée avant de construire le client ;
- de bout en bout, par le middleware du serveur : un membre, admin ou non, est servi,
  une ligne par patient écrite avant le rendu ; qui n'est pas membre et un agent hébergé
  sont refusés avant tout appel ; journal en échec = rien.

Toutes les valeurs sont factices.
"""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from oto_mcp.mcp_errors import McpError

C = "00000000-0000-4000-8000-00000000000c"
P = "00000000-0000-4000-8000-0000000000ff"
Q = "00000000-0000-4000-8000-0000000000ee"
ORG = 7


def _marque():
    from oto_mcp.lectures_sensibles import marque
    from oto_mcp.tools import nextmotion_patient  # noqa: F401 — déclaration à l'import

    return marque.marque_de("nextmotion_patient")


def test_declared_a_reserved_read_for_the_org_members():
    from oto_mcp.lectures_sensibles import marque

    m = _marque()
    assert marque.est_reservee("nextmotion_patient")
    assert m.connecteur == "nextmotion" and m.patient_exige is None
    assert {m.nature({}), m.nature({"op": "get"}), m.nature({"op": "update"})} == {
        "patient_list", "patient_get", "patient_update"}
    assert {"search", "birth_date", "phone_number", "data"} <= set(m.args_empreintes)



@pytest.mark.parametrize("outil,arguments,en_clair", [
    ("nextmotion_patient", {"op": "update", "patient_id": P,
                            "data": {"first_name": "Jeanne", "email": "j@exemple.test",
                                     "address": "1 rue Fictive"}}, None),
    ("oto_call", {"name": "nextmotion_patient", "arguments": {
        "op": "create", "clinic_id": C, "data": {"last_name": "Jeanne"}}}, C),
])
def test_the_identity_a_write_carries_never_reaches_the_call_log(outil, arguments, en_clair):
    """La charge et le `patient_id` partent en empreinte (le second, pour tout le
    connecteur) ; la clinique reste en clair."""
    from oto_mcp import calllog

    _marque()
    texte = json.dumps(calllog.truncated_args(arguments, tool=outil), default=str)
    assert "Jeanne" not in texte and "exemple.test" not in texte and "Fictive" not in texte
    assert P not in texte
    if en_clair is not None:
        assert en_clair in texte
    else:
        assert json.loads(texte)["patient_id"].startswith("#")

@pytest.mark.parametrize("charge,patients", [
    ({"count": 2, "has_more": False, "patients": [{"id": P}, {"id": Q}]}, [P, Q]),
    ({"count": 0, "has_more": False, "patients": []}, []),
    ({"patient": {"id": P, "last_name": "x"}}, [P]),
    ({"dry_run": True, "would": "update", "patient_id": P, "patient": {"id": P}}, [P]),
    ({"dry_run": True, "would": "create", "clinic_id": C, "data": {"email": "e"}}, []),
    ({"done": True, "op": "update", "patient_id": P}, []),
])
def test_servis_names_each_patient_returned(charge, patients):
    servis = _marque().servis({}, charge)
    assert [s.patient for s in servis] == patients
    assert [s.dossier for s in servis] == [f"patient:{p}" for p in patients]


@pytest.mark.parametrize("charge", [None, "x", {}, {"patients": "x"}, {"patient": None},
                                    {"patients": [{"id": P}, 3]}, {"dry_run": "yes"}])
def test_servis_raises_on_an_answer_of_another_shape(charge):
    with pytest.raises(ValueError):
        _marque().servis({}, charge)


def test_a_patient_without_an_id_is_refused_by_the_guard():
    from oto_mcp.lectures_sensibles import garde

    appel = garde.Appel(marque=_marque(), sub="sub-1", courriel=None, token_kind="oauth",
                        org_id=ORG, args={"op": "get"})
    with pytest.raises(garde.RefusLectureSensible) as e:
        garde.lignes(appel, {"patient": {"last_name": "x"}}, "uid-1")
    assert e.value.code == garde.PATIENT_INCONNU


# --- la clé détenue dans l'org de l'appel ---------------------------------------------

@pytest.fixture
def cle(monkeypatch):
    """La clé que la cascade résoudrait, et l'org de l'appel (7). L'équipe 3 est de l'org
    7, l'équipe 4 d'une autre."""
    from oto_mcp import group_store

    state = {"cle": ("member", f"{ORG}:sub-1"), "built": []}
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: ORG)
    monkeypatch.setattr("oto_mcp.access.resolve_credential",
                        lambda provider, want="auto", **kw: SimpleNamespace(
                            key="nm-test", entity_type=state["cle"][0],
                            entity_id=state["cle"][1]))
    monkeypatch.setattr(group_store, "get_group",
                        lambda g: {3: {"id": 3, "org_id": ORG}, 4: {"id": 4, "org_id": 8}}.get(g))
    inst = MagicMock(**{"get_patient.return_value": {"data": {"id": P}}})
    monkeypatch.setattr("oto.tools.nextmotion.NextmotionClient",
                        lambda **kw: state["built"].append(kw["api_key"]) or inst)
    return state


def _tool():
    from fastmcp import FastMCP
    from oto_mcp.tools import nextmotion_patient

    m = FastMCP("t")
    nextmotion_patient.register(m)
    return asyncio.run(m.get_tool("nextmotion_patient")).fn


@pytest.mark.parametrize("held", [("member", f"{ORG}:sub-1"), ("group", "3"),
                                  ("org", str(ORG))])
def test_a_key_held_in_the_call_org_serves(cle, held):
    cle["cle"] = held
    assert _tool()(op="get", patient_id=P)["patient"]["id"] == P
    assert cle["built"] == ["nm-test"]


@pytest.mark.parametrize("elsewhere", [("member", "8:sub-1"), ("group", "4"), ("group", "9"),
                                       ("org", "8"), ("user", "sub-1"), ("tenant", "t"),
                                       ("platform", "k"), (None, None)])
def test_a_key_held_elsewhere_is_refused_before_the_client(cle, elsewhere):
    cle["cle"] = elsewhere
    with pytest.raises(McpError, match="held in the org of the call"):
        _tool()(op="get", patient_id=P)
    assert cle["built"] == []


def test_no_org_for_the_call_is_refused(cle, monkeypatch):
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: None)
    with pytest.raises(McpError, match="held in the org of the call"):
        _tool()(op="get", patient_id=P)
    assert cle["built"] == []


# --- de bout en bout, par le middleware du serveur ------------------------------------

@pytest.fixture
def serveur(monkeypatch, cle):
    """Un ADMIN de l'org 7 (`role` pour en faire un simple membre, ou personne) ; `axes`
    = ce que porte son jeton."""
    from oto_mcp import access, db, org_store, roles, verrou_org
    from oto_mcp.auth import hooks
    from oto_mcp.db import lectures_sensibles as journal

    etat = SimpleNamespace(axes={}, travail=None, ecrit=[], role=roles.ORG_ADMIN)
    monkeypatch.setattr(hooks, "current_user_sub_from_token", lambda: "sub-1")
    monkeypatch.setattr(hooks, "current_token_axes", lambda: dict(etat.axes))
    monkeypatch.setattr(verrou_org, "travail_de_la_requete", lambda: etat.travail)
    monkeypatch.setattr(verrou_org, "hors", lambda *a, **k: False)
    monkeypatch.setattr("oto_mcp.db.lectures_sensibles.role_de_membre",
                        lambda org, sub: etat.role if org == ORG else None)
    monkeypatch.setattr(org_store, "org_du_compte_de_service", lambda sub: None)
    monkeypatch.setattr(roles, "is_platform_admin", lambda sub: False)
    monkeypatch.setattr(access, "is_super_admin", lambda sub: False)
    monkeypatch.setattr(access, "is_platform_operator", lambda sub: False)
    monkeypatch.setattr(db, "get_user", lambda sub: {"sub": sub, "email": "a@exemple.test"})
    monkeypatch.setattr(journal, "ecrire",
                        lambda lignes: etat.ecrit.append(list(lignes)) or len(lignes))
    return etat


def _par_le_serveur(**arguments):
    from fastmcp import Client, FastMCP
    from oto_mcp.middleware.lecture_sensible import LectureSensibleMiddleware
    from oto_mcp.tools import nextmotion_patient

    m = FastMCP("t")
    m.add_middleware(LectureSensibleMiddleware())
    nextmotion_patient.register(m)

    async def appel():
        async with Client(m) as c:
            return await c.call_tool("nextmotion_patient", arguments)
    return asyncio.run(appel())


@pytest.mark.parametrize("role", ["org_admin", "org_member"])
def test_end_to_end_a_member_is_served_one_line_per_patient(serveur, cle, monkeypatch, role):
    serveur.role = role
    inst = MagicMock(**{"list_patients.return_value": {"count": 2, "next": None, "data": [
        {"id": P, "last_name": "A"}, {"id": Q, "last_name": "B"}]}})
    monkeypatch.setattr("oto.tools.nextmotion.NextmotionClient", lambda **kw: inst)
    out = _par_le_serveur(clinic_id=C, search="Dupont")
    assert [p["id"] for p in out.structured_content["patients"]] == [P, Q]
    assert len(serveur.ecrit) == 1
    assert [(l["patient"], l["dossier"], l["nature"], l["org_id"]) for l in serveur.ecrit[0]] == [
        (P, f"patient:{P}", "patient_list", ORG), (Q, f"patient:{Q}", "patient_list", ORG)]
    assert "Dupont" not in json.dumps(serveur.ecrit, default=str)


@pytest.mark.parametrize("qui,code", [
    ({"role": None}, "sensitive_read_member_only"),
    ({"axes": {"token_kind": "delegation"}}, "sensitive_read_direct_only"),
])
def test_end_to_end_a_non_member_or_a_hosted_agent_is_refused_before_any_call(
        serveur, cle, monkeypatch, qui, code):
    inst = MagicMock()
    monkeypatch.setattr("oto.tools.nextmotion.NextmotionClient", lambda **kw: inst)
    for k, v in qui.items():
        setattr(serveur, k, v)
    with pytest.raises(Exception) as e:
        _par_le_serveur(op="get", patient_id=P)
    assert code in str(e.value)
    assert inst.method_calls == [] and serveur.ecrit == []


def test_end_to_end_a_failing_log_returns_nothing(serveur, cle, monkeypatch):
    from oto_mcp.db import lectures_sensibles as journal

    def panne(lignes):
        raise OSError("pg")
    monkeypatch.setattr(journal, "ecrire", panne)
    with pytest.raises(Exception) as e:
        _par_le_serveur(op="get", patient_id=P)
    assert "logged" in str(e.value) and P not in str(e.value)
