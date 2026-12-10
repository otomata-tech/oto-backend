"""`nextmotion_dossier` — le dossier du patient, en lecture seule, pour les membres de l'org.

Ce que ce fichier verrouille :
- le routage de chaque `op` vers la bonne lecture du client, et ses arguments ;
- un argument requis manquant nommé, un argument que l'op n'emploie pas REFUSÉ ;
- la garde d'appartenance DANS l'outil (défense en profondeur), posée avant tout appel au client ;
- la déclaration de lecture sensible : l'outil est marqué, `nature` est l'op, et
  `servis` rend une entrée par enregistrement, son patient et `<genre>:<id>` ;
- l'outil ne réécrit rien de ce que le client rend (la liste blanche est dans la lib).

Toutes les valeurs sont factices.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from oto_mcp.mcp_errors import McpError

C = "00000000-0000-4000-8000-00000000000c"
P = "00000000-0000-4000-8000-0000000000ff"
X = "00000000-0000-4000-8000-00000000000d"


@pytest.fixture
def admin(monkeypatch):
    state = {"admin": True}
    monkeypatch.setattr("oto_mcp.auth.hooks.current_user_sub_from_token", lambda: "sub-1")
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: 7)
    monkeypatch.setattr(
        "oto_mcp.db.lectures_sensibles.role_de_membre",
        lambda org, sub: "org_admin" if state["admin"] and (org, sub) == (7, "sub-1")
        else ("org_member" if state.get("member") else None))
    monkeypatch.setattr("oto_mcp.org_store.org_du_compte_de_service", lambda sub: None)
    # Un admin PLATEFORME passe `roles.is_org_admin` sur toute org : l'outil ne doit
    # jamais s'y fier.
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: True)
    return state


def _cle(entity_type="org", entity_id="7"):
    """La clé que la cascade résoudrait : par défaut, celle de l'org 7 de l'appel."""
    return SimpleNamespace(key="nm-test", mode=entity_type, entity_type=entity_type,
                           entity_id=entity_id, is_platform=False)


@pytest.fixture
def cle(monkeypatch):
    state = {"cle": _cle()}
    monkeypatch.setattr("oto_mcp.access.resolve_credential",
                        lambda provider, want="auto", **kw: state["cle"])
    return state


@pytest.fixture
def client(monkeypatch, admin, cle):
    inst = MagicMock()
    monkeypatch.setattr("oto.tools.nextmotion.NextmotionClient", lambda **kw: inst)
    return inst


def _tool():
    from fastmcp import FastMCP
    from oto_mcp.tools import nextmotion_dossier

    m = FastMCP("t")
    nextmotion_dossier.register(m)
    return asyncio.run(m.get_tool("nextmotion_dossier")).fn


@pytest.mark.parametrize("kwargs,method,args,kw", [
    ({"clinic_id": C, "patient_id": P}, "list_visits", (C,),
     {"patient_id": P, "visit_date": None, "limit": 50, "offset": 0}),
    ({"clinic_id": C, "visit_date": "2026-11-02", "limit": 10}, "list_visits", (C,),
     {"patient_id": None, "visit_date": "2026-11-02", "limit": 10, "offset": 0}),
    ({"op": "visit", "item_id": X}, "get_visit", (X,), {}),
    ({"op": "consultations", "clinic_id": C, "patient_id": P}, "list_consultations", (C,),
     {"patient_id": P, "limit": 50, "offset": 0}),
    ({"op": "consultation", "item_id": X}, "get_consultation", (X,), {}),
    ({"op": "treatments", "patient_id": P, "consultation_id": X}, "list_patient_treatments",
     (P,), {"consultation_id": X, "limit": 50, "offset": 0}),
    ({"op": "prescriptions", "patient_id": P}, "list_prescriptions", (P,),
     {"limit": 50, "offset": 0}),
    ({"op": "prescription", "item_id": X}, "get_prescription", (X,), {}),
    ({"op": "medical_history", "patient_id": P}, "get_medical_history", (P,), {}),
    ({"op": "consents", "clinic_id": C, "consent_form_id": X}, "list_consent_signatures",
     (C,), {"consent_form_id": X, "modified_since": None, "limit": 50, "offset": 0}),
    ({"op": "media", "patient_id": P}, "list_media_records", (P,), {"limit": 50, "offset": 0}),
    ({"op": "documents", "patient_id": P}, "list_patient_documents", (P,),
     {"limit": 50, "offset": 0}),
])
def test_each_op_routes_to_its_read(client, kwargs, method, args, kw):
    getattr(client, method).return_value = {"data": []}
    assert _tool()(**kwargs) == {"data": []}
    getattr(client, method).assert_called_once_with(*args, **kw)


def test_the_answer_is_returned_as_the_library_reduced_it(client):
    answer = {"data": {"id": X, "patient": P, "note": "n"}}
    client.get_visit.return_value = answer
    assert _tool()(op="visit", item_id=X) is answer


@pytest.mark.parametrize("kwargs,message", [
    ({"clinic_id": C}, "`patient_id` or `visit_date`"),
    ({"op": "visit"}, "`item_id`"),
    ({"op": "consultations", "clinic_id": C}, "`patient_id`"),
    ({"op": "treatments"}, "`patient_id`"),
    ({"op": "consents"}, "`clinic_id`"),
    ({"op": "visit", "item_id": X, "patient_id": P}, "does not use `patient_id`"),
    ({"op": "media", "patient_id": P, "clinic_id": C}, "does not use `clinic_id`"),
    ({"op": "visit", "item_id": X, "limit": 5}, "does not use `limit`"),
    ({"op": "medical_history", "patient_id": P, "offset": 0}, "does not use `offset`"),
])
def test_missing_or_unused_arguments_are_refused_before_any_call(client, kwargs, message):
    with pytest.raises(McpError, match=message):
        _tool()(**kwargs)
    assert client.method_calls == []


def test_a_non_member_is_refused_before_any_call(client, admin):
    admin["admin"] = False
    with pytest.raises(McpError, match="members of the org"):
        _tool()(op="medical_history", patient_id=P)
    assert client.method_calls == []


def test_a_platform_admin_who_is_not_a_member_is_refused(client, admin):
    """`roles.is_org_admin` dit oui (escalade plateforme), l'appartenance dit non."""
    admin["admin"] = False
    with pytest.raises(McpError, match="members of the org"):
        _tool()(op="visits", clinic_id=C, patient_id=P)
    assert client.method_calls == []


@pytest.mark.parametrize("genre", ["delegation", "org", "worker", "service"])
def test_a_call_that_names_no_person_is_refused_by_the_tool_itself(client, admin,
                                                                   monkeypatch, genre):
    """Defence in depth: even reached without the guard, the tool itself refuses a token
    that names no person, before any call."""
    monkeypatch.setattr("oto_mcp.auth.hooks.current_token_axes",
                        lambda: {"token_kind": genre})
    with pytest.raises(McpError):
        _tool()(op="visits", clinic_id=C, patient_id=P)
    assert client.method_calls == []


def test_a_plain_member_is_served(client, admin):
    admin.update(admin=False, member=True)
    _tool()(op="visits", clinic_id=C, patient_id=P)
    assert client.method_calls != []


def test_a_call_without_an_org_is_refused(client, monkeypatch):
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: None)
    with pytest.raises(McpError, match="members of the org"):
        _tool()(op="medical_history", patient_id=P)
    assert client.method_calls == []


@pytest.mark.parametrize("entity_type,entity_id", [
    ("member", "sub-1"), ("group", "7"), ("org", "8"), ("tenant", "7")])
def test_a_key_that_is_not_the_org_s_own_is_refused_before_any_call(
        client, cle, monkeypatch, entity_type, entity_id):
    """Clé personnelle, d'équipe, d'une autre org : la cascade la mettrait devant,
    l'outil la refuse — rien n'est construit ni appelé."""
    built = []
    monkeypatch.setattr("oto.tools.nextmotion.NextmotionClient",
                        lambda **kw: built.append(kw) or client)
    cle["cle"] = _cle(entity_type, entity_id)
    with pytest.raises(McpError, match="org's own Nextmotion key"):
        _tool()(op="medical_history", patient_id=P)
    assert built == [] and client.method_calls == []


def test_the_org_s_key_is_resolved_as_byo_and_used(client, cle, monkeypatch):
    seen = []
    monkeypatch.setattr("oto_mcp.access.resolve_credential",
                        lambda provider, want="auto", **kw: seen.append((provider, want))
                        or cle["cle"])
    client.get_medical_history.return_value = {"data": {"patient": P}}
    _tool()(op="medical_history", patient_id=P)
    assert seen == [("nextmotion", "byo")]


def test_an_upstream_rejection_never_quotes_nextmotion_s_answer(client):
    from oto.tools.common.errors import UpstreamHTTPError

    err = UpstreamHTTPError.__new__(UpstreamHTTPError)
    err.status_code, err.body = 400, {"errors": [{"code": "invalid", "detail": S}]}
    client.get_visit.side_effect = err
    with pytest.raises(McpError) as e:
        _tool()(op="visit", item_id=X)
    assert S not in str(e.value) and "invalid" in str(e.value)


def test_the_tool_is_declared_a_sensitive_read():
    from oto_mcp.lectures_sensibles import marque
    from oto_mcp.tools import nextmotion_dossier  # noqa: F401 — la déclaration est à l'import

    m = marque.marque_de("nextmotion_dossier")
    assert m is not None and m.connecteur == "nextmotion"
    assert m.patient_exige is None
    assert m.nature({"op": "prescriptions"}) == "prescriptions"
    assert m.nature({}) == "visits"


def test_servis_names_one_patient_and_record_per_row():
    from oto_mcp.lectures_sensibles import marque
    from oto_mcp.lectures_sensibles.marque import Servi
    from oto_mcp.tools import nextmotion_dossier  # noqa: F401

    servis = marque.marque_de("nextmotion_dossier").servis
    rows = {"count": 2, "data": [{"id": X, "patient": P}, {"id": C, "patient": X}]}
    assert list(servis({"op": "visits"}, rows)) == [
        Servi(patient=P, dossier=f"visit:{X}"), Servi(patient=X, dossier=f"visit:{C}")]
    assert list(servis({"op": "prescription"}, {"data": {"id": X, "patient": P}})) == [
        Servi(patient=P, dossier=f"prescription:{X}")]
    assert list(servis({"op": "medical_history"},
                       {"data": {"patient": P, "answers": []}})) == [
        Servi(patient=P, dossier=f"medical_history:{P}")]
    assert list(servis({"op": "media"}, {"data": []})) == []


@pytest.mark.parametrize("charge", [{}, {"data": None}, {"data": ["x"]}, "x", None,
                                    {"data": [{"id": X, "patient": P}, 3]}])
def test_servis_raises_on_an_answer_of_another_shape(charge):
    """La garde traduit l'erreur en refus : rien n'est rendu sans son journal."""
    from oto_mcp.lectures_sensibles import marque
    from oto_mcp.tools import nextmotion_dossier  # noqa: F401

    with pytest.raises(ValueError):
        marque.marque_de("nextmotion_dossier").servis({"op": "visits"}, charge)


def test_a_treatment_served_without_a_patient_is_refused_by_the_guard():
    """Op de soins : la réponse amont ne nomme pas le patient, la lib le recopie. Si un
    élément arrivait sans patient, la garde refuse la lecture — rien n'est rendu."""
    from oto_mcp.lectures_sensibles import garde, marque
    from oto_mcp.tools import nextmotion_dossier  # noqa: F401

    appel = garde.Appel(marque=marque.marque_de("nextmotion_dossier"), sub="sub-1",
                        courriel=None, token_kind="oauth", org_id=7,
                        args={"op": "treatments", "patient_id": P})
    with pytest.raises(garde.RefusLectureSensible) as e:
        garde.lignes(appel, {"count": 1, "data": [{"id": X, "notes": "n"}]}, "uid-1")
    assert e.value.code == garde.PATIENT_INCONNU
    ok = garde.lignes(appel, {"count": 1, "data": [{"id": X, "patient": P}]}, "uid-1")
    assert [(r["patient"], r["dossier"], r["nature"]) for r in ok] == [
        (P, f"treatment:{X}", "treatments")]


def test_a_row_without_a_patient_is_left_for_the_guard_to_refuse():
    """`servis` n'invente pas de patient : la garde refuse alors la lecture
    (`sensitive_read_patient_unknown`), rien n'est rendu."""
    from oto_mcp.lectures_sensibles import marque
    from oto_mcp.tools import nextmotion_dossier  # noqa: F401

    servis = marque.marque_de("nextmotion_dossier").servis
    assert [s.patient for s in servis({"op": "visit"}, {"data": {"id": X}})] == [None]


# --- contre le VRAI client : ce qui sort de la lib sort de l'outil, rien de plus -----

URL = "https://media.example.test/secret.jpg?sig=x"
INLINE = "data:image/png;base64,iVBORw0KGgo="
S = "SENTINELLE-DOSSIER"


def _vrai_client(monkeypatch, admin, payload, status=200):
    """Le vrai `NextmotionClient`, transport HTTP remplacé : la liste blanche jouée est
    celle de la lib épinglée."""
    import json as _json

    class _Resp:
        status_code = status
        headers = {"Content-Type": "application/json"}
        content = _json.dumps(payload).encode()
        text = content.decode()

        def json(self):
            return payload

    monkeypatch.setattr("requests.Session.request", lambda self, m, u, **kw: _Resp())
    monkeypatch.setattr("oto_mcp.access.resolve_credential",
                        lambda provider, want="auto", **kw: _cle())


def test_a_poisoned_visit_leaves_no_url_inline_file_nor_unlisted_field(monkeypatch, admin):
    import json as _json

    fichier = {"id": X, "file_uti": "public.jpeg", "file_size": 1, "media_file": URL}
    _vrai_client(monkeypatch, admin, {"count": 1, "next": None, "data": [{
        "id": X, "patient": {"id": P, "email": S, "photograph": fichier},
        "note": f"<img src=\"{INLINE}\">", "text_note": "ok", "audio": fichier,
        "document": fichier, "audio_transcript": "ok", "color": S, "nouveau": S,
        "visit_type": {"id": C, "subject": "Bilan", "price": S},
        "quickfill_fields": {"a": [{"q_id": "q1", "val": INLINE}]},
        "quickfill_fields_tmpl": {"q": [{"id": "q1", "val": "Croquis", "type": 6,
                                         "nouveau": S}]}}]})
    out = _tool()(clinic_id=C, patient_id=P)
    texte = _json.dumps(out)
    assert URL not in texte and "media_file" not in texte
    assert "data:" not in texte and S not in texte
    assert out["data"][0]["patient"] == P


def test_fields_keeps_the_patient_for_the_log(monkeypatch, admin):
    _vrai_client(monkeypatch, admin, {"count": 1, "next": None, "data": [
        {"id": X, "patient": {"id": P}, "name": "Bilan"}]})
    out = _tool()(op="consultations", clinic_id=C, patient_id=P, fields=["name"])
    assert out["data"] == [{"id": X, "patient": P, "name": "Bilan"}]


def test_a_real_upstream_400_is_reported_without_its_body(monkeypatch, admin):
    _vrai_client(monkeypatch, admin, {"errors": [{"code": "invalid", "detail": S}]},
                 status=400)
    with pytest.raises(McpError) as e:
        _tool()(op="visit", item_id=X)
    assert S not in str(e.value) and "HTTP 400" in str(e.value)


# --- de bout en bout, par la VRAIE garde du serveur (middleware MCP) -----------------

@pytest.fixture
def plateforme(monkeypatch, admin):
    """Ce que la garde lit de l'appel : un membre de l'org 7, appel direct d'une personne."""
    from oto_mcp import db, verrou_org
    from oto_mcp.auth import hooks

    monkeypatch.setattr(hooks, "current_token_axes", lambda: {})
    monkeypatch.setattr(verrou_org, "travail_de_la_requete", lambda: None)
    monkeypatch.setattr(verrou_org, "hors", lambda *a, **k: False)
    monkeypatch.setattr("oto_mcp.roles.is_platform_admin", lambda sub: False)
    monkeypatch.setattr("oto_mcp.access.is_super_admin", lambda sub: False)
    monkeypatch.setattr("oto_mcp.access.is_platform_operator", lambda sub: False)
    monkeypatch.setattr(db, "get_user", lambda sub: {"sub": sub, "email": "a@exemple.test"})


def _par_le_serveur(**arguments):
    from fastmcp import Client, FastMCP
    from oto_mcp.middleware.lecture_sensible import LectureSensibleMiddleware
    from oto_mcp.tools import nextmotion_dossier

    m = FastMCP("t")
    m.add_middleware(LectureSensibleMiddleware())
    nextmotion_dossier.register(m)

    async def appel():
        async with Client(m) as c:
            return await c.call_tool("nextmotion_dossier", arguments)
    return asyncio.run(appel())


_DEUX = {"count": 2, "next": None, "data": [
    {"id": X, "patient": {"id": P}, "note": "a"}, {"id": C, "patient": {"id": X}, "note": "b"}]}


@pytest.mark.parametrize("role", [{"admin": True}, {"admin": False, "member": True}])
def test_end_to_end_one_log_line_per_patient_before_the_answer(monkeypatch, admin, plateforme,
                                                               role):
    from oto_mcp.db import lectures_sensibles as journal

    admin.update(role)
    ecrit = []
    monkeypatch.setattr(journal, "ecrire", lambda lignes: ecrit.append(list(lignes)) or len(lignes))
    _vrai_client(monkeypatch, admin, _DEUX)
    out = _par_le_serveur(clinic_id=C, visit_date="2026-11-02")
    assert [r["patient"] for r in out.structured_content["data"]] == [P, X]
    assert len(ecrit) == 1
    assert [(l["patient"], l["dossier"], l["nature"], l["org_id"]) for l in ecrit[0]] == [
        (P, f"visit:{X}", "visits", 7), (X, f"visit:{C}", "visits", 7)]
    assert len({l["call_uid"] for l in ecrit[0]}) == 1


def test_end_to_end_a_failing_log_returns_nothing(monkeypatch, admin, plateforme):
    from oto_mcp.db import lectures_sensibles as journal

    def panne(lignes):
        raise OSError("pg")
    monkeypatch.setattr(journal, "ecrire", panne)
    _vrai_client(monkeypatch, admin, _DEUX)
    with pytest.raises(Exception) as e:
        _par_le_serveur(clinic_id=C, visit_date="2026-11-02")
    assert "sensitive_read_journal_failed" in repr(e.value) or "logged" in str(e.value)
    assert "note" not in str(e.value) and P not in str(e.value)


def test_end_to_end_a_non_member_is_refused_before_nextmotion(monkeypatch, admin, plateforme):
    from oto_mcp.db import lectures_sensibles as journal

    admin.update(admin=False, member=False)
    monkeypatch.setattr(journal, "ecrire", lambda lignes: pytest.fail("rien à écrire"))
    monkeypatch.setattr("requests.Session.request",
                        lambda *a, **k: pytest.fail("Nextmotion ne doit pas être appelé"))
    with pytest.raises(Exception) as e:
        _par_le_serveur(op="medical_history", patient_id=P)
    assert "sensitive_read_member_only" in str(e.value)


def test_an_upstream_code_is_quoted_only_when_it_looks_like_one(client):
    from oto.tools.common.errors import UpstreamHTTPError

    err = UpstreamHTTPError.__new__(UpstreamHTTPError)
    err.status_code, err.body = 400, {"errors": [{"code": "invalid_date"},
                                                 {"code": f"x {S}"}, {"code": "A" * 65}]}
    client.get_visit.side_effect = err
    with pytest.raises(McpError) as e:
        _tool()(op="visit", item_id=X)
    assert "invalid_date" in str(e.value) and S not in str(e.value) and "AAAA" not in str(e.value)


# --- la VRAIE cascade `resolve_credential` : seul le coffre est simulé ----------------

@pytest.fixture
def coffre(monkeypatch, admin):
    """Les clés Nextmotion posées, par niveau : membre (sub-1 dans l'org 7), équipe 3,
    org 7. La cascade réelle choisit ; l'outil juge ce qu'elle a choisi."""
    from oto_mcp import credentials_store, db, group_store, org_store

    state = {"member": None, "group": None, "org": None, "groupe_courant": None}
    monkeypatch.setattr("oto_mcp.access.current_group", lambda sub: state["groupe_courant"])
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")
    monkeypatch.setattr(db, "get_member_api_key",
                        lambda sub, org, prov, account="": state["member"]
                        if (sub, org, prov) == ("sub-1", 7, "nextmotion") else None)
    monkeypatch.setattr(db, "member_instance_suspended", lambda *a, **k: False)
    monkeypatch.setattr(db, "insert_tool_call", lambda payload: None)
    monkeypatch.setattr(credentials_store, "list_accounts", lambda *a, **k: [])
    monkeypatch.setattr(group_store, "get_group_secret",
                        lambda g, p, account="": state["group"] if (g, p) == (3, "nextmotion")
                        else None)
    monkeypatch.setattr(group_store, "has_group_secret",
                        lambda g, p, *a, **k: bool(state["group"]) and (g, p) == (3, "nextmotion"))
    monkeypatch.setattr(org_store, "get_org_secret",
                        lambda o, p, account="": state["org"] if (o, p) == (7, "nextmotion")
                        else None)
    built = []
    monkeypatch.setattr("oto.tools.nextmotion.NextmotionClient",
                        lambda **kw: built.append(kw["api_key"]) or MagicMock(**{
                            "get_medical_history.return_value": {"data": {"patient": P}}}))
    state["built"] = built
    return state


def test_real_cascade_the_org_key_serves(coffre):
    coffre["org"] = "K-ORG"
    _tool()(op="medical_history", patient_id=P)
    assert coffre["built"] == ["K-ORG"]


@pytest.mark.parametrize("niveau", ["member", "group"])
def test_real_cascade_a_member_or_team_key_put_first_is_refused(coffre, niveau):
    coffre.update(org="K-ORG", groupe_courant=3 if niveau == "group" else None)
    coffre[niveau] = "K-AUTRE"
    with pytest.raises(McpError, match="org's own Nextmotion key"):
        _tool()(op="medical_history", patient_id=P)
    assert coffre["built"] == []
