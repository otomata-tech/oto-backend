"""Le lanceur générique (`deploy/lanceur_secrets.py`, #967) : ce qu'il tire se dérive de
l'inventaire, où il le tire se déclare, et chaque absence refuse en nommant."""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import pathlib
import urllib.error
import urllib.parse

import pytest

from oto_mcp import env_secrets

_CHEMIN = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "lanceur_secrets.py"
_spec = importlib.util.spec_from_file_location("lanceur_secrets", _CHEMIN)
lanceur = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lanceur)


@pytest.fixture(autouse=True)
def _sans_dormir(monkeypatch):
    """Les nouveaux essais ne dorment pas pour de vrai."""
    monkeypatch.setattr(lanceur.time, "sleep", lambda _s: None)


def _env(tmp_path, **plus):
    (tmp_path / "scw").write_text("cle-api\n")
    env = {"OTO_SECRETS_REGION": "fr-par", "OTO_SECRETS_PROJET": "projet-1",
           "OTO_SECRETS_CHEMIN": "/prod", "OTO_SECRETS_OPTIONNELS": "",
           "CREDENTIALS_DIRECTORY": str(tmp_path), "OTO_ENV": "prod"}
    env.update(plus)
    return env


class _Reponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _gestionnaire(valeurs: dict, appels: list):
    def ouvrir(requete, timeout):
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(requete.full_url).query)
        appels.append((requete.full_url.split("?")[0], q, requete.headers, timeout))
        nom = q["secret_name"][0]
        if nom not in valeurs:
            raise urllib.error.HTTPError(requete.full_url, 404, "not found", {}, None)
        corps = {"data": base64.b64encode(valeurs[nom].encode()).decode()}
        return _Reponse(json.dumps(corps).encode())
    return ouvrir


def _tous_requis(suffixe="\n"):
    return {n: f"valeur-{n}{suffixe}" for n in env_secrets.secrets_requis()}


def test_tire_les_requis_par_nom_dans_le_projet_et_le_chemin_de_l_instance(tmp_path):
    appels = []
    env, noms = lanceur.preparer(_env(tmp_path), _gestionnaire(_tous_requis(), appels))
    assert noms == list(env_secrets.secrets_requis())
    for nom in noms:
        assert env[nom] == f"valeur-{nom}"          # fin de ligne retirée
    url, q, entetes, delai = appels[0]
    assert url == ("https://api.scaleway.com/secret-manager/v1beta1/regions/fr-par"
                   "/secrets-by-path/versions/latest_enabled/access")
    assert q["project_id"] == ["projet-1"] and q["secret_path"] == ["/prod"]
    assert entetes["X-auth-token"] == "cle-api" and delai == lanceur.DELAI_S


def test_une_instance_sans_ferme_ne_tire_pas_son_jeton(tmp_path):
    assert "OTO_FERME_TOKEN" not in env_secrets.secrets_requis()
    env, noms = lanceur.preparer(_env(tmp_path), _gestionnaire(_tous_requis(), []))
    assert "OTO_FERME_TOKEN" not in noms and "OTO_FERME_TOKEN" not in env


def test_une_instance_avec_ferme_tire_son_jeton_sans_le_declarer(tmp_path):
    """L'instance qui a sa ferme ne change rien à sa déclaration : `OTO_FERME_URL` posée,
    le jeton est tiré comme quand il était requis."""
    valeurs = {**_tous_requis(), "OTO_FERME_TOKEN": "jeton\n"}
    env, noms = lanceur.preparer(_env(tmp_path, OTO_FERME_URL="http://ferme.exemple.test"),
                                 _gestionnaire(valeurs, []))
    assert "OTO_FERME_TOKEN" in noms and env["OTO_FERME_TOKEN"] == "jeton"


def test_une_ferme_posee_sans_son_jeton_refuse_le_demarrage(tmp_path):
    with pytest.raises(lanceur.Refus, match="OTO_FERME_TOKEN"):
        lanceur.preparer(_env(tmp_path, OTO_FERME_URL="http://ferme.exemple.test"),
                         _gestionnaire(_tous_requis(), []))


def test_le_jeton_de_la_ferme_ne_se_declare_pas(tmp_path):
    with pytest.raises(lanceur.Refus, match="tiré dès que OTO_FERME_URL est posée"):
        lanceur.preparer(_env(tmp_path, OTO_SECRETS_OPTIONNELS="OTO_FERME_TOKEN"),
                         _gestionnaire({}, []))


def test_un_facultatif_declare_est_tire(tmp_path):
    valeurs = {**_tous_requis(), "MISTRAL_API_KEY": "m"}
    env, noms = lanceur.preparer(_env(tmp_path, OTO_SECRETS_OPTIONNELS="MISTRAL_API_KEY"),
                                 _gestionnaire(valeurs, []))
    assert noms[-1] == "MISTRAL_API_KEY" and env["MISTRAL_API_KEY"] == "m"


# --- le mode du coffre : la clé plate n'est dispensée que par une déclaration explicite
def test_sans_declaration_la_cle_plate_est_tiree_meme_avec_un_trousseau(tmp_path):
    """Transition : rien de neuf à déclarer, la clé plate reste requise et tirée."""
    valeurs = {**_tous_requis(), "OTO_MCP_TROUSSEAU": '{"02": "x"}'}
    env, noms = lanceur.preparer(_env(tmp_path, OTO_SECRETS_OPTIONNELS="OTO_MCP_TROUSSEAU"),
                                 _gestionnaire(valeurs, []))
    assert "OTO_MCP_MASTER_KEY" in noms and "OTO_MCP_TROUSSEAU" in noms


def test_sous_key_manager_seul_la_cle_plate_n_est_ni_tiree_ni_lue(tmp_path):
    appels = []
    valeurs = {n: v for n, v in _tous_requis().items() if n != "OTO_MCP_MASTER_KEY"}
    env, noms = lanceur.preparer(
        _env(tmp_path, OTO_MCP_COFFRE_MODE="key_manager",
             OTO_SECRETS_OPTIONNELS="OTO_MCP_TROUSSEAU"),
        _gestionnaire({**valeurs, "OTO_MCP_TROUSSEAU": '{"02": "x"}'}, appels))
    assert "OTO_MCP_MASTER_KEY" not in noms and "OTO_MCP_MASTER_KEY" not in env
    assert all(q["secret_name"] != ["OTO_MCP_MASTER_KEY"] for _, q, _, _ in appels)


@pytest.mark.parametrize("mode, optionnels, motif", [
    ("key_manager", "", "OTO_MCP_COFFRE_MODE=key_manager sans OTO_MCP_TROUSSEAU"),
    ("key_manager", "MISTRAL_API_KEY", "sans OTO_MCP_TROUSSEAU"),
    ("key_manager", "OTO_MCP_TROUSSEAU OTO_MCP_MASTER_KEY",
     "OTO_MCP_MASTER_KEY déclarée alors que OTO_MCP_COFFRE_MODE=key_manager"),
    ("kms", "OTO_MCP_TROUSSEAU", "seule valeur admise « key_manager »"),
])
def test_un_mode_du_coffre_incoherent_refuse(tmp_path, mode, optionnels, motif):
    with pytest.raises(lanceur.Refus, match=motif):
        lanceur.preparer(_env(tmp_path, OTO_MCP_COFFRE_MODE=mode,
                              OTO_SECRETS_OPTIONNELS=optionnels), _gestionnaire({}, []))


def test_un_secret_introuvable_refuse_en_le_nommant(tmp_path):
    valeurs = _tous_requis()
    del valeurs["OTO_MCP_MASTER_KEY"]
    with pytest.raises(lanceur.Refus, match=r"OTO_MCP_MASTER_KEY introuvable dans /prod \(HTTP 404\)"):
        lanceur.preparer(_env(tmp_path), _gestionnaire(valeurs, []))


def test_un_facultatif_declare_mais_absent_refuse(tmp_path):
    with pytest.raises(lanceur.Refus, match="MISTRAL_API_KEY introuvable"):
        lanceur.preparer(_env(tmp_path, OTO_SECRETS_OPTIONNELS="MISTRAL_API_KEY"),
                         _gestionnaire(_tous_requis(), []))


def test_un_secret_vide_refuse(tmp_path):
    valeurs = {**_tous_requis(), "DATABASE_URL": "\n"}
    with pytest.raises(lanceur.Refus, match="DATABASE_URL est vide"):
        lanceur.preparer(_env(tmp_path), _gestionnaire(valeurs, []))


@pytest.mark.parametrize("nom, motif", [
    ("OTO_ENV", "n'est pas un secret"),
    ("OTO_EXPORT_CLE_CIBLE", "jamais dans l'environnement du serveur"),
    ("DATABASE_URL", "est requis"),
])
def test_un_facultatif_mal_declare_refuse(tmp_path, nom, motif):
    with pytest.raises(lanceur.Refus, match=motif):
        lanceur.preparer(_env(tmp_path, OTO_SECRETS_OPTIONNELS=nom), _gestionnaire({}, []))


def test_les_facultatifs_doivent_etre_declares_meme_vides(tmp_path):
    env = _env(tmp_path)
    del env["OTO_SECRETS_OPTIONNELS"]
    with pytest.raises(lanceur.Refus, match="OTO_SECRETS_OPTIONNELS n'est pas déclarée"):
        lanceur.preparer(env, _gestionnaire({}, []))


def test_un_secret_venu_du_env_refuse(tmp_path):
    with pytest.raises(lanceur.Refus, match="déjà dans l'environnement.*MISTRAL_API_KEY"):
        lanceur.preparer(_env(tmp_path, MISTRAL_API_KEY="x"), _gestionnaire({}, []))


@pytest.mark.parametrize("retire", ["OTO_SECRETS_REGION", "OTO_SECRETS_PROJET",
                                    "OTO_SECRETS_CHEMIN"])
def test_la_configuration_absente_refuse(tmp_path, retire):
    env = _env(tmp_path)
    del env[retire]
    with pytest.raises(lanceur.Refus, match=retire):
        lanceur.preparer(env, _gestionnaire({}, []))


def test_sans_cle_d_api_refuse(tmp_path):
    env = _env(tmp_path)
    del env["CREDENTIALS_DIRECTORY"]
    with pytest.raises(lanceur.Refus, match="LoadCredential"):
        lanceur.preparer(env, _gestionnaire({}, []))


def test_main_execute_le_serveur_de_son_arbre_sans_ecrire_une_valeur(tmp_path, monkeypatch, capsys):
    for n, v in _env(tmp_path).items():
        monkeypatch.setenv(n, v)
    monkeypatch.setattr(lanceur, "preparer",
                        lambda env, **_: ({**env, "DATABASE_URL": "postgres://secret"}, ["DATABASE_URL"]))
    execute = {}
    monkeypatch.setattr(lanceur.os, "execve",
                        lambda chemin, args, env: execute.update(chemin=chemin, args=args, env=env))
    lanceur.main(["lanceur_secrets.py", "maintenance", "all"])
    serveur = str(_CHEMIN.parents[1] / ".venv" / "bin" / "oto-mcp")
    assert execute["chemin"] == serveur
    assert execute["args"] == [serveur, "maintenance", "all"]
    assert execute["env"]["DATABASE_URL"] == "postgres://secret"
    assert "postgres://secret" not in capsys.readouterr().err


def test_migrer_s_execute_comme_une_commande_oto_mcp_de_l_arbre():
    """`lanceur_secrets.py migrer upgrade head` : Alembic reçoit les secrets du lanceur
    (oto-backend#1105, docs/migrations-versionnees.md §5)."""
    serveur = str(_CHEMIN.parents[1] / ".venv" / "bin" / "oto-mcp")
    assert lanceur.cible(["migrer", "upgrade", "head"]) == [serveur, "migrer", "upgrade", "head"]


def test_main_rend_1_et_nomme_le_refus(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("OTO_SECRETS_OPTIONNELS", raising=False)
    assert lanceur.main(["lanceur_secrets.py"]) == 1
    assert "lanceur : REFUS" in capsys.readouterr().err


# --- ce que le lanceur démarre : le serveur, un script de l'arbre, ou rien (--noms) ---
ARBRE = _CHEMIN.parents[1]


def _script_de_l_arbre(nom="deploy/archive_tool_calls.py"):
    return [str(ARBRE / ".venv" / "bin" / "python"), str(ARBRE / nom)]


def test_script_execute_un_script_de_l_arbre_sous_son_python_avec_les_secrets(
        tmp_path, monkeypatch, capsys):
    for n, v in _env(tmp_path).items():
        monkeypatch.setenv(n, v)
    monkeypatch.setattr(lanceur, "preparer",
                        lambda env, **_: ({**env, "DATABASE_URL": "postgres://secret"}, ["DATABASE_URL"]))
    execute = {}
    monkeypatch.setattr(lanceur.os, "execve",
                        lambda chemin, args, env: execute.update(chemin=chemin, args=args, env=env))
    lanceur.main(["lanceur_secrets.py", "--script", "deploy/archive_tool_calls.py",
                  "--dry-run", "--retention-days", "30"])
    python, script = _script_de_l_arbre()
    assert execute["chemin"] == python
    assert execute["args"] == [python, script, "--dry-run", "--retention-days", "30"]
    assert execute["env"]["DATABASE_URL"] == "postgres://secret"
    assert "postgres://secret" not in capsys.readouterr().err


@pytest.mark.parametrize("arguments, motif", [
    (["--script"], "attend le chemin"),
    (["--script", "/etc/passwd"], "n'est pas un fichier .py de l'arbre"),
    (["--script", "../hors_arbre.py"], "n'est pas un fichier .py de l'arbre"),
    (["--script", "deploy/oto-mcp.service"], "n'est pas un fichier .py de l'arbre"),
    (["--script", "deploy/absent.py"], "n'existe pas dans l'arbre"),
    (["--noms", "maintenance"], "ne prend aucun autre argument"),
])
def test_une_forme_invalide_refuse_avant_de_tirer_un_secret(arguments, motif, monkeypatch, capsys):
    monkeypatch.setattr(lanceur, "preparer", lambda env, **_: pytest.fail("aucun secret ne se tire"))
    assert lanceur.main(["lanceur_secrets.py", *arguments]) == 1
    assert motif in capsys.readouterr().err


def test_noms_imprime_les_noms_de_l_environnement_final_sans_une_valeur(
        tmp_path, monkeypatch, capsys):
    for n, v in _env(tmp_path).items():
        monkeypatch.setenv(n, v)
    monkeypatch.setattr(lanceur, "preparer",
                        lambda env, **_: ({**env, "DATABASE_URL": "postgres://secret"}, ["DATABASE_URL"]))
    monkeypatch.setattr(lanceur.os, "execve", lambda *a: pytest.fail("--noms ne démarre rien"))
    assert lanceur.main(["lanceur_secrets.py", "--noms"]) == 0
    sortie = capsys.readouterr()
    noms = sortie.out.splitlines()
    assert noms == sorted(noms) and "DATABASE_URL" in noms and "CREDENTIALS_DIRECTORY" in noms
    assert "postgres://secret" not in sortie.out + sortie.err
    assert str(tmp_path) not in sortie.out and "cle-api" not in sortie.out + sortie.err


def test_noms_refuse_comme_un_demarrage_quand_un_secret_manque(tmp_path, monkeypatch, capsys):
    for n, v in _env(tmp_path).items():
        monkeypatch.setenv(n, v)
    monkeypatch.setattr(lanceur, "preparer",
                        lambda env, **_: (_ for _ in ()).throw(lanceur.Refus("X introuvable")))
    assert lanceur.main(["lanceur_secrets.py", "--noms"]) == 1
    assert capsys.readouterr().out == ""


def _api_instable(valeurs, echecs, appels):
    """`echecs` : suite des échecs d'abord rendus à CHAQUE secret, avant de répondre."""
    restants = {}

    def ouvrir(requete, timeout):
        nom = urllib.parse.parse_qs(urllib.parse.urlsplit(requete.full_url).query)["secret_name"][0]
        appels.append(nom)
        file = restants.setdefault(nom, list(echecs))
        if file:
            raise file.pop(0)
        corps = {"data": base64.b64encode(valeurs[nom].encode()).decode()}
        return _Reponse(json.dumps(corps).encode())
    return ouvrir


def _http(code):
    return urllib.error.HTTPError("https://x.test", code, "refus", {}, None)


def test_un_refus_passager_puis_un_succes_demarre(tmp_path, capsys):
    pauses, appels = [], []
    env, _ = lanceur.preparer(_env(tmp_path),
                              _api_instable(_tous_requis(), [_http(403), _http(500)], appels),
                              pause=pauses.append)
    assert env["DATABASE_URL"] == "valeur-DATABASE_URL"
    assert pauses == [2, 4] * len(env_secrets.secrets_requis())
    erreur = capsys.readouterr().err
    assert "DATABASE_URL : HTTP 403 — essai 1 sur 4" in erreur
    assert "DATABASE_URL : HTTP 500 — essai 2 sur 4" in erreur


def test_un_refus_permanent_refuse_apres_quatre_essais(tmp_path, capsys):
    pauses, appels = [], []
    with pytest.raises(lanceur.Refus, match=r"introuvable dans /prod \(HTTP 403\) après 4 essais"):
        lanceur.preparer(_env(tmp_path), _api_instable(_tous_requis(), [_http(403)] * 4, appels),
                         pause=pauses.append)
    assert len(appels) == 4 and pauses == [2, 4, 8]
    assert capsys.readouterr().err.count("sur 4") == 4


def test_une_erreur_reseau_est_reessayee_puis_refusee(tmp_path, capsys):
    pauses, appels = [], []
    reseau = urllib.error.URLError("connexion coupée")
    env, _ = lanceur.preparer(_env(tmp_path), _api_instable(_tous_requis(), [reseau], appels),
                              pause=pauses.append)
    assert "erreur réseau URLError" in capsys.readouterr().err and env["DATABASE_URL"]
    appels.clear()
    with pytest.raises(lanceur.Refus, match="lecture impossible .*erreur réseau.*après 4 essais"):
        lanceur.preparer(_env(tmp_path), _api_instable(_tous_requis(), [reseau] * 4, appels),
                         pause=lambda _s: None)
    assert len(appels) == 4


def test_aucune_valeur_au_journal(tmp_path, capsys):
    valeurs = {n: f"SECRET-{n}" for n in env_secrets.secrets_requis()}
    lanceur.preparer(_env(tmp_path), _api_instable(valeurs, [_http(500), _http(502)], []),
                     pause=lambda _s: None)
    assert "SECRET-" not in capsys.readouterr().err


def test_l_url_du_proprietaire_passe_a_une_commande_jamais_au_serveur(tmp_path):
    """Elle vient du fichier des migrations (root 600), jamais du gestionnaire de secrets :
    admise pour une commande (`base preparer`, `migrer`), refusée au serveur."""
    env = _env(tmp_path, OTO_MCP_MIGRATION_DATABASE_URL="postgresql://proprietaire@b/x")
    complet, noms = lanceur.preparer(env, _gestionnaire(_tous_requis(), []), serveur=False)
    assert "OTO_MCP_MIGRATION_DATABASE_URL" not in noms
    assert complet["OTO_MCP_MIGRATION_DATABASE_URL"] == "postgresql://proprietaire@b/x"
    with pytest.raises(lanceur.Refus, match="OTO_MCP_MIGRATION_DATABASE_URL"):
        lanceur.preparer(env, _gestionnaire(_tous_requis(), []))


def test_l_url_du_proprietaire_ne_se_declare_pas(tmp_path):
    env = _env(tmp_path, OTO_SECRETS_OPTIONNELS="OTO_MCP_MIGRATION_DATABASE_URL")
    with pytest.raises(lanceur.Refus, match="n'entre jamais dans l'environnement du serveur"):
        lanceur.preparer(env, _gestionnaire(_tous_requis(), []))
