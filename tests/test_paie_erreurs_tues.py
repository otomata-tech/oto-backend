"""PayFit, Silae, Malibou — le message d'un refus reste à l'appelant ; le journal d'appels
n'en garde que le type et le statut HTTP du fournisseur, Sentry rien.

Ce que ce fichier verrouille :
- chaque outil servi des trois connecteurs relève de `erreurs_tues` ;
- par le protocole, sous l'enveloppe d'erreur et le journal : l'appelant lit le message
  entier, la ligne garde `HTTP <statut>`, en appel direct comme via `oto_call`
  (la ligne de la cible et celle de l'enveloppe) ;
- Sentry n'emporte ni message, ni miette.

Toutes les valeurs sont factices.
"""
import asyncio
import importlib
import pathlib
from unittest.mock import MagicMock

import pytest

from oto_mcp import calllog

VALEUR = "Valeur-Inventee-7391"
RELEVE = pathlib.Path(__file__).resolve().parent / "surface_outils.txt"

#: connecteur → (module, classe du client, méthode, outil, arguments, réponse du fournisseur)
CAS = {
    "payfit": ("payfit_act", "oto.tools.payfit.PayfitClient", "create_collaborator",
               "payfit_act", {"op": "create_collaborator", "first_name": "A",
                              "last_name": "B", "personal_email": "a@example.com"},
               {"message": f"invalid value {VALEUR}"}),
    "silae": ("silae", "oto.tools.silae.SilaeClient", "list_dossiers",
              "silae_dossier", {"op": "list"},
              {"errors": [{"code": "E1", "message": f"invalid value {VALEUR}"}]}),
    "malibou": ("malibou", "oto.tools.malibou.MalibouClient", "list_collaborators",
                "malibou", {}, {"message": f"invalid value {VALEUR}"}),
}


@pytest.mark.parametrize("connecteur", CAS)
def test_every_served_tool_withholds_its_error_message(connecteur):
    from oto_mcp import providers
    from oto_mcp.lectures_sensibles import garde

    assert providers.connector_for_namespace(connecteur).erreurs_tues
    noms = [l.split("\t")[0] for l in RELEVE.read_text(encoding="utf-8").splitlines()]
    outils = [n for n in noms if n == connecteur or n.startswith(f"{connecteur}_")]
    assert outils and [o for o in outils if not garde.erreur_tue(o)] == []


@pytest.fixture
def jouer(monkeypatch):
    """Joue l'outil d'un cas par le protocole, le client du fournisseur levant `erreur`.
    Rend `(refusé, texte servi, lignes du journal)`."""
    from oto_mcp import access
    from oto_mcp.tools import meta

    async def rien(*a, **k):
        return None

    async def aucune(*a, **k):
        return []

    monkeypatch.setattr(access, "resolve_api_key", lambda *a, **k: ("k", False))
    monkeypatch.setattr(access, "resolve_credential_fields", lambda *a, **k: {})
    monkeypatch.setattr(meta, "_require_sub", lambda: "u")
    monkeypatch.setattr(meta.call_axes, "axes_for_call", lambda name: [])
    monkeypatch.setattr(meta.run_org, "pin_for_call", aucune)
    monkeypatch.setattr(meta.outils_du_travail, "exiger", rien)
    monkeypatch.setattr(meta.activation_gate, "require_active", rien)
    monkeypatch.setattr(meta.access_level_gate, "require_covered", rien)
    monkeypatch.setattr(meta.budget, "ouvrir_appel", lambda *a, **k: None)
    monkeypatch.setattr(meta.access, "regler_appel", lambda *a, **k: None)
    monkeypatch.setattr(meta.access, "regler_echec", lambda *a, **k: None)
    monkeypatch.setattr(meta.access, "current_org", lambda sub: None)

    def _jouer(connecteur, erreur, par_oto_call):
        from fastmcp import Client, FastMCP

        from oto_mcp.middleware.error_envelope import ErrorEnvelopeMiddleware
        from oto_mcp.middleware.erreur_en_resultat import ErreurEnResultatMiddleware

        module, classe, methode, outil, arguments, _ = CAS[connecteur]
        client = MagicMock()
        getattr(client, methode).side_effect = erreur
        monkeypatch.setattr(classe, lambda **kw: client)
        lignes = []

        async def sink(row):
            if row["tool"] != "initialize":
                lignes.append(row)

        async def identite():
            return {}

        monkeypatch.setattr(calllog, "ecrire_ligne", sink)

        async def scenario():
            m = FastMCP("t")
            importlib.import_module(f"oto_mcp.tools.{module}").register(m)
            meta.register(m)
            m.add_middleware(ErreurEnResultatMiddleware())
            m.add_middleware(ErrorEnvelopeMiddleware())
            m.add_middleware(calllog.ToolCallLogger(sink, server="oto", identity=identite))
            nom, args = (("oto_call", {"name": outil, "arguments": arguments})
                         if par_oto_call else (outil, arguments))
            async with Client(m) as c:
                r = await c.call_tool(nom, args, raise_on_error=False)
            await asyncio.gather(*list(calllog._PENDING))
            return r

        r = asyncio.run(scenario())
        getattr(client, methode).assert_called_once()
        texte = "".join(getattr(b, "text", "") for b in r.content)
        return r.is_error, texte, lignes

    return _jouer


def _refus(connecteur, statut):
    from oto.tools.common.errors import UpstreamHTTPError

    return UpstreamHTTPError(statut, CAS[connecteur][-1], service=connecteur)


@pytest.mark.parametrize("statut", [400, 422])
@pytest.mark.parametrize("connecteur", CAS)
def test_a_direct_call_serves_the_message_and_logs_the_status(jouer, connecteur, statut):
    refuse, texte, lignes = jouer(connecteur, _refus(connecteur, statut), False)

    assert refuse and VALEUR in texte and str(statut) in texte
    [ligne] = lignes
    assert ligne["tool"] == CAS[connecteur][3] and ligne["ok"] is False
    assert ligne["error"] == f"withheld: ToolError HTTP {statut} (message withheld)"
    assert VALEUR not in repr(lignes)


@pytest.mark.parametrize("connecteur", CAS)
def test_oto_call_serves_the_message_and_logs_the_status(jouer, connecteur):
    _, texte, lignes = jouer(connecteur, _refus(connecteur, 400), True)

    assert VALEUR in texte
    erreurs = {l["tool"]: l["error"] for l in lignes}
    assert erreurs == {
        CAS[connecteur][3]: "withheld: McpError HTTP 400 (message withheld)",
        "oto_call": "withheld: target error (message withheld)"}
    assert VALEUR not in repr(lignes)


@pytest.mark.parametrize("connecteur", CAS)
def test_a_value_refused_by_the_client_keeps_its_type_only(jouer, connecteur):
    refuse, texte, [ligne] = jouer(connecteur, ValueError(f"bad value {VALEUR}"), False)

    assert refuse and VALEUR in texte
    assert ligne["error"] == "withheld: ToolError (message withheld)"


@pytest.mark.parametrize("connecteur", CAS)
def test_sentry_takes_no_message(connecteur):
    from oto_mcp import sentry_setup

    sorti = sentry_setup._before_send(
        {"tags": {"mcp.tool": CAS[connecteur][3]},
         "exception": {"values": [{"type": "RuntimeError", "value": VALEUR}]},
         "breadcrumbs": {"values": [{"message": VALEUR}]}}, {})
    assert sorti is not None and VALEUR not in repr(sorti)
