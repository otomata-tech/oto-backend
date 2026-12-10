"""Nextmotion — aucun outil du connecteur ne laisse son message d'erreur au journal
d'appels ni à Sentry : seul le code en reste (R52).

Ce que ce fichier verrouille :
- le connecteur est déclaré `erreurs_tues` dans son entrée du registre, et chacun de
  ses outils servis en relève, marqué lecture sensible ou non ;
- le journal d'appels garde le CODE (`nextmotion_http_<statut>`,
  `nextmotion_invalid_input`, `nextmotion_bad_request`), jamais le message, en appel
  direct comme via `oto_call` ; un outil d'un autre connecteur garde son message ;
- Sentry n'emporte ni message, ni miette, ni extra d'un outil Nextmotion ;
- le refus servi à l'appelant porte son code, et jamais le corps de la réponse amont.

Toutes les valeurs sont factices.
"""
import pathlib

import pytest

from oto_mcp.mcp_errors import McpError

NOM = "Jeanne Exemple"
RELEVE = pathlib.Path(__file__).resolve().parent / "surface_outils.txt"


def _outils_servis():
    lignes = RELEVE.read_text(encoding="utf-8").splitlines()
    return sorted(l.split("\t")[0] for l in lignes if l.startswith("nextmotion_"))


def test_the_connector_is_declared_and_every_served_tool_falls_under_it():
    from oto_mcp import providers
    from oto_mcp.lectures_sensibles import garde

    assert providers.connector_for_namespace("nextmotion").erreurs_tues
    outils = _outils_servis()
    assert len(outils) > 10 and "nextmotion_appointment" in outils
    assert [o for o in outils if not garde.erreur_tue(o)] == []


@pytest.mark.parametrize("outil", ["serper_search", "hunter_email", "", None])
def test_a_tool_of_another_connector_keeps_its_message(outil):
    from oto_mcp.lectures_sensibles import garde

    assert not garde.erreur_tue(outil)


def _refus_amont(statut=400, corps=None):
    from oto.tools.common.errors import UpstreamHTTPError
    from oto_mcp.tools.nextmotion_garde import _run

    def appel():
        raise UpstreamHTTPError(statut, corps if corps is not None else {"email": [NOM]})

    with pytest.raises(McpError) as e:
        _run(appel)
    return e.value


def test_the_served_refusal_carries_its_code_never_the_answer():
    e = _refus_amont()
    assert NOM not in e.error.message and "HTTP 400" in e.error.message
    assert e.error.data == {"code": "nextmotion_http_400"}


@pytest.mark.parametrize("outil,arguments", [
    ("nextmotion_lead", None), ("nextmotion_appointment", None),
    ("oto_call", {"name": "nextmotion_lead", "arguments": {}}),
])
def test_the_call_log_keeps_the_code_never_the_message(outil, arguments):
    from oto_mcp import calllog

    texte = calllog.erreur_journalisable(outil, _refus_amont(), arguments)
    assert NOM not in texte and "nextmotion_http_400" in texte


def test_an_input_error_and_an_argument_error_keep_their_code_only():
    from oto_mcp import calllog
    from oto_mcp.tools.nextmotion_garde import _need, _run

    def appel():
        raise ValueError(f"unknown field for {NOM}")

    with pytest.raises(McpError) as e:
        _run(appel)
    assert calllog.erreur_journalisable("nextmotion_quote", e.value) == \
        "withheld: nextmotion_invalid_input (message withheld)"
    with pytest.raises(McpError) as e:
        _need("get", patient_id=None)
    assert calllog.erreur_journalisable("nextmotion_quote", e.value) == \
        "withheld: nextmotion_bad_request (message withheld)"


def test_an_unexpected_error_keeps_its_type_only():
    from oto_mcp import calllog

    texte = calllog.erreur_journalisable("nextmotion_invoice", RuntimeError(NOM))
    assert texte == "withheld: RuntimeError (message withheld)"
    assert NOM in calllog.erreur_journalisable("serper_search", RuntimeError(NOM))


def test_sentry_takes_nothing_of_a_nextmotion_error():
    from oto_mcp import sentry_setup

    evenement = {"tags": {"mcp.tool": "nextmotion_lead"},
                 "exception": {"values": [{"type": "RuntimeError", "value": NOM}]},
                 "breadcrumbs": {"values": [{"message": NOM}]},
                 "extra": {"x": NOM}, "logentry": {"message": NOM}}
    sorti = sentry_setup._before_send(evenement, {})
    assert sorti is not None and NOM not in repr(sorti)


def test_sentry_keeps_the_message_of_another_connector():
    from oto_mcp import sentry_setup

    evenement = {"tags": {"mcp.tool": "serper_search"},
                 "exception": {"values": [{"type": "RuntimeError", "value": "boom"}]}}
    sorti = sentry_setup._before_send(evenement, {})
    assert sorti is not None and "boom" in repr(sorti)


@pytest.mark.parametrize("cible,attendu", [
    ("nextmotion_patient", "sensitive_read: target error (message withheld)"),
    ("nextmotion_lead", "withheld: target error (message withheld)"),
    ("serper_search", None),
])
def test_the_oto_call_envelope_line_keeps_no_message_of_a_target_that_withholds(cible,
                                                                                attendu):
    """La ligne d'ENVELOPPE d'`oto_call` : la cible rend son échec en donnée, sans lever ;
    le journal la lit par `ToolCallLogger.on_call_tool`."""
    import asyncio
    import types

    from oto_mcp import calllog
    from oto_mcp.tools import nextmotion_patient  # noqa: F401 — sa marque est à l'import

    lignes = []

    async def sink(row):
        lignes.append(row)

    async def identite():
        return {}

    async def suite(_context):
        return types.SimpleNamespace(
            content=[], structured_content={"tool": cible, "ok": False, "error": NOM})

    async def scenario():
        journal = calllog.ToolCallLogger(sink, server="oto", identity=identite)
        contexte = types.SimpleNamespace(message=types.SimpleNamespace(
            name="oto_call", arguments={"name": cible, "arguments": {}}))
        await journal.on_call_tool(contexte, suite)
        await asyncio.gather(*list(calllog._PENDING))

    asyncio.run(scenario())
    [ligne] = lignes
    assert ligne["ok"] is False
    if attendu is None:
        assert NOM in ligne["error"]
    else:
        assert ligne["error"] == attendu and NOM not in repr(ligne)


@pytest.mark.parametrize("outil,tu", [("nextmotion_lead", True), ("serper_search", False)])
def test_the_in_app_agent_runs_a_withheld_tool_under_en_cours(monkeypatch, outil, tu):
    """L'agent intégré : l'outil s'exécute, et son échec inattendu se journalise, sous
    `garde.en_cours` — Sentry n'en emporte ni message ni miette."""
    import asyncio

    from oto_mcp import sentry_setup
    from oto_mcp.capabilities.copilot import boucle, classement
    from oto_mcp.capabilities.copilot.outils import Boite
    from oto_mcp.lectures_sensibles import garde

    vus = {}

    async def executer(*a, **k):
        vus["pendant"] = garde.outil_en_cours()
        vus["miette"] = sentry_setup._before_breadcrumb({"message": NOM}, {})
        raise RuntimeError(NOM)

    def exception(*a, **k):
        vus["au_journal"] = garde.outil_en_cours()

    monkeypatch.setattr(boucle, "executer", executer)
    monkeypatch.setattr(boucle.logger, "exception", exception)
    monkeypatch.setattr(classement, "classer", lambda *a, **k: classement.LECTURE)
    fil = {"sub": "u", "org_id": 1, "project_id": None, "run_id": None,
           "queue": [], "results": []}
    bloc = {"id": "t1", "name": outil, "input": {}}

    async def jouer():
        return [e async for e in boucle._lancer_outil(fil, Boite(frozenset(), {}, []), bloc)]

    evenements = asyncio.run(jouer())
    assert evenements[-1]["ok"] is False
    attendu = outil if tu else None
    assert vus["pendant"] == attendu and vus["au_journal"] == attendu
    assert (vus["miette"] is None) is tu
    assert garde.outil_en_cours() is None


@pytest.mark.parametrize("outil,tu", [("nextmotion_lead", True), ("serper_search", False)])
def test_a_withheld_tool_dispatched_by_executer_cible_runs_under_en_cours(monkeypatch,
                                                                          outil, tu):
    """oto_call, une recette, une cascade : `executer_cible` exécute — échec et journal
    compris — un outil dont les erreurs sont tues sous `garde.en_cours`, sans miette."""
    import asyncio

    from oto_mcp import sentry_setup
    from oto_mcp.lectures_sensibles import garde
    from oto_mcp.tools import meta

    async def rien(*a, **k):
        return None

    async def aucune(*a, **k):
        return []

    vus = {}

    async def trace(*a, **k):
        vus["au_journal"] = garde.outil_en_cours()

    monkeypatch.setattr(meta.call_axes, "axes_for_call", lambda name: [])
    monkeypatch.setattr(meta.run_org, "pin_for_call", aucune)
    monkeypatch.setattr(meta.outils_du_travail, "exiger", rien)
    monkeypatch.setattr(meta.activation_gate, "require_active", rien)
    monkeypatch.setattr(meta.access_level_gate, "require_covered", rien)
    monkeypatch.setattr(meta.compat, "traduire", rien)
    monkeypatch.setattr(meta.budget, "ouvrir_appel", lambda *a, **k: None)
    monkeypatch.setattr(meta.access, "regler_appel", lambda *a, **k: None)
    monkeypatch.setattr(meta.access, "regler_echec", lambda *a, **k: None)
    monkeypatch.setattr(meta.access, "current_org", lambda sub: None)
    monkeypatch.setattr(meta, "_trace_target_call", trace)
    monkeypatch.setattr(meta.connector_health, "suivre_appel", rien)

    class Outil:
        parameters = {"type": "object", "properties": {}}

        async def run(self, args):
            vus["pendant"] = garde.outil_en_cours()
            vus["miette"] = sentry_setup._before_breadcrumb({"message": NOM}, {})
            raise RuntimeError(NOM)

    issue = asyncio.run(meta.executer_cible(Outil(), "u", outil, outil, {}))
    assert issue.ok is False
    attendu = outil if tu else None
    assert vus["pendant"] == attendu and vus["au_journal"] == attendu
    assert (vus["miette"] is None) is tu
    assert garde.outil_en_cours() is None
