"""Banc des GESTES du déploiement bleu/vert de NOTRE box (#967).

Ce que ce banc prouve : rendre la bibliothèque bleu/vert générique ne change RIEN à ce
que notre déploiement (`deploy/oto-backend.sh`, la production) fait sur la machine. Il
rejoue chaque scénario réel — bascule dans les deux sens, retour arrière, et
les chemins d'échec (couleur morte au démarrage, `caddy validate` qui refuse, trafic
public en échec, certificat pas encore prêt puis jamais prêt, lanceur figé sur un
chemin) — dans une racine jetable, avec des
doublures qui JOURNALISENT chaque commande au lieu de l'exécuter, puis compare la
trace à une référence enregistrée depuis les scripts d'avant.

Retrait de la préproduction (19/11/2026) : le tronc ne déploie plus, le wrapper de
préproduction `oto-backend-canari.sh` et ses quatre scénarios `canari-*` sont retirés ;
aucun geste de production n'a bougé.

Lot 5 (30/09/2026) : nos deux wrappers déclarent `BG_LANCEUR=versionne`, et les
références de leurs scénarios ont été régénérées — seule la propagation du lanceur
(`cp -a start-encrypted.sh` + `chmod`) a disparu des gestes. Le mode historique
`propage`, gardé jusqu'au lot 5b pour le retour arrière, est rejoué par les scénarios
`prod-lanceur-propage` et `prod-lanceur-fige`, qui réécrivent le wrapper dans ce mode.

oto-backend#932 : l'installation passe par le verrou. Les deux lignes `[pip] … install -e .`
et `… --force-reinstall oto-core…`, et le log « oto-core requis par le manifeste »,
sont remplacés par la ligne `uv sync --frozen --quiet` (doublure `uv`) et le log
« installé par le verrou : uv.lock <sha12> » ; aucun autre geste n'a bougé. Le scénario
`prod-tag-sans-verrou` rejoue un tag antérieur au verrou : refus nommé, rien d'installé.

Vidange sans coupure (19/11/2026) : une montée ne coupe plus une vidange en cours, elle
l'ATTEND (`systemctl is-active --quiet <vidange>`, au lieu de `systemctl stop` de la
vidange) — `prod-montee-pendant-vidange`, et `prod-vidange-sans-fin` pour la borne ;
une couleur qui a servi avant une rebascule est VIDÉE, plus arrêtée net
(`prod-public-ko-rebascule`) ; le plafond passe de 120 à 240 s.

Bac à sable des fonctions (#1202) : après `uv sync`, `bg_install` pose le bac à sable
dans l'arbre de la couleur (`.venv/bin/python scripts/installer_bac_a_sable.py
<arbre>/.bac-a-sable`, doublure `PYTHON_DU_VENV`) ; chaque scénario qui installe gagne
cet appel et le log « bac à sable posé », et l'état final les deux installateurs. Deux
scénarios neufs : `prod-bac-a-sable-ko` (la pose échoue : rien ne démarre, l'ancienne
couleur reste) et `prod-tag-sans-bac-a-sable` (un tag sans installateur : les gestes
d'avant, à l'identique).

Retrait de la façade d'enregistrement (inscription des clients MCP par CIMD, chez Logto) :
la santé lit `/.well-known/oauth-protected-resource`, que le serveur monte sans
interrupteur, au lieu de la métadonnée d'autorisation que seule la façade servait. Les
références n'ont changé que de ce chemin, dans le `curl` local et dans `BG_PUBLIC`.

Le Python des couleurs (`BG_PYTHON`, 24/11/2026) : notre wrapper le déclare. Les scénarios
d'avant le rejouent SANS (la ligne `BG_PYTHON=` est retirée du wrapper du banc) : leurs
références n'ont pas bougé d'un octet, c'est la preuve qu'une bibliothèque qui ne le reçoit
pas fait les gestes d'avant. Les scénarios `prod-python-*` le gardent (variante
`BANC_BG_PYTHON`) : l'interpréteur y est une doublure qui rend `BANC_BG_PYTHON_VERSION`
(défaut 3.12.14), le venv de chaque couleur rend `BANC_VENV_VERSION` (défaut 3.10.12), un
`uv venv` en pose un qui rend `BANC_UV_VENV_VERSION` (défaut 3.12.14) ; leur trace finit par
la version du venv de chaque couleur (`### venvs`).

Le trousseau déclaré ailleurs (31/12/2026) : avant de démarrer une couleur, la montée lit son
unité et ses fichiers d'environnement (`systemctl cat`, `systemctl show -p EnvironmentFiles`) ;
chaque scénario qui installe gagne ces deux lectures, aucun autre geste n'a bougé.

La trace contient : chaque commande externe et ses arguments, dans l'ordre ; ce que
le script écrit sur sa sortie ; son code de sortie ; et l'état final des fichiers
qu'il écrit (amont Caddy, pointeur de couleur, coordonnée de version, unités posées).
Deux traces égales = les mêmes gestes, au caractère près.

Les chemins absolus des scripts (`/opt/`, `/etc/`, `/var/lock/`, `/run/lock/`) sont réécrits vers
la racine jetable AVANT exécution, puis la racine est retirée de la trace : les
chemins y apparaissent donc tels qu'ils sont sur la box.

Régénérer la référence (seulement quand un geste de notre box DOIT changer — c'est
alors une décision, qui se relit dans le diff des fichiers de référence) :

    python tests/deploy/_banc_bleu_vert.py --ecrire <dossier deploy/ de référence>
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ICI = pathlib.Path(__file__).resolve().parent
REFERENCES = ICI / "gestes_bleu_vert"
DEPLOY_DU_DEPOT = ICI.parents[1] / "deploy"

SHA = "0123456789abcdef0123456789abcdef01234567"
TAG = "v1.2.3"

# Scripts de notre box, sources de la réécriture de chemins.
SCRIPTS = ("oto-mcp-bluegreen.sh", "oto-backend.sh", "oto-mcp-drain.sh")

# nom -> (script, argument, environnement (prod), couleur active, variantes)
SCENARIOS: dict[str, tuple[str, list[str], str, str, dict[str, str]]] = {
    "prod-bleu-vers-vert": ("oto-backend.sh", [TAG], "prod", "blue", {}),
    "prod-vert-vers-bleu": ("oto-backend.sh", [TAG], "prod", "green", {}),
    "prod-retour-arriere": ("oto-backend.sh", ["--rollback"], "prod", "green", {}),
    "prod-sans-argument": ("oto-backend.sh", [], "prod", "blue", {}),
    "prod-public-ko-rebascule": ("oto-backend.sh", [TAG], "prod", "blue",
                                 {"BANC_PUBLIC_KO": "1"}),
    # Nom d'hôte neuf : Caddy obtient le certificat après le reload, le public ne
    # répond pas (000) aux deux premiers essais puis répond — la bascule tient.
    "prod-certificat-pas-pret": ("oto-backend.sh", [TAG], "prod", "blue",
                                 {"BANC_PUBLIC_SANS_REPONSE": "2"}),
    # Toujours aucune réponse au plafond : échec net, rebascule comme avant.
    "prod-certificat-jamais-pret": ("oto-backend.sh", [TAG], "prod", "blue",
                                    {"BANC_PUBLIC_SANS_REPONSE": "99"}),
    "prod-couleur-morte": ("oto-backend.sh", [TAG], "prod", "blue",
                           {"BANC_DEMARRAGE_KO": "1"}),
    "prod-caddy-refuse": ("oto-backend.sh", [TAG], "prod", "blue",
                          {"BANC_CADDY_KO": "1"}),
    "prod-lanceur-fige": ("oto-backend.sh", [TAG], "prod", "blue",
                          {"BANC_LANCEUR_PROPAGE": "1", "BANC_LANCEUR_FIGE": "1"}),
    "prod-tag-sans-maintenance": ("oto-backend.sh", [TAG], "prod", "blue",
                                  {"BANC_SANS_MAINTENANCE": "1"}),
    # Un tag antérieur à #932 ne porte pas de `uv.lock` : refusé, rien n'est installé.
    "prod-tag-sans-verrou": ("oto-backend.sh", [TAG], "prod", "blue",
                             {"BANC_SANS_VERROU": "1"}),
    # Le mode historique `BG_LANCEUR=propage` (retour arrière du lot 5, retiré au 5b) :
    # le lanceur hors git passe de la couleur en service à la nouvelle.
    "prod-lanceur-propage": ("oto-backend.sh", [TAG], "prod", "blue",
                             {"BANC_LANCEUR_PROPAGE": "1"}),
    # La pose du bac à sable des fonctions échoue (réseau, empreinte, contrôle) : la
    # couleur n'est pas démarrée, l'ancienne reste en service.
    "prod-bac-a-sable-ko": ("oto-backend.sh", [TAG], "prod", "blue",
                            {"BANC_BAC_A_SABLE_KO": "1"}),
    # Un tag antérieur à la pose du bac à sable ne porte pas son installateur : rien
    # n'est posé, l'installation continue comme avant.
    "prod-tag-sans-bac-a-sable": ("oto-backend.sh", [TAG], "prod", "blue",
                                  {"BANC_SANS_BAC_A_SABLE": "1"}),
    # Deux montées rapprochées : la vidange de la précédente tourne encore. La montée
    # attend qu'elle finisse, sans arrêter ni la vidange ni sa couleur, puis continue.
    "prod-montee-pendant-vidange": ("oto-backend.sh", [TAG], "prod", "blue",
                                    {"BANC_VIDANGE_EN_COURS": "3"}),
    # La vidange dure au-delà de sa plus longue vie possible : refus nommé, rien n'est
    # arrêté ni installé, la couleur en service n'a pas bougé.
    "prod-vidange-sans-fin": ("oto-backend.sh", [TAG], "prod", "blue",
                              {"BANC_VIDANGE_EN_COURS": "sans-fin"}),
    # --- Le Python des couleurs (BG_PYTHON déclaré, comme sur la box) ---
    # venv 3.10.12 de la couleur à installer : recréé sur BG_PYTHON, puis installé.
    "prod-python-venv-recree": ("oto-backend.sh", [TAG], "prod", "blue",
                                {"BANC_BG_PYTHON": "1"}),
    # venv déjà en 3.12.14 : gardé, rien n'est recréé.
    "prod-python-venv-garde": ("oto-backend.sh", [TAG], "prod", "blue",
                               {"BANC_BG_PYTHON": "1", "BANC_VENV_VERSION": "3.12.14"}),
    # `uv sync` échoue après la recréation : code ET venv d'avant remis, rien ne démarre.
    "prod-python-sync-ko": ("oto-backend.sh", [TAG], "prod", "blue",
                            {"BANC_BG_PYTHON": "1", "BANC_UV_SYNC_KO": "1",
                             "BANC_SHA_AVANT": "fedcba9876543210fedcba9876543210fedcba98"}),
    # `uv venv` échoue : l'ancien venv est remis, rien n'est installé.
    "prod-python-uv-venv-ko": ("oto-backend.sh", [TAG], "prod", "blue",
                               {"BANC_BG_PYTHON": "1", "BANC_UV_VENV_KO": "1"}),
    # Le venv obtenu ne rend pas le patch de BG_PYTHON : la garde refuse, pas de bascule.
    "prod-python-garde-refuse": ("oto-backend.sh", [TAG], "prod", "blue",
                                 {"BANC_BG_PYTHON": "1", "BANC_UV_VENV_VERSION": "3.12.13",
                                  "BANC_SHA_AVANT": "fedcba9876543210fedcba9876543210fedcba98"}),
    # BG_PYTHON ne s'exécute pas : refus avant toute installation.
    "prod-python-illisible": ("oto-backend.sh", [TAG], "prod", "blue",
                              {"BANC_BG_PYTHON": "1", "BANC_BG_PYTHON_ILLISIBLE": "1"}),
    # Le retour arrière ne lit pas BG_PYTHON : la couleur précédente repart sur son venv.
    "prod-python-retour-arriere": ("oto-backend.sh", ["--rollback"], "prod", "green",
                                   {"BANC_BG_PYTHON": "1"}),
    # --- Le rôle applicatif (docs/role-applicatif.md) ---
    # Régime posé (.env du service ET migration.env) : le schéma du tag est joué sous le
    # propriétaire, dans l'arbre installé, AVANT le démarrage de la couleur.
    "prod-role-applicatif": ("oto-backend.sh", [TAG], "prod", "blue",
                             {"BANC_REGIME": "applicatif"}),
    # Le rôle est déclaré au service mais migration.env manque : refus, rien ne démarre.
    "prod-role-sans-migration-env": ("oto-backend.sh", [TAG], "prod", "blue",
                                     {"BANC_REGIME": "sans-migration-env"}),
    # L'étape des migrations échoue : la couleur ne démarre pas, rien ne bascule.
    "prod-role-preparer-ko": ("oto-backend.sh", [TAG], "prod", "blue",
                              {"BANC_REGIME": "applicatif", "BANC_PREPARER_KO": "1"}),
    # migration.env n'est pas root:root 600 : refus, rien ne démarre.
    "prod-role-migration-env-ouvert": ("oto-backend.sh", [TAG], "prod", "blue",
                                       {"BANC_REGIME": "applicatif",
                                        "BANC_MIGRATION_ENV_DROITS": "root:root 644"}),
    # Le rôle déclaré au service n'est pas celui de migration.env : refus.
    "prod-role-differents": ("oto-backend.sh", [TAG], "prod", "blue",
                             {"BANC_REGIME": "roles-differents"}),
    # --- Le trousseau Key Manager (docs/connector-vault.md) : déclaré, l'unité doit donner
    # --- la clé d'API à la couleur, sinon refus avant l'étape des migrations.
    "prod-key-manager": ("oto-backend.sh", [TAG], "prod", "blue",
                         {"BANC_REGIME": "applicatif", "BANC_KEY_MANAGER": "pose"}),
    "prod-key-manager-sans-ligne": ("oto-backend.sh", [TAG], "prod", "blue",
                                    {"BANC_REGIME": "applicatif",
                                     "BANC_KEY_MANAGER": "sans-ligne"}),
    "prod-key-manager-cle-invalide": ("oto-backend.sh", [TAG], "prod", "blue",
                                      {"BANC_REGIME": "applicatif",
                                       "BANC_KEY_MANAGER": "cle-invalide"}),
    # Le trousseau posé dans l'environnement du service, hors de `OTO_SECRETS_OPTIONNELS`.
    "prod-trousseau-ailleurs": ("oto-backend.sh", [TAG], "prod", "blue",
                                {"BANC_REGIME": "applicatif",
                                 "BANC_TROUSSEAU_AILLEURS": "1"}),
    "vidange": ("oto-mcp-drain.sh", ["oto-mcp", "blue", "9103", "120"], "prod", "green", {}),
}

ARBRES = {"prod": "/opt/oto-mcp"}

# Doublures : chacune journalise `nom args…` dans $BANC_TRACE, puis se comporte comme
# le scénario le demande. Les commandes de fichiers (cp, chmod, install) s'exécutent
# réellement après journalisation : leur effet fait partie de l'état final comparé.
DOUBLURES = {
    # Une vidange (unité `*-drain-*`) est active aux BANC_VIDANGE_EN_COURS premières
    # questions (« sans-fin » : toujours), puis finie — par défaut, aucune ne tourne.
    "systemctl": r'''
case "$1 $3" in
  "is-active "*-drain-*)
    [ "${BANC_VIDANGE_EN_COURS:-0}" = sans-fin ] && exit 0
    [ "$(grep -c '^systemctl is-active --quiet .*-drain-' "$BANC_TRACE")" -le "${BANC_VIDANGE_EN_COURS:-0}" ] && exit 0
    exit 3 ;;
esac
case "$1" in
  # Une unité de couleur est active, sauf si son dernier geste dans la trace est un arrêt.
  is-active)
    [ -n "${BANC_DEMARRAGE_KO:-}" ] && exit 3
    case "$(grep -E "^systemctl (start|stop) $3\$" "$BANC_TRACE" | tail -n 1)" in
      "systemctl stop "*) exit 3 ;;
    esac
    exit 0 ;;
  cat) cat "$(dirname "$BANC_TRACE")/etc/systemd/system/${2%%@*}@.service.d/"*.conf ;;
  show) case "$3" in
      NeedDaemonReload) echo no ;;
      # Les fichiers de l'unité, relus avant une montée : le trousseau n'y a rien à faire.
      EnvironmentFiles) for f in opt/oto-mcp/.env etc/oto-mcp/lanceur-prod.env; do
        echo "$(dirname "$BANC_TRACE")/$f (ignore_errors=no)"; done ;;
      *) echo "Sun 2026-10-04 03:20:00 CEST" ;;
    esac ;;
esac
exit 0''',
    "curl": r'''
url=""; for a in "$@"; do case "$a" in http*) url="$a" ;; esac; done
case "$url" in
  *tls-check*) printf 404 ;;
  http://127.0.0.1:*) : ;;
  https://*)
    if [ -n "${BANC_PUBLIC_KO:-}" ]; then printf 503; exit 22; fi
    # Les BANC_PUBLIC_SANS_REPONSE premiers appels publics (celui-ci compris, déjà
    # journalisé) n'obtiennent aucune réponse HTTP : poignée TLS refusée, code 000.
    if [ "$(grep -c '^curl .*https://' "$BANC_TRACE")" -le "${BANC_PUBLIC_SANS_REPONSE:-0}" ]; then
      printf 000; exit 35
    fi
    printf 200 ;;
esac
exit 0''',
    # Avec BANC_SHA_AVANT, chaque arbre est à cette tête jusqu'à un `reset --hard` : vers un
    # sha, il y va ; vers un tag, il va à BANC_SHA. Sans : toujours BANC_SHA.
    "git": r'''
echo "  (dans $(pwd))" >> "$BANC_TRACE"
dossier=$(pwd); [ "$1" = -C ] && dossier=$2
etat="$BANC_ETAT/tete$(echo "$dossier" | tr / _)"
precedent=""
for a in "$@"; do
  case "$a" in
    --short) echo "${BANC_SHA:0:7}"; exit 0 ;;
    HEAD)
      if [ -n "${BANC_SHA_AVANT:-}" ]; then cat "$etat" 2>/dev/null || echo "$BANC_SHA_AVANT"
      else echo "$BANC_SHA"; fi
      exit 0 ;;
  esac
  if [ "$precedent" = --hard ]; then
    case "$a" in
      [0-9a-f]*[0-9a-f]) [ ${#a} = 40 ] && echo "$a" > "$etat" || echo "$BANC_SHA" > "$etat" ;;
      *) echo "$BANC_SHA" > "$etat" ;;
    esac
  fi
  precedent=$a
done
exit 0''',
    "caddy": r'''[ -n "${BANC_CADDY_KO:-}" ] && exit 1; exit 0''',
    # Comme le vrai `uv sync --frozen`, refuse un arbre sans verrou. `uv venv` pose, au
    # chemin donné en dernier, un venv dont l'interpréteur rend BANC_UV_VENV_VERSION.
    "uv": r'''
echo "  (dans $(pwd) ; UV_PYTHON_DOWNLOADS=${UV_PYTHON_DOWNLOADS-<absent>})" >> "$BANC_TRACE"
if [ "$1" = venv ]; then
  [ -n "${BANC_UV_VENV_KO:-}" ] && exit 1
  venv=${!#}
  /bin/mkdir -p "$venv/bin"
  /bin/cp "$BANC_ETAT/python-du-venv" "$venv/bin/python"
  echo "${BANC_UV_VENV_VERSION:-3.12.14}" > "$venv/bin/version-banc"
  exit 0
fi
[ -f uv.lock ] || { echo "uv : pas de uv.lock dans $(pwd)" >&2; exit 2; }
[ -n "${BANC_UV_SYNC_KO:-}" ] && exit 1
exit 0''',
    "ss": "exit 0",
    "systemd-run": r'''
case "$*" in *"base preparer"*) [ -n "${BANC_PREPARER_KO:-}" ] && exit 1 ;; esac
exit 0''',
    "journalctl": "exit 0",
    # Les droits de migration.env (root:root 600 attendu) : dictés par le banc, qui
    # n'écrit pas en root ; tout autre fichier, le vrai `stat`.
    "stat": r'''
case "$*" in *migration.env*) echo "${BANC_MIGRATION_ENV_DROITS:-root:root 600}"; exit 0 ;; esac
exec /usr/bin/stat "$@"''',
    "flock": "exit 0",
    "sleep": "exit 0",
    "date": r'''
case "$1" in
  -Is) echo "2026-09-29T12:00:00+02:00" ;;
  -u) echo "10:00:00Z" ;;
  *) echo "12:00:00" ;;
esac''',
    "cp": 'exec /bin/cp "$@"',
    "chmod": 'exec /bin/chmod "$@"',
    "install": 'exec /usr/bin/install "$@"',
}

# Le verrou du tag : lu par `uv sync`, et attesté dans la sortie par son empreinte.
VERROU_NOM = "uv.lock"
VERROU = "# uv.lock du banc\nversion = 1\n"

# Le témoin de relève (`BG_TEMOIN`), que tient tests/deploy/test_temoin_de_releve.py.
TEMOIN = ".oto-relevee"

# L'interpréteur du venv de la couleur : appelé par son chemin (jamais par le PATH),
# il est posé dans chaque arbre et journalise comme une doublure.
# `-c` (la lecture de sa version) : il rend celle de son venv (`bin/version-banc`).
PYTHON_DU_VENV = ('#!/bin/bash\necho "python $*" >> "$BANC_TRACE"\n'
                  'echo "  (dans $(pwd))" >> "$BANC_TRACE"\n'
                  '[ "$1" = -c ] && { cat "$(dirname "$0")/version-banc"; exit 0; }\n'
                  '[ -n "${BANC_BAC_A_SABLE_KO:-}" ] && exit 1\nexit 0\n')

# BG_PYTHON, tel que le wrapper le déclare (réécrit sous la racine comme tout /opt/).
BG_PYTHON = "/opt/oto-mcp-python/cpython-3.12.14-linux-x86_64-gnu/bin/python3.12"
PYTHON_DE_BG = ('#!/bin/bash\necho "python3.12 $*" >> "$BANC_TRACE"\n'
                '[ -n "${BANC_BG_PYTHON_ILLISIBLE:-}" ] && exit 1\n'
                'echo "${BANC_BG_PYTHON_VERSION:-3.12.14}"\n')

LANCEUR = '#!/bin/bash\nexec "$(cd "$(dirname "$0")" && pwd)/.venv/bin/oto-mcp"\n'
LANCEUR_FIGE = "#!/bin/bash\nexec /opt/oto-mcp-blue/.venv/bin/oto-mcp\n"

PYPROJECT = ('dependencies = [\n'
             '    "oto-core[anonymize] @ git+https://github.com/otomata-tech/oto-core.git@v9.9.9",\n'
             ']\n')


def _reecrire(texte: str, racine: str, variantes: dict[str, str] | None = None) -> str:
    for prefixe in ("/opt/", "/etc/", "/var/lock/", "/run/lock/"):
        texte = texte.replace(prefixe, racine + prefixe)
    if not (variantes or {}).get("BANC_BG_PYTHON"):
        texte = re.sub(r"(?m)^BG_PYTHON=.*\n", "", texte)
    if (variantes or {}).get("BANC_LANCEUR_PROPAGE"):
        texte = re.sub(r"(?m)^BG_LANCEUR=versionne$", "BG_LANCEUR=propage", texte)
    return texte


def _preparer(racine: pathlib.Path, deploy: pathlib.Path, env: str, active: str,
              variantes: dict[str, str]) -> pathlib.Path:
    r = str(racine)
    (racine / "opt/deploy").mkdir(parents=True)
    for nom in SCRIPTS:
        cible = racine / "opt/deploy" / nom
        cible.write_text(_reecrire((deploy / nom).read_text(encoding="utf-8"), r, variantes),
                         encoding="utf-8")
        cible.chmod(0o755)
    for d in ("etc/oto-mcp", "etc/caddy", "etc/systemd/system", "var/lock", "run/lock"):
        (racine / d).mkdir(parents=True)
    (racine / "etc/caddy/Caddyfile").write_text("# Caddyfile du banc\n")
    (racine / f"etc/oto-mcp/active-{env}").write_text(active + "\n")
    (racine / f"etc/caddy/upstream-oto-{env}.conf").write_text(
        "# amont d'avant la bascule\n")
    for couleur in ("blue", "green"):
        arbre = pathlib.Path(r + ARBRES[env] + "-" + couleur)
        (arbre / ".venv/bin").mkdir(parents=True)
        python = arbre / ".venv/bin/python"
        python.write_text(PYTHON_DU_VENV)
        python.chmod(0o755)
        (arbre / ".venv/bin/version-banc").write_text(
            variantes.get("BANC_VENV_VERSION", "3.10.12") + "\n")
        if not variantes.get("BANC_SANS_BAC_A_SABLE"):
            (arbre / "scripts").mkdir()
            (arbre / "scripts/installer_bac_a_sable.py").write_text("# installateur du tag\n")
        (arbre / "pyproject.toml").write_text(PYPROJECT)
        if not variantes.get("BANC_SANS_VERROU"):
            (arbre / VERROU_NOM).write_text(VERROU)
        (arbre / "deploy").mkdir()
        if variantes.get("BANC_LANCEUR_PROPAGE"):
            lanceur = arbre / "start-encrypted.sh"
            lanceur.write_text(LANCEUR_FIGE if variantes.get("BANC_LANCEUR_FIGE") else LANCEUR)
            lanceur.chmod(0o755)
        else:
            # Le lanceur est DANS le tag ; rien n'est propagé d'une couleur à l'autre.
            (arbre / "deploy" / "lanceur_secrets.py").write_text("# lanceur du tag\n")
        if not variantes.get("BANC_SANS_MAINTENANCE"):
            for u in ("oto-mcp-maintenance.service", "oto-mcp-maintenance.timer",
                      "oto-journal-archive.service", "oto-journal-archive.timer"):
                (arbre / "deploy" / u).write_text(f"# {u} de la couleur {couleur}\n")
    regime = variantes.get("BANC_REGIME")
    if regime:
        (racine / "opt/oto-mcp").mkdir(parents=True)
        (racine / "opt/oto-mcp/.env").write_text("OTO_MCP_APP_ROLE=oto_app\n")
        if regime in ("applicatif", "roles-differents"):
            (racine / "etc/oto-mcp/migration.env").write_text(
                f"OTO_MCP_APP_ROLE={'oto_app' if regime == 'applicatif' else 'autre_role'}\n"
                "OTO_MCP_MIGRATION_DATABASE_URL=postgresql://proprietaire@base/oto\n")
    key_manager = variantes.get("BANC_KEY_MANAGER")
    if key_manager:
        (racine / "etc/oto-mcp/lanceur-prod.env").write_text(
            'OTO_SECRETS_OPTIONNELS="MISTRAL_API_KEY OTO_MCP_TROUSSEAU"\n')
        cle = racine / "etc/oto-mcp/scw-kms.key"
        cle.write_text("00000000-1111-4222-8333-444444444444\n"
                       * (2 if key_manager == "cle-invalide" else 1))
        cle.chmod(0o600)
        complement = racine / "etc/systemd/system/oto-mcp@.service.d/scw-kms.conf"
        complement.parent.mkdir()
        complement.write_text("[Service]\n" + (
            "" if key_manager == "sans-ligne" else f"LoadCredential=scw-kms:{cle}\n"))
    if variantes.get("BANC_TROUSSEAU_AILLEURS"):
        with (racine / "opt/oto-mcp/.env").open("a") as f:
            f.write("OTO_MCP_TROUSSEAU='valeur-de-banc'\n")
    if variantes.get("BANC_BG_PYTHON"):
        bg_python = pathlib.Path(r + BG_PYTHON)
        bg_python.parent.mkdir(parents=True)
        bg_python.write_text(PYTHON_DE_BG)
        bg_python.chmod(0o755)
    doublures = racine / "banc-bin"
    doublures.mkdir()
    (doublures / "etat").mkdir()
    (doublures / "etat/python-du-venv").write_text(PYTHON_DU_VENV)
    (doublures / "etat/python-du-venv").chmod(0o755)
    for nom, corps in DOUBLURES.items():
        f = doublures / nom
        f.write_text('#!/bin/bash\necho "' + nom + ' $*" >> "$BANC_TRACE"\n' + corps + "\n")
        f.chmod(0o755)
    return doublures


def _etat(racine: pathlib.Path) -> list[str]:
    lignes = []
    # Le verrou est une ENTRÉE du tag que le script ne fait que lire : son empreinte
    # est déjà dans la sortie (« installé par le verrou : uv.lock <sha12> »). Le témoin de
    # relève se lit à part (`_releves`).
    for rel in sorted(p.relative_to(racine).as_posix() for p in racine.rglob("*")
                      if p.is_file() and not p.relative_to(racine).as_posix()
                      .startswith(("banc-bin/", "opt/deploy/", "opt/oto-mcp-python/", "trace"))
                      and "/.venv/" not in "/" + p.relative_to(racine).as_posix()
                      and p.name not in (VERROU_NOM, TEMOIN)):
        lignes.append(f"--- /{rel}")
        lignes.extend((racine / rel).read_text(encoding="utf-8").splitlines())
    return lignes


def _releves(racine: pathlib.Path, env: str) -> list[str]:
    """Les couleurs dont l'arbre porte le témoin de relève."""
    return [c for c in ("blue", "green")
            if pathlib.Path(f"{racine}{ARBRES[env]}-{c}", TEMOIN).exists()]


def _venvs(racine: pathlib.Path, env: str) -> list[str]:
    """La version que rend le venv de chaque couleur, et ce qui reste mis de côté."""
    lignes = []
    for couleur in ("blue", "green"):
        arbre = pathlib.Path(str(racine) + ARBRES[env] + "-" + couleur)
        version = arbre / ".venv/bin/version-banc"
        lignes.append(f"{couleur} : .venv "
                      + (version.read_text().strip() if version.exists() else "absent")
                      + (" ; .venv.avant-python présent"
                         if (arbre / ".venv.avant-python").exists() else ""))
    return lignes


def rejouer(deploy: pathlib.Path, scenario: str, *, releves: list[str] | None = None) -> str:
    """La trace du scénario. `releves` : une liste où noter les couleurs relevées à la fin ;
    ce qu'elle contient au départ désigne celles qui l'étaient déjà."""
    script, args, env, active, variantes = SCENARIOS[scenario]
    with tempfile.TemporaryDirectory(prefix="banc-bv-") as tmp:
        racine = pathlib.Path(tmp)
        doublures = _preparer(racine, deploy, env, active, variantes)
        for couleur in releves or ():
            pathlib.Path(f"{racine}{ARBRES[env]}-{couleur}", TEMOIN).write_text("relevée\n")
        trace = racine / "trace"
        trace.write_text("")
        environnement = {
            "PATH": f"{doublures}:/usr/bin:/bin",
            "BANC_TRACE": str(trace),
            "BANC_SHA": SHA,
            "BANC_ETAT": str(doublures / "etat"),
            "LANG": "C.UTF-8",
            **variantes,
        }
        fini = subprocess.run(["/bin/bash", str(racine / "opt/deploy" / script), *args],
                              env=environnement, cwd=str(racine),
                              capture_output=True, text=True, timeout=60)
        sortie = [f"### scénario {scenario} : {script} {' '.join(args)}",
                  f"### code de sortie : {fini.returncode}",
                  "### commandes", *trace.read_text().splitlines(),
                  "### sortie", *fini.stdout.splitlines(),
                  "### erreurs", *fini.stderr.splitlines(),
                  "### état final", *_etat(racine)]
        if variantes.get("BANC_BG_PYTHON"):
            sortie += ["### venvs", *_venvs(racine, env)]
        if releves is not None:
            releves[:] = _releves(racine, env)
        texte = "\n".join(sortie).replace(str(racine), "") + "\n"
    # Les durées mesurées (`SECONDS`) dépendent de la machine ; rien d'autre ne varie.
    return re.sub(r"(?<=en )\d+s\b|(?<=démarrage )\d+s\b|(?<=après )\d+s\b", "Ns", texte)


def reference(scenario: str) -> str:
    return (REFERENCES / f"{scenario}.txt").read_text(encoding="utf-8")


def _ecrire(deploy: pathlib.Path) -> None:
    if REFERENCES.exists():
        shutil.rmtree(REFERENCES)
    REFERENCES.mkdir()
    for scenario in SCENARIOS:
        (REFERENCES / f"{scenario}.txt").write_text(rejouer(deploy, scenario),
                                                     encoding="utf-8")
    print(f"{len(SCENARIOS)} références écrites depuis {deploy}")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--ecrire":
        sys.exit("usage : _banc_bleu_vert.py --ecrire <dossier deploy/>")
    _ecrire(pathlib.Path(sys.argv[2]).resolve())
