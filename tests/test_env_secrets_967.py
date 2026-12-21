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
    assert "DATABASE_URL" in requis
    assert all(inv.par_nom()[n].classe is inv.Classe.REQUISE for n in requis)
    assert not set(requis) & env_secrets.HORS_SERVEUR


def test_les_cles_du_coffre_sont_des_secrets_facultatifs_declares():
    """La clé plate n'est plus requise : l'instance déclare la ou les clés qu'elle porte
    (plate, transition, Key Manager seul), et au moins une."""
    assert env_secrets.CLES_DU_COFFRE == ("OTO_MCP_MASTER_KEY", "OTO_MCP_TROUSSEAU")
    for nom in env_secrets.CLES_DU_COFFRE:
        assert nom in env_secrets.SECRETS and nom not in env_secrets.secrets_requis()
        assert inv.par_nom()[nom].classe is inv.Classe.REGLAGE
        assert nom not in env_secrets.REQUIS_SI and nom not in env_secrets.HORS_SERVEUR
    for declares in (["OTO_MCP_MASTER_KEY"], ["OTO_MCP_MASTER_KEY", "OTO_MCP_TROUSSEAU"],
                     ["OTO_MCP_TROUSSEAU", "MISTRAL_API_KEY"]):
        assert env_secrets.refus_sans_cle_de_coffre(declares) is None
    for declares in ([], ["MISTRAL_API_KEY"]):
        assert "aucune clé de coffre" in env_secrets.refus_sans_cle_de_coffre(declares)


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
