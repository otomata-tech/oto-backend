"""La rotation de la clé de signature (`OTO_MCP_OAUTH_STATE_SECRET`) : l'ancienne clé
(`OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS`) ne vaut qu'en VÉRIFICATION, et seulement pour les
liens de désinscription d'envois non indispensables (`optout`, `digest_optout`,
`readers_digest_optout`). Les alertes d'agents (`agent_alert_optout`), messages de
service, n'y ont pas droit.

Pour CHAQUE famille de jetons signés par cette clé, ce banc prouve :

- un jeton signé avec l'ANCIENNE clé est refusé quand l'ancienne clé est posée — sauf
  `optout`, `digest_optout` et `readers_digest_optout`, acceptés avec elle et refusés
  sans elle ;
- un jeton signé avec la clé COURANTE est accepté, ancienne clé posée ou non.

S'y ajoutent : l'ancienne clé absente ou vide ne change rien ; égale à la courante, elle
refuse le démarrage et la vérification qui la consulterait ; la signature n'utilise que
la clé courante ; les empreintes du journal ne lisent pas l'ancienne clé.

Une famille de jetons ajoutée plus tard se range ici : refusée à l'ancienne clé, sauf
décision écrite (`docs/cle-de-signature.md`).
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Callable

import pytest

from oto_mcp import cle_de_signature, desktop_handoff, journal_secrets, large_uploads
from oto_mcp import liens_fichiers, outreach_optout, upload_tokens
from oto_mcp.auth import flow as oauth_flow
from oto_mcp.tools import pennylane_firm_relais, wttj_resume

ANCIENNE = "ancienne-cle-de-signature-de-banc"
COURANTE = "nouvelle-cle-de-signature-de-banc"
SUB = "sub-de-banc"
FICHIERS = "https://fichiers.exemple.tld"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.exemple.test")
    monkeypatch.setenv("OTO_MCP_FILES_BASE_URL", FICHIERS)
    monkeypatch.delenv("OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS", raising=False)


def _sous(monkeypatch, courante: str, precedente: str | None = None) -> None:
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", courante)
    if precedente is None:
        monkeypatch.delenv("OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS", raising=False)
    else:
        monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS", precedente)


# ── Les familles ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Famille:
    nom: str
    frapper: Callable[[], object]          # rend ce que `ouvrir` reçoit
    ouvrir: Callable[[object], bool]       # le jeton est-il accepté ?


def _dernier_segment(url: str) -> str:
    return url.rsplit("/", 1)[1].split("?", 1)[0]


def _state_oauth():
    return oauth_flow.sign_state("banc", {"sub": SUB, "jti": "j"})


def _code_scelle():
    return oauth_flow.seal_code("banc", "jti-de-banc", {"password": "x"})


def _upload():
    return upload_tokens.sign(SUB, 1, {"kind": "doc"})[0]


def _gros_depot():
    return upload_tokens.sign(SUB, 1, {"kind": "project_file_large"},
                              typ=large_uploads.TYP)[0]


def _relais():
    return _dernier_segment(pennylane_firm_relais.frapper(SUB, 1, 2, 3, "a.pdf")["url"])


def _lot_de_relais():
    return upload_tokens.sign(SUB, 1, {"kind": pennylane_firm_relais.KIND_LOT,
                                       "manifest_id": "m"},
                              typ=pennylane_firm_relais.TYP_LOT)[0]


def _cv():
    return _dernier_segment(wttj_resume.mint(SUB, 1, None, "ref-candidat"))


def _lien_de_fichier():
    url = liens_fichiers.lien(liens_fichiers.LECTURE,
                              {"Bucket": "b", "Key": "project-files/1/x.pdf"}, expiry=600)
    return _dernier_segment(url)


def _code_du_bureau():
    return desktop_handoff.emettre_code(SUB, state="s" * 43, code_challenge="c" * 43,
                                        redirect_uri="http://127.0.0.1:53682/callback")[0]


REFUSEES_A_L_ANCIENNE_CLE = [
    Famille("state_oauth", _state_oauth,
            lambda j: oauth_flow.read_state("banc", j) is not None),
    Famille("code_oauth_scelle", _code_scelle,
            lambda j: oauth_flow.unseal_code("banc", "jti-de-banc", j) is not None),
    Famille("upload", _upload, lambda j: upload_tokens.verify(j) is not None),
    Famille("upload_large", _gros_depot, lambda j: large_uploads.verifier(j) is not None),
    Famille("relay", _relais, lambda j: pennylane_firm_relais.verifier(j) is not None),
    Famille("relay_batch", _lot_de_relais,
            lambda j: pennylane_firm_relais.verifier_manifeste(j) is not None),
    Famille("wttj_resume", _cv, lambda j: wttj_resume.verify(j) is not None),
    Famille("file_get", _lien_de_fichier,
            lambda j: liens_fichiers.lire(j, liens_fichiers.LECTURE) is not None),
    Famille("desktop_handoff", _code_du_bureau,
            lambda j: desktop_handoff._ouvrir(j) is not None),
    # Message de service : un désabonnement forgé avec l'ancienne clé couperait les
    # alertes sans bruit. La personne les règle depuis ses réglages.
    Famille("agent_alert_optout",
            lambda: outreach_optout.lien_alertes(SUB).rsplit("/", 1)[1],
            lambda j: outreach_optout.verify_alertes(j) == SUB),
]

ACCEPTEES_A_L_ANCIENNE_CLE = [
    Famille("optout", lambda: outreach_optout.sign(SUB),
            lambda j: outreach_optout.verify(j) == SUB),
    Famille("digest_optout", lambda: outreach_optout.lien_digest(SUB).rsplit("/", 1)[1],
            lambda j: outreach_optout.verify_digest(j) == SUB),
    Famille("readers_digest_optout",
            lambda: outreach_optout.lien_lecteurs(SUB).rsplit("/", 1)[1],
            lambda j: outreach_optout.verify_lecteurs(j) == SUB),
]

TOUTES = REFUSEES_A_L_ANCIENNE_CLE + ACCEPTEES_A_L_ANCIENNE_CLE


def _ids(familles):
    return [f.nom for f in familles]


@pytest.mark.parametrize("famille", REFUSEES_A_L_ANCIENNE_CLE,
                         ids=_ids(REFUSEES_A_L_ANCIENNE_CLE))
def test_un_jeton_de_l_ANCIENNE_cle_est_refuse(monkeypatch, famille):
    _sous(monkeypatch, ANCIENNE)
    jeton = famille.frapper()
    assert famille.ouvrir(jeton), "le banc ne frappe pas un jeton valide"
    _sous(monkeypatch, COURANTE, precedente=ANCIENNE)
    assert not famille.ouvrir(jeton)


@pytest.mark.parametrize("famille", ACCEPTEES_A_L_ANCIENNE_CLE,
                         ids=_ids(ACCEPTEES_A_L_ANCIENNE_CLE))
def test_un_lien_de_desinscription_de_l_ANCIENNE_cle_reste_accepte(monkeypatch, famille):
    _sous(monkeypatch, ANCIENNE)
    jeton = famille.frapper()
    _sous(monkeypatch, COURANTE, precedente=ANCIENNE)
    assert famille.ouvrir(jeton)
    # Sans l'ancienne clé, le même lien tombe : c'est elle seule qui le tient.
    _sous(monkeypatch, COURANTE)
    assert not famille.ouvrir(jeton)


@pytest.mark.parametrize("famille", TOUTES, ids=_ids(TOUTES))
@pytest.mark.parametrize("precedente", [None, "", ANCIENNE],
                         ids=["sans_ancienne", "ancienne_vide", "ancienne_posee"])
def test_la_cle_COURANTE_marche_partout(monkeypatch, famille, precedente):
    _sous(monkeypatch, COURANTE, precedente=precedente)
    assert famille.ouvrir(famille.frapper())


@pytest.mark.parametrize("famille", TOUTES, ids=_ids(TOUTES))
@pytest.mark.parametrize("precedente", [None, ""], ids=["absente", "vide"])
def test_sans_ancienne_cle_RIEN_ne_change(monkeypatch, famille, precedente):
    """Absente ou vide : un jeton d'une autre clé est refusé, désinscription comprise."""
    _sous(monkeypatch, ANCIENNE)
    jeton = famille.frapper()
    _sous(monkeypatch, COURANTE, precedente=precedente)
    assert not famille.ouvrir(jeton)
    assert cle_de_signature.precedente() is None


def test_la_signature_n_utilise_QUE_la_cle_courante(monkeypatch):
    """Un lien frappé pendant la rotation est celui de la clé courante, octet pour octet."""
    def liens():
        return (outreach_optout.sign(SUB), outreach_optout.lien_digest(SUB),
                outreach_optout.lien_lecteurs(SUB), outreach_optout.lien_alertes(SUB))
    _sous(monkeypatch, COURANTE)
    seul = liens()
    _sous(monkeypatch, COURANTE, precedente=ANCIENNE)
    assert liens() == seul
    # Et il ne vérifie pas sous la seule ancienne clé.
    jeton = outreach_optout.sign(SUB)
    _sous(monkeypatch, ANCIENNE)
    assert outreach_optout.verify(jeton) is None


def test_un_lien_de_relance_de_l_ancienne_cle_ne_vaut_toujours_pas_digest(monkeypatch):
    """L'ancienne clé ouvre la signature, jamais le cloisonnement des `typ`."""
    _sous(monkeypatch, ANCIENNE)
    relance = outreach_optout.sign(SUB)
    lecteurs = outreach_optout.lien_lecteurs(SUB).rsplit("/", 1)[1]
    alertes = outreach_optout.lien_alertes(SUB).rsplit("/", 1)[1]
    _sous(monkeypatch, COURANTE, precedente=ANCIENNE)
    assert outreach_optout.verify_digest(relance) is None
    assert outreach_optout.verify(lecteurs) is None
    assert outreach_optout.verify_lecteurs(alertes) is None
    assert outreach_optout.verify_alertes(relance) is None


# ── Ancienne clé égale à la courante : refus explicite ────────────────────────


def test_ancienne_cle_EGALE_a_la_courante_refuse_le_demarrage(monkeypatch):
    _sous(monkeypatch, COURANTE, precedente=COURANTE)
    with pytest.raises(cle_de_signature.ClePrecedenteInvalide):
        cle_de_signature.verifier_reglages()


def test_le_demarrage_joue_la_garde():
    from oto_mcp import server
    assert "cle_de_signature.verifier_reglages()" in inspect.getsource(server.main)


@pytest.mark.parametrize("famille", ACCEPTEES_A_L_ANCIENNE_CLE,
                         ids=_ids(ACCEPTEES_A_L_ANCIENNE_CLE))
def test_ancienne_cle_EGALE_a_la_courante_leve_a_la_verification(monkeypatch, famille):
    """Pas de repli silencieux : la vérification qui la consulterait lève, même pour un
    jeton que la clé courante seule accepterait."""
    _sous(monkeypatch, COURANTE)
    jeton = famille.frapper()
    _sous(monkeypatch, COURANTE, precedente=COURANTE)
    with pytest.raises(cle_de_signature.ClePrecedenteInvalide):
        famille.ouvrir(jeton)


def test_ancienne_cle_distincte_et_valide_est_rendue(monkeypatch):
    _sous(monkeypatch, COURANTE, precedente=ANCIENNE)
    assert cle_de_signature.precedente() == ANCIENNE.encode()
    cle_de_signature.verifier_reglages()


# ── Les empreintes du journal : clé courante seule ────────────────────────────


def test_les_empreintes_du_journal_ignorent_l_ancienne_cle(monkeypatch):
    """`mask` (journal d'appels) et `fingerprint` (lecture d'un credential) changent à la
    rotation : elles suivent la clé courante, jamais l'ancienne."""
    monkeypatch.setattr(journal_secrets, "_KEY", None, raising=False)
    _sous(monkeypatch, COURANTE)
    seule = (journal_secrets.mask("jeton"), journal_secrets.fingerprint("ligne", "valeur"))
    monkeypatch.setattr(journal_secrets, "_KEY", None, raising=False)
    _sous(monkeypatch, COURANTE, precedente=ANCIENNE)
    assert (journal_secrets.mask("jeton"),
            journal_secrets.fingerprint("ligne", "valeur")) == seule
    monkeypatch.setattr(journal_secrets, "_KEY", None, raising=False)
    _sous(monkeypatch, ANCIENNE)
    assert journal_secrets.mask("jeton") != seule[0]
    monkeypatch.setattr(journal_secrets, "_KEY", None, raising=False)
