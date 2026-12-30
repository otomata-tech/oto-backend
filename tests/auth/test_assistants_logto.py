"""`oto-mcp maintenance assistant-logto` : l'application Logto tierce d'un assistant
(`auth/assistants_logto.py`).

À blanc rien n'est écrit ; appliquée, elle crée, déclare les droits et relit ; rejouée,
elle retrouve ; une application incomplète est nommée et sort en erreur. Aucune
application existante n'est modifiée. Logto est doublé au niveau de `requests`.
"""
from __future__ import annotations

import stat

import pytest
import requests

from oto_mcp import maintenance
from oto_mcp.auth import annuaire, inscription_dynamique as dcr

LOGTO = "https://auth.example.test"
BASE = f"{LOGTO}/api/applications"
MISTRAL = dcr.ASSISTANTS[0].retour
GEMINI = ("https://oauth-redirect.googleusercontent.com/r/"
          "user_bound_custom-mcp-112233445566778899-mcp_exemple_test")
SECRET = "secret-de-l-application"
AUCUN_DROIT = {"userScopes": [], "organizationScopes": [], "resourceScopes": [],
               "organizationResourceScopes": []}


class _Rep:
    def __init__(self, status: int, corps=None):
        self.status_code = status
        self._corps = corps

    def json(self):
        if self._corps is None:
            raise ValueError("pas de JSON")
        return self._corps

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")


class FauxLogto:
    """L'API de gestion : le POST des droits répond 201 sans JSON, comme Logto."""

    def __init__(self):
        self.applications: list[dict] = []
        self.droits: dict[str, dict] = {}
        self.ecritures: list[str] = []
        self.panne_des_droits = False
        self.droits_perdus = False

    def poser(self, id_: str, droits=("profile", "email"), **champs) -> None:
        self.applications.append({
            "id": id_, "name": "Le Chat", "type": "Native", "isThirdParty": True,
            "oidcClientMetadata": {"redirectUris": [MISTRAL]},
            "customClientMetadata": {}, **champs})
        self.droits[id_] = {**AUCUN_DROIT, "userScopes": list(droits)}

    def get(self, url, params=None, headers=None, timeout=None):
        if url == BASE:
            debut = (params["page"] - 1) * params["page_size"]
            return _Rep(200, self.applications[debut:debut + params["page_size"]])
        id_, _, suite = url.removeprefix(f"{BASE}/").partition("/")
        if suite == "user-consent-scopes":
            return _Rep(200, self.droits[id_])
        if suite == "secrets":
            return _Rep(200, [{"name": "s", "value": SECRET}])
        assert not suite
        return _Rep(200, next(a for a in self.applications if a["id"] == id_))

    def post(self, url, json=None, headers=None, timeout=None):
        self.ecritures.append(url.removeprefix(BASE))
        if url == BASE:
            self.poser("nouvelle", droits=(), **json)
            return _Rep(200, self.applications[-1])
        id_ = url.removeprefix(f"{BASE}/").removesuffix("/user-consent-scopes")
        if self.panne_des_droits:
            return _Rep(500)
        if not self.droits_perdus:
            self.droits[id_] = {**AUCUN_DROIT, **json}
        return _Rep(201)


@pytest.fixture
def logto(monkeypatch):
    faux = FauxLogto()
    monkeypatch.setenv("LOGTO_ENDPOINT", LOGTO)
    monkeypatch.setattr(annuaire, "_mgmt_token", lambda directory=None: "jeton")
    monkeypatch.setattr(requests, "get", faux.get)
    monkeypatch.setattr(requests, "post", faux.post)
    return faux


def _jouer(*argv) -> int:
    return maintenance.main(["assistant-logto", *map(str, argv)])


def test_a_blanc_rien_n_est_ecrit(logto, capsys):
    assert _jouer("le-chat") == maintenance.ASSISTANT_RESTE
    assert logto.ecritures == []
    assert "« Le Chat » à créer" in capsys.readouterr().out


def test_appliquee_cree_une_tierce_native_puis_la_retrouve(logto, capsys):
    assert _jouer("le-chat", "--appliquer") == maintenance.ASSISTANT_FAIT
    assert logto.ecritures == ["", "/nouvelle/user-consent-scopes"]
    [creee] = logto.applications
    assert (creee["name"], creee["type"], creee["isThirdParty"]) == ("Le Chat", "Native", True)
    assert creee["oidcClientMetadata"] == {"redirectUris": [MISTRAL],
                                           "postLogoutRedirectUris": []}
    assert creee["customClientMetadata"] == {}
    assert logto.droits["nouvelle"]["userScopes"] == ["email", "profile"]
    assert "OTO_MCP_DCR_LE_CHAT_CLIENT_ID=nouvelle" in capsys.readouterr().out

    assert _jouer("le-chat", "--appliquer") == maintenance.ASSISTANT_FAIT
    assert len(logto.ecritures) == 2
    assert "déjà en place" in capsys.readouterr().out


def test_type_spa_renouvelle_toujours_a_cote_d_une_native(logto):
    logto.poser("native")
    assert _jouer("le-chat", "--type", "SPA", "--appliquer") == maintenance.ASSISTANT_FAIT
    creee = logto.applications[-1]
    assert creee["type"] == "SPA" and creee["isThirdParty"] is True
    assert creee["customClientMetadata"] == {"alwaysIssueRefreshToken": True}


@pytest.mark.parametrize("argv, code", [
    (("le-chat",), maintenance.ASSISTANT_RESTE),
    (("le-chat", "--appliquer"), maintenance.ASSISTANT_FAIT)])
def test_applications_non_tierces_signalees_ni_reprises_ni_bloquantes(
        logto, capsys, argv, code):
    ailleurs = {"redirectUris": ["https://client.example/cb"]}
    logto.poser("meme-adresse", isThirdParty=False, name="Posée à la main")
    logto.poser("anterieure", isThirdParty=False, name="DCR · Autre",
                oidcClientMetadata=ailleurs)
    logto.poser("sans-rapport", isThirdParty=False, name="Web", oidcClientMetadata=ailleurs)
    assert _jouer(*argv) == code
    assert capsys.readouterr().err.splitlines() == [
        "AVERTISSEMENT : application non tierce meme-adresse, 'Posée à la main' ; "
        "laissée telle quelle",
        "AVERTISSEMENT : application non tierce anterieure, 'DCR · Autre' ; "
        "laissée telle quelle"]
    assert not any("meme-adresse" in e or "anterieure" in e for e in logto.ecritures)


@pytest.mark.parametrize("panne", ["panne_des_droits", "droits_perdus"])
def test_application_restee_incomplete_nommee_et_en_erreur(logto, capsys, panne):
    setattr(logto, panne, True)
    assert _jouer("le-chat", "--appliquer") == maintenance.ASSISTANT_ERREUR
    sortie = capsys.readouterr()
    assert "application nouvelle INCOMPLÈTE" in sortie.err
    assert "CLIENT_ID=" not in sortie.out


@pytest.mark.parametrize("champs", [
    {"name": "Autre"}, {"droits": ("email",)}, {"droits": ("email", "profile", "phone")},
    {"oidcClientMetadata": {"redirectUris": [MISTRAL, "https://client.example/cb"]}}])
def test_application_en_place_non_conforme_jamais_modifiee(logto, capsys, champs):
    logto.poser("place", **champs)
    assert _jouer("le-chat", "--appliquer") == maintenance.ASSISTANT_ERREUR
    assert logto.ecritures == []
    assert "application place INCOMPLÈTE" in capsys.readouterr().err


def test_deux_applications_pour_un_assistant_en_erreur(logto, capsys):
    logto.poser("a")
    logto.poser("b")
    assert _jouer("le-chat") == maintenance.ASSISTANT_ERREUR
    assert "2 applications tierces" in capsys.readouterr().err


# ── Gemini : une application par personne, avec secret ───────────────────────

def test_gemini_secret_dans_un_fichier_neuf_en_600_jamais_affiche(
        logto, tmp_path, capsys, caplog):
    fichier = tmp_path / "secret"
    assert _jouer("gemini", "--retour", GEMINI, "--secret-vers", fichier,
                  "--appliquer") == maintenance.ASSISTANT_FAIT
    [creee] = logto.applications
    assert (creee["name"], creee["type"], creee["isThirdParty"]) == (
        "Gemini", "Traditional", True)
    assert fichier.read_text() == f"{SECRET}\n"
    assert stat.S_IMODE(fichier.stat().st_mode) == 0o600
    sortie = capsys.readouterr()
    assert "client_id nouvelle" in sortie.out
    assert SECRET not in sortie.out + sortie.err + caplog.text


def test_gemini_a_blanc_rien_n_est_ecrit(logto):
    assert _jouer("gemini", "--retour", GEMINI) == maintenance.ASSISTANT_RESTE
    assert logto.ecritures == []


def test_gemini_fichier_existant_refuse_avant_toute_creation(logto, tmp_path):
    fichier = tmp_path / "secret"
    fichier.write_text("déjà là")
    with pytest.raises(SystemExit):
        _jouer("gemini", "--retour", GEMINI, "--secret-vers", fichier, "--appliquer")
    assert logto.ecritures == []
    assert fichier.read_text() == "déjà là"


@pytest.mark.parametrize("argv", [
    ("gemini",),
    ("gemini", "--retour", GEMINI, "--appliquer"),
    ("gemini", "--retour", GEMINI, "--type", "SPA"),
    ("gemini", "--retour", f"{GEMINI}/suite"),
    ("gemini", "--retour", "https://client.example/cb"),
    ("le-chat", "--retour", MISTRAL),
    ("le-chat", "--type", "Traditional"),
    ("claude",),
])
def test_usage_faux_refuse_avant_tout_appel(logto, argv):
    with pytest.raises(SystemExit) as e:
        _jouer(*argv)
    assert e.value.code == 2
    assert logto.ecritures == []
