"""La déclaration d'une cible (`deploy/cible/declaration.py`, #967) : refusée en entier
au moindre écart, validée contre l'inventaire du tag, et source de TOUT ce qui se
dérive — aucun chemin écrit par root ne vient d'une valeur libre."""
from __future__ import annotations

import copy
import importlib.util
import json

import pytest

from _banc_cible import DECLARATION, DEPOT

_spec = importlib.util.spec_from_file_location(
    "declaration_cible", DEPOT / "deploy" / "cible" / "declaration.py")
decl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(decl)


@pytest.fixture
def doc():
    return json.loads(DECLARATION.read_text())


def _refus(doc) -> list[str]:
    with pytest.raises(decl.Refus) as e:
        decl.valider(doc)
    return e.value.ecarts


def test_l_exemple_est_conforme(doc):
    assert decl.valider(copy.deepcopy(doc)) == doc


@pytest.mark.parametrize("modifier, attendu", [
    (lambda d: d.update(instance="Exemple!"), "instance :"),
    (lambda d: d.update(inconnue=1), "declaration.inconnue : clé inconnue"),
    (lambda d: d["secrets"].pop("projet"), "secrets.projet : manquante"),
    (lambda d: d["secrets"].update(projet="mon-projet"), "UUID"),
    (lambda d: d["roles"].update(staging={}), "roles.staging : rôle inconnu"),
    (lambda d: d["roles"]["prod"]["ports"].update(green=9205), "partagent un port"),
    (lambda d: d["roles"]["prod"]["ports"].update(blue=80), "ports.blue : entier entre 1024"),
    (lambda d: d["roles"]["prod"].update(hote_public="https://x"), "hote_public : nom d'hôte"),
    (lambda d: d["roles"]["prod"].update(ask="oui"), "ask : booléen"),
    (lambda d: d["roles"]["prod"].update(drain_max=0), "drain_max"),
    (lambda d: d["roles"]["prod"]["env"].update(OTO_MCP_MASTER_KEY="x"),
     "OTO_MCP_MASTER_KEY : c'est un secret"),
    (lambda d: d["roles"]["prod"]["env"].update(PORT="1"), "PORT : posée par l'unité"),
    # L'URL du propriétaire ne va que dans migration.env (docs/role-applicatif.md).
    (lambda d: d["roles"]["prod"]["env"].update(OTO_MCP_MIGRATION_DATABASE_URL="x"),
     "OTO_MCP_MIGRATION_DATABASE_URL : l'URL du propriétaire va dans migration.env"),
    (lambda d: d["roles"]["prod"]["env"].update(VARIABLE_INVENTEE="1"),
     "VARIABLE_INVENTEE : variable absente de l'inventaire"),
    (lambda d: d["roles"]["prod"]["env"].update(OTO_ENV="a\nb"), "chaîne sur une ligne"),
    (lambda d: d["roles"]["prod"]["env"].pop("OTO_BRAND_NAME"),
     "OTO_BRAND_NAME : exigée par l'inventaire"),
    # Retirée avec le relais d'autorisation : une déclaration qui la porte encore est
    # refusée en la nommant, avant le déploiement. (`OTO_MCP_CLAUDE_APP_ID`, elle, a la
    # forme `<credential>_ID` d'une famille dynamique de l'inventaire : elle passe.)
    (lambda d: d["roles"]["prod"]["env"].update(OTO_MCP_OAUTH_RELAY_HOSTS="mcp.x.test"),
     "OTO_MCP_OAUTH_RELAY_HOSTS : variable absente de l'inventaire"),
    (lambda d: d.update(python="3"), "python : MAJEUR.MINEUR ou MAJEUR.MINEUR.PATCH attendu"),
    (lambda d: d.update(python=3.12), "python : MAJEUR.MINEUR ou MAJEUR.MINEUR.PATCH attendu"),
    (lambda d: d.update(python="3.12.4.1"), "python : MAJEUR.MINEUR ou MAJEUR.MINEUR.PATCH attendu"),
    (lambda d: d["roles"]["prod"].update(secrets_optionnels=["OTO_ENV"]),
     "OTO_ENV n'est pas un secret facultatif"),
    (lambda d: d["roles"]["prod"].update(secrets_optionnels=["DATABASE_URL"]),
     "DATABASE_URL n'est pas un secret facultatif"),
    (lambda d: d["roles"]["prod"].update(secrets_optionnels=["OTO_EXPORT_CLE_CIBLE"]),
     "OTO_EXPORT_CLE_CIBLE n'est pas un secret facultatif"),
    # Secret conditionnel : tiré dès que `OTO_FERME_URL` est posée, il ne se déclare pas.
    (lambda d: d["roles"]["prod"].update(secrets_optionnels=["OTO_FERME_TOKEN"]),
     "OTO_FERME_TOKEN n'est pas un secret facultatif"),
    # Le mode du coffre : Key Manager seul exige le trousseau et refuse la clé plate.
    (lambda d: d["roles"]["prod"]["env"].update(OTO_MCP_COFFRE_MODE="key_manager"),
     "OTO_MCP_COFFRE_MODE=key_manager sans OTO_MCP_TROUSSEAU"),
    (lambda d: (d["roles"]["prod"]["env"].update(OTO_MCP_COFFRE_MODE="key_manager"),
                d["roles"]["prod"].update(secrets_optionnels=["OTO_MCP_TROUSSEAU",
                                                              "OTO_MCP_MASTER_KEY"])),
     "OTO_MCP_MASTER_KEY déclarée alors que OTO_MCP_COFFRE_MODE=key_manager"),
    (lambda d: d["roles"]["prod"]["env"].update(OTO_MCP_COFFRE_MODE="kms"),
     "seule valeur admise « key_manager »"),
    (lambda d: d["roles"]["prod"].update(secrets_optionnels=["OTO_MCP_MASTER_KEY"]),
     "OTO_MCP_MASTER_KEY n'est pas un secret facultatif"),
])
def test_chaque_ecart_est_nomme(doc, modifier, attendu):
    modifier(doc)
    assert any(attendu in e for e in _refus(doc)), _refus(doc)


def test_key_manager_seul_declare_avec_son_trousseau_est_conforme(doc):
    doc["roles"]["prod"]["env"]["OTO_MCP_COFFRE_MODE"] = "key_manager"
    doc["roles"]["prod"]["secrets_optionnels"] = ["OTO_MCP_TROUSSEAU"]
    assert decl.valider(copy.deepcopy(doc)) == doc


def test_tous_les_ecarts_sont_nommes_d_un_coup(doc):
    doc["instance"] = "X"
    doc["roles"]["prod"]["env"]["DATABASE_URL"] = "x"
    assert len(_refus(doc)) == 2


# --- la santé du bleu/vert lit un chemin que tout serveur sert -------------------
def test_le_chemin_de_sante_est_servi_sans_condition():
    """La santé lit la métadonnée de ressource protégée : la découverte la déclare, et le
    serveur la monte sans interrupteur — aucune variable n'est exigée pour devenir sain."""
    assert decl.chemin_de_sante() == "/.well-known/oauth-protected-resource"
    decouverte = (DEPOT / "oto_mcp/auth/decouverte.py").read_text(encoding="utf-8")
    serveur = (DEPOT / "oto_mcp/server.py").read_text(encoding="utf-8")
    assert f'Route("{decl.chemin_de_sante()}"' in decouverte
    assert "for route in reversed(decouverte.make_routes(" in serveur


def test_bg_public_suit_le_chemin_de_sante_de_la_bibliotheque(doc, tmp_path, monkeypatch):
    autre = tmp_path / "oto-mcp-bluegreen.sh"
    autre.write_text('#!/bin/bash\nHEALTH_PATH="/api/version"\n')
    monkeypatch.setattr(decl, "BIBLIOTHEQUE_BLEU_VERT", autre)
    decl.valider(doc)
    assert decl.variables(doc, "prod")["BG_PUBLIC"] == "https://mcp.exemple.test/api/version"
    # Une bibliothèque sans HEALTH_PATH est une panne, pas une règle muette.
    autre.write_text("#!/bin/bash\n")
    with pytest.raises(RuntimeError, match="HEALTH_PATH"):
        decl.chemin_de_sante()


def test_tout_se_derive_du_nom_et_du_role(doc):
    v = decl.variables(doc, "preprod")
    assert v["UTILISATEUR"] == "oto-exemple"
    assert v["BG_TREE"] == "/opt/exemple/preprod"
    assert v["BG_UPSTREAM"] == "/etc/caddy/upstream-exemple-preprod.conf"
    assert v["BG_ACTIVE"] == "/etc/exemple/preprod/active"
    assert v["BG_PUBLIC"] == "https://mcp-preprod.exemple.test/.well-known/oauth-protected-resource"
    assert v["BG_ASK"] == "" and v["BG_LANCEUR"] == "versionne"
    assert (v["BG_PORT_blue"], v["BG_PORT_green"]) == ("9205", "9206")
    # Chaque chemin est sous un préfixe fixe, jamais une valeur de la déclaration.
    for cle in ("BG_TREE", "BG_UPSTREAM", "BG_ACTIVE", "BG_LOCK", "BG_DRAIN", "CLE_SCW"):
        assert v[cle].startswith(("/opt/exemple/", "/etc/", "/var/lock/", "/usr/local/lib/exemple/"))


def test_le_choix_d_interpreteur_est_facultatif(doc):
    """`python` (MAJEUR.MINEUR) choisit l'interpréteur des venvs ; absent, c'est le plancher
    du tag (deploy/cible/deployer.sh)."""
    assert decl.variables(doc, "prod")["PYTHON_CHOISI"] == ""
    doc["python"] = "3.12"
    decl.valider(doc)
    assert decl.variables(doc, "prod")["PYTHON_CHOISI"] == "3.12"
    doc["python"] = "3.12.8"
    decl.valider(doc)
    assert decl.variables(doc, "prod")["PYTHON_CHOISI"] == "3.12.8"


@pytest.mark.parametrize("python", ["3", "3.12.8.1", "3.12.", "v3.12", "3.12.x", "3.12-dev", 312])
def test_un_choix_d_interpreteur_mal_forme_refuse(doc, python):
    doc["python"] = python
    with pytest.raises(decl.Refus, match="python : MAJEUR.MINEUR ou MAJEUR.MINEUR.PATCH attendu"):
        decl.valider(doc)


def test_la_cle_de_key_manager_est_celle_du_role(doc):
    for role in ("prod", "preprod"):
        assert decl.variables(doc, role)["CLE_KMS"] == ""
        doc["roles"][role]["secrets_optionnels"].append("OTO_MCP_TROUSSEAU")
        assert decl.variables(doc, role)["CLE_KMS"] == f"/etc/exemple/{role}/scw-kms.key"


def test_le_fichier_de_key_manager_ne_se_declare_pas(doc):
    doc["roles"]["prod"]["env"]["OTO_MCP_KMS_FICHIER"] = "/ailleurs/scw-kms.key"
    with pytest.raises(decl.Refus, match="prod.env.OTO_MCP_KMS_FICHIER : dérivée du rôle"):
        decl.valider(doc)


def test_un_role_non_declare_refuse(doc):
    del doc["roles"]["preprod"]
    with pytest.raises(decl.Refus, match="ne déclare pas ce rôle"):
        decl.variables(decl.valider(doc), "preprod")


def test_les_fichiers_d_environnement(doc, tmp_path):
    ecrits = decl.ecrire(doc, "prod", tmp_path)
    assert ecrits == ["/etc/exemple/prod/app.env", "/etc/exemple/prod/lanceur.env",
                      "/etc/exemple/prod/port-blue.env", "/etc/exemple/prod/port-green.env"]
    lanceur = (tmp_path / "etc/exemple/prod/lanceur.env").read_text()
    assert "OTO_SECRETS_OPTIONNELS=MISTRAL_API_KEY OTO_MCP_LOGTO_M2M_SECRET\n" in lanceur
    app = (tmp_path / "etc/exemple/prod/app.env").read_text()
    assert "OTO_LEGAL_DOCS='{\"cgu\"" in app


@pytest.mark.parametrize("valeur, ecrit", [
    ('{"a": 1}', "'{\"a\": 1}'"),
    ("fin  ", "'fin  '"),
    ("l'x \\ \"y\"", '"l\'x \\\\ \\"y\\""'),
])
def test_une_valeur_se_cite_pour_systemd(valeur, ecrit):
    # Relu par systemd à l'identique (vérifié avec `systemd-run -p EnvironmentFile=`).
    assert decl.valeur_env(valeur) == ecrit


def test_la_ligne_de_commande(doc, tmp_path, capsys):
    assert decl.main(["d", "verifier", str(DECLARATION)]) == 0
    assert decl.main(["d", "variables", str(DECLARATION), "prod"]) == 0
    assert "BG_LANCEUR=versionne" in capsys.readouterr().out
    assert decl.main(["d", "variables", str(DECLARATION), "staging"]) == 2
    mauvaise = tmp_path / "m.json"
    mauvaise.write_text("{")
    assert decl.main(["d", "verifier", str(mauvaise)]) == 1
    assert "déclaration illisible" in capsys.readouterr().err


def test_la_ferme_est_facultative(doc):
    """Une instance qui a sa ferme la déclare (l'exemple) ; une instance sans ferme ne
    déclare rien, et c'est conforme : l'abonnement personnel n'y est pas proposé."""
    assert "OTO_FERME_URL" not in decl.exigees_dans_env()
    for r in doc["roles"].values():
        r["env"].pop("OTO_FERME_URL", None)
    assert decl.valider(copy.deepcopy(doc)) == doc
