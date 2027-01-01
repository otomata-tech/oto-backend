"""Un message Teams dont la réponse est perdue : il a PU être publié, et le republier le
montrerait deux fois à tout le monde. L'agent doit relire le lieu avant de recommencer ;
un refus de Microsoft ou une connexion jamais ouverte, eux, ne sèment aucun doute.
Même montage que Outlook : vrai client, vraie enveloppe d'erreur, HTTP doublé.
"""
import pytest

from test_outlook_brouillon_laisse import (  # noqa: F401 — `graph` est une fixture
    CERTAIN, DOUTEUX, OBJET, _dit_le_doute, _refusee, graph)

CANAL = {"team_id": "t1", "channel_id": "19:c@thread.tacv2"}
LIEUX = pytest.mark.parametrize("arguments, sur, relire", [
    ({"op": "post", **CANAL}, "/messages", "op='list'"),
    ({"op": "post", "chat_id": "19:x@unq.gbl.spaces"}, "/messages", "op='list'"),
    ({"op": "reply", "message_id": "m1", **CANAL}, "/replies", "op='replies'")],
    ids=["canal", "conversation", "fil"])


@DOUTEUX
@LIEUX
def test_message_sans_reponse_il_a_pu_etre_publie(graph, panne, arguments, sur, relire):
    recues = graph(panne, sur=sur)
    message, suite = _refusee("teams_act", body=OBJET, **arguments)
    _dit_le_doute(message, suite)
    assert "message MAY have been posted" in message and relire in message
    assert ("administrator" in message) is ("team_id" in arguments)
    assert len(recues) == 1, "publié une seule fois"


@CERTAIN
@LIEUX
def test_message_refuse_a_coup_sur_aucun_doute(graph, panne, arguments, sur, relire):
    graph(panne, sur=sur)
    message, _ = _refusee("teams_act", body="Bonjour", **arguments)
    assert " MAY have " not in message
