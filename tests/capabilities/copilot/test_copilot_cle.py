"""Charging the in-app agent's model calls: never free on a re-billed key. A hold the
ledger could not take refuses the call (outside `off`); a ledger refusal keeps its
status; a key the org pays itself is never metered. Each call on a re-billed key is
written to the call journal, in tokens."""
from __future__ import annotations

import pytest

from oto_mcp import tours_en_jetons
from oto_mcp.access import credits as budget
from oto_mcp.access import credits_tours as tours
from oto_mcp.capabilities.copilot import cle

REFACTUREE = cle.Cle("sk-test", None, "platform")
DE_L_ORG = cle.Cle("sk-test", None, None)


def test_la_cle_ne_se_montre_jamais():
    assert "sk-test" not in repr(REFACTUREE)


@pytest.mark.parametrize("mode,refuse", [("report", True), ("enforce", True), ("off", False)])
def test_reservation_non_tenue(monkeypatch, mode, refuse):
    monkeypatch.setattr(tours, "reserver_tour", lambda *a, **k: {"held": False, "reserved": 0})
    monkeypatch.setattr(budget, "mode", lambda: mode)
    if refuse:
        with pytest.raises(cle.SansCle) as e:
            cle.reserver(REFACTUREE, "u", "s", 1, "m", 10, thread_id="thr", run_id=None)
        assert e.value.statut == 422 and e.value.code == budget.SANS_BAREME
    else:
        cle.reserver(REFACTUREE, "u", "s", 1, "m", 10, thread_id="thr", run_id=None)


@pytest.mark.parametrize("code,statut", [(budget.INSUFFISANT, 402),
                                         (budget.SANS_BAREME, 422),
                                         (budget.INDISPONIBLE, 503)])
def test_refus_du_registre(monkeypatch, code, statut):
    def refuse(*a, **k):
        raise tours.TourRefuse(code, "no", False)
    monkeypatch.setattr(tours, "reserver_tour", refuse)
    with pytest.raises(cle.SansCle) as e:
        cle.reserver(REFACTUREE, "u", "s", 1, "m", 10, thread_id="thr", run_id=None)
    assert (e.value.code, e.value.statut) == (code, statut)


def test_reservation_tenue_passe(monkeypatch):
    monkeypatch.setattr(tours, "reserver_tour", lambda *a, **k: {"held": True, "reserved": 3})
    cle.reserver(REFACTUREE, "u", "s", 1, "m", 10, thread_id="thr", run_id=None)


def test_cle_de_l_org_jamais_mesuree(monkeypatch):
    def jamais(*a, **k):
        raise AssertionError("metered")
    monkeypatch.setattr(tours, "reserver_tour", jamais)
    monkeypatch.setattr(tours, "regler_tour", jamais)
    monkeypatch.setattr(tours, "clore_les_tours", jamais)
    cle.reserver(DE_L_ORG, "u", "s", 1, "m", 10, thread_id="thr", run_id=None)
    monkeypatch.setattr(tours_en_jetons.usage, "inserer_tour_en_jetons", jamais)
    cle.regler(DE_L_ORG, "u", "s", 1, "m", {"input_tokens": 1}, "thr")
    cle.journaliser(DE_L_ORG, "u", "s", 1, "m", {"input_tokens": 1}, "thr", None)
    cle.clore(DE_L_ORG, "u")
    cle.liberer(DE_L_ORG, "u")


def test_reglement_aux_quatre_comptes(monkeypatch):
    vu = {}
    monkeypatch.setattr(tours, "regler_tour",
                        lambda uid, sub, org, jetons, meta, modele: vu.update(
                            uid=uid, jetons=jetons, meta=meta))
    cle.regler(REFACTUREE, "copilot:thr:000001", "s", 1, "claude-opus-5-5",
               {"input_tokens": 5, "output_tokens": 7}, "thr")
    assert vu["jetons"] == {"input_tokens": 5, "output_tokens": 7,
                            "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    assert vu["meta"]["key_mode"] == "platform"


def test_journal_aux_quatre_comptes(monkeypatch):
    vu = []
    monkeypatch.setattr(tours_en_jetons.usage, "inserer_tour_en_jetons",
                        lambda row, _fenetre: vu.append(row) or True)
    cle.journaliser(REFACTUREE, "copilot:thr:000001", "s", 1, "claude-opus-5-5",
                    {"input_tokens": 5, "output_tokens": 7, "cache_creation": {"x": 1}},
                    "thr", "run-1")
    [row] = vu
    assert {k: row[k] for k in ("kind", "tool", "sub", "org_id", "run_id", "call_uid",
                                "key_mode", "ok")} == {
        "kind": "settlement", "tool": "anthropic", "sub": "s", "org_id": 1,
        "run_id": "run-1", "call_uid": "copilot:thr:000001", "key_mode": "platform",
        "ok": True}
    assert row["args"] == {"copilot_thread": "thr", "model": "claude-opus-5-5",
                           "input_tokens": 5, "output_tokens": 7,
                           "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}


def test_un_appel_sans_jetons_ne_s_ecrit_pas_et_un_echec_se_signale_sans_lever(monkeypatch):
    def panne(row, _fenetre):
        raise RuntimeError("base")
    signales = []
    monkeypatch.setattr(tours_en_jetons.usage, "inserer_tour_en_jetons", panne)
    monkeypatch.setattr(tours_en_jetons, "signaler_perte",
                        lambda uid, **k: signales.append((uid, k)))
    cle.journaliser(REFACTUREE, "u", "s", 1, "m", {}, "thr", None)
    assert signales == [], "rien de consommé, rien à écrire"
    cle.journaliser(REFACTUREE, "copilot:thr:000002", "s", 1, "m", {"output_tokens": 3},
                    "thr", None)
    [(uid, k)] = signales
    assert uid == "copilot:thr:000002" and k["meta"] == {"copilot_thread": "thr"}
    assert k["org"] == 1 and k["model"] == "m" and k["tokens"] == {"output_tokens": 3}


def test_la_cle_d_un_appel_est_deterministe_et_chaque_appel_a_la_sienne(monkeypatch):
    """`copilot:<fil>:<rang>` : le rang est le compte d'appels de la conversation, écrit
    AVANT l'appel (`boucle._un_appel`) — la même clé pour le même appel, une autre pour
    l'appel suivant, même après une reprise de la conversation."""
    import asyncio

    from oto_mcp.capabilities.copilot import boucle, depense, modele
    assert cle.uid_du_tour("fil", 7) == cle.uid_du_tour("fil", 7) == "copilot:fil:000007"
    vus, sauves = [], []
    monkeypatch.setattr(depense, "atteint", lambda sub: False)
    monkeypatch.setattr(depense, "noter", lambda *a: 0)
    monkeypatch.setattr(cle, "reserver", lambda c, uid, *a, **k: vus.append(uid))
    monkeypatch.setattr(cle, "regler", lambda *a: None)
    monkeypatch.setattr(cle, "journaliser", lambda *a: None)

    async def sauver(fil):
        sauves.append(fil["model_calls"])
    monkeypatch.setattr(boucle, "sauver", sauver)

    async def fini(*a, releve=None, **k):
        yield ("end", {"role": "assistant", "content": [], "usage": {}})
    monkeypatch.setattr(modele, "flux", fini)
    fil = {"id": "fil", "sub": "s", "org_id": 1, "model_calls": 0, "system": "",
           "messages": [], "client_tools": []}

    async def appel():
        async for _ in boucle._un_appel(fil, boucle.Boite(frozenset(), {}, []),
                                        REFACTUREE, {}):
            pass
    asyncio.run(appel())
    asyncio.run(appel())
    assert vus == ["copilot:fil:000001", "copilot:fil:000002"]
    assert sauves[:1] == [1], "le rang est écrit avant l'appel"


def test_uid_jamais_prefixe_d_un_autre():
    assert not cle.uid_du_tour("t", 10).startswith(cle.uid_du_tour("t", 1))


def test_echec_http_libere_flux_coupe_regle(monkeypatch):
    """The HTTP-error path releases the hold; a stream cut after output settles it."""
    import asyncio

    from oto_mcp.capabilities.copilot import boucle, depense, modele
    appels = []
    monkeypatch.setattr(depense, "atteint", lambda sub: False)
    monkeypatch.setattr(depense, "noter", lambda *a: 0)
    monkeypatch.setattr(cle, "reserver", lambda *a, **k: None)
    monkeypatch.setattr(cle, "liberer", lambda c, uid: appels.append(("liberer", uid)))
    monkeypatch.setattr(cle, "clore", lambda c, uid: appels.append(("clore", uid)))

    async def sauver(_):
        return None
    monkeypatch.setattr(boucle, "sauver", sauver)

    def jouer(flux):
        monkeypatch.setattr(modele, "flux", flux)
        fil = {"id": "thr", "sub": "s", "org_id": 1, "model_calls": 0, "system": "",
               "messages": [], "client_tools": []}
        b = boucle.Boite(frozenset(), {}, [])

        async def go():
            with pytest.raises(modele.ErreurModele):
                async for _ in boucle._un_appel(fil, b, REFACTUREE, {}):
                    pass
        asyncio.run(go())

    async def refus_http(*a, **k):
        raise modele.ErreurModele("bad", 400)
        yield  # pragma: no cover

    async def coupe(*a, **k):
        yield ("text", "partial")
        raise modele.ErreurModele("cut")

    jouer(refus_http)
    jouer(coupe)
    assert [a[0] for a in appels] == ["liberer", "clore"]


def test_config_de_cle_partagee_illisible_refuse(monkeypatch):
    """The shared key's config (its workspace) unreadable: refused, named — never a call
    sent outside the workspace the key was granted under."""
    from oto_mcp.capabilities import _cle_exigee
    from oto_mcp.capabilities.copilot import cle as cles

    class Partagee:
        key, mode, entity_id = "sk-test", "platform", None

        @property
        def config(self):
            raise ValueError("vault hiccup")
    monkeypatch.setattr(cles, "_cle_de_modele", lambda org, depot: (None, None))
    monkeypatch.setattr(cles, "_depot_pose", lambda org, depot: False)
    monkeypatch.setattr(_cle_exigee, "cle_exigee", lambda org, depot: False)
    monkeypatch.setattr(_cle_exigee, "cle_partagee", lambda *a, **k: Partagee())
    with pytest.raises(cles.SansCle) as e:
        cles.resoudre(1, "s")
    assert (e.value.code, e.value.statut) == ("model_key_unreadable", 503)


def test_un_flux_coupe_se_journalise_a_ce_qu_il_a_consomme(monkeypatch):
    """The journal counts what the provider reported, the call finished or cut."""
    import asyncio

    from oto_mcp.capabilities.copilot import boucle, depense, modele
    vu = []
    monkeypatch.setattr(depense, "atteint", lambda sub: False)
    monkeypatch.setattr(depense, "noter", lambda *a: 0)
    monkeypatch.setattr(cle, "reserver", lambda *a, **k: None)
    monkeypatch.setattr(cle, "clore", lambda c, uid: None)
    monkeypatch.setattr(cle, "journaliser", lambda *a: vu.append(a))

    async def sauver(_):
        return None
    monkeypatch.setattr(boucle, "sauver", sauver)

    async def coupe(*a, releve=None, **k):
        releve["usage"] = {"input_tokens": 9, "output_tokens": 2}
        yield ("text", "partial")
        raise modele.ErreurModele("cut")
    monkeypatch.setattr(modele, "flux", coupe)
    fil = {"id": "thr", "sub": "s", "org_id": 1, "model_calls": 0, "system": "",
           "messages": [], "client_tools": [], "run_id": "run-1"}

    async def go():
        with pytest.raises(modele.ErreurModele):
            async for _ in boucle._un_appel(fil, boucle.Boite(frozenset(), {}, []),
                                            REFACTUREE, {}):
                pass
    asyncio.run(go())
    [(c, uid, sub, org, nom, usage, thread, run_id)] = vu
    assert (c, uid, sub, org, thread, run_id) == (
        REFACTUREE, "copilot:thr:000001", "s", 1, "thr", "run-1")
    assert usage == {"input_tokens": 9, "output_tokens": 2}


def test_la_reservation_garde_de_quoi_journaliser_l_appel_jamais_regle(monkeypatch):
    """Un appel coupé avant que le fournisseur dise son usage : la réservation porte la
    conversation, le run et le rang de la clé, pour que sa clôture l'écrive au journal."""
    vu = {}
    monkeypatch.setattr(tours, "reserver_tour",
                        lambda uid, sub, org, n, model, *, tour: vu.update(tour)
                        or {"held": True, "reserved": 3})
    cle.reserver(REFACTUREE, "copilot:thr:000004", "s", 1, "m", 10, thread_id="thr",
                 run_id="run-1")
    assert vu == {"org_id": 1, "run_id": "run-1", "key_mode": "platform",
                  "meta": {"copilot_thread": "thr"}}
