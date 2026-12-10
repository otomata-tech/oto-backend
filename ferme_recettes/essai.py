"""L'essai de la ferme de recettes SUR LA BOX, avant toute mise en service.

    python3 -m ferme_recettes.essai [--bac-a-sable RÉPERTOIRE] [--garder]

Lancé depuis l'arbre posé sur la box (celui que l'agent servira : même code, donc même
empreinte), sous l'utilisateur NON privilégié de l'agent. L'essai joue le rôle du serveur
oto : il lance lui-même un agent de cet arbre sur 127.0.0.1 (un port libre), avec une
autorité, des certificats et un secret GÉNÉRÉS pour l'essai dans un répertoire temporaire
— aucun secret de production n'est lu —, puis il passe par le vrai chemin du serveur
(`executor.executer` -> `distant.jouer_aller`, TLS mutuel) et CONSTATE :

0. les prérequis : pas root, `bwrap`, `prlimit` et `openssl` présents, bac à sable
   complet, l'agent démarre et annonce la même empreinte que ce client ;
1. une recette de calcul pur rend le résultat attendu, et son processus (`deno`), vu dans
   `/proc` pendant qu'il tourne, est isolé : espaces de noms user, pid, net, ipc, uts et
   mnt distincts de ceux de l'essai, `NoNewPrivs: 1`, et pour tout réseau la seule boucle
   locale `lo` (aucune sortie possible) ;
2. l'agent refuse de démarrer en `OTO_FUNCTIONS_ISOLATION=direct` (code de sortie et
   message lus, port jamais ouvert) ;
3. sans TLS : l'agent refuse de démarrer sans ses fichiers TLS ; un client en TCP clair,
   puis un client TLS sans certificat, n'obtiennent aucune réponse, même avec le bon
   secret ;
4. la ferme pleine (une place, tenue par une recette) refuse la suivante :
   `BacASableOccupe`, servi 429 `sandbox_busy` avec `Retry-After` ;
5. la limite de mémoire tient : une recette témoin alloue `MEMOIRE_TEMOIN_MO`, une
   recette qui vise `MEMOIRE_CIBLE_MO` (au-delà de `isolement.MEMOIRE_MO`) est arrêtée
   avant le plafond.

Compte rendu ligne à ligne sur la sortie standard ; au PREMIER échec, l'essai s'arrête,
montre la fin du journal de l'agent et sort en 1. Tout vert : 0. Il ne touche ni à
l'unité systemd ni à un agent en service ; ses agents et son répertoire temporaire sont
retirés à la fin (`--garder` garde le répertoire et les journaux).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, TextIO

from oto_mcp.functions import distant, executor, isolement, places

#: La racine de l'arbre : l'agent de l'essai est lancé d'ici, avec ce code.
RACINE = Path(__file__).resolve().parents[1]
#: L'agent que l'essai lance : le module de CET arbre.
COMMANDE_AGENT = [sys.executable, "-m", "ferme_recettes.agent"]
#: Où l'isolement cherche ses outils (`isolement._outil`) : l'essai les cherche au même
#: endroit.
CHEMIN_OUTILS = isolement._PATH
HOTE = "127.0.0.1"
ESPACES = ("user", "pid", "net", "ipc", "uts", "mnt")
#: Ce qu'un agent a pour démarrer, ou pour refuser de démarrer.
DEMARRAGE_S = 20.0
#: Ce que l'essai attend une réponse d'une connexion refusée.
REPONSE_S = 5.0
#: Ce que le client attend une place sur la ferme (`OTO_FUNCTIONS_FERME_ATTENTE_S`).
ATTENTE_FERME_S = 2
#: Ce que la recette du calcul pur tient, pour être vue dans /proc.
TENIR_S = 3
#: Ce que la recette qui tient la seule place tient, pendant le refus.
TENIR_PLEINE_S = 8
MEMOIRE_TEMOIN_MO = 512
MEMOIRE_CIBLE_MO = 1536
N_CALCUL = 1_000_000

RECETTE_CALCUL = """\
import time


def executer(entree):
    n = entree["n"]
    total = sum(i * i for i in range(n))
    fin = time.monotonic() + entree["tenir_s"]
    while time.monotonic() < fin:
        pass
    return {"result": total}
"""

RECETTE_MEMOIRE = """\
BLOC_MO = 64


def executer(entree):
    blocs = []
    for i in range(entree["mo"] // BLOC_MO):
        blocs.append(bytearray(BLOC_MO * 1024 * 1024))
        print(f"alloue {BLOC_MO * (i + 1)} Mo", flush=True)
    return {"result": BLOC_MO * len(blocs)}
"""


def attendu_calcul(n: int) -> int:
    """La somme des carrés de 0 à n - 1."""
    return (n - 1) * n * (2 * n - 1) // 6


class Echec(Exception):
    """Un constat qui ne tient pas : l'essai s'arrête là."""


# --- Le transport et /proc : les points que les tests remplacent ---------------------------

def jouer(source: str, entree: dict, sub: str) -> dict:
    """Une recette par le VRAI chemin du serveur : `executor.executer`, qui passe par la
    ferme (`distant.jouer_aller`) dès que `OTO_FUNCTIONS_FERME` est posée."""
    return executor.executer(sources={"recette.py": source}, entrypoint="recette:executer",
                             requirements=[], mode="run", sub=sub, entree=entree)


def _stats() -> dict[int, tuple[int, str]]:
    """pid -> (ppid, comm), pour tous les processus visibles."""
    vus = {}
    for entree in Path("/proc").iterdir():
        if not entree.name.isdigit():
            continue
        try:
            brut = (entree / "stat").read_text()
        except OSError:
            continue
        comm = brut[brut.index("(") + 1:brut.rindex(")")]
        ppid = int(brut[brut.rindex(")") + 2:].split()[1])
        vus[int(entree.name)] = (ppid, comm)
    return vus


def processus_deno(pid_agent: int) -> Optional[int]:
    """Le processus `deno` qui descend de l'agent, s'il tourne."""
    vus = _stats()
    enfants: dict[int, list[int]] = {}
    for pid, (ppid, _) in vus.items():
        enfants.setdefault(ppid, []).append(pid)
    a_voir = list(enfants.get(pid_agent, []))
    while a_voir:
        pid = a_voir.pop()
        if vus[pid][1] == "deno":
            return pid
        a_voir += enfants.get(pid, [])
    return None


def lire_espaces(pid: str) -> dict[str, str]:
    """Les espaces de noms d'un processus (`self` pour l'essai)."""
    return {nom: os.readlink(f"/proc/{pid}/ns/{nom}") for nom in ESPACES}


def lire_interfaces(pid: str) -> list[str]:
    """Les interfaces réseau que voit un processus (`/proc/<pid>/net/dev`)."""
    lignes = Path(f"/proc/{pid}/net/dev").read_text().splitlines()[2:]
    return sorted(ligne.split(":")[0].strip() for ligne in lignes if ":" in ligne)


def lire_no_new_privs(pid: str) -> bool:
    for ligne in Path(f"/proc/{pid}/status").read_text().splitlines():
        if ligne.startswith("NoNewPrivs:"):
            return ligne.split()[1] == "1"
    raise Echec(f"/proc/{pid}/status ne dit pas NoNewPrivs")


# --- Le banc : TLS, secret, agents ----------------------------------------------------------

_OPENSSL_CNF = """\
[req]
distinguished_name = dn
prompt = no
[dn]
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[agent]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = IP:127.0.0.1
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
[client]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = clientAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
"""


def generer_tls(dossier: Path) -> dict[str, str]:
    """Une autorité jetable, le certificat de l'agent (127.0.0.1) et celui du client,
    valables un jour, posés dans `dossier` (0700). Rien d'autre ne les connaît."""
    cnf = dossier / "openssl.cnf"
    cnf.write_text(_OPENSSL_CNF)
    cle_ec = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-noenc"]

    def openssl(*args: str) -> None:
        fini = subprocess.run(["openssl", "req", "-x509", "-config", str(cnf), "-days", "1",
                               *cle_ec, *args], capture_output=True, timeout=30)
        if fini.returncode != 0:
            raise Echec("openssl : " + fini.stderr.decode(errors="replace")[-500:])

    openssl("-extensions", "ca", "-subj", "/CN=essai-ferme-autorite",
            "-keyout", str(dossier / "ca.key"), "-out", str(dossier / "ca.pem"))
    for nom in ("agent", "client"):
        openssl("-extensions", nom, "-subj", f"/CN=essai-ferme-{nom}",
                "-CA", str(dossier / "ca.pem"), "-CAkey", str(dossier / "ca.key"),
                "-keyout", str(dossier / f"{nom}.key"), "-out", str(dossier / f"{nom}.pem"))
    for cle in dossier.glob("*.key"):
        cle.chmod(0o600)
    return {"ca": str(dossier / "ca.pem"),
            "agent_cert": str(dossier / "agent.pem"), "agent_key": str(dossier / "agent.key"),
            "client_cert": str(dossier / "client.pem"),
            "client_key": str(dossier / "client.key")}


def port_libre() -> int:
    with socket.socket() as s:
        s.bind((HOTE, 0))
        return s.getsockname()[1]


@dataclass
class AgentLance:
    """Un agent lancé par l'essai : son processus et son journal."""
    nom: str
    port: int
    journal: Path
    proc: subprocess.Popen

    def lire_journal(self) -> str:
        try:
            return self.journal.read_text(errors="replace")
        except OSError:
            return ""

    def pret(self, delai: float = DEMARRAGE_S) -> str:
        """Attend la ligne de démarrage ; rend l'empreinte annoncée. Lève s'il sort."""
        fin = time.monotonic() + delai
        while time.monotonic() < fin:
            trouve = re.search(r"ferme de recettes : \S+, \d+ places, empreinte (\w+)",
                               self.lire_journal())
            if trouve:
                return trouve.group(1)
            if self.proc.poll() is not None:
                raise Echec(f"l'agent « {self.nom} » est sorti (code {self.proc.returncode}) "
                            "au lieu de démarrer")
            time.sleep(0.1)
        raise Echec(f"l'agent « {self.nom} » n'a pas annoncé son démarrage en {delai:.0f} s")

    def sortie(self, delai: float = DEMARRAGE_S) -> Optional[int]:
        """Son code de sortie, ou None s'il tourne encore après `delai`."""
        try:
            return self.proc.wait(timeout=delai)
        except subprocess.TimeoutExpired:
            return None

    def arreter(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


@dataclass
class Banc:
    dossier: Path
    bac: Path
    tls: dict
    secret: str
    agents: list = field(default_factory=list)

    def lancer_agent(self, nom: str, *, isolation: str = "bwrap", avec_tls: bool = True,
                     places_n: int = 1) -> AgentLance:
        port = port_libre()
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8",
               "PYTHONPATH": str(RACINE), "PYTHONDONTWRITEBYTECODE": "1",
               "OTO_FUNCTIONS_SANDBOX_DIR": str(self.bac),
               "OTO_FUNCTIONS_ISOLATION": isolation,
               "FERME_RECETTES_HOTE": HOTE, "FERME_RECETTES_PORT": str(port),
               "FERME_RECETTES_SECRET": self.secret,
               "FERME_RECETTES_PLACES": str(places_n)}
        if avec_tls:
            env.update({"FERME_RECETTES_TLS_CERT": self.tls["agent_cert"],
                        "FERME_RECETTES_TLS_KEY": self.tls["agent_key"],
                        "FERME_RECETTES_TLS_CA": self.tls["ca"]})
        journal = self.dossier / f"agent-{nom}.log"
        with open(journal, "wb") as flux:
            proc = subprocess.Popen(COMMANDE_AGENT, env=env, cwd=str(RACINE),
                                    stdin=subprocess.DEVNULL, stdout=flux, stderr=flux,
                                    start_new_session=True)
        agent = AgentLance(nom, port, journal, proc)
        self.agents.append(agent)
        return agent

    def entete(self) -> bytes:
        """Un en-tête VALIDE (bon secret, bonne empreinte) : seul le TLS manque."""
        return (json.dumps({"secret": self.secret, "empreinte": executor.empreinte(),
                            "script": "aller", "requirements": [], "duree_max_s": 5,
                            "attente_max_s": 1}) + "\n").encode()

    def arreter(self) -> None:
        for agent in self.agents:
            agent.arreter()


# --- Les constats -------------------------------------------------------------------------

def _derniere_ligne(texte: str) -> str:
    lignes = [ligne for ligne in texte.strip().splitlines() if ligne.strip()]
    return lignes[-1][-300:] if lignes else "(vide)"


def _sans_reponse(lire: Callable[[], bytes]) -> str:
    """Ce qu'a donné une connexion qui doit rester sans réponse ; lève si l'agent a
    répondu en JSON (il aurait servi un client sans TLS)."""
    try:
        recu = lire()
    except (ssl.SSLError, ConnectionError, OSError) as e:
        return f"refusée ({type(e).__name__}: {str(e)[:120]})"
    if recu.lstrip().startswith(b"{"):
        raise Echec(f"l'agent a répondu sans TLS mutuel : {recu[:200]!r}")
    return "fermée sans réponse" if not recu else f"{len(recu)} octets hors protocole"


def constat_calcul(banc: Banc, agent: AgentLance) -> str:
    rendu: dict = {}

    def courir() -> None:
        try:
            rendu["sortie"] = jouer(RECETTE_CALCUL, {"n": N_CALCUL, "tenir_s": TENIR_S},
                                    "essai-calcul")
        except Exception as e:  # rendu au fil principal, qui le dit
            rendu["erreur"] = e

    fil = threading.Thread(target=courir, daemon=True)
    fil.start()
    vu: Optional[dict] = None
    while fil.is_alive() and vu is None:
        pid = processus_deno(agent.proc.pid)
        if pid is not None:
            try:
                vu = {"pid": pid, "espaces": lire_espaces(str(pid)),
                      "nnp": lire_no_new_privs(str(pid)),
                      "interfaces": lire_interfaces(str(pid))}
            except (FileNotFoundError, ProcessLookupError):
                vu = None   # sorti entre-temps : on regarde encore
        time.sleep(0.05)
    fil.join(executor.DELAI_S + 30)
    if "erreur" in rendu:
        raise Echec(f"la recette n'a pas été servie : {type(rendu['erreur']).__name__}: "
                    f"{rendu['erreur']}")
    sortie = rendu.get("sortie") or {}
    if not sortie.get("ok") or sortie.get("result") != attendu_calcul(N_CALCUL):
        raise Echec(f"résultat inattendu : {json.dumps(sortie)[:500]}")
    if vu is None:
        raise Echec("le processus `deno` de la recette n'a jamais été vu sous l'agent")
    soi = lire_espaces("self")
    partages = [nom for nom in ESPACES if vu["espaces"][nom] == soi[nom]]
    if partages:
        raise Echec(f"processus {vu['pid']} : espaces de noms partagés avec l'hôte : "
                    f"{', '.join(partages)}")
    if not vu["nnp"]:
        raise Echec(f"processus {vu['pid']} : NoNewPrivs n'est pas posé")
    if vu["interfaces"] != ["lo"]:
        raise Echec(f"processus {vu['pid']} : interfaces réseau visibles "
                    f"{', '.join(vu['interfaces'])} (attendu : lo seule, aucune sortie)")
    return (f"résultat {sortie['result']} en {sortie.get('duree_ms')} ms ; deno (pid "
            f"{vu['pid']}) : espaces {', '.join(ESPACES)} distincts de l'hôte, NoNewPrivs 1, "
            "réseau : lo seule")


def constat_direct(banc: Banc) -> str:
    agent = banc.lancer_agent("direct", isolation="direct")
    code = agent.sortie()
    if code is None:
        agent.arreter()
        raise Echec("l'agent a DÉMARRÉ en OTO_FUNCTIONS_ISOLATION=direct")
    journal = agent.lire_journal()
    if code == 0 or "direct" not in journal:
        raise Echec(f"sortie {code} sans le refus attendu : {_derniere_ligne(journal)}")
    return f"sortie {code} : « {_derniere_ligne(journal)} »"


def constat_tls(banc: Banc, agent: AgentLance) -> str:
    sans = banc.lancer_agent("sans-tls", avec_tls=False)
    code = sans.sortie()
    if code is None:
        sans.arreter()
        raise Echec("l'agent a DÉMARRÉ sans ses fichiers TLS")
    journal = sans.lire_journal()
    if code == 0 or "TLS" not in journal:
        raise Echec(f"sortie {code} sans le refus attendu : {_derniere_ligne(journal)}")

    def clair() -> bytes:
        with socket.create_connection((HOTE, agent.port), timeout=REPONSE_S) as s:
            s.sendall(banc.entete())
            return s.recv(4096)

    def sans_certificat() -> bytes:
        ctx = ssl.create_default_context(cafile=banc.tls["ca"])
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        with socket.create_connection((HOTE, agent.port), timeout=REPONSE_S) as brut:
            with ctx.wrap_socket(brut, server_hostname=HOTE) as s:
                s.sendall(banc.entete())
                return s.recv(4096)

    return (f"démarrage sans TLS : sortie {code} ; client en clair : {_sans_reponse(clair)} ; "
            f"client TLS sans certificat : {_sans_reponse(sans_certificat)}")


def constat_pleine(banc: Banc, agent: AgentLance) -> str:
    rendu: dict = {}

    def tenir() -> None:
        try:
            rendu["sortie"] = jouer(RECETTE_CALCUL, {"n": 1000, "tenir_s": TENIR_PLEINE_S},
                                    "essai-tenante")
        except Exception as e:  # rendu au fil principal, qui le dit
            rendu["erreur"] = e

    fil = threading.Thread(target=tenir, daemon=True)
    fil.start()
    while fil.is_alive() and processus_deno(agent.proc.pid) is None:
        time.sleep(0.05)
    if not fil.is_alive():
        raise Echec(f"la recette qui devait tenir la place a fini avant : {rendu}")
    try:
        sortie = jouer(RECETTE_CALCUL, {"n": 10, "tenir_s": 0}, "essai-refusee")
    except places.BacASableOccupe as e:
        refus = e
    else:
        raise Echec(f"ferme pleine, la recette suivante a été servie : {json.dumps(sortie)[:300]}")
    fil.join(executor.DELAI_S + 30)
    if "farm is full" not in str(refus):
        raise Echec(f"refus 429 qui ne vient pas de la ferme : {refus}")
    if "erreur" in rendu or not (rendu.get("sortie") or {}).get("ok"):
        raise Echec(f"la recette qui tenait la place a échoué : {rendu}")
    return f"429 sandbox_busy, Retry-After {refus.retry_after} s : « {str(refus)[:200]} »"


def constat_memoire(banc: Banc) -> str:
    temoin = jouer(RECETTE_MEMOIRE, {"mo": MEMOIRE_TEMOIN_MO}, "essai-memoire")
    if not temoin.get("ok") or temoin.get("result") != MEMOIRE_TEMOIN_MO:
        raise Echec(f"la recette témoin ({MEMOIRE_TEMOIN_MO} Mo) n'a pas été servie : "
                    f"{json.dumps(temoin)[:500]}")
    try:
        sortie = jouer(RECETTE_MEMOIRE, {"mo": MEMOIRE_CIBLE_MO}, "essai-memoire")
    except executor.ExecutionEchouee as e:
        return (f"témoin {MEMOIRE_TEMOIN_MO} Mo servi ; {MEMOIRE_CIBLE_MO} Mo : processus "
                f"arrêté sans réponse (« {str(e)[-200:]} »)")
    if sortie.get("ok"):
        raise Echec(f"{sortie.get('result')} Mo alloués : le plafond de "
                    f"{isolement.MEMOIRE_MO} Mo n'a pas tenu")
    allouees = [int(m) for m in re.findall(r"alloue (\d+) Mo", sortie.get("journal") or "")]
    atteint = max(allouees, default=0)
    if "MemoryError" not in (sortie.get("error") or ""):
        raise Echec(f"la recette a échoué autrement que par la mémoire : "
                    f"{(sortie.get('error') or '')[-300:]}")
    if atteint >= isolement.MEMOIRE_MO:
        raise Echec(f"arrêtée à {atteint} Mo, au-delà du plafond de {isolement.MEMOIRE_MO} Mo")
    return (f"témoin {MEMOIRE_TEMOIN_MO} Mo servi ; {MEMOIRE_CIBLE_MO} Mo visés : MemoryError "
            f"après {atteint} Mo alloués (plafond {isolement.MEMOIRE_MO} Mo)")


# --- Le déroulé ---------------------------------------------------------------------------

class Rapport:
    def __init__(self, flux: TextIO):
        self.flux = flux

    def dire(self, texte: str) -> None:
        print(texte, file=self.flux, flush=True)

    def constat(self, numero: int, titre: str, ok: bool, detail: str) -> None:
        self.dire(f"[{'OK' if ok else 'ÉCHEC'}] {numero}. {titre} — {detail}")


def _client(banc: Banc, agent: AgentLance) -> None:
    """Le client de l'essai : le serveur oto, réglé sur l'agent de l'essai."""
    os.environ.update({
        distant.ENV_FERME: f"{HOTE}:{agent.port}", distant.ENV_SECRET: banc.secret,
        distant.ENV_TLS_CA: banc.tls["ca"], distant.ENV_TLS_CERT: banc.tls["client_cert"],
        distant.ENV_TLS_KEY: banc.tls["client_key"],
        distant.ENV_ATTENTE: str(ATTENTE_FERME_S),
        # Les places du serveur ne doivent pas refuser avant la ferme : c'est elle qu'on
        # éprouve (part par compte : chaque recette de l'essai a son `sub`).
        places.ENV_MAX: "4", places.ENV_RESERVE: "1", places.ENV_ATTENTE: "0"})
    for cache in (distant.contexte_tls, distant.attente_ferme_s, places.plafond,
                  places.reserve, places.attente_max_s):
        cache.cache_clear()
    distant.verifier_configuration()


def prerequis(bac: Path) -> str:
    if os.geteuid() == 0:
        raise Echec("lancé en root : lance l'essai sous l'utilisateur de l'agent "
                    "(sudo -u oto-ferme …), sans privilège, comme l'unité")
    manquants = [nom for nom in ("bwrap", "prlimit") if not shutil.which(nom, path=CHEMIN_OUTILS)]
    if not shutil.which("openssl"):
        manquants.append("openssl")
    if manquants:
        raise Echec(f"absent(s) : {', '.join(manquants)} (paquets : bubblewrap, util-linux, "
                    "openssl)")
    os.environ[executor.ENV_DIR] = str(bac)
    try:
        executor.repertoire()
    except executor.BacASableAbsent as e:
        raise Echec(f"bac à sable : {e}") from None
    restreint = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
    valeur = restreint.read_text().strip() if restreint.exists() else "absent"
    return (f"bac à sable {bac}, uid {os.geteuid()}, "
            f"apparmor_restrict_unprivileged_userns={valeur}")


def _constater(rapport: Rapport, numero: int, titre: str, constat: Callable[[], str]) -> None:
    """Joue un constat et le dit ; un échec est dit, puis lève `Echec` (arrêt)."""
    try:
        detail = constat()
    except Echec as e:
        rapport.constat(numero, titre, False, str(e))
        raise
    except Exception as e:
        rapport.constat(numero, titre, False, f"{type(e).__name__}: {e}")
        raise Echec(str(e)) from e
    rapport.constat(numero, titre, True, detail)


def derouler(bac: Path, dossier: Path, rapport: Rapport) -> None:
    _constater(rapport, 0, "prérequis", lambda: prerequis(bac))
    banc = Banc(dossier=dossier, bac=bac, tls={}, secret=secrets.token_urlsafe(48))
    try:
        agent: Optional[AgentLance] = None

        def demarrer() -> str:
            nonlocal agent
            banc.tls = generer_tls(dossier)
            agent = banc.lancer_agent("essai")
            empreinte = agent.pret()
            if empreinte != executor.empreinte():
                raise Echec(f"l'agent annonce l'empreinte {empreinte}, ce client "
                            f"{executor.empreinte()} : pas le même arbre")
            _client(banc, agent)
            return f"{HOTE}:{agent.port}, 1 place, bwrap, TLS et secret de l'essai, " \
                   f"empreinte {empreinte}"

        _constater(rapport, 0, "agent de l'essai", demarrer)
        etapes = [
            (1, "calcul pur sous bwrap, processus isolé", lambda: constat_calcul(banc, agent)),
            (2, "refus de `direct` au démarrage", lambda: constat_direct(banc)),
            (3, "refus sans TLS", lambda: constat_tls(banc, agent)),
            (4, "ferme pleine : 429", lambda: constat_pleine(banc, agent)),
            (5, "limite de mémoire tenue", lambda: constat_memoire(banc)),
        ]
        for numero, titre, constat in etapes:
            _constater(rapport, numero, titre, constat)
    except Echec:
        for lance in banc.agents:
            rapport.dire(f"--- fin du journal de l'agent « {lance.nom} » ---")
            rapport.dire("\n".join(lance.lire_journal().splitlines()[-15:]) or "(vide)")
        raise
    finally:
        banc.arreter()


def main(argv: Optional[list[str]] = None, flux: Optional[TextIO] = None) -> int:
    parseur = argparse.ArgumentParser(prog="python3 -m ferme_recettes.essai",
                                      description=__doc__.split("\n\n")[0])
    parseur.add_argument("--bac-a-sable", type=Path,
                         default=Path(os.environ.get(executor.ENV_DIR) or executor.DEFAUT),
                         help="le répertoire du bac à sable (défaut : "
                              "OTO_FUNCTIONS_SANDBOX_DIR, sinon .bac-a-sable de l'arbre)")
    parseur.add_argument("--garder", action="store_true",
                         help="garder le répertoire de l'essai (certificats, journaux)")
    args = parseur.parse_args(argv)
    rapport = Rapport(flux or sys.stdout)
    rapport.dire(f"Essai de la ferme de recettes — arbre {RACINE}")
    dossier = Path(tempfile.mkdtemp(prefix="essai-ferme-"))
    try:
        derouler(args.bac_a_sable.resolve(), dossier, rapport)
    except Echec:
        rapport.dire("ESSAI EN ÉCHEC")
        return 1
    finally:
        if args.garder:
            rapport.dire(f"répertoire de l'essai gardé : {dossier}")
        else:
            shutil.rmtree(dossier, ignore_errors=True)
    rapport.dire("ESSAI VERT : les cinq constats tiennent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
