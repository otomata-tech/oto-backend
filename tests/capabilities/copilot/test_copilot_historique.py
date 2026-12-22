"""The replayed history is one the API accepts: a tool search nobody will answer leaves with
the turn the person closed, an empty message leaves too, everything else stays."""
from __future__ import annotations

from oto_mcp.capabilities.copilot import boucle, historique

PENSEE = {"type": "thinking", "thinking": "", "signature": "s"}
RECHERCHE = {"type": "server_tool_use", "id": "srv_1", "name": "tool_search_tool_bm25",
             "input": {"query": "x"}}
APPEL = {"type": "tool_use", "id": "tu_1", "name": "data_write", "input": {}}


def _fil(*contenus):
    return {"messages": [{"role": "user", "content": "q"},
                         *({"role": "assistant", "content": c} for c in contenus)],
            "queue": [], "results": [], "pending": None}


def test_un_tour_mixte_laisse_ouvert_perd_sa_recherche_et_garde_le_reste():
    fil = _fil([PENSEE, RECHERCHE, APPEL])
    boucle.regler_interrompus(fil, "stopped")
    assert historique.regler_recherches_en_attente(fil["messages"]) == 1
    assert fil["messages"][1]["content"] == [PENSEE, APPEL]
    assert fil["messages"][2]["content"][0]["tool_use_id"] == "tu_1"


def test_une_pause_du_serveur_abandonnee_ne_laisse_pas_de_message_vide():
    fil = _fil([RECHERCHE])
    assert historique.regler_recherches_en_attente(fil["messages"]) == 1
    assert [m["role"] for m in fil["messages"]] == ["user"]


def test_un_refus_sans_un_mot_ne_laisse_pas_de_message_vide():
    fil = _fil([])
    assert historique.regler_recherches_en_attente(fil["messages"]) == 0
    assert [m["role"] for m in fil["messages"]] == ["user"]


def test_une_recherche_repondue_reste():
    resultat = {"type": "tool_search_tool_result", "tool_use_id": "srv_1", "content": {}}
    fil = _fil([PENSEE, RECHERCHE, resultat, {"type": "text", "text": "ok"}])
    avant = repr(fil["messages"])
    assert historique.regler_recherches_en_attente(fil["messages"]) == 0
    assert repr(fil["messages"]) == avant
