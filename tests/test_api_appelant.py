"""`X-Oto-Sub` d'une Custom API : le compte de l'appel, vers la base de la carte seule.

De vrais serveurs HTTP sur la boucle locale (la carte, le serveur de jetons, un autre
port) : ce qui est jugé est ce qui arrive sur le fil.
"""
from __future__ import annotations

import asyncio
import http.server
import json
import threading
from types import SimpleNamespace

import pytest
import requests
from fastmcp import FastMCP

from oto_mcp import (credentials_store, custom_ops, egress, egress_transport, file_source,
                     session_org)
from oto_mcp.auth import api_oauth, hooks
from oto_mcp.connectors import (api_appelant, api_apps, api_mcp, api_operations, api_session,
                                health)
from oto_mcp.custom_ops_definition import validate_definition
from oto_mcp.mcp_errors import McpError
from oto_mcp.providers.api import AUTH_MODES
from oto_mcp.tools import api as api_tool, api_calls, api_ops

COMPTE = "usr_a1b2c3"
LIGNE = ("org", "7", "")


class _Main(http.server.BaseHTTPRequestHandler):
    def _repondre(self):
        srv = self.server
        corps = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        # Tous les noms qu'un serveur CGI ou WSGI confondrait avec `X-Oto-Sub`.
        srv.recus.append((self.command, self.path.split("?")[0], [
            v for k, v in self.headers.items() if k.lower().replace("_", "-") == "x-oto-sub"]))
        chemin = self.path.split("?")[0]
        statut, entetes, rendu = srv.reponses.get(chemin, (200, {}, {}))
        if chemin == "/mcp" and corps:
            msg = json.loads(corps)
            entetes = {"Mcp-Session-Id": "s"}
            rendu = {"jsonrpc": "2.0", "id": msg.get("id"),
                     "result": {"tools": [{"name": "lire"}], "content": []}}
        brut = json.dumps(rendu).encode()
        self.send_response(statut)
        for k, v in entetes.items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(brut)))
        self.end_headers()
        self.wfile.write(brut)

    do_GET = do_POST = do_DELETE = _repondre

    def log_message(self, *a):
        pass


@pytest.fixture
def serveurs(monkeypatch):
    """`(carte, autre)` : deux serveurs, donc deux ports, du même hôte."""
    monkeypatch.setattr(egress, "decide", lambda *a, **k: None)
    monkeypatch.setattr(egress, "check_url", lambda *a, **k: None)
    monkeypatch.setattr(egress, "refuse_instance", lambda *a, **k: None)
    ouverts = []
    for _ in range(2):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Main)
        srv.recus, srv.reponses = [], {}
        srv.url = f"http://127.0.0.1:{srv.server_address[1]}"
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        ouverts.append(srv)
    yield tuple(ouverts)
    for srv in ouverts:
        srv.shutdown()
        srv.server_close()


@pytest.fixture(autouse=True)
def pot(monkeypatch):
    monkeypatch.setattr(api_session, "read_jar", lambda row, fields: None)
    monkeypatch.setattr(api_session, "jar_writer", lambda row, fields: lambda texte: None)


def _carte(serveurs, mode="bearer", **champs) -> dict:
    carte, autre = serveurs
    etapes = ({"login": {"path": "/login"}} if mode == "session"
              else {"login": {"path": "/entree", "method": "GET"}})
    for chemin in ("/login", "/entree"):
        carte.reponses.setdefault(chemin, (200, {"Set-Cookie": "s=1"}, {}))
    autre.reponses.setdefault("/token", (200, {}, {"access_token": "T"}))
    return {"base_url": carte.url, "auth_mode": mode, "token": "K", "header_name": "X-Key",
            "query_param": "cle", "username": "u", "password": "p", "client_id": "c",
            "client_secret": "d", "token_url": autre.url + "/token",
            "session": json.dumps(etapes), "caller_header": "on", **champs}


def _get(fields, headers=None, chemin="/x"):
    return api_tool.client_for(fields, headers, row=LIGNE).get(chemin)


def _portes(srv) -> list:
    return [valeurs for _, _, valeurs in srv.recus]


# ── 1. éteint par défaut, jeu de valeurs fermé ───────────────────────────────

@pytest.mark.parametrize("reglage", [{}, {"caller_header": ""}, {"caller_header": "off"}])
def test_eteint_rien_ne_part(serveurs, reglage):
    fields = _carte(serveurs)
    del fields["caller_header"]
    with hooks.sub_override(COMPTE):
        _get({**fields, **reglage})
    assert _portes(serveurs[0]) == [[]]


def test_le_reglage_se_valide_a_la_pose():
    carte = {"base_url": "https://api.acme.test", "auth_mode": "none"}
    assert "caller_header" not in credentials_store.validate_fields("api", carte)
    assert credentials_store.validate_fields(
        "api", {**carte, "caller_header": "on"})["caller_header"] == "on"
    with pytest.raises(credentials_store.CredentialFieldsInvalid) as e:
        credentials_store.validate_fields("api", {**carte, "caller_header": "oui"})
    assert e.value.code == "invalid_field_value"


def _connexion(**champs):
    return api_apps.valider_connexion(
        {"base_url": "https://api.acme.test", "auth_mode": "none", **champs},
        titulaire=egress.titulaire_de("org", 7))


def test_le_reglage_d_une_application(dns_simule):
    dns_simule["api.acme.test"] = {"93.184.216.34"}
    assert _connexion(caller_header="on")["caller_header"] == "on"
    assert "caller_header" not in _connexion()
    with pytest.raises(api_apps.AppRefused, match="caller_header"):
        _connexion(caller_header="oui")


def test_l_application_decide_pour_ses_cles(monkeypatch):
    conn = {"base_url": "https://api.acme.test", "auth_mode": "none", "caller_header": "on"}
    app = {"id": 1, "org_id": 7, "account": "a", "archived_at": None, "connection": conn}
    monkeypatch.setattr(api_apps.store, "lien", lambda *a: 1)
    monkeypatch.setattr(api_apps.store, "get", lambda i: app)
    monkeypatch.setattr(health, "mark_rejected", lambda *a: None)

    def servie(cle):
        return api_apps.servie(SimpleNamespace(
            entity_type="org", entity_id="7", account="a", fields=cle)).fields
    assert api_appelant.actif(servie({**conn, "caller_header": "off"}))
    app["connection"] = {k: v for k, v in conn.items() if k != "caller_header"}
    assert not api_appelant.actif(servie(conn))


# ── 2. allumé : tous les modes, tous les chemins d'appel ─────────────────────

@pytest.mark.parametrize("mode", AUTH_MODES)
def test_chaque_mode_porte_le_compte_vers_la_base_seule(serveurs, monkeypatch, mode):
    monkeypatch.setattr(api_oauth, "access_token_for", lambda row, fields: "T")
    with hooks.sub_override(COMPTE):
        _get(_carte(serveurs, mode))
    carte, autre = serveurs
    assert carte.recus[-1] == ("GET", "/x", [COMPTE])
    assert all(v == [COMPTE] for v in _portes(carte))
    assert _portes(autre) == ([[]] if mode == "oauth2" else [])


@pytest.fixture
def outils(serveurs, monkeypatch):
    """Les outils enregistrés, sur la carte des serveurs ; `appeler(nom, **args)`."""
    fields = _carte(serveurs, doc_path="/doc")
    rc = SimpleNamespace(fields=fields, entity_type="org", entity_id="7", account="", app=None)
    action = {"name": "lire", "description": "d", "method": "POST", "path": "/action",
              "input": {"type": "object", "properties": {}}}
    d = {"headers": {}, "variables": {}, "operations": [action]}
    monkeypatch.setattr(api_tool, "_resolve", lambda: rc)
    monkeypatch.setattr(api_calls, "_resolved", lambda *a: rc)
    monkeypatch.setattr(api_calls, "_definition", lambda rc: d)
    monkeypatch.setattr(api_calls, "_account_for", lambda *a: None)
    monkeypatch.setattr(api_calls, "_require_admin", lambda *a: None)
    m = FastMCP("t")
    for module in (api_tool, api_ops, api_calls):
        module.register(m)

    def appeler(nom, **args):
        return asyncio.run(m.call_tool(nom, args))
    return SimpleNamespace(appeler=appeler, fields=fields)


@pytest.mark.parametrize("nom,args,chemin", [
    ("api_get", {"path": "/x"}, "/x"),
    ("api_post", {"path": "/x", "body": {}}, "/x"),
    ("api_doc", {}, "/doc"),
    ("api_act", {"op": "call", "operation": "lire"}, "/action"),
    ("api_act", {"op": "request", "method": "POST", "path": "/x"}, "/x"),
    ("api_act", {"op": "import", "source": "doc_path"}, "/doc"),
])
def test_chaque_outil_porte_le_compte(serveurs, outils, nom, args, chemin):
    serveurs[0].reponses["/doc"] = (200, {}, {"openapi": "3.0.0", "paths": {}})
    with hooks.sub_override(COMPTE):
        outils.appeler(nom, **args)
    (_, vu, porte), = serveurs[0].recus
    assert (vu, porte) == (chemin, [COMPTE])


def test_un_fichier_lu_par_la_carte_porte_le_compte(serveurs, outils):
    with hooks.sub_override(COMPTE):
        file_source.resolve({"kind": "api", "path": "/x"})
    assert _portes(serveurs[0]) == [[COMPTE]]


@pytest.mark.parametrize("op", ["mcp_tools", "call_mcp"])
def test_le_protocole_mcp_porte_le_compte_a_chaque_requete(serveurs, outils, op):
    outils.fields.update(protocol="mcp", base_url=serveurs[0].url + "/mcp")
    with hooks.sub_override(COMPTE):
        if op == "mcp_tools":
            outils.appeler("api", op=op)
        else:
            outils.appeler("api_act", op=op, operation="lire")
    # initialize, notification, la requête, la fin de session.
    assert [m for m, _, _ in serveurs[0].recus] == ["POST"] * 3 + ["DELETE"]
    assert _portes(serveurs[0]) == [[COMPTE]] * 4


def test_un_document_public_importe_par_url_ne_le_recoit_pas(serveurs, outils):
    serveurs[1].reponses["/doc"] = (200, {}, {"openapi": "3.0.0", "paths": {}})
    with hooks.sub_override(COMPTE):
        outils.appeler("api_act", op="import", source="url", url=serveurs[1].url + "/doc")
    assert _portes(serveurs[1]) == [[]]


def test_les_routes_rest_lisent_au_nom_de_l_appelant(monkeypatch):
    """L'import d'un `doc_path` et le test d'une connexion n'ont pas de jeton MCP : la
    route pose le compte de la requête."""
    from oto_mcp.capabilities.connectors import api_apps as cap_apps, api_operations as cap
    vus = []

    def noter(*a, **k):
        vus.append(hooks.current_user_sub_from_token())
        return [], []
    monkeypatch.setattr(cap, "_row", lambda ctx, inp: LIGNE)
    monkeypatch.setattr(cap.credentials_store, "get_credential_with_meta", lambda *a: None)
    monkeypatch.setattr(api_operations, "import_candidates", noter)
    ctx = SimpleNamespace(sub=COMPTE)
    cap._import(ctx, SimpleNamespace(source="doc_path", url=None, document=None))

    from oto_mcp.connectors import activation_gate, cle_perso
    app = {"id": 1, "account": "a", "connection": {"protocol": "mcp"}, "definition": {}}
    monkeypatch.setattr(cap_apps, "_app", lambda *a: app)
    monkeypatch.setattr(cle_perso, "interdite", lambda *a: False)
    monkeypatch.setattr(activation_gate, "exiger_connectable_capacite", lambda *a, **k: None)
    monkeypatch.setattr(cap_apps.credentials_store, "get_credential_with_meta",
                        lambda *a: {"secret": "{}"})
    monkeypatch.setattr(api_apps, "servie", lambda rc: SimpleNamespace(app=app, fields={}))
    monkeypatch.setattr(api_mcp, "_une_fois", lambda *a: noter() and {"tools": []})
    assert cap_apps._test(ctx, SimpleNamespace(org_id=7, account="a"))["ok"] is True
    assert vus == [COMPTE, COMPTE]


# ── 3. la valeur du serveur gagne, le nom est réservé ────────────────────────

NOMS = ["X-Oto-Sub", "x-oto-sub", "X_OTO_SUB"]


@pytest.mark.parametrize("nom", NOMS)
@pytest.mark.parametrize("reglage,attendu", [("on", [COMPTE]), ("off", [])])
def test_un_en_tete_constant_deja_enregistre_est_ignore(serveurs, nom, reglage, attendu):
    with hooks.sub_override(COMPTE):
        _get(_carte(serveurs, caller_header=reglage), {nom: "usr_autre", "X-Version": "2"})
    assert _portes(serveurs[0]) == [attendu]


@pytest.mark.parametrize("nom", NOMS)
def test_le_nom_est_refuse_dans_une_definition(nom):
    with pytest.raises(custom_ops.OperationsInvalid, match="reserved"):
        validate_definition({"headers": {nom: "x"}})


@pytest.mark.parametrize("nom", NOMS)
@pytest.mark.parametrize("reglage", ["on", "off"])
def test_le_nom_est_refuse_pour_la_cle(serveurs, dns_simule, nom, reglage):
    champs = {"auth_mode": "header", "header_name": nom, "caller_header": reglage}
    with pytest.raises(credentials_store.CredentialFieldsInvalid) as e:
        credentials_store.validate_fields(
            "api", {"base_url": "https://api.acme.test", "token": "K", **champs})
    assert e.value.code == "invalid_field_value"
    with pytest.raises(api_apps.AppRefused, match="reserved"):
        _connexion(**champs)
    with pytest.raises(McpError, match="reserved"):
        api_ops.setup_params("Acme", None, "header", nom, None, None)
    # Une carte posée avant : refusée par son nom, la clé ne part pas sous ce nom.
    with hooks.sub_override(COMPTE), pytest.raises(McpError, match="reserves"):
        api_tool.client_from_fields({**_carte(serveurs), **champs}, row=LIGNE)
    assert serveurs[0].recus == []


# ── 4. l'origine de la base, et elle seule ───────────────────────────────────

def _session(serveurs):
    with hooks.sub_override(COMPTE):
        passage = api_appelant.pour(_carte(serveurs), serveurs[0].url)
    return egress_transport.session(connector="api", titulaire=egress.PLATEFORME,
                                    avant_envoi=passage)


def test_une_redirection_suivie_vers_un_autre_port_ne_l_emporte_pas(serveurs):
    carte, autre = serveurs
    carte.reponses["/ici"] = (302, {"Location": "/fin"}, {})
    carte.reponses["/ailleurs"] = (307, {"Location": autre.url + "/retour"}, {})
    autre.reponses["/retour"] = (302, {"Location": carte.url + "/fin"}, {})
    with _session(serveurs) as s:
        s.get(carte.url + "/ici")
        s.get(carte.url + "/ailleurs")
    assert _portes(autre) == [[]]
    assert _portes(carte) == [[COMPTE]] * 4


def test_un_appel_de_la_carte_ne_suit_aucune_redirection(serveurs):
    carte, autre = serveurs
    carte.reponses["/x"] = (302, {"Location": autre.url + "/x"}, {})
    with hooks.sub_override(COMPTE), pytest.raises(ValueError, match="redirect"):
        _get(_carte(serveurs))
    assert (_portes(carte), autre.recus) == ([[COMPTE]], [])


@pytest.mark.parametrize("mode", ["session", "visitor"])
def test_les_etapes_de_connexion_ne_l_emportent_pas_ailleurs(serveurs, mode):
    carte, autre = serveurs
    fields = _carte(serveurs, mode)
    etapes = json.loads(fields["session"])
    if mode == "session":
        etapes["follow"] = {"field": "suite"}
        carte.reponses["/login"] = (200, {"Set-Cookie": "s=1"}, {"suite": autre.url + "/pas"})
    else:
        carte.reponses["/entree"] = (302, {"Set-Cookie": "s=1",
                                           "Location": autre.url + "/pas"}, {})
    with hooks.sub_override(COMPTE):
        _get({**fields, "session": json.dumps(etapes)})
    assert _portes(autre) == [[]]
    assert _portes(carte) == [[COMPTE]] * 2


# ── 5. le compte est celui de l'appel ────────────────────────────────────────

@pytest.mark.parametrize("nature", ["user", "delegation", None])
def test_le_compte_est_celui_du_jeton_quel_qu_il_soit(serveurs, monkeypatch, nature):
    """Une personne, un travail hébergé ou planifié (`delegation`) : le même chemin."""
    monkeypatch.setattr("fastmcp.server.dependencies.get_access_token",
                        lambda: SimpleNamespace(claims={"sub": COMPTE, "token_kind": nature}))
    _get(_carte(serveurs))
    assert _portes(serveurs[0]) == [[COMPTE]]


def test_un_appel_sans_compte_ne_l_envoie_pas(serveurs, monkeypatch):
    monkeypatch.delenv("OTO_MCP_DEV_SUB", raising=False)
    _get(_carte(serveurs), {"X-Oto-Sub": "usr_autre"})
    assert _portes(serveurs[0]) == [[]]


@pytest.mark.parametrize("face", ["mcp", "rest"])
def test_une_requete_authentifiee_sans_compte_lisible_est_refusee(serveurs, monkeypatch, face):
    if face == "mcp":
        monkeypatch.setattr("fastmcp.server.dependencies.get_access_token",
                            lambda: SimpleNamespace(claims={}))
    else:
        monkeypatch.setattr(hooks, "_porteur_rest", SimpleNamespace(get=lambda: {}))
        monkeypatch.delenv("OTO_MCP_DEV_SUB", raising=False)
    with pytest.raises(api_appelant.AppelantRefuse, match="could not be read"):
        _get(_carte(serveurs))
    assert serveurs[0].recus == []
    _get(_carte(serveurs, caller_header="off"))      # éteint : le compte n'est pas lu


@pytest.fixture
def consultation():
    """Oto consulté « en tant que » COMPTE, écriture acceptée : ce que pose
    `ViewAsMiddleware`. Les parcours entiers, par les vraies routes :
    `tests/connectors/test_api_apps_live.py` et `tests/capabilities/copilot/test_copilot_rest.py`."""
    vue = session_org.set_view_user(COMPTE)
    qui = session_org.set_view_as_operator("usr_operateur")
    with hooks.sub_override(COMPTE):
        yield
    session_org.reset_view_as_operator(qui)
    session_org.reset_view_user(vue)


def test_une_consultation_en_tant_que_est_refusee_sans_rien_envoyer(serveurs, consultation):
    fields = _carte(serveurs)
    with pytest.raises(McpError) as e:
        api_tool.client_from_fields(fields, row=LIGNE)
    with pytest.raises(api_mcp.McpRefused) as m:
        api_mcp.list_tools(fields, LIGNE, {})
    with pytest.raises(api_operations.ImportFailed) as i:
        api_operations.fetch_doc_path_document({**fields, "doc_path": "/doc"}, LIGNE)
    assert m.value.code == "mcp_caller_refused"
    for dit in (str(e.value), str(m.value), str(i.value)):
        assert "viewing oto as someone else" in dit and "Nothing was sent" in dit
        assert "Leave this view" in dit and "`caller_header` off" in dit
        assert COMPTE not in dit and "usr_operateur" not in dit
    assert serveurs[0].recus == [] and serveurs[1].recus == []


@pytest.mark.parametrize("reglage", ["off", ""])
def test_une_consultation_reglage_eteint_ne_change_rien(serveurs, consultation, reglage):
    _get(_carte(serveurs, caller_header=reglage))
    assert _portes(serveurs[0]) == [[]]


# ── 6. un identifiant qu'un en-tête n'admet pas ──────────────────────────────

@pytest.mark.parametrize("compte", ["usr\r\nX-Autre: 1", "usr_1\n", "usr 1", "usré", "u" * 300])
def test_un_identifiant_invalide_est_refuse_sans_etre_cite(serveurs, compte):
    fields = _carte(serveurs)
    with hooks.sub_override(compte):
        with pytest.raises(McpError) as e:
            api_tool.client_from_fields(fields, row=LIGNE)
        with pytest.raises(api_mcp.McpRefused) as m:
            api_mcp.list_tools(fields, LIGNE, {})
        with pytest.raises(api_operations.ImportFailed) as i:
            api_operations.fetch_doc_path_document({**fields, "doc_path": "/doc"}, LIGNE)
    assert m.value.code == "mcp_caller_refused"
    for dit in (str(e.value), str(m.value), str(i.value)):
        assert "account id" in dit and compte not in dit and "usr" not in dit
    assert serveurs[0].recus == []


@pytest.mark.parametrize("compte", [
    "prenom@acme.test", "tiers:prenom@acme.test", "tiers:prenom%40acme.test",
    "tiers:prenom%2540acme.test"])
def test_une_adresse_mail_ne_part_jamais(serveurs, compte):
    fields = _carte(serveurs)
    with hooks.sub_override(compte):
        with pytest.raises(McpError) as e:
            api_tool.client_from_fields(fields, row=LIGNE)
        with pytest.raises(api_mcp.McpRefused) as m:
            api_mcp.list_tools(fields, LIGNE, {})
        assert serveurs[0].recus == []
        for dit in (str(e.value), str(m.value)):
            assert "Turn `caller_header` off" in dit and "opaque" in dit
            assert "prenom" not in dit and "acme" not in dit and "tiers" not in dit
        _get({**fields, "caller_header": "off"})     # éteint : l'appel n'est pas jugé
    assert _portes(serveurs[0]) == [[]]


@pytest.mark.parametrize("compte", [
    "a1b2c3d4e5f6", "tiers:a1b2c3d4e5f6", "service:a1b2c3d4", "tiers:auth0|5f%7Ca"])
def test_les_formes_d_identifiant_admises_partent_telles_quelles(serveurs, compte):
    with hooks.sub_override(compte):
        _get(_carte(serveurs))
    assert _portes(serveurs[0]) == [[compte]]


def test_le_passage_ne_montre_pas_le_compte():
    assert COMPTE not in repr(api_appelant.EnTeteAppelant(COMPTE, None))


def test_un_adaptateur_garde_son_passage_a_la_copie():
    import pickle
    passage = api_appelant.EnTeteAppelant(COMPTE, ("http", "a.test", 80))
    s = egress_transport.session(connector="api", titulaire=egress.PLATEFORME,
                                 avant_envoi=passage)
    copie = pickle.loads(pickle.dumps(s.get_adapter("http://a.test/")))
    demande = requests.Request("GET", "http://a.test/").prepare()
    copie._avant_envoi(demande)
    assert demande.headers["X-Oto-Sub"] == COMPTE
