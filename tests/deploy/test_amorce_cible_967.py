"""L'amorce d'une instance cible (`deploy/cible/amorcer.sh`, #967) fait naître un rôle
sur une machine nue, n'y refait rien la seconde fois, et refuse en nommant ce que le
socle doit poser. Banc : `_banc_cible.py` (root simulé, racine jetable)."""
from __future__ import annotations

import json
import re

import pytest

from _banc_cible import DECLARATION, Banc, TRONC


@pytest.fixture
def banc(tmp_path):
    return Banc(tmp_path)


def test_naissance_d_un_role_sur_machine_nue(banc):
    fini = banc.lancer("amorcer.sh", "prod")
    assert fini.returncode == 0, fini.stderr
    cmds = banc.commandes()
    assert "useradd --system --user-group --no-create-home --home-dir /nonexistent " \
           "--shell /usr/sbin/nologin oto-exemple" in cmds
    for c in ("blue", "green"):
        assert f"git clone --quiet {TRONC} /opt/exemple/prod-{c}" in cmds
        assert (f"uv venv --quiet --seed --python 3.10 --python-preference only-managed "
                f"/opt/exemple/prod-{c}/.venv") in cmds
    assert "uv python install --quiet 3.10" in cmds
    assert banc.lire("/etc/exemple/prod/active") == "blue\n"
    # l'unité : rendue, non-root, lanceur versionné de l'arbre, clé par LoadCredential
    unite = banc.lire("/etc/systemd/system/exemple-prod@.service")
    assert not re.search(r"@[A-Z_]+@", unite)
    assert "User=oto-exemple" in unite and "User=root" not in unite
    # Un lecteur de fichier arrêté par le noyau n'arrête pas le service.
    assert re.search(r"^OOMPolicy=continue$", unite, re.M)
    assert re.search(r"^TimeoutStopSec=150$", unite, re.M)  # le `drain_max` du rôle + la marge
    assert f"LoadCredential=scw:{banc.racine}/etc/exemple/scw.key" in unite
    assert (f"ExecStart={banc.racine}/opt/exemple/prod-%i/.venv/bin/python "
            f"{banc.racine}/opt/exemple/prod-%i/deploy/lanceur_secrets.py") in unite
    # l'amont initial pointe la couleur de naissance
    amont = banc.lire("/etc/caddy/upstream-exemple-prod.conf")
    assert "(exemple_prod_upstream)" in amont and "reverse_proxy 127.0.0.1:9203" in amont
    assert "(exemple_prod_ask)" not in amont
    # les fichiers d'environnement : non-secret seulement, lisibles de root seul
    app = banc.lire("/etc/exemple/prod/app.env")
    assert "OTO_BRAND_NAME='Exemple'" in app and "DATABASE_URL" not in app
    assert "OTO_SECRETS_CHEMIN=/prod" in banc.lire("/etc/exemple/prod/lanceur.env")
    assert banc.lire("/etc/exemple/prod/port-green.env").endswith("PORT=9207\n")
    assert banc.mode("/etc/exemple/prod/app.env") == "0o600"
    assert banc.mode("/etc/exemple/prod") == "0o700"
    assert banc.mode("/usr/local/lib/exemple/oto-mcp-drain.sh") == "0o755"
    assert "systemctl daemon-reload" in cmds


def test_la_seconde_fois_rien_ne_renait(banc):
    assert banc.lancer("amorcer.sh", "prod").returncode == 0
    banc.trace.write_text("")
    (banc.racine / "etc/exemple/prod/active").write_text("green\n")
    fini = banc.lancer("amorcer.sh", "prod")
    assert fini.returncode == 0, fini.stderr
    cmds = banc.commandes()
    assert not [c for c in cmds if c.startswith(("useradd", "git clone", "uv venv"))]
    assert banc.lire("/etc/exemple/prod/active") == "green\n"     # jamais réécrit


def test_deux_roles_cohabitent(banc):
    assert banc.lancer("amorcer.sh", "preprod").returncode == 0
    assert banc.lancer("amorcer.sh", "prod").returncode == 0
    assert "reverse_proxy 127.0.0.1:9205" in banc.lire("/etc/caddy/upstream-exemple-preprod.conf")
    assert "OTO_SECRETS_CHEMIN=/preprod" in banc.lire("/etc/exemple/preprod/lanceur.env")


def test_sans_cle_d_api_refuse(banc):
    banc.cle.unlink()
    fini = banc.lancer("amorcer.sh", "prod")
    assert fini.returncode == 1 and "clé d'API du Secret Manager absente" in fini.stderr


def test_une_cle_lisible_par_d_autres_refuse(banc):
    banc.cle.chmod(0o644)
    fini = banc.lancer("amorcer.sh", "prod")
    assert fini.returncode == 1 and "0600" in fini.stderr


def test_un_caddyfile_qui_n_importe_pas_l_amont_dit_quoi_ajouter(banc):
    banc.caddyfile(avec_import=False)
    fini = banc.lancer("amorcer.sh", "prod")
    assert fini.returncode == 1
    assert "import /etc/caddy/upstream-exemple-prod.conf" in fini.stderr.replace(str(banc.racine), "")
    assert "import exemple_prod_upstream" in fini.stderr


def test_un_arbre_qui_suit_un_autre_depot_refuse(banc):
    assert banc.lancer("amorcer.sh", "prod").returncode == 0
    (banc.racine / "opt/exemple/prod-green/.git/origine").write_text("https://ailleurs.test/x.git\n")
    fini = banc.lancer("amorcer.sh", "prod")
    assert fini.returncode == 1 and "pas le tronc" in fini.stderr


def _plancher(banc, version: str) -> None:
    py = banc.tag / "pyproject.toml"
    texte, n = re.subn(r'^requires-python\s*=\s*"[^"]*"', f'requires-python = ">={version}"',
                       py.read_text(encoding="utf-8"), count=1, flags=re.M)
    assert n == 1
    py.write_text(texte, encoding="utf-8")


def test_un_venv_que_le_tag_admet_reste_tel_quel_sans_mot(banc):
    """3.12 sous `>=3.10` : le `requires-python` est satisfait, rien à dire ni à faire."""
    assert banc.lancer("amorcer.sh", "prod", BANC_PYV="3.12").returncode == 0
    banc.trace.write_text("")
    fini = banc.lancer("amorcer.sh", "prod")
    assert fini.returncode == 0, fini.stderr
    assert "n'admet pas" not in fini.stdout
    assert not [c for c in banc.commandes() if c.startswith("uv venv")]


def test_un_venv_que_le_tag_n_admet_pas_se_dit_sans_refus_ni_recreation(banc):
    """3.10 sous `>=3.12` : l'écart se dit. Le venv d'une couleur ne change de Python qu'à
    la montée qui l'installe : l'amorce tourne aussi au retour arrière, quand la couleur
    inactive EST le retour (tests/deploy/test_plancher_python_cible.py)."""
    assert banc.lancer("amorcer.sh", "prod").returncode == 0
    _plancher(banc, "3.12")
    banc.trace.write_text("")
    fini = banc.lancer("amorcer.sh", "prod")
    assert fini.returncode == 0, fini.stderr
    assert ("/opt/exemple/prod-green/.venv est en Python 3.10, que le requires-python du tag "
            "n'admet pas (plancher 3.12)") in fini.stdout.replace(str(banc.racine), "")
    assert not [c for c in banc.commandes() if c.startswith("uv venv")]


def test_l_amorce_installe_aussi_l_interpreteur_choisi(banc, tmp_path):
    declaration = tmp_path / "declaration_python.json"
    doc = json.loads(DECLARATION.read_text())
    doc["python"] = "3.12"
    declaration.write_text(json.dumps(doc))
    fini = banc.lancer("amorcer.sh", "prod", declaration=declaration)
    assert fini.returncode == 0, fini.stderr
    cmds = banc.commandes()
    assert "uv python install --quiet 3.10" in cmds and "uv python install --quiet 3.12" in cmds
    # la naissance d'un venv reste au plancher : c'est la montée qui suit le choix
    assert ("uv venv --quiet --seed --python 3.10 --python-preference only-managed "
            "/opt/exemple/prod-blue/.venv") in cmds


def test_sans_depot_du_tronc_refuse(banc):
    fini = banc.lancer("amorcer.sh", "prod", OTO_CIBLE_DEPOT="")
    assert fini.returncode == 1 and "OTO_CIBLE_DEPOT" in fini.stderr


def test_une_declaration_refusee_n_amorce_rien(banc, tmp_path):
    doc = json.loads(DECLARATION.read_text())
    doc["roles"]["prod"]["env"]["DATABASE_URL"] = "postgres://x"
    mauvaise = tmp_path / "mauvaise.json"
    mauvaise.write_text(json.dumps(doc))
    fini = banc.lancer("amorcer.sh", "prod", declaration=mauvaise)
    assert fini.returncode == 1 and "DATABASE_URL : c'est un secret" in fini.stderr
    assert [c.split()[2] for c in banc.commandes()] == ["variables"]   # rien d'autre


def test_la_maintenance_suit_la_couleur_active(banc):
    assert banc.lancer("amorcer.sh", "prod").returncode == 0
    (banc.racine / "etc/exemple/prod/active").write_text("green\n")
    fini = banc.lancer("amorcer.sh", "prod", "maintenance")
    assert fini.returncode == 0, fini.stderr
    service = banc.lire("/etc/systemd/system/exemple-prod-maintenance.service")
    assert f"{banc.racine}/opt/exemple/prod-green/deploy/lanceur_secrets.py maintenance all" in service
    assert "User=oto-exemple" in service
    assert banc.lire("/etc/systemd/system/exemple-prod-maintenance.timer") == \
        (banc.tag / "deploy/oto-mcp-maintenance.timer").read_text()
    assert "systemctl enable --now exemple-prod-maintenance.timer" in banc.commandes()


def test_l_archive_du_journal_suit_la_couleur_active(banc):
    """Sans elle, la rétention du journal d'appels ne tourne jamais sur une instance
    cible : le journal grossit sans que rien ne le signale."""
    assert banc.lancer("amorcer.sh", "prod").returncode == 0
    (banc.racine / "etc/exemple/prod/active").write_text("green\n")
    fini = banc.lancer("amorcer.sh", "prod", "maintenance")
    assert fini.returncode == 0, fini.stderr
    service = banc.lire("/etc/systemd/system/exemple-prod-journal-archive.service")
    arbre = f"{banc.racine}/opt/exemple/prod-green"
    assert (f"ExecStart={arbre}/.venv/bin/python {arbre}/deploy/lanceur_secrets.py "
            "--script deploy/archive_tool_calls.py") in service
    assert "User=oto-exemple" in service
    assert f"EnvironmentFile={banc.racine}/etc/exemple/prod/lanceur.env" in service
    assert not re.search(r"@[A-Z_]+@", service)
    assert (banc.tag / "deploy/archive_tool_calls.py").is_file()
    assert banc.lire("/etc/systemd/system/exemple-prod-journal-archive.timer") == \
        (banc.tag / "deploy/oto-journal-archive.timer").read_text()
    assert "systemctl enable --now exemple-prod-journal-archive.timer" in banc.commandes()
