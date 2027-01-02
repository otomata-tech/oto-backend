"""Banc des scripts d'une instance cible (#967) : les exécuter pour de vrai, en root
simulé, dans une racine jetable.

Même principe que `_banc_bleu_vert.py` : les chemins absolus des scripts (`/opt/`,
`/etc/`, `/usr/local/lib/`, `/var/lock/`) sont réécrits vers la racine jetable, et les
commandes qui toucheraient la machine (useradd, uv, git, caddy, systemctl) sont des
doublures qui journalisent. Les chemins DÉRIVÉS de la déclaration sortent de
`declaration.py` : une doublure de `python3` les préfixe au passage, sans rien changer
au code livré.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import stat
import subprocess

ICI = pathlib.Path(__file__).resolve().parent
DEPOT = ICI.parents[1]
DECLARATION = ICI / "declaration_exemple.json"
TRONC = "https://github.com/exemple/tronc.git"
SHA = "0123456789abcdef0123456789abcdef01234567"

DOUBLURES = {
    "id": r'''
if [ "$1" = -u ] && [ -n "${2:-}" ]; then [ -e "$BANC_RACINE/utilisateurs/$2" ] && echo 999 && exit 0; exit 1; fi
echo 0''',
    "useradd": r'''mkdir -p "$BANC_RACINE/utilisateurs"; touch "$BANC_RACINE/utilisateurs/${!#}"''',
    "uv": r'''
# `venv` : l'interpréteur du venv est la version DEMANDÉE (`--python X`), sauf dictée
# (`BANC_PYV`, un uv qui servirait autre chose) ; comme le vrai, refuse un dossier existant.
if [ "$1" = venv ]; then
  cible="${!#}" version=""; prec=""
  for a in "$@"; do [ "$prec" = --python ] && version=$a; prec=$a; done
  [ -e "$cible" ] && { echo "uv : $cible existe déjà" >&2; exit 2; }
  [ -n "${BANC_UV_VENV_KO:-}" ] && { mkdir -p "$cible"; echo "uv : interpréteur $version introuvable" >&2; exit 2; }
  mkdir -p "$cible/bin"
  printf '#!/bin/bash\necho %s\n' "${BANC_PYV:-${version:-3.10}}" > "$cible/bin/python"; chmod +x "$cible/bin/python"
fi
# `sync --frozen` (oto-backend#932) : comme le vrai, refuse un arbre sans verrou.
# `BANC_UV_SYNC_KO` : un `uv sync` qui échoue après avoir commencé à remplir le venv.
if [ "$1" = sync ]; then
  [ -f uv.lock ] || { echo "uv : pas de uv.lock dans $(pwd)" >&2; exit 2; }
  if [ -n "${BANC_UV_SYNC_KO:-}" ]; then touch .venv/a-moitie-rempli; echo "uv : sync en échec" >&2; exit 2; fi
fi''',
    "git": r'''
if [ "$1" = clone ]; then mkdir -p "${!#}/.git"; echo "$3" > "${!#}/.git/origine"; exit 0; fi
if [ "$1" = -C ] && [ "$3" = remote ]; then cat "$2/.git/origine"; exit 0; fi
# L'arbre du RUNNER (#2269) a sa tête à lui (`.git/tete`, absente au clone) : `reset --hard`
# la pose et apporte le projet et le verrou du runner ; `BANC_RUNNER_FETCH_KO` : son fetch échoue.
case "${2:-}" in
  *-runner)
    if [ "$1" = -C ]; then
      case "$3" in
        fetch) [ -n "${BANC_RUNNER_FETCH_KO:-}" ] && { echo "git : fetch du runner en échec" >&2; exit 1; }; exit 0 ;;
        # le projet du tag tient lieu de celui du runner : le banc au vrai uv
        # (`test_plancher_python_cible_uv_reel.py`) y installe un projet minimal, hors réseau
        reset) echo "${!#}" > "$2/.git/tete"; cp "$BANC_TAG/pyproject.toml" "$BANC_TAG/uv.lock" "$2/"; exit 0 ;;
        rev-parse) [ -f "$2/.git/tete" ] && { cat "$2/.git/tete"; exit 0; }; exit 128 ;;
      esac
    fi ;;
esac
# `BANC_GIT_FETCH_KO` : le fetch de l'installation échoue (réseau, dépôt).
if [ "$1" = fetch ] && [ -n "${BANC_GIT_FETCH_KO:-}" ]; then echo "git : fetch en échec" >&2; exit 1; fi
# `BANC_GIT_TETES` : chaque arbre a sa tête (`.git/tete`), que `reset --hard <réf>` déplace
# et que `rev-parse HEAD` lit ; sans elle, tout arbre est au sha du banc.
if [ -n "${BANC_GIT_TETES:-}" ]; then
  dossier=.; [ "$1" = -C ] && dossier=$2
  case " $* " in
    *" reset "*) echo "${!#}" > "$dossier/.git/tete" ;;
    *" rev-parse HEAD "*) [ -f "$dossier/.git/tete" ] && { cat "$dossier/.git/tete"; exit 0; } ;;
  esac
fi
# `reset --hard <tag>` : l'arbre prend le contenu du tag (ce que le déploiement lit).
if [ "$1" = reset ]; then
  mkdir -p deploy && cp "$BANC_TAG/deploy/lanceur_secrets.py" deploy/ \
    && cp "$BANC_TAG/pyproject.toml" "$BANC_TAG/uv.lock" .
fi
# Le miroir de la porte : le tag existe-t-il, est-il sur le tronc, que contient-il.
case " $* " in
  *" --verify "*) [ -n "${BANC_TAG_INCONNU:-}" ] && exit 1; echo "$BANC_SHA"; exit 0 ;;
  *" merge-base "*) [ -n "${BANC_HORS_TRONC:-}" ] && exit 1; exit 0 ;;
  *" archive "*) exec tar -c -C "$BANC_TAG" deploy oto_mcp pyproject.toml ;;
esac
for a in "$@"; do case "$a" in --short) echo 0123456; exit 0 ;; HEAD) echo "$BANC_SHA"; exit 0 ;; esac; done''',
    "caddy": "exit 0",
    # Aucune vidange ne tourne (unité `*-vidange`) : la montée n'a rien à attendre.
    # Les unités de couleur ont un état : `start` les rend actives, `stop` les arrête ;
    # `BANC_UNITE_ACTIVE` en garde une active malgré un `stop` (un arrêt qui n'a pas pris).
    "systemctl": r'''case "$1 $3" in "is-active "*-vidange*) exit 3 ;; esac
etat="$BANC_RACINE/unites-actives"; mkdir -p "$etat"
case "$1" in
  start) touch "$etat/$2" ;;
  stop) rm -f "$etat/$2" ;;
  # Comme le vrai : le gabarit de l'unité puis ses compléments, 1 si elle n'existe pas ;
  # `EnvironmentFiles`, ceux des deux, `%i` remplacé, un par ligne.
  cat|show) unite="${!#}"; couleur="${unite##*@}"; couleur="${couleur%.service}"
    case "$unite" in *@*) unite="${unite%%@*}@.service" ;; esac
    unites="$BANC_RACINE/etc/systemd/system"
    [ "${3:-}" = NeedDaemonReload ] && { echo "${BANC_A_RECHARGER:-no}"; exit 0; }
    [ -f "$unites/$unite" ] || { [ "$1" = show ]; exit; }
    if [ "$1" = cat ]; then cat "$unites/$unite" "$unites/$unite.d/"*.conf 2>/dev/null
    else cat "$unites/$unite" "$unites/$unite.d/"*.conf 2>/dev/null \
      | sed -n "s/%i/$couleur/g; s/^EnvironmentFile=\(.*\)/\1 (ignore_errors=no)/p"
    fi ;;
  is-active)
    [ -n "${BANC_DEMARRAGE_KO:-}" ] && exit 3
    [ "$3" = "${BANC_UNITE_ACTIVE:-}" ] && exit 0
    case "$3" in *@blue|*@green) [ -e "$etat/$3" ] || exit 3 ;; esac ;;
esac
exit 0''',
    "curl": r'''
url=""; for a in "$@"; do case "$a" in http*) url="$a" ;; esac; done
case "$url" in
  *tls-check*) printf 404 ;;
  http://127.0.0.1:*) : ;;
  https://*) printf 200 ;;
esac''',
    "flock": "exit 0",
    "ss": "exit 0",
    # La garde des migrations (#1163, #1195) passe par le lanceur, sous systemd-run : la
    # doublure rend le verdict qu'on lui dicte — à la montée (`--migrer` :
    # `BANC_MIGRATIONS_CODE`, `BANC_MIGRATIONS_DIT`), au retour (`--retour` :
    # `BANC_RETOUR_CODE`, `BANC_RETOUR_DIT`) ; sans dictée, la base est à jour. Le verdict
    # lui-même, et la migration, sont jugés à part, sur le script.
    "systemd-run": r'''
case " $* " in
  # Le secret de machine du runner (#2269) : la commande l'écrit dans le fichier qu'on lui
  # nomme (0600) ; `BANC_RUNNER_SECRET_KO` : elle refuse.
  *" runner secret "*)
    [ -n "${BANC_RUNNER_SECRET_KO:-}" ] && { echo "runner secret : REFUS — base injoignable" >&2; exit 1; }
    prec=""; for a in "$@"; do [ "$prec" = --fichier ] && fichier=$a; prec=$a; done
    (umask 077; echo "OTO_WORKER_SECRET=otow_${BANC_RUNNER_SECRET:-banc}" > "$fichier")
    exit 0 ;;
  *" --script deploy/cible/migrations_a_jour.py --retour "*)
    [ -n "${BANC_RETOUR_DIT:-}" ] && echo "$BANC_RETOUR_DIT" >&2
    exit "${BANC_RETOUR_CODE:-0}" ;;
  *" --script deploy/cible/migrations_a_jour.py "*)
    [ -n "${BANC_MIGRATIONS_DIT:-}" ] && echo "$BANC_MIGRATIONS_DIT" >&2
    exit "${BANC_MIGRATIONS_CODE:-0}" ;;
esac
exit 0''',
    # Le runner (#2269) s'arme : sa ligne de démarrage est au journal, sauf
    # `BANC_RUNNER_MUET` (un runner qui ne s'arme jamais).
    "journalctl": r'''
case " $* " in
  *"-runner.service "*) [ -z "${BANC_RUNNER_MUET:-}" ] && echo "worker de recettes armé — file du banc" ;;
esac
exit 0''',
    "sleep": "exit 0",
    "python3": r'''
if [ "${2:-}" = variables ]; then
  /usr/bin/python3 "$@" | sed -e "s#=/#=$BANC_RACINE/#"; exit "${PIPESTATUS[0]}"
fi
if [ "${2:-}" = ecrire ]; then exec /usr/bin/python3 "$1" "$2" "$3" "$4" "$BANC_RACINE"; fi
exec /usr/bin/python3 "$@"''',
}

PREFIXES = ("/opt/", "/etc/", "/usr/local/lib/", "/var/lock/", "/var/lib/", "/run/")


class Banc:
    def __init__(self, racine: pathlib.Path):
        self.racine = racine
        self.tag = racine / "tag"
        self.trace = racine / "trace"
        self.trace.write_text("")
        for rel in ("deploy", "oto_mcp"):
            (self.tag / rel).mkdir(parents=True)
        for f in (DEPOT / "deploy").glob("*"):
            if f.is_file():
                shutil.copy2(f, self.tag / "deploy" / f.name)
        shutil.copytree(DEPOT / "deploy" / "cible", self.tag / "deploy" / "cible")
        for f in ("__init__.py", "env_inventory.py", "env_secrets.py"):
            shutil.copy2(DEPOT / "oto_mcp" / f, self.tag / "oto_mcp" / f)
        for f in ("pyproject.toml", "uv.lock"):
            shutil.copy2(DEPOT / f, self.tag / f)
        # Le banc éprouve la MÉCANIQUE du plancher (naissance, écart, migration), pas le
        # plancher du dépôt : ses récits sont écrits sous `>=3.10`, qu'on fige ici pour
        # qu'un relèvement du `requires-python` (3.12 le 29/11/2026) ne les réécrive pas.
        # Un récit qui veut un autre plancher le pose lui-même (`_plancher`).
        py = self.tag / "pyproject.toml"
        texte, n = re.subn(r'^requires-python\s*=\s*"[^"]*"', 'requires-python = ">=3.10"',
                           py.read_text(encoding="utf-8"), count=1, flags=re.M)
        assert n == 1, "requires-python introuvable dans le pyproject du dépôt"
        py.write_text(texte, encoding="utf-8")
        for script in (self.tag / "deploy" / "cible").glob("*.sh"):
            texte = script.read_text(encoding="utf-8")
            for p in PREFIXES:
                texte = texte.replace(p, str(racine) + p)
            script.write_text(texte, encoding="utf-8")
        # La bibliothèque bleu/vert prend le verrou mémoire de la box sous /run/lock/ :
        # redirigé vers le /var/lock/ de la racine jetable (le /run/ du banc doit rester
        # vide après la porte), pour que le banc ne crée rien sur la machine qui le joue.
        lib = self.tag / "deploy" / "oto-mcp-bluegreen.sh"
        lib.write_text(lib.read_text(encoding="utf-8").replace("/run/lock/", f"{racine}/var/lock/")
                       .replace("/etc/systemd/", f"{racine}/etc/systemd/"), encoding="utf-8")
        self.bin = racine / "banc-bin"
        self.bin.mkdir()
        for nom, corps in DOUBLURES.items():
            f = self.bin / nom
            f.write_text('#!/bin/bash\necho "' + nom + ' $*" >> "$BANC_TRACE"\n' + corps + "\n")
            f.chmod(0o755)
        (racine / "etc/caddy").mkdir(parents=True)
        (racine / "etc/exemple").mkdir(parents=True, mode=0o700)
        self.cle = racine / "etc/exemple/scw.key"
        self.cle.write_text("cle\n")
        self.cle.chmod(0o600)
        (racine / "etc/systemd/system").mkdir(parents=True)
        (racine / "var/lock").mkdir(parents=True)
        self.caddyfile(avec_import=True)

    def caddyfile(self, avec_import: bool) -> None:
        lignes = ["# Caddyfile du banc"]
        if avec_import:
            lignes += [f"import {self.racine}/etc/caddy/upstream-exemple-{r}.conf"
                       for r in ("preprod", "prod")]
        (self.racine / "etc/caddy/Caddyfile").write_text("\n".join(lignes) + "\n")

    def lancer(self, script: str, *args: str, declaration: pathlib.Path = DECLARATION,
               **env: str) -> subprocess.CompletedProcess:
        environnement = {"PATH": f"{self.bin}:/usr/bin:/bin", "BANC_TRACE": str(self.trace),
                         "BANC_RACINE": str(self.racine), "LANG": "C.UTF-8",
                         "OTO_CIBLE_DEPOT": TRONC, "BANC_TAG": str(self.tag),
                         "BANC_SHA": SHA, **env}
        return subprocess.run(["/bin/bash", str(self.tag / "deploy" / "cible" / script),
                               str(declaration), *args],
                              env=environnement, capture_output=True, text=True, timeout=60)

    def porte(self, commande: str, entree: str | None = None, **env: str
              ) -> subprocess.CompletedProcess:
        """La porte telle que sshd l'appelle : UN argument, la déclaration sur stdin."""
        (self.racine / "run").mkdir(exist_ok=True)
        environnement = {"PATH": f"{self.bin}:/usr/bin:/bin", "BANC_TRACE": str(self.trace),
                         "BANC_RACINE": str(self.racine), "LANG": "C.UTF-8",
                         "BANC_TAG": str(self.tag), "BANC_SHA": SHA, **env}
        return subprocess.run(["/bin/bash", str(self.tag / "deploy" / "cible" / "porte.sh"),
                               commande],
                              input=DECLARATION.read_text() if entree is None else entree,
                              env=environnement, capture_output=True, text=True, timeout=60)

    def commandes(self) -> list[str]:
        return self.trace.read_text().replace(str(self.racine), "").splitlines()

    def lire(self, chemin: str) -> str:
        return (self.racine / chemin.lstrip("/")).read_text(encoding="utf-8")

    def mode(self, chemin: str) -> str:
        return oct(stat.S_IMODE(os.stat(self.racine / chemin.lstrip("/")).st_mode))
