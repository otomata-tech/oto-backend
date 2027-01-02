"""`OTO_CLES_PLATEFORME_OUVERTES` : une installation garde sa clé plateforme ouverte.

Le réglage lève la lecture forcée « fermée » de `credentials_store.OUVERTURE_IGNOREE`, et
rien d'autre : absent, la clé ne sert que les accordés ; posé, une ligne `open` sert comme
avant et une ligne `closed` reste fermée ; un nom hors de la liste refuse le démarrage.
Sur une vraie base, par le résolveur réel, l'arête « tout le monde » présente, que
l'ancien chemin ou la chaîne décide.
"""
from __future__ import annotations

import inspect

import pytest

from oto_mcp import credentials_store, providers
from oto_mcp.mcp_errors import McpError
from test_cle_plateforme_restee_ouverte_live import (  # noqa: F401 — `base` est une fixture
    FERMES, ORG, SUB, _ligne_restee_ouverte, _resoudre, base, par_connecteur_ferme)

REGLAGE = "OTO_CLES_PLATEFORME_OUVERTES"


def _fermer(provider: str) -> None:
    from oto_mcp.db import _connect

    with _connect() as conn:
        conn.execute("UPDATE connector_credentials SET share_mode = 'closed' "
                     "WHERE entity_type = 'platform' AND connector = %s", (provider,))


def _fiche(provider: str) -> dict:
    return next(r for r in providers.public_catalog() if r["name"] == provider)


def _instances(provider: str) -> list[str]:
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.capabilities.connectors import instances

    vue = instances._list_instances(ResolvedCtx(sub=SUB, org_id=ORG),
                                    instances.ListInstancesInput(connector=provider))
    return [i["via"] for i in vue["instances"]]


def _diagnostic(provider: str):
    from oto_mcp.connectors import readiness

    return readiness.diagnose(SUB, provider, org=ORG, group=None)


@pytest.mark.parametrize("valeur", [None, "  "])
@par_connecteur_ferme
def test_absent_ou_vide_la_cle_reste_fermee(base, monkeypatch, provider, valeur):  # noqa: F811
    monkeypatch.delenv(REGLAGE, raising=False)
    if valeur is not None:
        monkeypatch.setenv(REGLAGE, valeur)
    _ligne_restee_ouverte(provider)
    with pytest.raises(McpError, match=f"No `{provider}` key configured for you"):
        _resoudre(provider)
    assert _fiche(provider)["free_tier"] is None
    assert _instances(provider) == []
    assert _diagnostic(provider).reason == "no_credential"


@par_connecteur_ferme
def test_pose_la_cle_ouverte_sert_et_les_vues_le_disent(base, monkeypatch, provider):  # noqa: F811
    monkeypatch.setenv(REGLAGE, f" {provider.capitalize()} ,")
    _ligne_restee_ouverte(provider)
    servi = _resoudre(provider)
    assert servi.is_platform and servi.secret == "cle-plateforme"
    assert _fiche(provider)["free_tier"] == {
        "daily_quota": providers.REGISTRY[provider].default_quota}
    assert _instances(provider) == ["free_tier"]
    assert _diagnostic(provider) is None
    cle = ("platform", "env", provider, "")
    assert credentials_store.sharing_for_vault_rows([cle])[cle][0] == "open"
    assert credentials_store.list_all_platform_instances()[provider][0]["share_mode"] == "open"


@par_connecteur_ferme
def test_pose_une_ligne_fermee_reste_fermee(base, monkeypatch, provider):  # noqa: F811
    monkeypatch.setenv(REGLAGE, provider)
    _ligne_restee_ouverte(provider)
    _fermer(provider)
    with pytest.raises(McpError, match=f"No `{provider}` key configured for you"):
        _resoudre(provider)
    assert _instances(provider) == []


@par_connecteur_ferme
def test_pose_une_cle_neuve_nait_fermee(base, monkeypatch, provider):  # noqa: F811
    monkeypatch.setenv(REGLAGE, provider)
    credentials_store.set_platform_key("env", provider, "cle-plateforme", set_by="admin")
    with pytest.raises(McpError, match=f"No `{provider}` key configured for you"):
        _resoudre(provider)


@par_connecteur_ferme
def test_pose_la_cle_de_l_appelant_passe_devant(base, monkeypatch, provider):  # noqa: F811
    monkeypatch.setenv(REGLAGE, provider)
    _ligne_restee_ouverte(provider)
    credentials_store.set_credential("member", f"{ORG}:{SUB}", provider, "cle-perso", set_by=SUB)
    servi = _resoudre(provider)
    assert not servi.is_platform and servi.secret == "cle-perso"


@par_connecteur_ferme
def test_pose_une_revocation_coupe_toujours(base, monkeypatch, provider):  # noqa: F811
    monkeypatch.setenv(REGLAGE, provider)
    _ligne_restee_ouverte(provider)
    credentials_store.platform_revoke(provider, f"org:{ORG}")
    with pytest.raises(McpError):
        _resoudre(provider)


@pytest.mark.parametrize("valeur", ["", "apollo", "apollo,serpapi"])
def test_les_autres_connecteurs_ne_bougent_pas(base, monkeypatch, valeur):  # noqa: F811
    monkeypatch.setenv(REGLAGE, valeur)
    nommes = set(valeur.split(",")) if valeur else set()
    for nom in ("kaspr", "serper"):
        _ligne_restee_ouverte(nom)
    credentials_store.set_platform_key("env", "hunter", "cle-hunter", set_by="admin")
    assert _resoudre("serper").is_platform
    for nom in ("kaspr", "hunter"):
        with pytest.raises(McpError, match=f"No `{nom}` key configured for you"):
            _resoudre(nom)
    for nom, c in providers.REGISTRY.items():
        if nom not in nommes:
            assert credentials_store.palier_ouvert(nom) is c.platform_key_open
            assert (_fiche(nom)["free_tier"] is not None) is c.platform_key_open


@pytest.mark.parametrize("valeur", ["inconnu", "apollo,inconnu", "hunter", "serper", "all", ","])
def test_un_nom_hors_de_la_liste_refuse_le_demarrage(monkeypatch, valeur):
    monkeypatch.setenv(REGLAGE, valeur)
    with pytest.raises(RuntimeError, match=f"{REGLAGE}.*apollo, kaspr, serpapi"):
        credentials_store.verifier_reglages()


@pytest.mark.parametrize("valeur", [None, "", "apollo", ",".join(FERMES)])
def test_une_valeur_lisible_demarre(monkeypatch, valeur):
    monkeypatch.delenv(REGLAGE, raising=False)
    if valeur is not None:
        monkeypatch.setenv(REGLAGE, valeur)
    credentials_store.verifier_reglages()


def test_le_demarrage_joue_la_garde():
    from oto_mcp import server

    assert "credentials_store.verifier_reglages()" in inspect.getsource(server.main)


def test_pose_l_ouverture_d_office_exclut_le_connecteur(pg_module_dsn, monkeypatch):
    """Ouvrir d'office un connecteur dont la clé sert tout le monde est une décision."""
    psycopg = pytest.importorskip("psycopg")
    from psycopg.rows import dict_row

    from oto_mcp.connectors import activation

    monkeypatch.setenv("OTO_CONNECTEURS_ACTIFS_PAR_DEFAUT", "1")
    with psycopg.connect(pg_module_dsn, row_factory=dict_row, autocommit=True) as conn:
        for valeur, exclu in ((",".join(FERMES), True), ("", False)):
            conn.execute("DROP TABLE IF EXISTS connector_availability")
            activation.init_schema(conn)
            monkeypatch.setenv(REGLAGE, valeur)
            ouverture = activation.seed_default_on(conn)
            for nom in FERMES:
                assert (nom in ouverture.exclus) is exclu
                assert (nom in ouverture.ouverts) is not exclu
