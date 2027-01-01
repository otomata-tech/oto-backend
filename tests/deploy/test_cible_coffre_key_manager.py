"""Une montée de rôle qui déclare un trousseau Key Manager : l'étape des migrations ouvre
le coffre (`maintenance copies-du-coffre`), donc `deployer.sh` lui passe la clé d'API de
Key Manager, comme celle du Secret Manager : un `LoadCredential`, jamais une valeur.

`deployer.sh` est exécuté pour de vrai (`_banc_cible.py`, root simulé). La doublure de
`systemd-run` fait ici ce que fait systemd : elle range chaque `LoadCredential` dans
`$CREDENTIALS_DIRECTORY`, lit les `EnvironmentFile`, puis joue la VRAIE commande
`copies-du-coffre` (sans copie à faire), contre un Key Manager local.

Chaque rôle a SON accès, `/etc/<instance>/<rôle>/scw-kms.key` : un rôle ne reçoit pas
l'accès de l'autre."""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from _banc_cible import DECLARATION, DEPOT, Banc

JETON = "00000000-1111-4222-8333-444444444444"
JETON_PREPROD = "55555555-6666-4777-8888-999999999999"
CLE_PLATE = bytes(range(32, 64)).hex()
DEK = bytes(range(32))
CREDENTIAL = "-p LoadCredential=scw-kms:/etc/exemple/prod/scw-kms.key"

SYSTEMD_RUN = r'''#!{python} -I
import os, shlex, subprocess, sys, tempfile
args = sys.argv[1:]
with open(os.environ["BANC_TRACE"], "a") as trace:
    trace.write("systemd-run " + " ".join(args) + "\n")
if "deploy/cible/migrations_a_jour.py" in args:
    env = {{"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONPATH": {depot!r}}}
    proprietes = [args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "-p"]
    with tempfile.TemporaryDirectory() as credentials:
        for nom, valeur in proprietes:
            if nom == "EnvironmentFile":
                for ligne in open(valeur, encoding="utf-8"):
                    if "=" in ligne and not ligne.startswith("#"):
                        cle, brut = ligne.rstrip("\n").split("=", 1)
                        env[cle] = "".join(shlex.split(brut)) if brut[:1] in "'\"" else brut
            if nom == "LoadCredential":
                ident, chemin = valeur.split(":", 1)
                with open(os.path.join(credentials, ident), "w") as f:
                    f.write(open(chemin).read())
        env["CREDENTIALS_DIRECTORY"] = credentials
        # Ce que le lanceur tire du Secret Manager.
        env["OTO_MCP_MASTER_KEY"] = {plate!r}
        env["OTO_MCP_TROUSSEAU"] = '{{"02": "enveloppe"}}'
        sys.exit(subprocess.run([sys.executable, "-c", {etape!r}], env=env).returncode)
if "secret" in args and "--fichier" in args:
    fichier = args[args.index("--fichier") + 1]
    with open(os.open(fichier, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
        f.write("OTO_WORKER_SECRET=otow_banc\n")
'''

ETAPE = '''
from oto_mcp import crypto, maintenance
crypto.KMS_API = {base!r} + "/regions/{{region}}/keys/{{cle}}/decrypt"
maintenance.copies_declarees = lambda: ()
raise SystemExit(maintenance.main(["copies-du-coffre"]))
'''


@pytest.fixture
def kms():
    """Key Manager en local : il ouvre la clé de données à qui présente le bon jeton."""
    jetons = []

    class Gestion(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            jetons.append(self.headers.get("X-Auth-Token"))
            corps = json.dumps({"plaintext": base64.b64encode(DEK).decode()}).encode()
            self.send_response(200 if jetons[-1] in (JETON, JETON_PREPROD) else 403)
            self.send_header("Content-Length", str(len(corps)))
            self.end_headers()
            self.wfile.write(corps)

        def log_message(self, *args):
            pass

    serveur = ThreadingHTTPServer(("127.0.0.1", 0), Gestion)
    threading.Thread(target=serveur.serve_forever, daemon=True).start()
    serveur.jetons = jetons
    yield serveur
    serveur.shutdown()
    serveur.server_close()


@pytest.fixture
def banc(tmp_path, kms):
    b = Banc(tmp_path)
    etape = ETAPE.format(base=f"http://127.0.0.1:{kms.server_address[1]}")
    f = b.bin / "systemd-run"
    f.write_text(SYSTEMD_RUN.format(python=sys.executable, depot=str(DEPOT),
                                    plate=CLE_PLATE, etape=etape), encoding="utf-8")
    # Pour chaque rôle, son accès et les compléments posés à la main.
    for role, jeton in (("prod", JETON), ("preprod", JETON_PREPROD)):
        cle = _cle(b, role)
        cle.parent.mkdir(mode=0o700)
        cle.write_text(jeton + "\n")
        cle.chmod(0o600)
        for unite in ("@", "-maintenance"):
            _complement(b, role, unite).parent.mkdir()
            _complement(b, role, unite).write_text(f"[Service]\nLoadCredential=scw-kms:{cle}\n")
    return b


def _cle(banc, role="prod"):
    return banc.racine / f"etc/exemple/{role}/scw-kms.key"


def _complement(banc, role="prod", unite="@"):
    return banc.racine / f"etc/systemd/system/exemple-{role}{unite}.service.d/scw-kms.conf"


@pytest.fixture
def declaration(tmp_path):
    """La déclaration d'exemple, le trousseau déclaré pour la prod seulement."""
    doc = json.loads(DECLARATION.read_text(encoding="utf-8"))
    prod = doc["roles"]["prod"]
    prod["secrets_optionnels"].append("OTO_MCP_TROUSSEAU")
    prod["env"].update(OTO_MCP_KMS_CLE="cle-de-banc", OTO_MCP_KMS_REGION="fr-par")
    f = tmp_path / "declaration.json"
    f.write_text(json.dumps(doc), encoding="utf-8")
    return f


@pytest.fixture
def deux_roles(declaration):
    """Le trousseau déclaré pour les deux rôles de la machine."""
    doc = json.loads(declaration.read_text(encoding="utf-8"))
    preprod = doc["roles"]["preprod"]
    preprod["secrets_optionnels"].append("OTO_MCP_TROUSSEAU")
    preprod["env"].update(OTO_MCP_KMS_CLE="autre-cle", OTO_MCP_KMS_REGION="fr-par")
    declaration.write_text(json.dumps(doc), encoding="utf-8")
    return declaration


def _lanceurs(banc):
    return [c for c in banc.commandes() if "deploy/lanceur_secrets.py" in c]


def test_l_etape_des_migrations_ouvre_le_coffre(banc, declaration, kms):
    fini = banc.lancer("deployer.sh", "deployer", "prod", "v1.2.3", declaration=declaration)
    sortie = fini.stdout + fini.stderr
    assert fini.returncode == 0, sortie
    assert kms.jetons == [JETON]
    assert banc.lire("/etc/exemple/prod/active") == "green\n"
    lanceurs = _lanceurs(banc)
    assert len(lanceurs) == 2 and all(CREDENTIAL in c for c in lanceurs)
    # Le chemin passe en argument, jamais la clé : ni commande, ni sortie.
    assert JETON not in banc.trace.read_text() + sortie


def test_le_retour_arriere_recoit_le_meme_acces(banc, declaration):
    assert banc.lancer("deployer.sh", "deployer", "prod", "v1.2.3",
                       declaration=declaration).returncode == 0
    banc.trace.write_text("")
    fini = banc.lancer("deployer.sh", "retour", "prod", "v1.2.3", declaration=declaration)
    assert fini.returncode == 0, fini.stdout + fini.stderr
    [garde] = _lanceurs(banc)
    assert CREDENTIAL in garde and garde.endswith("--retour")


@pytest.mark.parametrize("droits, motif", [
    (None, "la clé d'API de Key Manager manque : poser /etc/exemple/prod/scw-kms.key"),
    (0o644, "/etc/exemple/prod/scw-kms.key doit être en 0600"),
])
def test_un_trousseau_declare_sans_sa_cle_refuse_avant_tout(banc, declaration, droits, motif):
    cle = banc.racine / "etc/exemple/prod/scw-kms.key"
    cle.unlink() if droits is None else cle.chmod(droits)
    fini = banc.lancer("deployer.sh", "deployer", "prod", "v1.2.3", declaration=declaration)
    assert fini.returncode == 1
    assert motif in fini.stderr.replace(str(banc.racine), "")
    assert "rien n'a basculé" in fini.stderr
    assert not _lanceurs(banc)


@pytest.mark.parametrize("complement", [
    None,
    "[Service]\nLoadCredential=scw-kms:/ailleurs/scw-kms.key\n",
    "[Service]\n# LoadCredential=scw-kms:{cle}\n",
    "[Service]\nLoadCredential=scw-kms:{cle}\nLoadCredential=\n",
], ids=["absent", "autre fichier", "en commentaire", "annulé ensuite"])
def test_une_unite_sans_la_ligne_refuse_avant_la_migration(banc, declaration, complement):
    cle = banc.racine / "etc/exemple/prod/scw-kms.key"
    if complement is None:
        _complement(banc).unlink()
    else:
        _complement(banc).write_text(complement.format(cle=cle))
    fini = banc.lancer("deployer.sh", "deployer", "prod", "v1.2.3", declaration=declaration)
    dit = fini.stderr.replace(str(banc.racine), "")
    assert fini.returncode == 1
    assert "aucune migration jouée, rien n'a basculé" in dit
    assert "l'unité exemple-prod@green.service ne porte pas la ligne" in dit
    # Le geste : le fichier à poser, la ligne exacte, le rechargement.
    assert "/etc/systemd/system/exemple-prod@.service.d/scw-kms.conf" in dit
    assert "\n  LoadCredential=scw-kms:/etc/exemple/prod/scw-kms.key\n" in dit
    assert "systemctl daemon-reload" in dit
    assert not _lanceurs(banc) and "systemctl start" not in banc.trace.read_text()
    assert banc.lire("/etc/exemple/prod/active") == "blue\n"


def test_un_complement_pose_sans_rechargement_refuse(banc, declaration):
    fini = banc.lancer("deployer.sh", "deployer", "prod", "v1.2.3", declaration=declaration,
                       BANC_A_RECHARGER="yes")
    assert fini.returncode == 1 and "systemctl daemon-reload" in fini.stderr
    assert not _lanceurs(banc)


@pytest.mark.parametrize("contenu", ["{j}\n{j}\n", " {j}\n", "{j}\r\n", "autre-chose\n"])
def test_un_fichier_de_cle_invalide_refuse_avant_la_migration(banc, declaration, contenu):
    (banc.racine / "etc/exemple/prod/scw-kms.key").write_text(contenu.format(j=JETON), newline="")
    fini = banc.lancer("deployer.sh", "deployer", "prod", "v1.2.3", declaration=declaration)
    assert fini.returncode == 1
    assert "la clé secrète seule, sur une seule ligne" in fini.stderr
    assert not _lanceurs(banc)
    for interdit in (JETON, "autre-chose"):
        assert interdit not in fini.stdout + fini.stderr + banc.trace.read_text()


def test_un_role_sans_trousseau_ne_demande_rien(tmp_path, declaration):
    """Même fichier présent sur la machine, même autre rôle passé à Key Manager : ce rôle
    garde ses commandes d'avant."""
    banc = Banc(tmp_path)
    for dossier in ("exemple", "exemple/prod", "exemple/preprod"):
        (tmp_path / "etc" / dossier).mkdir(exist_ok=True)
        (tmp_path / "etc" / dossier / "scw-kms.key").write_text(JETON)
    fini = banc.lancer("deployer.sh", "deployer", "preprod", "v1.2.3", declaration=declaration)
    assert fini.returncode == 0, fini.stdout + fini.stderr
    assert _lanceurs(banc) and "scw-kms" not in banc.trace.read_text()
    assert "OTO_MCP_KMS_FICHIER" not in banc.lire("/etc/exemple/preprod/lanceur.env")


# --- un accès par rôle -------------------------------------------------------------
@pytest.mark.parametrize("role, autre, jeton", [("prod", "preprod", JETON),
                                                ("preprod", "prod", JETON_PREPROD)])
def test_la_montee_d_un_role_ne_touche_pas_l_acces_de_l_autre(banc, deux_roles, kms, role,
                                                              autre, jeton):
    """L'accès de l'autre rôle est un tube sans écrivain, en 0000 : le lire suspendrait la
    montée (délai du banc), le contrôler la refuserait. Ses compléments n'existent plus."""
    _cle(banc, autre).unlink()
    os.mkfifo(_cle(banc, autre), 0o000)
    for unite in ("@", "-maintenance"):
        _complement(banc, autre, unite).unlink()
    fini = banc.lancer("deployer.sh", "deployer", role, "v1.2.3", declaration=deux_roles)
    sortie = fini.stdout + fini.stderr
    assert fini.returncode == 0, sortie
    assert kms.jetons == [jeton]
    lanceurs = _lanceurs(banc)
    assert lanceurs and all(f"scw-kms:/etc/exemple/{role}/scw-kms.key" in c for c in lanceurs)
    assert f"/etc/exemple/{autre}/" not in "\n".join(banc.commandes())
    assert (f"\nOTO_MCP_KMS_FICHIER=/etc/exemple/{role}/scw-kms.key\n"
            in banc.lire(f"/etc/exemple/{role}/lanceur.env"))


@pytest.mark.parametrize("unite", ["@", "-maintenance"])
def test_un_complement_qui_nomme_l_acces_de_l_autre_role_refuse(banc, deux_roles, unite):
    _complement(banc, "prod", unite).write_text(
        f"[Service]\nLoadCredential=scw-kms:{_cle(banc, 'preprod')}\n")
    fini = banc.lancer("deployer.sh", "deployer", "prod", "v1.2.3", declaration=deux_roles)
    dit = fini.stderr.replace(str(banc.racine), "")
    assert fini.returncode == 1 and "aucune migration jouée" in dit
    assert "\n  LoadCredential=scw-kms:/etc/exemple/prod/scw-kms.key\n" in dit
    assert f"/etc/systemd/system/exemple-prod{unite}.service.d/scw-kms.conf" in dit
    assert not _lanceurs(banc)


@pytest.mark.parametrize("deja_posee", [False, True])
def test_une_maintenance_sans_son_complement_refuse_avant_la_migration(banc, declaration,
                                                                       deja_posee):
    if deja_posee:
        (banc.racine / "etc/systemd/system/exemple-prod-maintenance.service").write_text("")
    _complement(banc, unite="-maintenance").unlink()
    fini = banc.lancer("deployer.sh", "deployer", "prod", "v1.2.3", declaration=declaration)
    assert fini.returncode == 1 and not _lanceurs(banc)
    assert "l'unité exemple-prod-maintenance.service ne porte pas la ligne" in fini.stderr


def test_l_ancien_chemin_par_instance_refuse_et_dit_quoi_renommer(banc, declaration):
    ancien = banc.racine / "etc/exemple/scw-kms.key"
    _cle(banc).rename(ancien)
    fini = banc.lancer("deployer.sh", "deployer", "prod", "v1.2.3", declaration=declaration)
    dit = fini.stderr.replace(str(banc.racine), "")
    assert fini.returncode == 1 and "rien n'a basculé" in dit
    assert "mv /etc/exemple/scw-kms.key /etc/exemple/prod/scw-kms.key" in dit
    assert "exemple-prod@.service et de exemple-prod-maintenance.service" in dit
    assert not _lanceurs(banc) and ancien.exists() and not _cle(banc).exists()
    # Le nouveau posé, l'ancien ne gêne plus : l'autre rôle peut encore l'attendre.
    _cle(banc).write_text(JETON + "\n")
    _cle(banc).chmod(0o600)
    fini = banc.lancer("deployer.sh", "deployer", "prod", "v1.2.3", declaration=declaration)
    assert fini.returncode == 0, fini.stdout + fini.stderr


# --- un trousseau déclaré ailleurs que dans la déclaration ---------------------------
@pytest.mark.parametrize("ligne", [
    "Environment=OTO_MCP_TROUSSEAU={v}",
    'Environment="AUTRE=1#" "OTO_MCP_TROUSSEAU={v}"',
    "Environment=OTO_SECRETS_OPTIONNELS=OTO_MCP_TROUSSEAU",
    "EnvironmentFile={f}",
    "EnvironmentFile={glob}",
])
@pytest.mark.parametrize("role", ["prod", "preprod"], ids=["declare", "non declare"])
def test_un_trousseau_declare_ailleurs_refuse_avant_la_migration(banc, declaration, role, ligne):
    fichier = banc.racine / "etc/exemple/ailleurs.env"
    fichier.write_text("# commentaire\nOTO_MCP_TROUSSEAU='valeur-de-banc'\n" + "A=1\n" * 20000)
    pose = banc.racine / f"etc/systemd/system/exemple-{role}@.service.d/ailleurs.conf"
    pose.write_text("[Service]\n" + ligne.format(
        v="valeur-de-banc", f=fichier, glob=fichier.with_name("ailleurs*")) + "\n")
    fini = banc.lancer("deployer.sh", "deployer", role, "v1.2.3", declaration=declaration)
    dit = fini.stderr.replace(str(banc.racine), "")
    assert fini.returncode == 1 and "aucune migration jouée" in dit
    assert (f"déclaré ailleurs que dans OTO_SECRETS_OPTIONNELS de /etc/exemple/{role}/lanceur.env"
            in dit)
    assert ("/etc/exemple/ailleurs.env" in dit) == ("EnvironmentFile" in ligne)
    assert not _lanceurs(banc) and "valeur-de-banc" not in fini.stdout + fini.stderr


def test_un_trousseau_nomme_en_commentaire_ne_refuse_pas(tmp_path, declaration):
    banc = Banc(tmp_path)
    pose = banc.racine / "etc/systemd/system/exemple-preprod@.service.d/note.conf"
    pose.parent.mkdir()
    pose.write_text("[Service]\n# OTO_MCP_TROUSSEAU : voir la documentation\n")
    fini = banc.lancer("deployer.sh", "deployer", "preprod", "v1.2.3", declaration=declaration)
    assert fini.returncode == 0, fini.stdout + fini.stderr
