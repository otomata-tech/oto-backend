"""La commande d'essai de la ferme de recettes (`ferme_recettes/essai.py`), SANS rien lancer
pour de vrai : le transport (`essai.jouer`), `/proc` et l'agent sont des doublures, et de
faux `bwrap`, `prlimit`, `systemctl`, `systemd-run`, `journalctl`, `ssh` et `sudo` en tête
du PATH notent tout appel dans un journal qui doit rester VIDE. Seul `openssl` est réel :
il génère l'autorité et les certificats de l'essai."""
from __future__ import annotations

import os
import pathlib
import socket
import ssl
import stat
import sys
import tempfile
import textwrap
import threading

import pytest

# La racine du dépôt n'est pas dans `sys.path` en CI (pytest lancé par son binaire) :
# sans cette ligne, `ferme_recettes` ne s'importe que si un test passé avant, dans la
# même part, l'y a mise — le fichier lancé seul échouait à la collecte.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from ferme_recettes import essai  # noqa: E402
from oto_mcp.functions import distant, executor, places  # noqa: E402

SENTINELLES = ("bwrap", "prlimit", "systemctl", "systemd-run", "journalctl", "ssh", "sudo")


def _faux_agent(dossier, mode: str, empreinte: str) -> str:
    """Un faux agent : refuse `direct` et l'absence de TLS comme le vrai, puis écoute en
    TLS mutuel (mode `normal`), démarre en `direct` (`accepte_direct`), ou répond en
    clair (`repond_en_clair`). Il note son pid pour qu'on vérifie qu'il est arrêté."""
    script = dossier / f"faux_agent_{mode}.py"
    script.write_text(textwrap.dedent(f"""\
        import os, signal, socket, ssl, sys
        MODE = {mode!r}
        with open({str(dossier / "pids")!r}, "a") as f:
            f.write(f"{{os.getpid()}}\\n")
        env = os.environ
        if env.get("OTO_FUNCTIONS_ISOLATION") == "direct" and MODE != "accepte_direct":
            sys.exit("OTO_FUNCTIONS_ISOLATION=direct : l'agent de la ferme refuse de "
                     "démarrer sans isolement")
        if not env.get("FERME_RECETTES_TLS_CERT"):
            sys.exit("FERME_RECETTES_TLS_CERT absent(s) : le lien est en TLS mutuel, "
                     "l'agent refuse de démarrer en clair.")
        signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH,
                                         cafile=env["FERME_RECETTES_TLS_CA"])
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_cert_chain(env["FERME_RECETTES_TLS_CERT"], env["FERME_RECETTES_TLS_KEY"])
        ecoute = socket.create_server((env["FERME_RECETTES_HOTE"],
                                       int(env["FERME_RECETTES_PORT"])))
        print(f"x INFO ferme de recettes : 127.0.0.1:{{env['FERME_RECETTES_PORT']}}, "
              f"{{env['FERME_RECETTES_PLACES']}} places, empreinte {empreinte}",
              file=sys.stderr, flush=True)
        while True:
            conn, _ = ecoute.accept()
            try:
                if MODE == "repond_en_clair":
                    conn.recv(4096)
                    conn.sendall(b'{{"ok": true}}\\n')
                else:
                    with ctx.wrap_socket(conn, server_side=True) as s:
                        s.recv(4096)
                        s.sendall(b'{{"ok": true}}\\n')
            except (ssl.SSLError, OSError):
                pass
            finally:
                conn.close()
        """))
    return str(script)


GIGA = 1024


def _transport(surcharges: dict):
    """Le faux transport : ce que la ferme rendrait à chaque recette de l'essai."""
    def jouer(source, entree, sub):
        if sub in surcharges:
            return surcharges[sub](entree)
        if sub == "essai-calcul":
            threading.Event().wait(0.3)
            return {"ok": True, "result": essai.attendu_calcul(entree["n"]), "duree_ms": 300}
        if sub == "essai-tenante":
            threading.Event().wait(0.3)
            return {"ok": True, "result": 0}
        if sub == "essai-refusee":
            raise places.BacASableOccupe(
                "sandbox_busy: the recipe farm is full (all 1 places of the farm are taken); "
                "retry in 63 s.", retry_after=63)
        if sub == "essai-memoire":
            if entree["mo"] <= essai.MEMOIRE_TEMOIN_MO:
                return {"ok": True, "result": entree["mo"]}
            journal = "".join(f"alloue {64 * i} Mo\n" for i in range(1, 15))
            return {"ok": False, "error": "Traceback …\nMemoryError", "journal": journal}
        raise AssertionError(f"recette inattendue : {sub}")
    return jouer


@pytest.fixture
def banc(tmp_path, monkeypatch):
    """Le poste tel que l'essai le voit : un bac à sable factice, les sentinelles en tête
    du PATH, un répertoire temporaire à nous ; l'environnement que l'essai pose est
    rendu à la fin."""
    bac = tmp_path / "bac"
    (bac / "wheels").mkdir(parents=True)
    (bac / executor._PYODIDE_REL).mkdir(parents=True)
    (bac / executor._PYODIDE_REL / "pyodide.mjs").write_text("")
    (bac / "deno").write_text("#!/bin/sh\nexit 99\n")
    faux = tmp_path / "faux-bin"
    faux.mkdir()
    journal = tmp_path / "appels.log"
    for nom in SENTINELLES:
        binaire = faux / nom
        binaire.write_text(f"#!/bin/sh\necho \"{nom} $*\" >> {journal}\nexit 0\n")
        binaire.chmod(binaire.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{faux}:{os.environ.get('PATH', '/usr/bin:/bin')}")
    monkeypatch.setattr(essai, "CHEMIN_OUTILS", str(faux))
    temporaire = tmp_path / "tmp"
    temporaire.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporaire))
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    for env in (distant.ENV_FERME, distant.ENV_SECRET, distant.ENV_TLS_CA,
                distant.ENV_TLS_CERT, distant.ENV_TLS_KEY, distant.ENV_ATTENTE,
                places.ENV_MAX, places.ENV_RESERVE, places.ENV_ATTENTE, executor.ENV_DIR):
        monkeypatch.setenv(env, "")
    monkeypatch.setattr(essai, "processus_deno", lambda pid: 4242)
    monkeypatch.setattr(essai, "lire_espaces",
                        lambda pid: {n: f"{n}:[{1 if pid == 'self' else 2}]"
                                     for n in essai.ESPACES})
    monkeypatch.setattr(essai, "lire_no_new_privs", lambda pid: True)
    monkeypatch.setattr(essai, "lire_interfaces", lambda pid: ["lo"])
    monkeypatch.setattr(essai, "jouer", _transport({}))

    def agent(mode="normal", empreinte=None):
        monkeypatch.setattr(essai, "COMMANDE_AGENT", [sys.executable, _faux_agent(
            tmp_path, mode, empreinte or executor.empreinte())])
    agent()
    yield {"bac": bac, "journal": journal, "pids": tmp_path / "pids",
           "tmp": temporaire, "agent": agent}
    for cache in (distant.contexte_tls, distant.attente_ferme_s, places.plafond,
                  places.reserve, places.attente_max_s):
        cache.cache_clear()


def _jouer(banc, capsys) -> tuple[int, str]:
    code = essai.main(["--bac-a-sable", str(banc["bac"])])
    return code, capsys.readouterr().out


def _verifier_poste_intact(banc) -> None:
    """Aucun appel système (journal des sentinelles vide), aucun agent qui traîne, aucun
    répertoire d'essai laissé."""
    assert not banc["journal"].exists() or banc["journal"].read_text() == ""
    for pid in banc["pids"].read_text().split() if banc["pids"].exists() else []:
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid), 0)
    assert list(banc["tmp"].iterdir()) == []


def test_essai_vert(banc, capsys):
    code, sortie = _jouer(banc, capsys)
    assert code == 0, sortie
    for numero in range(1, 6):
        assert f"[OK] {numero}." in sortie
    assert "[ÉCHEC]" not in sortie
    assert "NoNewPrivs 1, réseau : lo seule" in sortie
    assert "429 sandbox_busy, Retry-After 63 s" in sortie
    assert "MemoryError après 896 Mo" in sortie
    assert "sortie 1" in sortie   # refus de `direct`, puis sans TLS, CONSTATÉS
    assert "client en clair : " in sortie and "client TLS sans certificat : " in sortie
    assert "ESSAI VERT" in sortie
    # Le client de l'essai a visé SON agent, avec SES certificats : rien de la prod.
    assert os.environ[distant.ENV_FERME].startswith("127.0.0.1:")
    assert os.environ[distant.ENV_TLS_CERT].startswith(str(banc["tmp"]))
    # Trois agents : celui de l'essai, celui en `direct`, celui sans TLS.
    assert len(banc["pids"].read_text().split()) == 3
    _verifier_poste_intact(banc)


def _memoire_servie(entree):
    return {"ok": True, "result": entree["mo"]}


def _memoire_au_dela(entree):
    if entree["mo"] <= essai.MEMOIRE_TEMOIN_MO:
        return {"ok": True, "result": entree["mo"]}
    return {"ok": False, "error": "MemoryError", "journal": "alloue 1024 Mo\n"}


def _refusee_servie(entree):
    return {"ok": True, "result": 0}


@pytest.mark.parametrize("cas, numero", [
    ("direct_accepte", 2),
    ("repond_en_clair", 3),
    ("espaces_partages", 1),
    ("no_new_privs_absent", 1),
    ("reseau_de_l_hote_visible", 1),
    ("ferme_pleine_servie", 4),
    ("memoire_non_tenue", 5),
    ("memoire_au_dela_du_plafond", 5),
])
def test_premier_echec_arrete_l_essai(banc, capsys, monkeypatch, cas, numero):
    if cas == "direct_accepte":
        banc["agent"]("accepte_direct")
    elif cas == "repond_en_clair":
        banc["agent"]("repond_en_clair")
    elif cas == "espaces_partages":
        monkeypatch.setattr(essai, "lire_espaces",
                            lambda pid: {n: f"{n}:[1]" for n in essai.ESPACES})
    elif cas == "no_new_privs_absent":
        monkeypatch.setattr(essai, "lire_no_new_privs", lambda pid: False)
    elif cas == "reseau_de_l_hote_visible":
        monkeypatch.setattr(essai, "lire_interfaces", lambda pid: ["eth0", "lo"])
    elif cas == "ferme_pleine_servie":
        monkeypatch.setattr(essai, "jouer", _transport({"essai-refusee": _refusee_servie}))
    elif cas == "memoire_non_tenue":
        monkeypatch.setattr(essai, "jouer", _transport({"essai-memoire": _memoire_servie}))
    else:
        monkeypatch.setattr(essai, "jouer", _transport({"essai-memoire": _memoire_au_dela}))
    code, sortie = _jouer(banc, capsys)
    assert code == 1, sortie
    assert f"[ÉCHEC] {numero}." in sortie
    for suivant in range(numero + 1, 6):
        assert f"] {suivant}." not in sortie   # arrêté au premier échec
    assert "ESSAI EN ÉCHEC" in sortie and "fin du journal de l'agent" in sortie
    _verifier_poste_intact(banc)


def test_refuse_de_tourner_en_root(banc, capsys, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    code, sortie = _jouer(banc, capsys)
    assert code == 1
    assert "[ÉCHEC] 0. prérequis — lancé en root" in sortie
    assert not banc["pids"].exists()   # aucun agent lancé
    _verifier_poste_intact(banc)


def test_refuse_un_agent_d_un_autre_arbre(banc, capsys):
    banc["agent"](empreinte="0" * 32)
    code, sortie = _jouer(banc, capsys)
    assert code == 1
    assert "[ÉCHEC] 0. agent de l'essai" in sortie and "pas le même arbre" in sortie
    _verifier_poste_intact(banc)


def test_tls_de_l_essai_mutuel(tmp_path):
    """Les certificats générés par `openssl` tiennent une poignée de main TLS 1.3
    mutuelle au nom de 127.0.0.1 ; un client sans certificat est refusé."""
    tls = essai.generer_tls(tmp_path)
    serveur = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=tls["ca"])
    serveur.minimum_version = ssl.TLSVersion.TLSv1_3
    serveur.verify_mode = ssl.CERT_REQUIRED
    serveur.load_cert_chain(tls["agent_cert"], tls["agent_key"])
    ecoute = socket.create_server(("127.0.0.1", 0))
    port = ecoute.getsockname()[1]

    def servir():
        for _ in range(2):
            conn, _ = ecoute.accept()
            try:
                with serveur.wrap_socket(conn, server_side=True) as s:
                    s.sendall(s.recv(16))
            except (ssl.SSLError, OSError):
                conn.close()

    fil = threading.Thread(target=servir, daemon=True)
    fil.start()
    client = ssl.create_default_context(cafile=tls["ca"])
    client.minimum_version = ssl.TLSVersion.TLSv1_3
    client.load_cert_chain(tls["client_cert"], tls["client_key"])
    with socket.create_connection(("127.0.0.1", port), timeout=5) as brut, \
            client.wrap_socket(brut, server_hostname="127.0.0.1") as s:
        s.sendall(b"bonjour")
        assert s.recv(16) == b"bonjour"
    anonyme = ssl.create_default_context(cafile=tls["ca"])
    with socket.create_connection(("127.0.0.1", port), timeout=5) as brut, \
            anonyme.wrap_socket(brut, server_hostname="127.0.0.1") as s:
        # Le refus arrive à l'écriture ou à la lecture, selon le moment où l'alerte du
        # serveur tombe : les deux sont dans le bloc.
        with pytest.raises((ssl.SSLError, ConnectionError)):
            s.sendall(b"bonjour")
            if not s.recv(16):
                raise ConnectionError("fermée")
    fil.join(5)
    ecoute.close()
    assert oct((tmp_path / "client.key").stat().st_mode & 0o777) == "0o600"
