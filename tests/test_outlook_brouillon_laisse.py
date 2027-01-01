"""Une écriture Outlook interrompue : ce que l'agent lit, pour ne pas la faire deux fois.

Rédiger prend plusieurs requêtes (le brouillon, le texte d'une réponse, une par pièce).
Quand une requête qui suit la création échoue, le brouillon EXISTE : l'agent doit
l'apprendre, savoir où il est, et ne pas refaire la création (elle en ferait un second).

Quand la réponse de l'écriture elle-même est perdue (coupure, délai, 5xx), elle a PU
aboutir : brouillon créé, mail parti, rendez-vous posé et participants invités. L'agent
doit vérifier avant de recommencer. « Rien n'est parti » ne se dit que si c'est sûr : un
refus de Microsoft (4xx), ou une connexion jamais ouverte.
Le VRAI `MailClient` (HTTP doublé) et la VRAIE enveloppe d'erreur : la phrase vient de la
bibliothèque, un essai qui la fabriquerait ne verrait pas qu'elle a changé.
"""
import asyncio
import json

import pytest
import requests

OBJET, DESTINATAIRE, FICHIER = "Objet-prive", "claire@prive.example", "bulletin-prive.pdf"
PRIVES = (OBJET, DESTINATAIRE, FICHIER)


class _Resp:
    headers: dict = {}
    request = None

    def __init__(self, status, payload):
        self.status_code = status
        self.content = json.dumps(payload).encode()
        self.text = self.content.decode()

    def json(self):
        return json.loads(self.content)


def _refus(status):
    return _Resp(status, {"error": {"code": "ErrorDeTest", "message":
                                    f"{FICHIER} {OBJET} {DESTINATAIRE} refused"}})


COUPURE = requests.ConnectionError(f"connection aborted {FICHIER}")
DELAI = requests.ReadTimeout(f"read timed out {FICHIER}")


@pytest.fixture
def graph(monkeypatch):
    """`graph(panne, sur=…, brouillon=…)` : la requête dont l'adresse finit par `sur` (ou la
    méthode `sur`) échoue par `panne` ; rend la liste des requêtes reçues."""
    from oto_mcp import file_source

    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")
    monkeypatch.setattr("oto_mcp.auth.microsoft.access_token_for", lambda sub, service: "AT")
    monkeypatch.setattr(file_source, "resolve", lambda src, max_bytes: file_source.
                        ResolvedFile(b"%PDF", FICHIER, "application/pdf"))

    def pose(panne, *, sur="/attachments", brouillon="d1"):
        recues = []

        def request(self, method, url, **kw):
            recues.append((method, url))
            if url.endswith(sur) or method == sur:
                if isinstance(panne, Exception):
                    raise type(panne)(*panne.args, request=panne.request)  # la lib réécrit `args`
                return panne
            return _Resp(201, {"id": brouillon, "subject": OBJET, "body": {
                "contentType": "html", "content": "<p>cité</p>"}})

        monkeypatch.setattr("requests.Session.request", request)
        return recues

    return pose


def _refusee(outil, **arguments):
    """L'erreur servie à l'agent, à travers le protocole et l'enveloppe d'erreur."""
    from fastmcp import Client, FastMCP
    from oto_mcp.mcp_errors import ErreurAmont
    from oto_mcp.middleware.error_envelope import ErrorEnvelopeMiddleware
    from oto_mcp.tools import onenote, outlook, outlook_calendar, sharepoint, teams

    async def appel():
        serveur = FastMCP("t")
        serveur.add_middleware(ErrorEnvelopeMiddleware())
        for module in (outlook, outlook_calendar, teams, onenote, sharepoint):
            module.register(serveur)
        async with Client(serveur) as c:
            return await c.call_tool_mcp(outil, arguments)

    try:
        rendu = asyncio.run(appel())
    except ErreurAmont as e:
        return e.error.message, ((e.error.data or {}).get("oto") or {})
    assert rendu.isError
    return " ".join(b.text for b in rendu.content), {}


NEUF = {"to": [DESTINATAIRE], "subject": OBJET, "body": "Bonjour",
        "attachments": [{"kind": "url", "url": "https://a/x.pdf"}]}


def _dit_le_brouillon(message, suite):
    assert "draft" in message and "created" in message and "not sent" in message
    assert "Drafts folder" in message and "op='drafts'" in message
    assert "not create it again" in message
    assert "retry" not in (message + str(suite.get("hint"))).lower()
    assert not suite.get("retryable")
    assert not [p for p in PRIVES if p in message + json.dumps(suite)]


@pytest.mark.parametrize("panne, dit", [
    (_refus(413), "was refused"), (_refus(403), "was refused"), (_refus(429), "was refused"),
    (_refus(500), "may be there"), (_refus(503), "may be there"), (_refus(504), "may be there"),
    (COUPURE, "may be there"), (DELAI, "may be there")],
    ids=["413", "403", "429", "500", "503", "504", "coupure", "delai"])
@pytest.mark.parametrize("outil, op", [("outlook", "draft"), ("outlook_act", "send")])
def test_piece_refusee_le_brouillon_est_dit(graph, outil, op, panne, dit):
    recues = graph(panne)
    message, suite = _refusee(outil, op=op, **NEUF)
    _dit_le_brouillon(message, suite)
    assert dit in message and "0 of 1 attachments" in message and "d1" in message
    assert len(recues) == 2, "ni nouvelle création, ni envoi"


@pytest.mark.parametrize("panne", [_refus(400), _refus(500), COUPURE],
                         ids=["400", "500", "coupure"])
@pytest.mark.parametrize("sur, manque", [("PATCH", "your text "),
                                         ("/attachments", "with its text")])
def test_reponse_inachevee_le_brouillon_est_dit(graph, panne, sur, manque):
    graph(panne, sur=sur)
    message, suite = _refusee("outlook", op="draft", reply_to="m1", body="Merci",
                              attachments=NEUF["attachments"])
    _dit_le_brouillon(message, suite)
    assert manque in message


def test_numero_a_barre_non_relu_le_brouillon_est_dit(graph):
    # Le numéro du brouillon porte une barre et Microsoft ne le rend pas à la relecture.
    graph(_refus(404), sur="GET", brouillon="d/1")
    _dit_le_brouillon(*_refusee("outlook", op="draft", **NEUF))


@pytest.mark.parametrize("panne", [_refus(400), _refus(500), COUPURE],
                         ids=["400", "500", "coupure"])
def test_creation_refusee_aucun_brouillon_n_est_annonce(graph, panne):
    graph(panne, sur="/me/messages")
    message, _ = _refusee("outlook", op="draft", **NEUF)
    assert "draft was created" not in message


# --- l'écriture elle-même : sa réponse perdue, ou un échec certain ----------------

def _jamais_connecte():
    from urllib3.exceptions import MaxRetryError, NewConnectionError
    return requests.ConnectionError(MaxRetryError(
        None, "/x", NewConnectionError(None, f"refused {FICHIER}")))


DOUTEUX = pytest.mark.parametrize("panne", [COUPURE, DELAI, _refus(500), _refus(503),
                                            _refus(504)],
                                  ids=["coupure", "delai", "500", "503", "504"])
CERTAIN = pytest.mark.parametrize("panne", [
    _refus(400), _refus(403), _refus(429), _jamais_connecte(),
    requests.ConnectTimeout("t")], ids=["400", "403", "429", "refusee", "ouverture"])
COMPOSE = pytest.mark.parametrize("redaction", [
    {"to": [DESTINATAIRE], "subject": OBJET, "body": "Bonjour"},
    {"reply_to": "m1", "body": "Merci"}], ids=["neuf", "reponse"])


def _dit_le_doute(message, suite):
    assert " MAY have " in message and "before checking" in message
    assert "Nothing left" not in message
    assert "retry" not in (message + str(suite.get("hint"))).lower()
    assert not suite.get("retryable")
    assert not [p for p in PRIVES if p in message + json.dumps(suite)]


@DOUTEUX
@COMPOSE
def test_envoi_sans_reponse_le_mail_a_pu_partir(graph, panne, redaction):
    recues = graph(panne, sur="/send")
    message, suite = _refusee("outlook_act", op="send", **redaction)
    _dit_le_doute(message, suite)
    assert "sentitems" in message and "op='drafts'" in message and "d1" in message
    assert sum(url.endswith("/send") for _, url in recues) == 1


@DOUTEUX
def test_envoi_d_un_brouillon_existant_sans_reponse(graph, panne):
    graph(panne, sur="/send")
    message, suite = _refusee("outlook_act", op="send", draft_id="d1")
    _dit_le_doute(message, suite)
    assert "sentitems" in message


@CERTAIN
@COMPOSE
def test_envoi_echoue_a_coup_sur_rien_n_est_parti(graph, panne, redaction):
    graph(panne, sur="/send")
    message, _ = _refusee("outlook_act", op="send", **redaction)
    assert "Nothing left the mailbox" in message and "draft_id" in message
    assert " MAY have " not in message
    assert not [p for p in PRIVES if p in message]


@DOUTEUX
@pytest.mark.parametrize("redaction, sur", [
    ({"to": [DESTINATAIRE], "subject": OBJET, "body": "Bonjour"}, "/me/messages"),
    ({"reply_to": "m1", "body": "Merci"}, "/createReply"),
    ({"reply_to": "m1", "reply_all": True, "body": "Merci"}, "/createReplyAll")],
    ids=["neuf", "reponse", "reponse-a-tous"])
@pytest.mark.parametrize("outil, op", [("outlook", "draft"), ("outlook_act", "send")])
def test_creation_sans_reponse_un_brouillon_a_pu_naitre(graph, panne, redaction, sur,
                                                       outil, op):
    recues = graph(panne, sur=sur)
    message, suite = _refusee(outil, op=op, **redaction)
    _dit_le_doute(message, suite)
    assert "A draft MAY have been created" in message and "Drafts folder" in message
    assert len(recues) == 1


@CERTAIN
def test_creation_echouee_a_coup_sur_aucun_doute(graph, panne):
    graph(panne, sur="/me/messages")
    message, _ = _refusee("outlook", op="draft", **NEUF)
    assert " MAY have " not in message


RDV = {"subject": OBJET, "start": "2026-10-15T14:00:00", "end": "2026-10-15T15:00:00"}


@DOUTEUX
@pytest.mark.parametrize("arguments, sur, dit", [
    ({"op": "create", **RDV, "attendees": [DESTINATAIRE], "notify_attendees": True},
     "/events", "attendees invited"),
    ({"op": "create", **RDV}, "/events", "event MAY have been created ("),
    ({"op": "update", "event_id": "e1", "subject": OBJET}, "PATCH", "op='get'"),
    ({"op": "rm", "event_id": "e1"}, "DELETE", "op='get'")],
    ids=["invitation", "creation", "modification", "suppression"])
def test_agenda_sans_reponse_l_ecriture_a_pu_aboutir(graph, panne, arguments, sur, dit):
    graph(panne, sur=sur)
    message, suite = _refusee("outlook_calendar_event", **arguments)
    _dit_le_doute(message, suite)
    assert dit in message


@CERTAIN
def test_agenda_echoue_a_coup_sur_aucun_doute(graph, panne):
    graph(panne, sur="/events")
    message, _ = _refusee("outlook_calendar_event", op="create", **RDV)
    assert " MAY have " not in message


def test_la_lecture_avant_ecriture_ne_seme_pas_de_doute(graph):
    # Un numéro à barre se relit avant d'écrire : cette lecture coupée n'a rien écrit.
    panne = requests.ReadTimeout("t", request=requests.Request("GET", "https://g/x"))
    graph(panne, sur="GET")
    message, _ = _refusee("outlook", op="draft", reply_to="m/1", body="Merci")
    assert " MAY have " not in message


def test_connexion_jamais_ouverte_par_le_vrai_transport(monkeypatch):
    """La forme que `requests` donne vraiment à une connexion refusée, sans réseau : la
    session gardée, l'ouverture de socket doublée."""
    from oto_mcp import egress, egress_transport
    from oto_mcp.tools._microsoft_graph import may_be_done

    monkeypatch.setattr(egress, "resolved_addresses", lambda hote, port: {"93.184.216.34"})

    def refuse(*a):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(egress_transport, "_ouvrir", refuse)
    s = egress_transport.session(connector="outlook", titulaire=egress.AUCUN)
    with pytest.raises(requests.ConnectionError) as e:
        s.post("https://graph.microsoft.com/v1.0/me/messages", json={})
    assert not may_be_done(e.value)
