"""Le noyau de la connexion d'un client de bureau par le navigateur (`desktop_handoff.py`).

Sans base : la forme acceptée (le contrat du client de bureau), le code signé et son
jugement — consommé AVANT les vérifications qui peuvent échouer, un seul refus vu du
client — et les seaux de débit. La route servie, sur une vraie base :
`tests/api/test_desktop_handoff_rest.py`.
"""
from __future__ import annotations

import base64
import hashlib
import json

import pytest

from oto_mcp import desktop_handoff as noyau

STATE = "s" * 43
VERIFIER = "v" * 43
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(
    b"=").decode()
RETOUR = "http://127.0.0.1:51234/callback"


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-banc")
    monkeypatch.delenv("OTO_DESKTOP_HANDOFF_TTL_S", raising=False)
    monkeypatch.delenv("OTO_DESKTOP_OTT_TTL_S", raising=False)
    noyau.vider_seaux()
    yield
    noyau.vider_seaux()


# ── forme ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("uri", [
    "http://127.0.0.1:1024/callback", "http://127.0.0.1:65535/callback", RETOUR])
def test_adresse_de_retour_acceptee(uri):
    assert noyau.redirect_uri_valide(uri)


@pytest.mark.parametrize("uri", [
    "http://127.0.0.1:1023/callback",          # port réservé
    "http://127.0.0.1:65536/callback",         # hors plage
    "http://127.0.0.1:08080/callback",         # zéro de tête
    "http://localhost:51234/callback",         # pas localhost
    "https://127.0.0.1:51234/callback",
    "http://127.0.0.2:51234/callback",
    "http://127.0.0.1/callback",               # pas de port
    "http://127.0.0.1:51234/callback/",
    "http://127.0.0.1:51234/callback?x=1",
    "http://127.0.0.1:51234/callback#f",
    "http://127.0.0.1:51234/other",
    "http://127.0.0.1:51234/callback\n",       # `$` aurait accepté ce saut de ligne
    "http://evil.test@127.0.0.1:51234/callback",
    None, 51234, ["http://127.0.0.1:51234/callback"],
])
def test_adresse_de_retour_refusee(uri):
    assert not noyau.redirect_uri_valide(uri)


def test_demande_valide_et_ses_refus():
    assert noyau.demande_valide(STATE, CHALLENGE, "S256", RETOUR)
    assert not noyau.demande_valide(STATE, CHALLENGE, "plain", RETOUR)
    assert not noyau.demande_valide("court", CHALLENGE, "S256", RETOUR)
    assert not noyau.demande_valide("s" * 129, CHALLENGE, "S256", RETOUR)
    assert not noyau.demande_valide(STATE + "\n", CHALLENGE, "S256", RETOUR)
    assert not noyau.demande_valide(STATE, CHALLENGE + "=", "S256", RETOUR)
    assert not noyau.demande_valide(STATE, CHALLENGE[:-1], "S256", RETOUR)
    assert not noyau.demande_valide(None, CHALLENGE, "S256", RETOUR)
    assert not noyau.demande_valide(123, CHALLENGE, "S256", RETOUR)


def test_echange_valide_et_ses_refus():
    code, _ = noyau.emettre_code("usr_a", state=STATE, code_challenge=CHALLENGE,
                                 redirect_uri=RETOUR)
    assert noyau.echange_valide(code, VERIFIER, STATE, RETOUR)
    assert noyau.echange_valide(code, "a.b_c~-" * 7, STATE, RETOUR)
    assert not noyau.echange_valide(code, "v" * 42, STATE, RETOUR)
    assert not noyau.echange_valide(code, "v" * 129, STATE, RETOUR)
    assert not noyau.echange_valide(code, "v" * 42 + "+", STATE, RETOUR)
    assert not noyau.echange_valide("", VERIFIER, STATE, RETOUR)
    assert not noyau.echange_valide(code + " ", VERIFIER, STATE, RETOUR)
    assert not noyau.echange_valide(code, VERIFIER, STATE, "http://localhost:1/callback")


# ── le code ───────────────────────────────────────────────────────────────────

class _Rejeu:
    """L'anti-rejeu, comme la base : True la première fois, False ensuite."""

    def __init__(self):
        self.vus: list[str] = []

    def __call__(self, jti: str) -> bool:
        if jti in self.vus:
            return False
        self.vus.append(jti)
        return True


def _code(**kw):
    return noyau.emettre_code("usr_a", state=STATE, code_challenge=CHALLENGE,
                              redirect_uri=RETOUR, **kw)[0]


def _juger(code, rejeu, **kw):
    args = {"code_verifier": VERIFIER, "state": STATE, "redirect_uri": RETOUR}
    args.update(kw)
    return noyau.juger_code(code, consommer=rejeu, **args)


def test_code_accepte_une_fois_puis_rejoue():
    rejeu = _Rejeu()
    code = _code()
    v = _juger(code, rejeu)
    assert v.accepte and v.sub == "usr_a"
    assert _juger(code, rejeu).motif == "reused"


def test_le_code_dure_60_s_par_defaut_et_se_regle(monkeypatch):
    assert noyau.emettre_code("u", state=STATE, code_challenge=CHALLENGE,
                              redirect_uri=RETOUR)[1] == 60
    monkeypatch.setenv("OTO_DESKTOP_HANDOFF_TTL_S", "30")
    assert noyau.ttl_code() == 30
    monkeypatch.setenv("OTO_DESKTOP_OTT_TTL_S", "90")
    assert noyau.ttl_ott() == 90
    monkeypatch.setenv("OTO_DESKTOP_OTT_TTL_S", "0")
    with pytest.raises(ValueError):
        noyau.ttl_ott()


def test_code_echu_est_consomme_puis_refuse():
    rejeu = _Rejeu()
    code = _code(maintenant=1_000)
    v = _juger(code, rejeu)
    assert v.motif == "expired"
    assert len(rejeu.vus) == 1, "consommé AVANT le jugement de l'échéance"


@pytest.mark.parametrize("champ,valeur,motif", [
    ("state", "t" * 43, "state_mismatch"),
    ("redirect_uri", "http://127.0.0.1:51235/callback", "redirect_uri_mismatch"),
    ("code_verifier", "w" * 43, "verifier_mismatch"),
])
def test_une_liaison_fausse_brule_le_code(champ, valeur, motif):
    rejeu = _Rejeu()
    code = _code()
    assert _juger(code, rejeu, **{champ: valeur}).motif == motif
    # Une seule tentative par code : le bon essai qui suit est un rejeu.
    assert _juger(code, rejeu).motif == "reused"


def test_code_forge_ou_d_une_autre_famille_est_inconnu_sans_consommer(monkeypatch):
    rejeu = _Rejeu()
    code = _code()
    payload, sig = code.split(".")
    altere = payload[:-2] + ("AA" if payload[-2:] != "AA" else "BB") + "." + sig
    assert _juger(altere, rejeu).motif == "unknown"
    # Même payload, signé du SECRET lui-même (pas de la sous-clé) : refusé.
    from oto_mcp import upload_tokens
    jeton, _ = upload_tokens.sign("usr_a", None, {}, typ=noyau.TYP)
    assert _juger(jeton, rejeu).motif == "unknown"
    # Signé par une autre clé : refusé.
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "autre-secret")
    assert _juger(code, rejeu).motif == "unknown"
    assert rejeu.vus == [], "un code inconnu ne consomme rien"


def test_le_code_ne_porte_ni_state_ni_verificateur():
    code = _code()
    payload = json.loads(base64.urlsafe_b64decode(code.split(".")[0] + "=="))
    assert set(payload) == {"typ", "jti", "sub", "sh", "cc", "ru", "exp"}
    assert STATE not in code and VERIFIER not in code
    assert len(payload["jti"]) >= 22          # ≥ 128 bits


# ── débit ─────────────────────────────────────────────────────────────────────

def test_seau_refuse_au_dela_de_la_rafale_puis_se_remplit():
    d = noyau.Debit(3, 60)
    assert [noyau.prendre_jeton("t", "k", d, maintenant=0) for _ in range(3)] == [None] * 3
    attente = noyau.prendre_jeton("t", "k", d, maintenant=0)
    assert attente is not None and 1 <= attente <= 20
    assert noyau.prendre_jeton("t", "autre", d, maintenant=0) is None
    assert noyau.prendre_jeton("t", "k", d, maintenant=21) is None


# ── journal ───────────────────────────────────────────────────────────────────

def test_le_journal_ne_porte_pas_le_code(caplog):
    caplog.set_level("INFO", logger="oto_mcp.desktop_handoff")
    noyau.journaliser("exchange", "ok", sub="usr_a", ip="192.0.2.1",
                      user_agent="client\nforgé")
    ligne = caplog.records[-1].getMessage()
    assert "usr_a" in ligne and "192.0.2.1" in ligne and "\n" not in ligne
