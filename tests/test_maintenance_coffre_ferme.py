"""La passe quotidienne (`oto-mcp maintenance all`) quand le trousseau est déclaré mais ne
s'ouvre pas : code 2, aucun travail joué. Sans trousseau, rien ne change."""
from __future__ import annotations

import pytest

from oto_mcp import crypto, maintenance


@pytest.fixture
def joues(monkeypatch):
    """Les travaux réellement joués, chacun remplacé par un témoin ; un jeu de deux."""
    faits: list[str] = []

    def temoin(nom):
        return lambda *, dry_run=False: faits.append(nom) or {}

    monkeypatch.setattr(maintenance, "_ALL", ("retention", "blocks"))
    for nom in maintenance._ALL:
        monkeypatch.setitem(maintenance._TRAVAUX, nom, temoin(nom))
    monkeypatch.setattr(crypto, "_OUVERTES", None)
    for nom in ("OTO_MCP_TROUSSEAU", "OTO_MCP_KMS_CLE", "OTO_MCP_KMS_REGION",
                "OTO_MCP_CLE_ECRITURE", "OTO_MCP_COFFRE_MODE", "OTO_MCP_KMS_FICHIER",
                "CREDENTIALS_DIRECTORY"):
        monkeypatch.delenv(nom, raising=False)
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", "00" * 32)
    return faits


@pytest.fixture
def trousseau_declare(monkeypatch, tmp_path):
    monkeypatch.setenv("OTO_MCP_TROUSSEAU", '{"02": "enveloppe"}')
    monkeypatch.setenv("OTO_MCP_KMS_CLE", "cle-de-banc")
    monkeypatch.setenv("OTO_MCP_KMS_REGION", "fr-par")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))   # sans `scw-kms`


def test_l_unite_sans_la_cle_d_api_rend_2_et_ne_joue_rien(joues, trousseau_declare, capsys):
    assert maintenance.main(["all", "--dry-run"]) == maintenance.COFFRE_FERME == 2
    assert joues == []
    erreurs = capsys.readouterr().err
    assert "LoadCredential=scw-kms:" in erreurs and "aucun travail" in erreurs


@pytest.mark.parametrize("contenu", [None, "\n"], ids=["sans fichier", "vide"])
def test_le_refus_cite_le_fichier_attendu_du_role(joues, trousseau_declare, monkeypatch,
                                                  tmp_path, capsys, caplog, contenu):
    attendu = "/etc/exemple/preprod/scw-kms.key"
    monkeypatch.setenv("OTO_MCP_KMS_FICHIER", attendu)
    if contenu is not None:
        (tmp_path / "scw-kms").write_text(contenu)
    assert maintenance.main(["all", "--dry-run"]) == 2 and joues == []
    for texte in (capsys.readouterr().err, caplog.text):
        assert f"LoadCredential=scw-kms:{attendu}" in texte


def test_key_manager_injoignable_rend_2(joues, trousseau_declare, monkeypatch, tmp_path):
    (tmp_path / "scw-kms").write_text("00000000-1111-4222-8333-444444444444\n")

    def coupe(requete, timeout):
        raise ConnectionRefusedError

    monkeypatch.setattr(crypto, "_ouvrir", coupe)
    monkeypatch.setattr(crypto, "KMS_PAUSE_S", 0)
    assert maintenance.main(["all", "--dry-run"]) == 2
    assert joues == []


def test_le_trousseau_ouvert_joue_tout(joues, trousseau_declare, monkeypatch):
    monkeypatch.setattr(crypto, "_cles_enveloppees", lambda d: {0x02: bytes(32)})
    assert maintenance.main(["all", "--dry-run"]) == 0
    assert joues == ["retention", "blocks"]


@pytest.mark.parametrize("plate", ["00" * 32, None])
def test_sans_trousseau_rien_n_est_regarde(joues, monkeypatch, plate):
    if plate is None:
        monkeypatch.delenv("OTO_MCP_MASTER_KEY")
    monkeypatch.setattr(crypto, "trousseau", lambda: pytest.fail("trousseau ouvert"))
    assert maintenance.main(["all", "--dry-run"]) == 0
    assert joues == ["retention", "blocks"]


def test_un_travail_joue_seul_reste_permis(joues, trousseau_declare):
    assert maintenance.main(["retention", "--dry-run"]) == 0
    assert joues == ["retention"]
