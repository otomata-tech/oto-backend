"""Connecteur Apify — actors de scraping hébergés (api.apify.com).

Verrouille : l'entrée de registre (keyed byo-only, catégorie Prospection), la
surface MCP sous le namespace `apify`, la jointure tool↔client oto-core (garde
version-skew), la sonde « tester la connexion », et les deux endroits où le module
protège l'utilisateur : le 408 du mode synchrone doit ORIENTER vers le mode
asynchrone, et les garde-fous de coût doivent atteindre le client.
"""
import asyncio
from contextlib import ExitStack
from unittest.mock import patch

import pytest

from oto_mcp import providers
from oto_mcp.connectors import verify as connector_verify
from oto_mcp.tool_visibility import namespace_of

pytestmark = pytest.mark.usefixtures("trace_sans_base")

EXPECTED_TOOLS = {
    "apify_store_search", "apify_actors", "apify_actor",
    "apify_run_sync", "apify_run", "apify_run_status", "apify_abort_run",
    "apify_dataset_items",
}


@pytest.fixture(scope="module")
def all_tools():
    from fastmcp import FastMCP
    from oto_mcp.tools import register_all

    m = FastMCP("t")
    register_all(m)
    return {t.name for t in asyncio.run(m._list_tools())}


def _tool(name):
    from fastmcp import FastMCP
    from oto_mcp.tools import apify

    m = FastMCP("t")
    apify.register(m)
    return asyncio.run(m.get_tool(name))


# --- registre -----------------------------------------------------------------

def test_apify_is_keyed_connector_platform_grant_only():
    c = providers.REGISTRY["apify"]
    assert c.kind == "tools"
    assert c.keyed and c.secret_kind == "api_key"
    assert c.auth_modes == frozenset({"byo_user", "byo_org", "platform"})
    # platform sur grant explicite (revente au crédit) : jamais en libre-service.
    assert c.platform_key_open is False
    assert c.default_quota == 0
    assert "apify" in providers.KEY_PROVIDERS
    assert c.category == "Web search & scraping"
    assert c.publisher_name == "Apify"


def test_apify_has_onboarding_doc():
    kinds = {s.kind for s in providers.REGISTRY["apify"].doc_sections}
    assert {"prerequisite", "usage"} <= kinds


# --- surface MCP --------------------------------------------------------------

def test_apify_tools_register_under_namespace(all_tools):
    assert EXPECTED_TOOLS <= all_tools
    assert all(namespace_of(t) == "apify"
               for t in all_tools if t.startswith("apify_"))


def test_verify_probe_registered(all_tools):
    # La sonde s'enregistre dans `register(mcp)` — au boot, `_build_mcp` → `register_all`.
    # `all_tools` rejoue ce chemin : sans lui, ce test ne passait que si un AUTRE test du
    # même processus l'avait déjà fait (rouge isolé, révélé par la suite en parts, #1111).
    assert connector_verify.supports("apify")


# --- jointure tool ↔ client oto-core (garde version-skew) ---------------------

def test_client_exposes_methods_called_by_tools():
    from oto.tools.apify.client import ApifyClient
    for meth in ("store_search", "actors", "actor",
                 "run", "run_status", "abort_run", "dataset_items"):
        assert callable(getattr(ApifyClient, meth, None)), f"ApifyClient.{meth} manquant"


# --- garde-fous de coût & orientation sur 408 ---------------------------------

@pytest.fixture(autouse=True)
def _sans_base():
    """Ces tests ne parlent pas à la base : le suivi des lancements a son fichier
    (`test_apify_spend_control.py`), et son repli journalise."""
    with patch("oto_mcp.tools.apify._hors_du_lanceur", return_value=False), \
            patch("oto_mcp.tools.apify._plafond_par_defaut", return_value=5.0), \
            patch("oto_mcp.tools.apify._plafond_max", return_value=25.0), \
            patch("oto_mcp.tools.apify._borne_byok", return_value=1000.0), \
            patch("oto_mcp.tools.apify._org_de_l_appel", return_value=None), \
            patch("oto_mcp.tools.apify._org_qui_prete", return_value=None):
        yield


def _with_fake_client():
    key = patch("oto_mcp.access.resolve_api_key", return_value=("fake-key", False))
    cls = patch("oto.tools.apify.client.ApifyClient")
    return key, cls


def test_run_sync_forwards_cost_guards():
    key, cls = _with_fake_client()
    with key, cls as client_cls:
        inst = client_cls.return_value
        inst.run.return_value = {"data": {"id": "r1", "status": "SUCCEEDED",
                                          "usageTotalUsd": 0.01,
                                          "defaultDatasetId": "ds1"}}
        inst.dataset_items.return_value = []
        _tool("apify_run_sync").fn(
            actor_id="apify/google-maps-scraper",
            run_input={"searchStringsArray": ["boulangerie Marseille"]},
            max_items=20, max_total_charge_usd=1.5,
        )

        kwargs = inst.run.call_args.kwargs
        assert kwargs["max_items"] == 20
        assert kwargs["max_total_charge_usd"] == 1.5
        assert kwargs["wait_for_finish"] == 60, "Apify plafonne waitForFinish à 60 s"


def test_sync_timeout_points_to_the_async_path():
    """Un 408 amont (ex. au lancement) garde son orientation vers le mode asynchrone."""
    from oto_mcp.mcp_errors import McpError
    from oto.tools.common.errors import UpstreamHTTPError

    key, cls = _with_fake_client()
    with key, cls as client_cls:
        client_cls.return_value.run.side_effect = UpstreamHTTPError(
            408, {"error": "timeout"}, service="apify")
        with pytest.raises(McpError, match="apify_run_status"):
            _tool("apify_run_sync").fn(actor_id="apify/x")


# --- la ligne FACTURÉE : le coût réel d'un run TERMINÉ, une fois par run -------
#
# `apify_run_status` est le seul outil qui lit le coût d'un run (`usageTotalUsd`).
# Il le trace en micro-dollars (unité de Jev) avec le run pour JOB de la ligne
# (`apify_run_id`, servi `job_id` par la lentille) — et SEULEMENT quand le run est
# dans un état terminal : avant, le chiffre est partiel, et un facturier qui garde
# le premier chiffre vu pour un job garderait celui-là.

RUN = "HG7ML7M8z78YcAPEB"   # la FORME d'un id de run Apify, fictif


def _statut(reponse, run_id=RUN, **kwargs):
    """Appelle `apify_run_status` sur une réponse amont donnée ; rend
    `(sortie, traces)` — `traces` = chaque `note_call_trace` de l'appel."""
    key, cls = _with_fake_client()
    with key, cls as client_cls, \
            patch("oto_mcp.tools.apify.session_org.note_call_trace") as trace:
        client_cls.return_value.api_key = "fake-key"   # `ApifyClient(api_key=…)`
        client_cls.return_value.run_status.return_value = reponse
        out = _tool("apify_run_status").fn(run_id=run_id, **kwargs)
    return out, [c.kwargs for c in trace.call_args_list]


def _sans_recu(out):
    """La réponse sans le reçu que l'outil AJOUTE à un dict (`apify_recu`)."""
    return ({k: v for k, v in out.items() if k != "receipt"} if isinstance(out, dict)
            else out)


@pytest.mark.parametrize("status", ["SUCCEEDED", "FAILED", "TIMED-OUT", "ABORTED"])
def test_a_finished_run_traces_its_cost_in_microdollars_and_its_run(status):
    """Un run en échec, coupé ou arrêté a coûté aussi : les quatre états terminaux."""
    reponse = {"data": {"id": RUN, "status": status, "usageTotalUsd": 0.0421,
                        "defaultDatasetId": "ds1"}}
    out, traces = _statut(reponse)
    assert traces == [{"quantity": 42100, "apify_run_id": RUN}]
    assert _sans_recu(out) == reponse, \
        "la réponse est servie telle quelle, son reçu AJOUTÉ (`apify_recu`)"


@pytest.mark.parametrize("status", ["READY", "RUNNING", "TIMING-OUT", "ABORTING",
                                    "", "succeeded"])
def test_a_run_that_is_not_finished_traces_a_free_poll_without_its_job(status):
    """Le coût n'est pas final : la consultation trace 0 (gratuite, jamais NULL que le
    registre lirait 1) et SANS le run — un facturier qui garde le premier chiffre d'un
    job garderait sinon un partiel. `TIMING-OUT` et `ABORTING` sont des états de
    TRANSITION, pas des états terminaux."""
    _, traces = _statut({"data": {"id": RUN, "status": status, "usageTotalUsd": 0.5}})
    assert traces == [{"quantity": 0}]


@pytest.mark.parametrize("run", [
    {"id": RUN, "status": "SUCCEEDED"},                               # champ absent
    {"id": RUN, "status": "SUCCEEDED", "usageTotalUsd": None},
    {"id": RUN, "status": "SUCCEEDED", "usageTotalUsd": "0.04"},      # pas un nombre
    {"id": RUN, "status": "SUCCEEDED", "usageTotalUsd": True},
    {"id": RUN, "status": "SUCCEEDED", "usageTotalUsd": -0.01},
    {"id": RUN, "status": "SUCCEEDED", "usageTotalUsd": float("nan")},
    {"id": RUN, "status": "SUCCEEDED", "usageTotalUsd": float("inf")},
])
def test_a_finished_run_without_a_readable_cost_traces_0_and_says_so(run, caplog):
    """Un chiffre absent n'est pas un zéro facturé, un chiffre deviné serait facturé,
    et un chiffre muet serait perdu : 0 sans le run, et un avertissement qui nomme le
    run et le TYPE reçu — jamais la valeur."""
    with caplog.at_level("WARNING", logger="oto_mcp.tools.apify"):
        _, traces = _statut({"data": run})
    assert traces == [{"quantity": 0}]
    assert len(caplog.records) == 1 and RUN in caplog.records[0].getMessage()


@pytest.mark.parametrize("status", [None, ["SUCCEEDED"], 3])
def test_an_unreadable_status_traces_0_and_says_so(status, caplog):
    with caplog.at_level("WARNING", logger="oto_mcp.tools.apify"):
        _, traces = _statut({"data": {"id": RUN, "status": status, "usageTotalUsd": 0.5}})
    assert traces == [{"quantity": 0}]
    assert len(caplog.records) == 1 and RUN in caplog.records[0].getMessage()


@pytest.mark.parametrize("usd,micro", [
    (0, 0),                    # mesuré, rien à facturer : un 0 TRACÉ
    (0.0, 0),
    (1, 1_000_000),
    (0.000001, 1),
    (0.0000004, 1),            # arrondi au micro-dollar SUPÉRIEUR, comme Jev
    (3 * 1e-05, 30),           # 3.0000000000000004e-05 : pas 31
    (12.345678, 12_345_678),
])
def test_the_cost_is_rounded_up_to_the_microdollar_like_jev(usd, micro):
    from oto_mcp.tools import jev

    _, traces = _statut({"data": {"id": RUN, "status": "SUCCEEDED", "usageTotalUsd": usd}})
    assert traces == [{"quantity": micro, "apify_run_id": RUN}]
    assert micro == jev._microdollars(usd), "même unité et même arrondi que Jev"


def test_the_job_is_the_run_apify_names_else_the_one_that_was_asked():
    """L'id de la RÉPONSE fait foi ; sans lui, celui de l'appel — jamais une ligne
    facturable sans job, que le facturier ne saurait pas compter une seule fois."""
    fini = {"status": "SUCCEEDED", "usageTotalUsd": 0.01}
    _, traces = _statut({"data": {**fini, "id": RUN}}, run_id="3KH8gEpp4d8uQSe8T")
    assert traces == [{"quantity": 10000, "apify_run_id": RUN}]
    _, traces = _statut({"data": dict(fini)}, run_id=RUN)
    assert traces == [{"quantity": 10000, "apify_run_id": RUN}]


def test_a_flat_answer_is_read_like_the_enveloped_one():
    """Le client oto-core rend l'enveloppe `{data: {…}}` de l'API v2 ; un corps à plat
    se lit pareil plutôt que de cesser de facturer en silence."""
    _, traces = _statut({"id": RUN, "status": "SUCCEEDED", "usageTotalUsd": 0.002})
    assert traces == [{"quantity": 2000, "apify_run_id": RUN}]


@pytest.mark.parametrize("reponse", [{}, {"data": None}, {"data": []}, [], None])
def test_an_unreadable_answer_traces_0_says_so_and_does_not_break_the_call(reponse, caplog):
    with caplog.at_level("WARNING", logger="oto_mcp.tools.apify"):
        out, traces = _statut(reponse)
    assert traces == [{"quantity": 0}] and _sans_recu(out) == reponse
    assert len(caplog.records) == 1 and RUN in caplog.records[0].getMessage()


def test_a_refused_status_call_traces_nothing():
    from oto_mcp.mcp_errors import McpError
    from oto.tools.common.errors import UpstreamHTTPError

    key, cls = _with_fake_client()
    with key, cls as client_cls, \
            patch("oto_mcp.tools.apify.session_org.note_call_trace") as trace:
        client_cls.return_value.run_status.side_effect = UpstreamHTTPError(
            404, {"error": "not found"}, service="apify")
        with pytest.raises(McpError):
            _tool("apify_run_status").fn(run_id=RUN)
    trace.assert_not_called()


def test_every_other_apify_tool_traces_a_free_call():
    """Lancer, arrêter, lire : chacun trace 0 — jamais NULL, que le registre lirait 1 —
    même quand l'amont rend un run TERMINÉ avec son coût (`apify_run` avec
    `wait_for_finish`, `apify_abort_run`). Le coût d'un run se relève par
    `apify_run_status` — et par `apify_run_sync` pour le run qu'il a lui-même mené à
    terme (tests plus bas)."""
    fini = {"data": {"id": RUN, "status": "SUCCEEDED", "usageTotalUsd": 0.5,
                     "defaultDatasetId": "ds1"}}
    appels = {
        "apify_run": ("run", {"actor_id": "apify/x", "wait_for_finish": 60}),
        "apify_abort_run": ("abort_run", {"run_id": RUN}),
        "apify_dataset_items": ("dataset_items", {"dataset_id": "WkzbQMuFYuamGv3YF"}),
        "apify_actor": ("actor", {"actor_id": "apify/x"}),
        "apify_actors": ("actors", {}),
        "apify_store_search": ("store_search", {"search": "maps"}),
    }
    assert set(appels) == EXPECTED_TOOLS - {"apify_run_status", "apify_run_sync"}
    for outil, (methode, kwargs) in appels.items():
        key, cls = _with_fake_client()
        with key, cls as client_cls, \
                patch("oto_mcp.tools.apify.session_org.note_call_trace") as trace:
            getattr(client_cls.return_value, methode).return_value = fini
            _tool(outil).fn(**kwargs)
        assert [c.kwargs for c in trace.call_args_list] == [{"quantity": 0}], outil


# --- apify_run_sync : lancer, attendre par tranches, relever le coût du run --------
#
# Le point d'entrée synchrone d'Apify ne rend que les éléments (ni id de run ni coût) :
# un run passé par lui n'était JAMAIS facturé. L'outil lance donc le run, l'attend par
# tranches de 60 s (plafond de `waitForFinish`) dans 300 s au total, lit son dataset, et
# trace le coût du run TERMINÉ comme `apify_run_status` — même unité, même job.

def _sync(run_reponse, statuts=(), items=None, horloge=None, **kwargs):
    """Appelle `apify_run_sync` : `run` rend `run_reponse`, chaque `run_status` le
    statut suivant de `statuts` (une exception y est levée), `dataset_items` rend
    `items` (ou la lève si c'en est une). Rend `(sortie | exception, traces, client)`."""
    from oto_mcp.mcp_errors import McpError

    key, cls = _with_fake_client()
    with ExitStack() as pile:
        pile.enter_context(key)
        inst = pile.enter_context(cls).return_value
        inst.api_key = "fake-key"   # `ApifyClient(api_key=…)`
        trace = pile.enter_context(
            patch("oto_mcp.tools.apify.session_org.note_call_trace"))
        if horloge is not None:
            pile.enter_context(
                patch("oto_mcp.tools.apify._maintenant", side_effect=horloge))
        inst.run.return_value = run_reponse
        inst.run_status.side_effect = list(statuts)
        if isinstance(items, Exception):
            inst.dataset_items.side_effect = items
        else:
            inst.dataset_items.return_value = [{"a": 1}] if items is None else items
        try:
            out = _tool("apify_run_sync").fn(actor_id="apify/x", **kwargs)
        except McpError as e:
            out = e
    return out, [c.kwargs for c in trace.call_args_list], inst


def _r(status, usd=0.0421):
    return {"data": {"id": RUN, "status": status, "usageTotalUsd": usd,
                     "defaultDatasetId": "ds1"}}


def test_run_sync_finished_at_once_returns_the_items_and_bills_the_run():
    out, traces, inst = _sync(_r("SUCCEEDED"), limit=5, fields=["title"])
    assert out == [{"a": 1}], "même forme qu'avant : la LISTE des éléments"
    assert traces == [{"quantity": 42100, "apify_run_id": RUN}]
    inst.run_status.assert_not_called()
    inst.dataset_items.assert_called_once_with("ds1", limit=5, fields=["title"])


def test_run_sync_waits_by_slices_until_the_run_finishes_then_bills_once():
    out, traces, inst = _sync(_r("RUNNING", 0.01),
                              statuts=[_r("RUNNING", 0.02), _r("SUCCEEDED", 0.03)],
                              horloge=[0, 70, 140])
    assert out == [{"a": 1}]
    assert traces == [{"quantity": 30000, "apify_run_id": RUN}], \
        "seul le coût FINAL est tracé, une fois — jamais un partiel"
    waits = [c.kwargs["wait_for_finish"] for c in inst.run_status.call_args_list]
    assert waits == [60, 60]


def test_run_sync_never_waits_past_300_s_in_all():
    _, _, inst = _sync(_r("RUNNING"), statuts=[_r("SUCCEEDED")], horloge=[0, 270])
    assert inst.run_status.call_args.kwargs["wait_for_finish"] == 30


def test_run_sync_out_of_budget_names_the_run_bills_nothing_and_aborts_nothing():
    """Le run continue chez Apify : l'erreur le nomme pour `apify_run_status`, qui
    relèvera son coût une fois terminé — rien n'est tracé ici, donc rien deux fois."""
    from oto_mcp.mcp_errors import McpError

    out, traces, inst = _sync(_r("RUNNING"), statuts=[_r("RUNNING")] * 5,
                              horloge=[0, 100, 200, 299.5])
    assert isinstance(out, McpError)
    assert RUN in str(out) and "apify_run_status" in str(out)
    assert traces == [{"quantity": 0}]
    inst.abort_run.assert_not_called()
    inst.dataset_items.assert_not_called()


@pytest.mark.parametrize("status", ["FAILED", "TIMED-OUT", "ABORTED"])
def test_run_sync_on_a_run_that_did_not_succeed_is_billed_and_answered(status):
    """Un run en échec a coûté, et une erreur n'est pas un appel facturé : il est
    relevé ICI et RENDU (pas levé), avec ce qu'il a produit et son run id."""
    out, traces, inst = _sync(_r(status), items=[{"partiel": 1}])
    assert out["run_id"] == RUN and out["status"] == status
    assert RUN in out["error"] and "apify_run_status" in out["error"]
    assert out["items"] == [{"partiel": 1}]
    assert traces == [{"quantity": 42100, "apify_run_id": RUN}]
    inst.dataset_items.assert_called_once()


def _ppe(usd, comptes, reserves):
    """Un run pay-per-event : `usageTotalUsd` ne compte que les événements RÉSERVÉS."""
    run = _r("SUCCEEDED", usd=usd)
    run["data"].update({
        "chargedEventCounts": comptes,
        "accountedChargedEventCounts": reserves,
        "pricingInfo": {"pricingModel": "PAY_PER_EVENT", "pricingPerEvent": {
            "actorChargeEvents": {
                "place-scraped": {"eventPriceUsd": 0.003},
                "filter-applied": {"eventPriceUsd": 0.001},
                "apify-actor-start": {"eventPriceUsd": 0.00005}}}}})
    return run


def test_events_counted_but_not_yet_booked_are_billed_at_their_price():
    """Mesuré le 14/10/2026 (run Dlvmeb19jTs5K0k1a, Google Maps, 3 lieux) : $0.0002 à
    SUCCEEDED (le démarrage seul), $0.0122 neuf secondes plus tard. Le facturier garde
    le PREMIER chiffre d'un job : l'écart se chiffre ici, au prix de l'acteur."""
    tot = {"place-scraped": 3, "filter-applied": 3, "apify-actor-start": 4}
    tot_0 = {"place-scraped": 0, "filter-applied": 0, "apify-actor-start": 4}
    _, avant, _ = _sync(_ppe(0.0002, tot, tot_0))
    _, apres, _ = _sync(_ppe(0.0122, tot, tot))
    assert avant == apres == [{"quantity": 12200, "apify_run_id": RUN}]


def test_a_run_without_event_counts_bills_its_usage_total():
    """Un acteur payé à l'usage (pas d'événements) : `usageTotalUsd` seul, inchangé."""
    _, traces, _ = _sync(_r("SUCCEEDED", usd=0.0421))
    assert traces == [{"quantity": 42100, "apify_run_id": RUN}]


@pytest.mark.parametrize("absent", [True, False])
def test_without_booked_counts_the_cost_is_not_final_and_it_is_said(absent, caplog):
    """Sans `accountedChargedEventCounts` (absent, ou `null` — le type que l'API
    déclare), rien ne dit ce que `usageTotalUsd` contient déjà : ajouter tous les
    événements comptés pourrait les facturer deux fois (0,0244), `usageTotalUsd` seul
    pourrait être la sous-facturation signalée le 12/11/2026. Le chiffre n'est pas final :
    0 SANS le job, le relevé de nuit facture le run une fois tout réservé, et le
    journal le dit."""
    run = _ppe(0.0122, {"place-scraped": 3, "filter-applied": 3}, None)
    if absent:
        del run["data"]["accountedChargedEventCounts"]
    with caplog.at_level("WARNING", logger="oto_mcp.tools.apify"):
        _, traces, _ = _sync(run)
    assert traces == [{"quantity": 0}]
    assert len(caplog.records) == 1
    assert RUN in caplog.records[0].getMessage()
    assert "apify_run_sync" in caplog.records[0].getMessage()


def test_an_event_not_booked_without_a_readable_price_defers_the_bill_and_says_so(caplog):
    """Un événement compté, pas encore réservé et sans prix lisible : le chiffre n'est
    pas FINAL. Le facturer à ce qui est réservé (0,0002 + 3 × 0,003) en ferait le
    premier chiffre du job — la sous-facturation pour de bon (12/11/2026). 0 SANS le job :
    la lecture suivante ou le relevé de nuit facture le vrai chiffre, et le journal
    le dit."""
    run = _ppe(0.0002, {"place-scraped": 3, "mystery-event": 5},
               {"place-scraped": 0, "mystery-event": 0})
    with caplog.at_level("WARNING", logger="oto_mcp.tools.apify"):
        _, traces, _ = _sync(run)
    assert traces == [{"quantity": 0}]
    assert len(caplog.records) == 1
    assert "mystery-event" in caplog.records[0].getMessage()
    assert RUN in caplog.records[0].getMessage()


def test_an_event_already_booked_needs_no_price():
    """Tout est réservé : `usageTotalUsd` est le chiffre final, prix lisible ou non."""
    run = _ppe(0.0122, {"place-scraped": 3, "mystery-event": 5},
               {"place-scraped": 3, "mystery-event": 5})
    _, traces, _ = _sync(run)
    assert traces == [{"quantity": 12200, "apify_run_id": RUN}]


# --- prix PAR PALIER : la plupart du Store (signalé le 12/11/2026) ---------------
#
# harvestapi/linkedin-company-employees (et la plupart des acteurs du Store) ne porte
# plus `eventPriceUsd` : ses événements sont tarifés par palier d'abonnement
# (`eventTieredPricingUsd`, FREE … DIAMOND), la forme lue sur sa carte publique le
# 15/11/2026. L'écart non réservé n'était donc jamais chiffré, et un run lu à
# SUCCEEDED se facturait 0 (rien de réservé) ou le seul démarrage (0,02 $).

def _palier_ppe(usd, comptes, reserves):
    run = _r("SUCCEEDED", usd=usd)
    run["data"].update({
        "chargedEventCounts": comptes,
        "accountedChargedEventCounts": reserves,
        "pricingInfo": {"pricingModel": "PAY_PER_EVENT", "pricingPerEvent": {
            "actorChargeEvents": {
                "short-profile": {"eventTieredPricingUsd": {
                    "FREE": {"tieredEventPriceUsd": 0.003},
                    "BRONZE": {"tieredEventPriceUsd": 0.003},
                    "GOLD": {"tieredEventPriceUsd": 0.0015}}},
                "actor-start": {"eventTieredPricingUsd": {
                    "FREE": {"tieredEventPriceUsd": 0.02},
                    "BRONZE": {"tieredEventPriceUsd": 0.02},
                    "GOLD": {"tieredEventPriceUsd": 0.015}}}}}}})
    return run


def _sync_au_palier(run, palier):
    """`_sync`, l'abonnement du compte étant `palier` (None = illisible) ; rend aussi
    les lectures du palier."""
    with patch("oto_mcp.tools.apify._palier", return_value=palier) as lu:
        out, traces, inst = _sync(run)
    for appel in lu.call_args_list:
        assert appel.args == ("fake-key",), "the tier of the key that ran the run"
    return out, traces, lu


@pytest.mark.parametrize("reserves,usd", [
    ({}, 0.0),                                         # rien de réservé : était 0
    ({"actor-start": 1, "short-profile": 0}, 0.02),    # le démarrage seul : était 20000
    ({"actor-start": 1, "short-profile": 25}, 0.095),  # tout réservé : déjà juste
])
def test_a_tiered_run_bills_its_real_cost_whatever_apify_booked_so_far(reserves, usd):
    """25 profils `short` sur un compte BRONZE : 0,02 + 25 × 0,003 = 0,095 $, que la
    lecture arrive avant, pendant ou après la réservation d'Apify."""
    comptes = {"actor-start": 1, "short-profile": 25}
    _, traces, _ = _sync_au_palier(_palier_ppe(usd, comptes, reserves), "BRONZE")
    assert traces == [{"quantity": 95000, "apify_run_id": RUN}]


def test_a_tiered_run_is_priced_at_the_account_tier_not_the_highest():
    """Le plafond prend le palier le plus cher ; une facture prend celui du compte."""
    comptes = {"actor-start": 1, "short-profile": 8}
    _, traces, _ = _sync_au_palier(_palier_ppe(0.0, comptes, {}), "GOLD")
    assert traces == [{"quantity": 27000, "apify_run_id": RUN}]   # 0,015 + 8 × 0,0015


def test_the_tier_is_read_only_when_a_tiered_gap_must_be_priced():
    comptes = {"actor-start": 1, "short-profile": 8}
    _, traces, lu = _sync_au_palier(_palier_ppe(0.044, comptes, comptes), "BRONZE")
    assert traces == [{"quantity": 44000, "apify_run_id": RUN}]
    lu.assert_not_called()
    _, _, lu = _sync_au_palier(_palier_ppe(0.0, comptes, {}), "BRONZE")
    assert lu.call_count == 1, "deux événements à palier, une seule lecture"


@pytest.mark.parametrize("palier", [None, "PLATINUM"])
def test_a_tiered_gap_without_the_account_tier_price_defers_the_bill(palier, caplog):
    """Palier illisible, ou absent de la carte : rien de deviné, rien de partiel —
    0 SANS le job, et la fiche de lancement reste ouverte pour le relevé."""
    comptes = {"actor-start": 1, "short-profile": 25}
    with patch("oto_mcp.tools.apify._hors_du_lanceur") as hors, \
            caplog.at_level("WARNING", logger="oto_mcp.tools.apify"):
        _, traces, _ = _sync_au_palier(_palier_ppe(0.02, comptes, {"actor-start": 1}),
                                       palier)
    assert traces == [{"quantity": 0}]
    hors.assert_not_called()
    assert len(caplog.records) == 1
    assert "short-profile" in caplog.records[0].getMessage()


def test_a_priced_gap_above_the_run_ceiling_defers_the_bill(caplog):
    """Apify ne facture jamais un run au-delà de son plafond : un écart chiffré qui le
    dépasse est un prix faux (palier mal lu), pas un coût. Rien de facturé, la fiche
    reste ouverte, le relevé prendra le chiffre d'Apify."""
    comptes = {"actor-start": 1, "short-profile": 25}
    run = _palier_ppe(0.02, comptes, {"actor-start": 1})
    run["data"]["options"] = {"maxTotalChargeUsd": 0.05}
    with patch("oto_mcp.tools.apify._hors_du_lanceur") as hors, \
            caplog.at_level("WARNING", logger="oto_mcp.tools.apify"):
        _, traces, _ = _sync_au_palier(run, "BRONZE")
    assert traces == [{"quantity": 0}]
    hors.assert_not_called()
    assert any("ceiling" in r.getMessage() for r in caplog.records)


def test_run_status_prices_a_tiered_gap_too():
    comptes = {"actor-start": 1, "short-profile": 25}
    with patch("oto_mcp.tools.apify._palier", return_value="BRONZE"):
        _, traces = _statut(_palier_ppe(0.0, comptes, {}))
    assert traces == [{"quantity": 95000, "apify_run_id": RUN}]


class _Reponse:
    def __init__(self, corps, statut=200):
        self.corps, self.status_code = corps, statut

    def raise_for_status(self):
        import requests
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self.corps


def test_the_tier_is_the_plan_of_the_account_read_once_per_key(monkeypatch):
    import requests
    from oto_mcp.tools import apify

    monkeypatch.setattr(apify, "_paliers_lus", {})
    with patch.object(requests, "get",
                      return_value=_Reponse({"data": {"plan": {"tier": "BRONZE"}}})) as get:
        assert apify._palier("k1") == "BRONZE"
        assert apify._palier("k1") == "BRONZE"
        assert get.call_count == 1, "gardé pour la clé"
        assert get.call_args.kwargs["headers"] == {"Authorization": "Bearer k1"}
        apify._palier("k2")
        assert get.call_count == 2, "une autre clé, un autre compte"
    assert all("k1" not in empreinte for empreinte in apify._paliers_lus), \
        "la clé elle-même n'est jamais gardée"


@pytest.mark.parametrize("reponse", [
    _Reponse({}, 403), _Reponse({"data": {"plan": {}}}), _Reponse({"data": None}),
    _Reponse([]), None,                  # None : le réseau tombe
])
def test_an_unreadable_tier_is_none_said_and_not_kept(reponse, monkeypatch, caplog):
    import requests
    from oto_mcp.tools import apify

    monkeypatch.setattr(apify, "_paliers_lus", {})
    effet = {"side_effect": requests.ConnectionError("down")} if reponse is None \
        else {"return_value": reponse}
    with patch.object(requests, "get", **effet) as get, \
            caplog.at_level("WARNING", logger="oto_mcp.tools.apify"):
        assert apify._palier("k") is None
        apify._palier("k")
    assert get.call_count == 2, "un échec n'est pas gardé"
    assert caplog.records


def test_run_sync_bills_a_finished_run_even_when_its_output_cannot_be_read():
    """Le run est terminé, donc il a coûté : il est relevé AVANT la lecture du
    dataset, et l'échec de lecture est RENDU (seul un appel répondu est facturé),
    avec le run et le dataset pour la reprise — jamais un second lancement."""
    from oto.tools.common.errors import UpstreamHTTPError

    erreur = UpstreamHTTPError(503, "unavailable", service="apify")
    out, traces, inst = _sync(_r("SUCCEEDED"), items=erreur)
    assert traces == [{"quantity": 42100, "apify_run_id": RUN}]
    assert out["run_id"] == RUN and out["status"] == "SUCCEEDED"
    assert out["dataset_id"] == "ds1" and out["items"] is None
    assert RUN in out["error"] and "apify_dataset_items" in out["error"]


def test_run_sync_names_the_run_when_waiting_for_it_fails():
    """Une panne PENDANT l'attente : le run existe et tourne encore — l'erreur le
    nomme pour `apify_run_status`, rien n'est facturé ici (son coût n'est pas final)."""
    from oto.tools.common.errors import UpstreamHTTPError
    from oto_mcp.mcp_errors import McpError

    erreur = UpstreamHTTPError(503, "unavailable", service="apify")
    out, traces, inst = _sync(_r("RUNNING"), statuts=[erreur], horloge=[0, 10])
    assert isinstance(out, McpError)
    assert RUN in str(out) and "apify_run_status" in str(out)
    assert traces == []
    inst.dataset_items.assert_not_called()


def test_a_cost_warning_names_the_tool_that_read_it(caplog):
    run = _r("SUCCEEDED", usd=None)
    with caplog.at_level("WARNING", logger="oto_mcp.tools.apify"):
        _sync(run)
        _statut(run)
    noms = [r.getMessage().split(" ")[0] for r in caplog.records]
    assert noms == ["apify_run_sync", "apify_run_status"]


@pytest.mark.parametrize("reponse", [{}, {"data": {"status": "READY"}}, None])
def test_run_sync_without_a_run_id_fails_loudly(reponse):
    from oto_mcp.mcp_errors import McpError

    out, _, _ = _sync(reponse)
    assert isinstance(out, McpError) and "run id" in str(out)


def test_the_run_reaches_the_journal_as_the_job_of_the_billed_line():
    """Bout en bout sur le VRAI relevé (pas un mock) : ce que l'outil consigne passe la
    liste fermée des args journalisés et la lentille le lit sous ce nom comme `job_id` ;
    l'argument `run_id`, lui, n'est PAS un nom de job — d'autres outils le portent pour
    autre chose (`run_finish`). Clé qui facture : gardée sur la ligne CIBLE d'un
    `oto_call`, jamais sur l'enveloppe."""
    from oto_mcp import server, session_org
    from oto_mcp.calllog import apply_call_trace, truncated_args
    from oto_mcp.db import usage as dbu
    from oto_mcp.tools import meta

    assert "apify_run_id" in server._TRACED_ARGS
    assert "apify_run_id" in dbu.BILLABLE_JOB_ARGS
    assert "apify_run_id" in meta._BILLING_TRACE_KEYS
    assert "run_id" not in dbu.BILLABLE_JOB_ARGS and "job_id" not in dbu.BILLABLE_JOB_ARGS

    key, cls = _with_fake_client()
    releve: dict = {}
    tok = session_org.set_call_trace(releve)
    try:
        with key, cls as client_cls:
            client_cls.return_value.run_status.return_value = {
                "data": {"id": RUN, "status": "SUCCEEDED", "usageTotalUsd": 0.0421}}
            _tool("apify_run_status").fn(run_id=RUN)
    finally:
        session_org.reset_call_trace(tok)

    row = apply_call_trace(
        {"args": truncated_args({"run_id": RUN}, tool="apify_run_status")},
        releve, server._TRACED_ARGS)
    assert row["quantity"] == 42100
    assert row["args"] == {"run_id": RUN, "apify_run_id": RUN}


# --- Une coupure réseau sur l'attente d'un run (Total Energies, 17/12/2026) ----------
#
# Le client ne rejoue que des statuts HTTP : un read timeout sur `GET /actor-runs/{id}`
# remontait nu, sans le run. L'attente est un GET idempotent : elle est rejouée, et un
# échec final nomme le run pour `apify_run_status`.

def test_run_sync_replays_a_poll_cut_by_a_read_timeout():
    import requests

    coupure = requests.ReadTimeout("Read timed out. (read timeout=90)")
    out, traces, inst = _sync(_r("RUNNING"), statuts=[coupure, _r("SUCCEEDED")],
                              horloge=[0, 100, 110])
    assert out == [{"a": 1}]
    assert inst.run_status.call_count == 2
    assert [c.kwargs["timeout"] for c in inst.run_status.call_args_list] == [75, 75], \
        "le read timeout suit l'attente demandée, sous le budget"
    assert traces == [{"quantity": 42100, "apify_run_id": RUN}]
    inst.run.assert_called_once()


def test_run_sync_names_the_run_when_the_poll_keeps_timing_out():
    import requests
    from oto_mcp.mcp_errors import McpError

    coupures = [requests.ReadTimeout("t"), requests.ConnectionError("reset"),
                requests.ReadTimeout("t")]
    out, traces, inst = _sync(_r("RUNNING"), statuts=coupures, horloge=[0, 10, 20, 30])
    assert isinstance(out, McpError)
    assert RUN in str(out) and "apify_run_status" in str(out)
    assert "ReadTimeout" in str(out)
    assert inst.run_status.call_count == 3
    inst.run.assert_called_once()   # le lancement n'est jamais rejoué
    inst.dataset_items.assert_not_called()
    assert traces == []


def test_run_sync_a_success_resets_the_tolerated_cuts():
    import requests

    t = requests.ReadTimeout("t")
    out, _, inst = _sync(_r("RUNNING"),
                         statuts=[t, t, _r("RUNNING"), t, t, _r("SUCCEEDED")],
                         horloge=[0, 10, 20, 30, 40, 50, 60])
    assert out == [{"a": 1}] and inst.run_status.call_count == 6


def test_run_sync_does_not_replay_a_start_cut_by_a_timeout():
    import requests

    key, cls = _with_fake_client()
    with key, cls as c, patch("oto_mcp.tools.apify.session_org.note_call_trace"):
        inst = c.return_value
        inst.api_key = "fake-key"
        inst.run.side_effect = requests.ReadTimeout("t")
        with pytest.raises(requests.ReadTimeout):
            _tool("apify_run_sync").fn(actor_id="apify/x")
    inst.run.assert_called_once()
    inst.run_status.assert_not_called()


def test_run_sync_answers_with_the_run_when_reading_its_output_times_out():
    import requests

    out, traces, _ = _sync(_r("SUCCEEDED"), items=requests.ReadTimeout("t"))
    assert traces == [{"quantity": 42100, "apify_run_id": RUN}]
    assert out["run_id"] == RUN and out["items"] is None
    assert "apify_dataset_items" in out["error"]
