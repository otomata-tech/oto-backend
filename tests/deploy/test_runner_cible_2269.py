"""Le runner d'une instance cible, installé et armé par la montée (#2269, étape 1).

Toute exécution de fond pour les clients passe par le runner : une montée qui ne le pose
pas livre une instance où les déclencheurs de recette sont refusés
(`recipe_worker_unavailable`). Banc : `_banc_cible.py` (root simulé, doublures) — le
secret de machine est écrit par la doublure de `oto-mcp runner secret`, la commande
elle-même est jugée dans `tests/test_secret_du_runner.py`."""
from __future__ import annotations

import pathlib
import re

import pytest

from _banc_cible import Banc

EPINGLE = (pathlib.Path(__file__).resolve().parents[2] / "deploy" / "cible" / "runner.sha")
UNITE = "/etc/systemd/system/exemple-prod-runner.service"


def commit_epingle() -> str:
    lignes = [l.strip() for l in EPINGLE.read_text().splitlines()
              if l.strip() and not l.lstrip().startswith("#")]
    assert len(lignes) == 1
    return lignes[0]


@pytest.fixture
def banc(tmp_path):
    return Banc(tmp_path)


def monter(banc: Banc, tag: str = "v1.2.3", **env: str):
    banc.trace.write_text("")
    return banc.lancer("deployer.sh", "deployer", "prod", tag, **env)


def test_l_epingle_est_un_commit_de_40_caracteres():
    assert re.fullmatch(r"[0-9a-f]{40}", commit_epingle())


def test_la_montee_cree_le_secret_installe_le_runner_et_attend_qu_il_s_arme(banc):
    fini = monter(banc)
    assert fini.returncode == 0, fini.stdout + fini.stderr
    cmds = banc.commandes()
    # le secret : sous le lanceur de la couleur qui sert, sur la base du rôle, par un
    # chemin — jamais une valeur en argument
    secret = [c for c in cmds if " runner secret " in c]
    assert len(secret) == 1
    assert "/opt/exemple/prod-green/deploy/lanceur_secrets.py runner secret " \
        "--fichier /etc/exemple/prod/runner.env --label exemple-prod recette" in secret[0]
    assert "LoadCredential=scw:" in secret[0]
    assert banc.mode("/etc/exemple/prod/runner.env") == "0o600"
    # le runner : son dépôt public, au commit épinglé par le tag, installé par son verrou
    assert "git clone --quiet https://github.com/otomata-tech/oto-runner.git " \
        "/opt/exemple/prod-runner" in cmds
    assert f"git -C /opt/exemple/prod-runner reset --quiet --hard {commit_epingle()}" in cmds
    assert "uv sync --frozen --quiet" in cmds
    # l'unité : rendue, activée, relancée, après la bascule et le secret
    unite = banc.lire(UNITE)
    assert "Environment=OTO_RUNNER_DEPOT=recette" in unite
    assert "Environment=OTO_RUNNER_ARMED=1" in unite
    assert "Environment=OTO_BASE=https://mcp.exemple.test\n" in unite
    assert "DynamicUser=yes" in unite
    assert "/etc/exemple/prod/runner.env" in unite
    assert not re.search(r"@[A-Z_]+@", unite)
    assert "systemctl enable exemple-prod-runner.service" in cmds
    i_restart = cmds.index("systemctl restart exemple-prod-runner.service")
    assert cmds.index(secret[0]) < i_restart
    assert any(c.startswith("systemctl start exemple-prod@green") for c in cmds[:i_restart])
    assert "runner : exemple-prod-runner armé" in fini.stdout


def test_le_runner_ne_vise_jamais_le_defaut_du_runner(banc):
    """Le runner lit DEUX adresses, chacune avec son défaut À LUI, qui vise une autre
    instance : `OTO_BASE` (la file, REST) et `OTO_MCP_URL` (la session MCP du travail).
    L'unité pose les deux, sur l'hôte public du rôle. Chercher le défaut dans l'unité ne
    prouve rien : il vit dans le code du runner, et s'applique quand la ligne MANQUE."""
    assert monter(banc).returncode == 0
    unite = banc.lire(UNITE)
    poses = dict(re.findall(r"^Environment=([A-Z_]+)=(.*)$", unite, re.M))
    assert poses.get("OTO_BASE") == "https://mcp.exemple.test"
    assert poses.get("OTO_MCP_URL") == "https://mcp.exemple.test/mcp"
    assert "mcp.oto.cx" not in unite


def test_une_montee_qui_ne_change_rien_ne_relance_pas_le_runner(banc):
    assert monter(banc, "v1.2.3").returncode == 0
    fini = monter(banc, "v1.3.0")
    assert fini.returncode == 0, fini.stdout + fini.stderr
    cmds = banc.commandes()
    assert "systemctl restart exemple-prod-runner.service" not in cmds
    assert not [c for c in cmds if c.startswith("git -C /opt/exemple/prod-runner fetch")]
    assert "inchangé" in fini.stdout


def test_un_secret_change_relance_le_runner(banc):
    assert monter(banc).returncode == 0
    fini = monter(banc, "v1.3.0", BANC_RUNNER_SECRET="neuf")
    assert fini.returncode == 0, fini.stdout + fini.stderr
    assert "systemctl restart exemple-prod-runner.service" in banc.commandes()


def test_le_retour_arriere_ne_touche_pas_le_runner(banc):
    assert monter(banc, "v1.2.3").returncode == 0
    assert monter(banc, "v1.3.0").returncode == 0
    banc.trace.write_text("")
    fini = banc.lancer("deployer.sh", "retour", "prod", "v1.3.0")
    assert fini.returncode == 0, fini.stdout + fini.stderr
    assert not [c for c in banc.commandes()
                if "prod-runner" in c or " runner secret " in c]


def test_un_secret_non_assure_fait_echouer_la_montee_sans_poser_le_runner(banc):
    fini = monter(banc, BANC_RUNNER_SECRET_KO="1")
    assert fini.returncode == 1
    assert "le secret de machine de son runner n'est pas assuré" in fini.stderr
    assert not (banc.racine / UNITE.lstrip("/")).exists()
    # le back-end, lui, a basculé et sert : rien n'est rebasculé
    assert banc.lire("/etc/exemple/prod/active") == "green\n"


def test_un_runner_qui_ne_s_arme_pas_fait_echouer_la_montee(banc):
    fini = monter(banc, BANC_RUNNER_MUET="1")
    assert fini.returncode == 1
    assert "ne s'est pas armé" in fini.stderr
    assert "n'est pas armé" in fini.stderr
    # aucune empreinte : la montée suivante le relancera
    assert not (banc.racine / "etc/exemple/prod/runner.empreinte").exists()


def test_un_fetch_du_runner_en_echec_fait_echouer_la_montee(banc):
    fini = monter(banc, BANC_RUNNER_FETCH_KO="1")
    assert fini.returncode == 1
    assert "fetch du runner en échec" in fini.stderr


def test_une_epingle_illisible_refuse_avant_la_bascule(banc):
    (banc.tag / "deploy" / "cible" / "runner.sha").write_text("main\n")
    fini = monter(banc)
    assert fini.returncode == 1
    assert "épingle du runner illisible" in fini.stderr
    assert "rien n'a basculé" in fini.stderr
    assert banc.lire("/etc/exemple/prod/active") == "blue\n"
    assert not [c for c in banc.commandes() if c.startswith("systemctl start exemple-prod@")]
