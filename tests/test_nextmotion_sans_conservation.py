"""Nextmotion — servi sans conservation : le résultat d'un outil du connecteur atteint son
appelant et n'est pas gardé ensuite (R52, chantier 2).

Ce que ce fichier verrouille :
- chaque outil servi est classé : hors du mode (les agrégats nommés un par un dans `sauf`)
  ou dedans ; un outil d'un autre connecteur n'y est pas ;
- le fil d'un run garde l'appel et remplace le résultat par un marqueur, en appel direct
  comme via `oto_call` (la cible se lit dans le tour assistant qui précède), échec
  compris ; un outil hors du mode garde son résultat ;
- l'agent intégré travaille, le temps de la requête, avec ce qu'on lui a servi ; ce qui
  s'écrit en base porte le marqueur dès le pas qui a reçu le résultat (la conversation de
  Slack est la même ligne), et la compaction ne relit que des marqueurs ;
- `via=<outil du mode>` est refusé, et l'écriture refusée ne laisse aucun argument en
  clair au journal ; une recette qui l'appelle est refusée à la publication, à
  l'exécution (publiée avant, sans rien citer) et depuis une recette-code ;
- `search`, `data` et `patient_id` passent au journal d'appels en empreinte ;
- un refus de Nextmotion ne cite jamais le corps de sa réponse : statut et codes.

Toutes les valeurs sont factices.
"""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from oto_mcp.mcp_errors import McpError

NOM = "Jeanne Exemple"
RELEVE = pathlib.Path(__file__).resolve().parent / "surface_outils.txt"
#: Les agrégats hors du mode, tels que décidés : la liste ne s'élargit pas sans le dire.
HORS_DU_MODE = {"nextmotion_statistics", "nextmotion_catalog", "nextmotion_product",
                "nextmotion_clinic", "nextmotion_practitioner", "nextmotion_setting"}


def _outils_servis():
    lignes = RELEVE.read_text(encoding="utf-8").splitlines()
    return sorted(l.split("\t")[0] for l in lignes if l.startswith("nextmotion_"))


# ── classement ──────────────────────────────────────────────────────────────────

def test_every_served_tool_is_classified():
    from oto_mcp import providers
    from oto_mcp.lectures_sensibles import garde

    servis = _outils_servis()
    con = providers.connector_for_namespace("nextmotion")
    assert con.sans_conservation and con.conserves == HORS_DU_MODE
    assert con.args_empreintes == {"search", "data", "patient_id"}
    assert HORS_DU_MODE <= set(servis)
    dans = {o for o in servis if garde.sans_conservation(o)}
    assert dans == set(servis) - HORS_DU_MODE
    assert {"nextmotion_patient", "nextmotion_dossier", "nextmotion_patient_stats",
            "nextmotion_patient_demographics", "nextmotion_lead"} <= dans


@pytest.mark.parametrize("outil", ["serper_search", "hunter_email", "data_rows", "", None])
def test_another_tool_is_not_in_the_mode(outil):
    from oto_mcp.lectures_sensibles import garde

    assert not garde.sans_conservation(outil)
    assert garde.args_sans_conservation(outil) == frozenset()


# ── le fil d'un run ─────────────────────────────────────────────────────────────

def _tool_use(i, nom, **entree):
    return {"type": "tool_use", "id": i, "name": f"mcp__oto__{nom}", "input": entree}


def _tool_result(i, texte, erreur=False):
    return {"type": "tool_result", "tool_use_id": i, "is_error": erreur,
            "content": [{"type": "text", "text": texte}]}


@pytest.fixture
def fil(monkeypatch):
    from oto_mcp.capabilities import run_thread as RT

    etat = {"assistant": [], "apposes": []}
    monkeypatch.setattr(RT.db, "get_run_head", lambda run_id: {"sub": "w", "org_id": 1})
    monkeypatch.setattr(RT.roles, "is_org_admin", lambda sub, org: False)
    monkeypatch.setattr(RT.db, "derniers_bruts",
                        lambda run_id, role, limit=20: list(reversed(etat["assistant"])))
    monkeypatch.setattr(RT.db, "append_run_message",
                        lambda run_id, role, content, raw=None:
                        (etat["apposes"].append(raw), {"seq": 1})[1])

    def apposer(appels, brut):
        from oto_mcp.capabilities._types import ResolvedCtx
        RT._thread(ResolvedCtx(sub="w", org_id=1), RT.ThreadInput(
            op="append", run_id="run-A", role="tool",
            content={"tool_calls": appels}, provider_raw=brut))
        return etat["apposes"][-1]

    etat["apposer"] = apposer
    return etat


def test_run_thread_keeps_the_call_not_the_result(fil):
    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t1", "nextmotion_lead", search=NOM),
        _tool_use("t2", "serper_search", q="x")]})
    brut = {"role": "user", "content": [_tool_result("t1", NOM),
                                        _tool_result("t2", "libre")]}
    garde = fil["apposer"]([{"name": "nextmotion_lead", "ok": True},
                            {"name": "serper_search", "ok": True}], brut)
    from oto_mcp.lectures_sensibles.resultats import MARQUEUR
    assert NOM not in repr(garde)
    assert garde["content"][0]["content"].startswith(MARQUEUR)
    assert "characters served" in garde["content"][0]["content"]
    assert garde["content"][0]["tool_use_id"] == "t1"
    assert "libre" in repr(garde["content"][1])


def test_run_thread_strips_a_failed_call_too(fil):
    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t1", "nextmotion_quote", patient_id=7)]})
    garde = fil["apposer"]([{"name": "nextmotion_quote", "ok": False}],
                           {"role": "user", "content": [_tool_result("t1", NOM, True)]})
    assert NOM not in repr(garde)


def test_run_thread_reads_the_target_of_oto_call(fil):
    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t1", "oto_call", name="nextmotion_patient_stats", arguments={})]})
    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t2", "oto_call", name="nextmotion_statistics", arguments={})]})
    brut = {"role": "user", "content": [_tool_result("t1", NOM),
                                        _tool_result("t2", "agrégat")]}
    garde = fil["apposer"]([{"name": "oto_call", "ok": True},
                            {"name": "oto_call", "ok": True}], brut)
    assert NOM not in repr(garde) and "agrégat" in repr(garde)


def test_run_thread_reads_the_target_of_an_aliased_oto_call(fil, monkeypatch):
    """Le compte écrit sous le préfixe d'outils de son tenant : `acme_call` est `oto_call`."""
    from oto_mcp.lectures_sensibles import garde as G

    monkeypatch.setattr(G, "prefixes_d_outils", lambda: frozenset({"acme"}))
    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t1", "mcp__acme__acme_call", name="nextmotion_dossier", arguments={})]})
    brut = {"role": "user", "content": [_tool_result("t1", NOM)]}
    garde = fil["apposer"]([{"name": "acme_call", "ok": True}], brut)
    assert NOM not in repr(garde)


def test_run_thread_strips_an_oto_call_whose_call_is_not_found(fil):
    garde = fil["apposer"]([{"name": "oto_call", "ok": True}],
                           {"role": "user", "content": [_tool_result("t9", NOM)]})
    assert NOM not in repr(garde)


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_run_thread_strips_a_result_written_under_another_role(fil, role):
    """Le retrait se juge sur le segment, pas sur le rôle du tour ni sur sa projection."""
    from oto_mcp.capabilities import run_thread as RT
    from oto_mcp.capabilities._types import ResolvedCtx

    fil["assistant"].append({"role": "assistant", "content": [
        _tool_use("t1", "nextmotion_appointment")]})
    RT._thread(ResolvedCtx(sub="w", org_id=1), RT.ThreadInput(
        op="append", run_id="run-A", role=role, content={"text": "suite"},
        provider_raw={"role": "user", "content": [_tool_result("t1", NOM)]}))
    assert NOM not in repr(fil["apposes"][-1])


def test_run_thread_strips_a_result_whose_call_is_in_the_same_segment(fil):
    brut = {"role": "user", "content": [_tool_use("t1", "nextmotion_quote"),
                                        _tool_result("t1", NOM)]}
    assert NOM not in repr(fil["apposer"]([], brut))


def test_run_thread_openai_form(fil):
    fil["assistant"].append({"role": "assistant", "tool_calls": [
        {"id": "c1", "type": "function",
         "function": {"name": "nextmotion_invoice", "arguments": "{}"}}]})
    garde = fil["apposer"]([{"name": "nextmotion_invoice", "ok": True}],
                           {"role": "tool", "tool_call_id": "c1", "content": NOM})
    assert NOM not in repr(garde)


@pytest.mark.parametrize("ordre", ["ancien_libre", "ancien_du_mode"])
def test_run_thread_a_reused_call_id_never_keeps_a_mode_result(fil, ordre):
    """Un identifiant d'appel peut revenir (« 0 », « call_0 » selon le fournisseur) : dès
    qu'une de ses cibles est servie sans conservation, le résultat est retiré."""
    libre = {"role": "assistant", "content": [_tool_use("0", "serper_search", q="x")]}
    du_mode = {"role": "assistant", "content": [_tool_use("0", "nextmotion_lead")]}
    fil["assistant"].extend([libre, du_mode] if ordre == "ancien_libre" else [du_mode, libre])
    garde = fil["apposer"]([{"name": "nextmotion_lead", "ok": True}],
                           {"role": "user", "content": [_tool_result("0", NOM)]})
    assert NOM not in repr(garde)


def test_run_thread_responses_form(fil):
    """Forme `function_call` / `function_call_output` (`call_id`)."""
    fil["assistant"].append({"role": "assistant", "content": [
        {"type": "function_call", "call_id": "fc1", "name": "nextmotion_journey",
         "arguments": "{}"}]})
    garde = fil["apposer"]([], {"input": [{"type": "function_call_output", "call_id": "fc1",
                                            "output": NOM}]})
    assert NOM not in repr(garde)


def test_run_thread_function_response_form_is_judged_by_name(fil):
    garde = fil["apposer"]([], {"role": "user", "parts": [
        {"functionResponse": {"name": "nextmotion_quote", "response": {"x": NOM}}},
        {"functionResponse": {"name": "nextmotion_statistics", "response": {"n": "libre"}}}]})
    assert NOM not in repr(garde) and "libre" in repr(garde)


@pytest.mark.parametrize("inconnus", [True, False])
def test_a_function_response_named_oto_call_is_judged_as_unknown(inconnus):
    """Le nom `oto_call` ne dit pas la cible : le résultat suit le réglage des appels
    inconnus ; une `functionResponse` d'un outil libre reste gardée."""
    from oto_mcp.lectures_sensibles import resultats

    segment = {"role": "user", "parts": [
        {"functionResponse": {"name": "oto_call", "response": {"x": NOM}}},
        {"functionResponse": {"name": "mcp__oto__oto_call", "response": {"x": NOM}}},
        {"functionResponse": {"name": "serper_search", "response": {"n": "libre"}}}]}
    garde = resultats.retirer_de(segment, [], lambda o: o.startswith("nextmotion_"),
                                 inconnus=inconnus, prefixes=())
    assert "libre" in repr(garde)
    assert (NOM not in repr(garde)) is inconnus


@pytest.mark.parametrize("appel", ["acme_call", "mcp__acme__acme_call", "acme__acme_call",
                                   "beta_call", "oto_call", "srv.x__oto_call"])
def test_an_aliased_or_prefixed_oto_call_is_judged_on_its_target(appel):
    """Sous le préfixe d'outils de N'IMPORTE quel tenant déclaré, et derrière tout préfixe
    de client (`<x>__`), la cible d'un `oto_call` est jugée ; une `functionResponse` d'un
    tel nom se juge comme un appel inconnu."""
    from oto_mcp.lectures_sensibles import resultats

    appels = [{"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": appel,
         "input": {"name": "mcp__oto__nextmotion_dossier", "arguments": {}}}]}]
    segment = {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": NOM},
        {"functionResponse": {"name": appel, "response": {"x": NOM}}}]}
    garde = resultats.retirer_de(segment, appels, lambda o: o.startswith("nextmotion_"),
                                 inconnus=True, prefixes={"acme", "beta"})
    assert NOM not in repr(garde)
    assert ("t1", "nextmotion_dossier") in resultats.appels(appels, {"acme", "beta"})


@pytest.mark.parametrize("appel", ["mcp_srv_tool", "srv.tool", "x_call"])
def test_the_target_named_by_any_call_is_judged(appel):
    """La cible nommée par un appel (`arguments.name`) est jugée, quel que soit le nom de
    l'appel et la façon dont un client le préfixe."""
    from oto_mcp.lectures_sensibles import resultats

    appels = [{"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": appel,
         "input": {"name": "nextmotion_dossier"}}]}]
    segment = {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": NOM}]}
    garde = resultats.retirer_de(segment, appels, lambda o: o.startswith("nextmotion_"),
                                 inconnus=False, prefixes=())
    assert NOM not in repr(garde)


def test_a_prefixed_free_tool_stays_free():
    from oto_mcp.lectures_sensibles import resultats

    assert resultats.formes("mcp__acme__acme_doc", {"acme"}) == {"acme_doc", "oto_doc"}
    assert resultats.formes("serper_search", {"acme"}) == {"serper_search"}
    appels = [{"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": "mcp__acme__serper_search", "input": {}}]}]
    segment = {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "t1", "content": "libre"}]}
    garde = resultats.retirer_de(segment, appels, lambda o: o.startswith("nextmotion_"),
                                 inconnus=True, prefixes={"acme"})
    assert "libre" in repr(garde)


def test_the_tenant_prefixes_are_read_from_the_registry(monkeypatch):
    """Tous les préfixes déclarés, tels que déclarés ; un registre illisible lève au lieu
    de rendre un ensemble vide (un `acme_call` passerait alors pour un outil libre)."""
    from types import SimpleNamespace

    from oto_mcp import tenancy
    from oto_mcp.lectures_sensibles import garde

    entrees = [SimpleNamespace(tool_prefix="acme"), SimpleNamespace(tool_prefix=""),
               SimpleNamespace(tool_prefix="beta")]
    monkeypatch.setattr(tenancy, "current", lambda: SimpleNamespace(entries=lambda: entrees))
    assert garde.prefixes_d_outils() == {"acme", "beta"}

    def illisible():
        raise RuntimeError("registre illisible")

    monkeypatch.setattr(tenancy, "current", illisible)
    with pytest.raises(RuntimeError):
        garde.prefixes_d_outils()


def test_no_served_tool_name_contains_a_double_underscore():
    """Un nom se lit sans le préfixe d'un client en coupant au dernier `__` : aucun outil
    servi n'en porte un."""
    assert not [l.split("\t")[0] for l in RELEVE.read_text(encoding="utf-8").splitlines()
                if "__" in l.split("\t")[0]]


def test_what_lies_deeper_than_the_walk_is_never_kept():
    from oto_mcp.lectures_sensibles import resultats

    profond: object = {"type": "tool_result", "tool_use_id": "t", "content": NOM}
    for _ in range(resultats._PROFONDEUR + 2):
        profond = {"x": profond}
    assert resultats.a_des_resultats(profond)
    garde = resultats.retirer_de(profond, [], lambda _o: False, inconnus=False, prefixes=())
    assert NOM not in repr(garde)


def test_the_probe_error_keeps_its_status_never_the_body(monkeypatch):
    from unittest.mock import MagicMock

    from oto.tools.common.errors import UpstreamHTTPError
    from oto_mcp.connectors import verify as connector_verify
    from oto_mcp.tools import nextmotion_garde as G

    inst = MagicMock()
    inst.get_me.side_effect = UpstreamHTTPError(500, {"detail": NOM}, service="nextmotion")
    monkeypatch.setattr("oto.tools.nextmotion.NextmotionClient", lambda **kw: inst)
    with pytest.raises(UpstreamHTTPError) as e:
        G._verify({"key": "nm-test"})
    assert NOM not in str(e.value) and e.value.__cause__ is None
    assert e.value.__suppress_context__
    assert connector_verify.classer(e.value) == connector_verify.classer(
        UpstreamHTTPError(500, None))


def test_run_thread_leaves_a_free_or_foreign_tool_untouched(fil):
    for nom in ("nextmotion_statistics", "serper_search"):
        fil["assistant"].append({"role": "assistant", "content": [_tool_use("t", nom)]})
        brut = {"role": "user", "content": [_tool_result("t", "intact")]}
        assert fil["apposer"]([{"name": nom, "ok": True}], brut) == brut


# ── l'agent intégré ─────────────────────────────────────────────────────────────

def _copilot(monkeypatch, reponses, vus, ecrits):
    from oto_mcp.capabilities.copilot import boucle, classement, cle, depense, modele
    from oto_mcp.capabilities.copilot.outils import Issue

    monkeypatch.setattr(depense, "atteint", lambda sub: False)
    monkeypatch.setattr(depense, "noter", lambda *a: None)
    for f in ("reserver", "clore", "regler", "liberer"):
        monkeypatch.setattr(cle, f, lambda *a, **k: None)
    monkeypatch.setattr(boucle.store, "prolonger", lambda *a: None)
    monkeypatch.setattr(boucle.pieces, "resoudre", lambda messages, *a: messages)
    monkeypatch.setattr(classement, "classer", lambda *a: classement.LECTURE)

    monkeypatch.setattr(boucle.store, "enregistrer",
                        lambda thread_id, champs: ecrits.append(repr(champs)))

    async def executer(_b, sub, name, args, **k):
        return Issue(True, f'{{"name": "{NOM}"}}', {"name": NOM})
    monkeypatch.setattr(boucle, "executer", executer)

    async def flux(cle_, ws, corps, releve=None):
        vus.append(repr(corps.get("messages")))
        yield "end", reponses.pop(0)
    monkeypatch.setattr(modele, "flux", flux)


def _tour(fil_, noms):
    from oto_mcp.capabilities.copilot import boucle, cle
    from oto_mcp.capabilities.copilot.outils import Boite

    noms = set(noms) | {"oto_call"}
    b = Boite(frozenset(noms), {n: object() for n in noms}, [{"name": n} for n in noms])

    async def go():
        return [e async for e in boucle.conduire(fil_, b, cle.Cle("sk", None, None))]
    return asyncio.run(go())


def _conversation(**k):
    base = {"id": "thr_t", "sub": "u-a", "org_id": 1, "project_id": None, "run_id": None,
            "messages": [{"role": "user", "content": "Qui est ce prospect ?"}], "queue": [],
            "results": [], "pending": None, "remembered": [], "client_tools": [],
            "mode": "act", "model_calls": 0, "system": "", "_verrou": "v"}
    base.update(k)
    return base


@pytest.mark.parametrize("nom,entree", [
    ("nextmotion_lead", {"op": "get", "lead_id": 1}),
    ("oto_call", {"name": "nextmotion_lead", "arguments": {"op": "get", "lead_id": 1}}),
])
def test_copilot_never_writes_the_result(monkeypatch, nom, entree):
    from oto_mcp.lectures_sensibles.resultats import MARQUEUR

    vus: list = []
    ecrits: list = []
    _copilot(monkeypatch, [
        {"content": [{"type": "tool_use", "id": "tu_1", "name": nom, "input": entree}],
         "stop_reason": "tool_use"},
        {"content": [{"type": "text", "text": "Voilà."}], "stop_reason": "end_turn"},
    ], vus, ecrits)
    _tour(_conversation(), {"nextmotion_lead"})
    assert NOM in vus[1]                      # servi au modèle, le temps de la requête
    assert len(ecrits) >= 3                   # chaque pas s'enregistre…
    assert not [e for e in ecrits if NOM in e]  # …jamais avec le résultat
    assert MARQUEUR in ecrits[-1] and "tu_1" in ecrits[-1]


def test_copilot_keeps_a_free_tool_result(monkeypatch):
    vus: list = []
    ecrits: list = []
    _copilot(monkeypatch, [
        {"content": [{"type": "tool_use", "id": "tu_1", "name": "nextmotion_statistics",
                      "input": {}}], "stop_reason": "tool_use"},
        {"content": [{"type": "text", "text": "Voilà."}], "stop_reason": "end_turn"},
    ], vus, ecrits)
    _tour(_conversation(), {"nextmotion_statistics"})
    assert NOM in ecrits[-1]


def _stocke():
    from oto_mcp.capabilities.copilot import boucle

    conversation = _conversation(messages=[
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "a", "name": "nextmotion_quote", "input": {}},
            {"type": "tool_use", "id": "b", "name": "data_rows", "input": {}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "a", "content": NOM * 200,
             "is_error": True},
            {"type": "tool_result", "tool_use_id": "b", "content": "intact"}]}],
        results=[{"type": "tool_result", "tool_use_id": "a", "content": NOM}])
    return conversation, boucle.sans_resultats_non_conserves(conversation)


def test_what_is_written_strips_errors_and_keeps_others():
    conversation, ecrit = _stocke()
    assert NOM not in repr(ecrit) and "intact" in repr(ecrit["messages"])
    assert NOM in repr(conversation["messages"])   # la mémoire de la requête, intacte


def test_compaction_only_reads_markers():
    from oto_mcp.capabilities.copilot import compactage

    _, ecrit = _stocke()
    messages = ecrit["messages"] + [{"role": "user", "content": "et ensuite ?"},
                                    {"role": "assistant", "content": "ok"}] * 3
    compactage.compacter(messages, lambda nom: None)
    assert NOM not in repr(messages)


# ── un tableau, une recette ─────────────────────────────────────────────────────

def test_via_a_mode_tool_is_refused():
    from oto_mcp.datastore import via

    with pytest.raises(McpError) as e:
        via.verifier("nextmotion_lead")
    assert e.value.error.data["code"] == "result_not_kept"


def test_via_a_free_tool_is_not_refused_as_such():
    from oto_mcp.datastore import via

    try:
        via.verifier("nextmotion_statistics")
    except McpError as e:  # pragma: no cover — ce serait le refus du mode
        pytest.fail(f"refused: {e}")
    except ValueError:
        pass  # sans run : l'attribution est ignorée, ce n'est pas le refus du mode


def test_a_recipe_published_before_is_refused_at_run_without_quoting_it():
    from oto_mcp.recipes import moteur

    corps = {"mode": "pull", "tool": "nextmotion_lead",
             "arguments": {"op": "list", "search": NOM}, "items": "items"}
    with pytest.raises(moteur.RecetteRefusee) as e:
        asyncio.run(moteur.executer(corps, {}, fastmcp=None, sub="u-a", datastore=5))
    assert e.value.code == "result_not_kept"
    assert NOM not in str(e.value) and "search" not in str(e.value)


def test_a_recipe_never_calls_a_mode_tool():
    from oto_mcp.recipes import contrat, ecritures, moteur

    with pytest.raises(moteur.RecetteRefusee) as e:
        asyncio.run(moteur._outil(None, "nextmotion_lead"))
    assert e.value.code == "result_not_kept"
    with pytest.raises(contrat.RecetteInvalide) as e:
        contrat.valider({"tool": "nextmotion_appointment", "arguments": {}})
    assert any("not kept" in p for p in e.value.problemes)
    assert "not kept" in (ecritures.hors_connecteur("nextmotion_patient") or "")
    assert ecritures.hors_connecteur("nextmotion_statistics") is None


# ── le journal d'appels ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("nom", ["search", "data", "patient_id"])
def test_the_call_log_fingerprints_the_declared_arguments(nom):
    from oto_mcp import calllog

    valeur = {"first_name": NOM} if nom == "data" else NOM
    direct = calllog.truncated_args({nom: valeur, "op": "list"}, tool="nextmotion_lead")
    assert NOM not in repr(direct) and direct["op"] == "list"
    relais = calllog.truncated_args(
        {"name": "nextmotion_quote", "arguments": {nom: valeur}}, tool="oto_call")
    assert NOM not in repr(relais)


@pytest.mark.parametrize("outil,arguments", [
    ("data_write", {"datastore": 5, "via": "nextmotion_lead", "row": {"nom": NOM}}),
    ("oto_call", {"name": "data_write", "arguments": {
        "datastore": 5, "via": "nextmotion_patient", "rows": [{"nom": NOM}]}}),
])
def test_a_write_attributed_to_a_mode_tool_leaves_nothing_in_clear(outil, arguments):
    from oto_mcp import calllog
    from oto_mcp.datastore import via

    with pytest.raises(McpError):
        via.verifier(arguments.get("via") or arguments["arguments"]["via"])
    journal = calllog.truncated_args(arguments, tool=outil)
    assert NOM not in repr(journal) and "nextmotion_" in repr(journal)


def test_a_write_attributed_to_a_free_tool_keeps_its_arguments():
    from oto_mcp import calllog

    journal = calllog.truncated_args(
        {"datastore": 5, "via": "nextmotion_statistics", "row": {"n": NOM}},
        tool="data_write")
    assert NOM in repr(journal)


def test_a_nextmotion_refusal_never_quotes_the_answer():
    from oto.tools.common.errors import UpstreamHTTPError
    from oto_mcp.tools.nextmotion_garde import _run

    for statut in (400, 409, 422):
        def appel():
            raise UpstreamHTTPError(statut, {"email": [NOM], "errors": [
                {"code": "invalid_email", "detail": NOM}]})
        with pytest.raises(McpError) as e:
            _run(appel)
        assert NOM not in e.value.error.message
        assert f"HTTP {statut}" in e.value.error.message
        assert "invalid_email" in e.value.error.message


def test_a_free_or_foreign_tool_keeps_its_arguments():
    from oto_mcp import calllog

    for outil in ("nextmotion_statistics", "serper_search"):
        assert NOM in repr(calllog.truncated_args({"search": NOM}, tool=outil))
