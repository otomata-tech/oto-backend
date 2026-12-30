"""Le journal du serveur d'un envoi : l'issue et le transport, ni destinataire ni message."""
from __future__ import annotations

import ast
import logging
import pathlib
import re

import httpx
import pytest

import oto_mcp
from oto_mcp import email

pytestmark = pytest.mark.usefixtures("contenus_reduits")

DESTINATAIRE, OBJET, CORPS = "quelqu.un@exemple.test", "objet-d-essai", "corps-d-essai"
_ENVOIS = {
    "relais": lambda: email._par_relais("https://relais.test/api/send", "b", DESTINATAIRE, OBJET,
                                        CORPS, "a@exemple.test", None, None),
    "resend": lambda: email.send_via_resend(DESTINATAIRE, OBJET, CORPS, api_key="k",
                                            from_email="a@exemple.test"),
    "tem": lambda: email.send_via_scaleway_tem(DESTINATAIRE, OBJET, CORPS, secret_key="k",
                                               project_id="p", from_email="a@exemple.test"),
}


@pytest.mark.parametrize("statut", [403, 422, None], ids=["403", "422", "réseau"])
@pytest.mark.parametrize("transport", _ENVOIS)
def test_un_refus_du_transport(monkeypatch, caplog, transport, statut):
    def post(url, **kw):
        if statut is None:
            raise httpx.ConnectError(f"{DESTINATAIRE} {CORPS}")
        return httpx.Response(statut, json={"name": "validation_error", "message":
                                            f"{DESTINATAIRE} {OBJET} {CORPS}"})
    monkeypatch.setattr(httpx, "post", post)
    with caplog.at_level(logging.DEBUG):
        assert _ENVOIS[transport]() is False
    dit = [r.getMessage() for r in caplog.records if r.name == "oto_mcp.email"]
    assert dit and not re.search(f"{DESTINATAIRE}|{OBJET}|{CORPS}", " ".join(dit))
    if statut:
        assert str(statut) in dit[0] and "validation_error" in dit[0]


@pytest.mark.parametrize("corps", [b"<html>quelqu.un@exemple.test</html>", b"[]",
                                   b'{"name": "Quelqu.un@exemple.test", "code": 3}'])
def test_un_refus_sans_code(corps):
    assert email._nature_du_refus(httpx.Response(500, content=corps)) == "sans code"


#: Les noms sous lesquels voyagent un destinataire ou un message.
_NOMS = re.compile(r"\b(to|to_email|recipients?|destinataires?|cc|bcc|copies|attendees|subject|"
                   r"body|html|text)\b")
_RACINE = pathlib.Path(oto_mcp.__file__).parent


def _journalises(source: str) -> list[str]:
    """Les valeurs passées au journal du serveur ; `len(x)` ne dit qu'un nombre, et de
    `contenus_reduits.en_clair(texte, sinon)` seul `sinon` sort quand le réglage est allumé."""
    out = []
    for n in ast.walk(ast.parse(source)):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr in ("debug", "info", "warning", "error", "exception", "critical")
                and ast.unparse(n.func.value).split(".")[-1] in ("log", "logger", "_log", "logging")):
            args = [b for a in n.args for b in
                    (a.args[1:] if isinstance(a, ast.Call)
                     and ast.unparse(a.func) == "contenus_reduits.en_clair" else [a])]
            fstr = [v.value for a in args for v in ast.walk(a)
                    if isinstance(v, ast.FormattedValue)]
            out += [t for a in [*args[1:], *fstr]
                    if not isinstance(a, ast.JoinedStr)      # jugée par ses valeurs, `fstr`
                    and not (t := ast.unparse(a)).startswith("len(")]
    return out


def test_aucun_outil_ne_journalise_un_destinataire():
    fichiers = [*(_RACINE / "tools").rglob("*.py"), *(_RACINE / "capabilities").rglob("*.py"),
                _RACINE / "email.py", _RACINE / "scheduler.py"]
    assert {f.name: v for f in fichiers
            if (v := [t for t in _journalises(f.read_text()) if _NOMS.search(t)])} == {}
    assert _journalises('log.info(f"à {to}")\nlogger.info("%s %d", to, len(cc))') == ["to", "to"]
    assert _journalises('log.info("a%s", contenus_reduits.en_clair(f"à {to}", f"b {cc}"))')[-1] == "cc"
