"""Le JavaScript d'une app se COMPILE-t-il ? Lu à l'écriture, jamais exécuté.

Un `<script>` qui ne se compile pas (une accolade jamais fermée, une apostrophe dans une
chaîne) est jeté EN ENTIER par le navigateur : la page s'ouvre morte, devant le premier
lecteur, quand l'agent qui l'a écrite est parti. On le dit à qui écrit, dans `warnings`,
un avertissement par script, avec la ligne dans le HTML complet.

**Le juge est V8**, celui d'un navigateur : le `node` que `patchright` (dépendance du
service) livre dans sa roue. `vm.Script` / `vm.SourceTextModule` compilent et ne lancent
rien : le module n'est ni lié ni évalué. Une grammaire tree-sitter laisse passer ce qui
tue la page (`let a` déclaré deux fois, `await` hors module) ; les analyseurs en Python
pur refusent la syntaxe d'aujourd'hui.

**Avertir, jamais refuser, jamais faire échouer** : node absent, tué, trop lent, réponse
illisible, script trop gros, pile épuisée → aucun avertissement, et le journal le dit.

**Borné** : un processus À PART, tué à `DELAI_S`, sans environnement, sous `--permission`
(ni fichier, ni processus), tas et données plafonnés ; au plus `PLACES` à la fois par
serveur ; `MAX_SCRIPT` caractères par script, `MAX_TOTAL` par page, `MAX_BALISES` balises
lues. L'appelant attend dans un fil (`capabilities/_execution.py`), pas dans la boucle.

Ne sont jugés que les scripts que le navigateur lancerait : ni `src`, ni bloc de données
(JSON, import map, gabarit), ni `nomodule`, ni ceux d'un commentaire, d'un `<template>`,
d'un texte brut (`textarea`, `noscript`…) ou d'un SVG.
"""
from __future__ import annotations

import json
import logging
import re
import resource
import subprocess
import threading
from importlib.util import find_spec
from pathlib import Path
from typing import NamedTuple, Optional

from .apps_sections import (_FIN_COMMENTAIRE, _TYPES_JS, BRUTS, _balise, _bas, _fin_brut)

logger = logging.getLogger(__name__)

MAX_SCRIPT = 1_000_000
MAX_TOTAL = 2_000_000
MAX_SCRIPTS = 100
MAX_BALISES = 200_000
# Au-delà, une ligne dit combien il en reste : la borne commune (`apps_html.MAX_WARNINGS`)
# garde de la place pour les autres avertissements.
MAX_AVERTISSEMENTS = 8
MAX_RAISON = 160

DELAI_S = 3
ATTENTE_S = 1
PLACES = 2
TAS_MO = 256
DONNEES_MO = 1024
_places = threading.BoundedSemaphore(PLACES)

_SCRIPT = re.compile(r"<script[\t\n\f\r />]", re.I)
# Les fins de ligne que V8 compte ; le HTML, lui, se compte en `\n` (comme `apps_html`).
_LIGNE_JS = re.compile("\r\n|[\n\r\u2028\u2029]")

# `decorateErrorStack` (interne, d'où `--expose-internals`) pose « s:<ligne> » en tête de
# la pile d'une erreur de MODULE, que `vm.Script` pose déjà seul. S'il disparaît, la ligne
# manque et l'avertissement nomme celle de la balise. Une `RangeError` (pile épuisée) ou
# une regex trop grosse dépend de la machine : pas un verdict sur le code.
_JUGE = r"""
const vm = require('node:vm');
let orner = () => {};
try { orner = require('internal/util').decorateErrorStack; } catch {}
let lu = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (d) => { lu += d; });
process.stdin.on('end', () => {
  const out = JSON.parse(lu).map(({ code, module }) => {
    try {
      if (module) new vm.SourceTextModule(code, { identifier: 's' });
      else new vm.Script(code, { filename: 's' });
      return null;
    } catch (e) {
      const raison = String(e.message);
      if (e.name !== 'SyntaxError'
          || /(Regular expression too large|Stack overflow)$/i.test(raison)) return null;
      try { orner(e); } catch {}
      const m = /^s:(\d+)\n/.exec(e.stack);
      return [raison.slice(0, 1000), m ? Number(m[1]) : null];
    }
  });
  process.stdout.write(JSON.stringify(out));
});
"""


class _Script(NamedTuple):
    balise: int     # où commence `<script`
    debut: int      # où commence son code
    code: str
    module: bool


def _execute(attrs: list[tuple[str, str]]) -> Optional[str]:
    """`module` ou `classique` si le navigateur lance ce `<script>` en ligne, None sinon."""
    a = dict(reversed(attrs))       # le premier attribut d'un nom l'emporte
    if "src" in a:
        return None
    typ = _bas(a["type"]).strip("\t\n\f\r ") if "type" in a else None
    if typ is None and a.get("language"):
        typ = "text/" + _bas(a["language"])
    if typ == "module":
        return "module"
    return "classique" if (typ or "") in _TYPES_JS and "nomodule" not in a else None


def scripts(html: str) -> list[_Script]:
    """Les `<script>` en ligne que le navigateur lancerait, dans l'ordre, dans les bornes."""
    out: list[_Script] = []
    if not _SCRIPT.search(html):
        return out
    n, i, total = len(html), 0, 0
    inerte = {"template": 0, "svg": 0, "math": 0}
    for _ in range(MAX_BALISES):
        j = html.find("<", i)
        if j < 0 or j + 1 >= n or len(out) >= MAX_SCRIPTS:
            break
        if html.startswith("<!--", j):
            if html.startswith((">", "->"), j + 4):
                i = html.index(">", j) + 1
                continue
            m = _FIN_COMMENTAIRE.search(html, j + 4)
            if m is None:
                break
            i = m.end()
            continue
        fermante = html[j + 1] == "/"
        c = html[j + 1 + fermante:j + 2 + fermante]
        if not (c.isascii() and c.isalpha()):
            i = j + 1
            continue
        b = _balise(html, j, fermante)
        if b is None:
            break
        i, nom, attrs, auto = b
        if fermante:
            if inerte.get(nom):
                inerte[nom] -= 1
            continue
        etranger = inerte["svg"] or inerte["math"]
        if nom in inerte:
            inerte[nom] += not (auto and nom != "template")
        elif nom in BRUTS and not etranger:
            fin = _fin_brut(html, i, nom)
            fin = n if fin < 0 else fin
            genre = _execute(attrs) if nom == "script" and not inerte["template"] else None
            if genre and fin - i <= MAX_SCRIPT and total + fin - i <= MAX_TOTAL:
                total += fin - i
                out.append(_Script(j, i, html[i:fin], genre == "module"))
            i = fin
    return out


def _node() -> Path:
    """Le `node` de la roue `patchright`, sans importer le paquet."""
    spec = find_spec("patchright")
    if spec is None or not spec.submodule_search_locations:
        raise FileNotFoundError("patchright")
    return Path(spec.submodule_search_locations[0]) / "driver" / "node"


def _borner(pid: int) -> None:
    """Linux : mémoire, temps CPU et core du processus, que le tas de V8 ne couvre pas."""
    if not hasattr(resource, "prlimit"):
        return
    for quoi, borne in ((resource.RLIMIT_DATA, DONNEES_MO * 1024 * 1024),
                        (resource.RLIMIT_CPU, DELAI_S + 1), (resource.RLIMIT_CORE, 0)):
        resource.prlimit(pid, quoi, (borne, borne))


def _juger(lot: list[_Script]) -> list[Optional[list]]:
    """Pour chaque script : None, ou `[raison, ligne dans le script | None]`. Lève si le
    juge ne répond pas."""
    entree = json.dumps([{"code": s.code, "module": s.module} for s in lot]).encode()
    with subprocess.Popen(
            [str(_node()), f"--max-old-space-size={TAS_MO}", "--permission",
             "--expose-internals", "--experimental-vm-modules", "--no-warnings", "-e", _JUGE],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={}, cwd="/") as proc:
        try:
            _borner(proc.pid)
            sortie, _ = proc.communicate(entree, timeout=DELAI_S)
        finally:
            proc.kill()
    if proc.returncode != 0:
        raise RuntimeError(f"node a fini en {proc.returncode}")
    rendu = json.loads(sortie)
    if len(rendu) != len(lot):
        raise ValueError("réponse incomplète")
    return rendu


def _phrase(html: str, s: _Script, raison: str, ligne: Optional[int]) -> str:
    ouvre = html.count("\n", 0, s.balise) + 1
    if ligne is None:
        ou = ouvre
    else:
        pos = s.debut
        for k, m in enumerate(_LIGNE_JS.finditer(s.code), 2):
            if k > ligne:
                break
            pos = s.debut + m.end()
        ou = html.count("\n", 0, pos) + 1
    raison = " ".join(raison.split())
    if len(raison) > MAX_RAISON:
        raison = raison[:MAX_RAISON] + "…"
    if raison == "Unexpected end of input":
        raison += " (a bracket or a template string is never closed)"
    return (f"Line {ou}: the <script> opened on line {ouvre} has a JavaScript syntax error: "
            f"{raison}. The browser drops the whole script, so none of it runs: fix it "
            "before anyone opens the app.")


def avertissements(html: Optional[str]) -> list[str]:
    """Un avertissement par `<script>` en ligne qui ne se compile pas. Vide = rien vu, ou
    pas pu juger : ne lève jamais."""
    try:
        lot = scripts(html or "")
        if not lot:
            return []
        if not _places.acquire(timeout=ATTENTE_S):
            logger.warning("syntaxe du JavaScript d'une app non jugée : %d contrôles en cours",
                           PLACES)
            return []
        try:
            rendu = _juger(lot)
        finally:
            _places.release()
        out = [_phrase(html, s, *r) for s, r in zip(lot, rendu) if r]
    except Exception as e:
        # Le type seul : le message d'une erreur de lecture peut citer le code de l'app.
        logger.warning("syntaxe du JavaScript d'une app non jugée : %s", type(e).__name__)
        return []
    if len(out) > MAX_AVERTISSEMENTS:
        reste = len(out) - MAX_AVERTISSEMENTS
        out = [*out[:MAX_AVERTISSEMENTS],
               f"{reste} more <script> with a JavaScript syntax error: fix the ones above, "
               "then validate again."]
    return out
