"""The model stream, parsed: text and progress as they come, the whole message at the
end with every block as the API sent it (thinking signature kept), a provider error
scrubbed of the key. No real model call: a stub transport answers."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from oto_mcp.capabilities.copilot import modele

EVENTS = [
    {"type": "message_start", "message": {"usage": {"input_tokens": 10,
                                                    "cache_read_input_tokens": 5}}},
    {"type": "content_block_start", "index": 0,
     "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
    {"type": "content_block_delta", "index": 0,
     "delta": {"type": "thinking_delta", "thinking": "Checking"}},
    {"type": "content_block_delta", "index": 0,
     "delta": {"type": "signature_delta", "signature": "sig"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Hi"}},
    {"type": "content_block_stop", "index": 1},
    {"type": "content_block_start", "index": 2,
     "content_block": {"type": "tool_use", "id": "tu", "name": "data_rows", "input": {}}},
    {"type": "content_block_delta", "index": 2,
     "delta": {"type": "input_json_delta", "partial_json": '{"datastore":'}},
    {"type": "content_block_delta", "index": 2,
     "delta": {"type": "input_json_delta", "partial_json": " 4}"}},
    {"type": "content_block_stop", "index": 2},
    {"type": "message_delta", "delta": {"stop_reason": "tool_use"},
     "usage": {"output_tokens": 30}},
    {"type": "message_stop"},
]


def _sse(events) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def _brancher(monkeypatch, handler):
    monkeypatch.setattr(modele, "_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def _jouer(cle="sk-test"):
    async def go():
        return [x async for x in modele.flux(cle, None, {"model": modele.MODELE})]
    return asyncio.run(go())


def test_flux_assemble_le_message(monkeypatch):
    vus = {}

    def handler(req: httpx.Request):
        vus["h"] = dict(req.headers)
        vus["corps"] = json.loads(req.content)
        return httpx.Response(200, content=_sse(EVENTS),
                              headers={"content-type": "text/event-stream"})
    _brancher(monkeypatch, handler)
    sorties = _jouer()
    assert ("thinking", "Checking") in sorties and ("text", "Hi") in sorties
    fin = sorties[-1]
    assert fin[0] == "end"
    msg = fin[1]
    assert msg["stop_reason"] == "tool_use"
    assert msg["content"][0] == {"type": "thinking", "thinking": "Checking",
                                 "signature": "sig"}
    assert msg["content"][2]["input"] == {"datastore": 4}
    assert msg["usage"] == {"input_tokens": 10, "cache_read_input_tokens": 5,
                            "output_tokens": 30}
    assert vus["h"]["anthropic-beta"].split(",") == [
        "thinking-display-updates-2026-08-18", "thinking-binding-controls-2026-08-01"]


def test_une_reflexion_vide_garde_sa_signature():
    """The usual thinking block of the 5.6 models has no text: it goes back as it came."""
    a = modele.Assembleur()
    for ev in (EVENTS[1], EVENTS[3], EVENTS[4]):
        a.nourrir(ev)
    assert a.message()["content"] == [{"type": "thinking", "thinking": "", "signature": "sig"}]


@pytest.mark.parametrize("ou", ["message_start", "message_delta"])
def test_les_reflexions_ecartees_sont_journalisees(monkeypatch, caplog, ou):
    ecartees = [{"type": "thinking_dropped", "path": "messages.3.content.0",
                 "reason": "prefix_binding_mismatch"},
                {"type": "thinking_dropped", "path": "messages.5.content.0",
                 "reason": "prefix_binding_mismatch"},
                {"type": "un_type_neuf", "path": "messages.7.content.0"}]
    events = json.loads(json.dumps(EVENTS))
    if ou == "message_start":
        events[0]["message"]["input_transformations"] = ecartees
    else:
        events[-2]["input_transformations"] = ecartees
    _brancher(monkeypatch, lambda req: httpx.Response(200, content=_sse(events)))
    with caplog.at_level("INFO", logger=modele.logger.name):
        assert _jouer()[-1][0] == "end"
    assert "'thinking_dropped/prefix_binding_mismatch': 2" in caplog.text
    assert "messages.3.content.0" in caplog.text


def test_rien_d_ecarte_rien_au_journal(monkeypatch, caplog):
    _brancher(monkeypatch, lambda req: httpx.Response(200, content=_sse(EVENTS)))
    with caplog.at_level("INFO", logger=modele.logger.name):
        _jouer()
    assert "écartée" not in caplog.text


def test_erreur_du_fournisseur_sans_la_cle(monkeypatch):
    def handler(req):
        return httpx.Response(400, json={"error": {"message": "bad key sk-test here"}})
    _brancher(monkeypatch, handler)
    with pytest.raises(modele.ErreurModele) as e:
        _jouer("sk-test")
    assert "sk-test" not in e.value.message and e.value.statut == 400


def test_corps_de_requete():
    c = modele.corps_de_requete("sys", [{"name": "t"}], [{"role": "user", "content": "x"}])
    assert c["thinking"] == {"type": "adaptive", "display": "updates",
                             "block_binding": {"prefix_mismatch_behavior": "drop_block"}}
    assert c["output_config"] == {"effort": "medium"} and c["model"] == modele.MODELE
    assert c["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert c["stream"] is True


def test_cache_sur_le_dernier_message_d_une_copie():
    """The history is cached up to the last message of what is sent; the stored history
    is never touched (no breakpoint left behind on earlier messages)."""
    historique = [{"role": "user", "content": [{"type": "text", "text": "a"}]},
                  {"role": "assistant", "content": [{"type": "text", "text": "b"}]},
                  {"role": "user", "content": [
                      {"type": "tool_result", "tool_use_id": "t", "content": "c"},
                      {"type": "text", "text": "d"}]}]
    avant = repr(historique)
    c = modele.corps_de_requete("sys", [], historique)
    envoyes = c["messages"]
    assert envoyes[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in envoyes[-1]["content"][0]
    assert all("cache_control" not in b for m in envoyes[:-1] for b in m["content"])
    assert repr(historique) == avant
    texte = modele.corps_de_requete("sys", [], [{"role": "user", "content": "x"}])
    assert texte["messages"][0]["content"] == [
        {"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}]


def test_flux_releve_l_usage_au_fil_de_l_eau(monkeypatch):
    """A call cut mid-stream still reports what it consumed (the daily ceiling)."""
    import asyncio

    import httpx

    def handler(request):
        corps = (
            'data: {"type":"message_start","message":{"usage":'
            '{"input_tokens":120,"cache_read_input_tokens":30,"output_tokens":1}}}\n\n'
            'data: {"type":"error","error":{"message":"overloaded"}}\n\n')
        return httpx.Response(200, text=corps)
    _brancher(monkeypatch, handler)
    releve: dict = {}

    async def go():
        async for _ in modele.flux("sk-test", None, {"model": modele.MODELE},
                                   releve=releve):
            pass
    with pytest.raises(modele.ErreurModele):
        asyncio.run(go())
    assert releve["usage"]["input_tokens"] == 120
    assert releve["usage"]["cache_read_input_tokens"] == 30
