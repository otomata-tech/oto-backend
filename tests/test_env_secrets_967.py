"""La liste des secrets (`oto_mcp/env_secrets.py`, #967) ne nomme que des variables de
l'inventaire, et ses requis sont ceux dont une instance ne peut se passer."""
from oto_mcp import env_inventory as inv, env_secrets


def test_chaque_secret_est_une_variable_inventoriee():
    assert env_secrets.SECRETS <= set(inv.par_nom())


def test_les_familles_secretes_existent():
    assert env_secrets.FAMILLES_SECRETES <= {f.nom for f in inv.FAMILLES_DYNAMIQUES}


def test_hors_serveur_est_un_sous_ensemble_des_secrets():
    assert env_secrets.HORS_SERVEUR <= env_secrets.SECRETS


def test_les_requis_sont_les_secrets_de_classe_requise():
    requis = env_secrets.secrets_requis()
    assert {"DATABASE_URL", "OTO_MCP_MASTER_KEY"} <= set(requis)
    assert all(inv.par_nom()[n].classe is inv.Classe.REQUISE for n in requis)
    assert not set(requis) & env_secrets.HORS_SERVEUR


def test_la_moitie_secrete_d_un_credential_d_annuaire_est_un_secret():
    assert env_secrets.est_secret("OTO_MCP_LOGTO_M2M_SECRET")
    assert not env_secrets.est_secret("OTO_MCP_LOGTO_M2M_ID")
    assert not env_secrets.est_secret("OTO_ENV")


def test_un_secret_conditionnel_est_un_secret_facultatif_de_l_inventaire():
    for secret, declencheur in env_secrets.REQUIS_SI.items():
        assert secret in env_secrets.SECRETS and secret not in env_secrets.secrets_requis()
        assert inv.par_nom()[secret].classe is inv.Classe.REGLAGE
        assert declencheur in inv.par_nom() and not env_secrets.est_secret(declencheur)
    assert env_secrets.secrets_conditionnels({"OTO_FERME_URL": "http://x"}) == ("OTO_FERME_TOKEN",)
    assert env_secrets.secrets_conditionnels({"OTO_FERME_URL": ""}) == ()
    assert env_secrets.secrets_conditionnels({}) == ()


def test_seule_la_declaration_key_manager_dispense_de_la_cle_plate():
    assert env_secrets.REQUIS_SAUF_SI == {
        "OTO_MCP_MASTER_KEY": ("OTO_MCP_COFFRE_MODE", "key_manager")}
    assert inv.par_nom()["OTO_MCP_COFFRE_MODE"].classe is inv.Classe.REGLAGE
    assert not env_secrets.est_secret("OTO_MCP_COFFRE_MODE")
    for secret, (variable, _) in env_secrets.REQUIS_SAUF_SI.items():
        assert secret in env_secrets.secrets_requis() and variable in inv.par_nom()
    assert "OTO_MCP_MASTER_KEY" in env_secrets.secrets_requis({})
    assert "OTO_MCP_MASTER_KEY" in env_secrets.secrets_requis({"OTO_MCP_COFFRE_MODE": ""})
    assert "OTO_MCP_MASTER_KEY" not in env_secrets.secrets_requis(
        {"OTO_MCP_COFFRE_MODE": "key_manager"})


def test_le_mode_du_coffre_se_juge_avant_de_tirer():
    juge = env_secrets.refus_du_mode_coffre
    assert juge({}, []) is None
    assert juge({}, ["OTO_MCP_TROUSSEAU"]) is None
    assert juge({"OTO_MCP_COFFRE_MODE": "key_manager"}, ["OTO_MCP_TROUSSEAU"]) is None
    assert "sans OTO_MCP_TROUSSEAU" in juge({"OTO_MCP_COFFRE_MODE": "key_manager"}, [])
    assert "la clé plate est retirée" in juge({"OTO_MCP_COFFRE_MODE": "key_manager"},
                                              ["OTO_MCP_TROUSSEAU", "OTO_MCP_MASTER_KEY"])
    assert "seule valeur admise" in juge({"OTO_MCP_COFFRE_MODE": "plate"}, [])
