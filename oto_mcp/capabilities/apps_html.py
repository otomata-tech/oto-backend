"""Ce que le HTML d'une app demande et que son manifeste ne lui ouvre pas.

Une app ouverte trie, filtre, regroupe et mesure sur les seuls champs que son
manifeste déclare (`apps_appel.py`, et le pont du front avant lui) : le reste est
refusé À L'OUVERTURE — « An app can only sort on a field it declares. » —, et une
écriture hors de `set` / `add` l'est au clic, devant
le premier lecteur, quand l'agent qui l'a écrite est parti. On lit donc le HTML À
L'ÉCRITURE (`create`, `update`, `patch`, `restore`, `validate`) et on rend ces écarts en
`warnings` à qui écrit, pour qu'il les corrige tout de suite.

**Des avertissements, jamais un refus** : c'est une lecture du texte, pas une
exécution. Seuls les appels écrits en clair se lisent — `oto.rows("leads",
{orderBy: "score"})`, le pont pouvant porter un autre nom (`const T = window.oto`) — ou celui
sous lequel le produit de l'org sert la plateforme (`ponts`, donné par l'appelant) ;
un nom de table ou des options passés par variable échappent
à la lecture (l'appel les jugera). Un `orderBy` / `groupBy` écrit hors d'un tel
appel (une fonction d'aide qui reçoit ses options) est jugé contre TOUS les
tableaux déclarés : il n'avertit que si aucun ne le lit.

Mêmes règles que l'appel (`apps_manifeste.lisible`) : un champ déclaré, ou l'élément d'une liste par sa
colonne (`tags[]`, `contacts[].role`) ; sans liste de champs, tout ; `_created_at`
et `_updated_at` en plus pour trier et filtrer ; la recherche (`q`) seulement sans
liste de champs.

**Les écritures** (`set`, `update`, `add`, `upsert`), par les règles du geste
(`apps_appel._geste`, `_upsert`, `_valeur_permise`) : le champ dans `set` (`add` pour un
ajout, les deux pour un `upsert`), la valeur littérale parmi celles de `set`. Un champ que
le périmètre de lignes d'un rôle impose passe à l'ajout. La clé d'un `upsert` se lit sur le
schéma vivant, jamais ici : UN champ d'`add` hors de `set` peut être elle, on ne dit rien ;
deux, l'un des deux est refusé à coup sûr.

**Borné** : le HTML fait jusqu'à 5 000 000 de caractères (`apps.MAX_HTML`), écrit par
un agent ; la lecture reste linéaire (~0,5 s à cette taille, ~0,1 s à un million). On examine au plus
`MAX_APPELS` appels (et autant de tris libres), les arguments d'un appel au plus sur
`MAX_ARGS` caractères (au-delà, non jugé), et une balise `<script` sans `>` s'arrête
au prochain `<` : aucune lecture ne repart du début pour chaque occurrence.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from typing import Iterable, Optional

from ._types import AuthzDenied
from .apps_manifeste import DATES, TYPES_LIBRES, lisible
from .apps_roles import champs_de_perimetre

# Au-delà, on s'arrête : un agent n'a pas besoin de cent fois la même phrase.
MAX_WARNINGS = 20
# Le coût de la lecture, borné quel que soit le HTML : appels (et tris libres)
# examinés, caractères des arguments d'un appel, noms donnés au pont.
MAX_APPELS = 500
MAX_ARGS = 4000
MAX_ALIAS = 50

# Le pont, toujours sous ce nom, et la forme d'un autre (`ponts`).
PONT = "oto"
_IDENTIFIANT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_CHAINE = re.compile(r"""\s*(['"`])([^'"`\\$]*)\1\s*$""", re.S)
_LIBRE = re.compile(r"""\b(orderBy|groupBy)\s*:\s*(['"`])([^'"`\\$]+)\2""")
_CLE = re.compile(r"""^\s*(?:(['"`])([^'"`]+)\1|([A-Za-z_$][\w$]*))\s*(?::|$)""", re.S)
# `[^<>]*` et non `[^>]*` : un `<script` sans `>` s'arrête au prochain `<` au lieu de
# parcourir tout le reste du texte, une fois par occurrence.
_SCRIPT = re.compile(r"(<script\b[^<>]*>)(.*?)(</script\s*>|$)", re.S | re.I)

# Les écritures, et leur nombre d'arguments. Un pont renommé (`const s = oto`) partage
# souvent son nom avec un `Set` ou une `Map` d'une autre fonction (`s.add(x)`,
# `s.set(k, v)`) : sous un nom qui n'est pas celui du pont, seul l'appel complet est jugé.
_ECRITURES = {"set": 4, "update": 3, "add": 2, "upsert": 2}
_NOMBRE = re.compile(r"-?\d+(\.\d+)?")
_MOTS = {"true": True, "false": False, "null": None}
# Une expression régulière dans les arguments (`v.replace(/'/g, "")`) : sa guillemet
# ouvrirait une chaîne qui n'existe pas. Écriture non jugée.
_REGEX = re.compile(r"[(,=:\[!&|?{;+]\s*/(?![/*])")


def _blanc(texte: str) -> str:
    """Le même texte en blanc, retours à la ligne gardés : les lignes ne bougent pas."""
    return re.sub(r"[^\n]", " ", texte)


def _code(html: str) -> str:
    """Le JavaScript de `html`, à la même place : hors des `<script>` et dans les
    commentaires, du blanc. Une apostrophe du texte de la page (« don't ») n'ouvre
    ainsi aucune chaîne, et un `)` commenté ne ferme rien. Sans `<script>`, tout est
    du code."""
    if _SCRIPT.search(html):
        morceaux, fin = [], 0
        for m in _SCRIPT.finditer(html):
            morceaux += [_blanc(html[fin:m.start(2)]), m.group(2)]
            fin = m.end(2)
        html = "".join(morceaux) + _blanc(html[fin:])
    out, i, n = [], 0, len(html)
    while i < n:
        c = html[i]
        if c in "'\"`":
            j = i + 1
            # Une chaîne '…' ou "…" s'arrête à la ligne (une regex /'/ ne mange pas la
            # suite) ; un gabarit `…` court sur plusieurs.
            while j < n and html[j] != c and (html[j] != "\n" or c == "`"):
                j += 2 if html[j] == "\\" else 1
            out.append(html[i:j + 1])
            i = j + 1
        elif html.startswith("//", i):
            j = html.find("\n", i)
            j = n if j < 0 else j
            out.append(_blanc(html[i:j]))
            i = j
        elif html.startswith("/*", i):
            j = html.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(_blanc(html[i:j]))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _fin(src: str, i: int, ferme: str) -> int:
    """L'indice juste après le `ferme` qui équilibre l'ouvrant en `src[i]`, en
    sautant les chaînes ; -1 si le texte s'arrête avant."""
    prof, n = 0, len(src)
    while i < n:
        c = src[i]
        if c in "'\"`":
            i += 1
            while i < n and src[i] != c:
                i += 2 if src[i] == "\\" else 1
        elif c in "([{":
            prof += 1
        elif c in ")]}":
            prof -= 1
            if prof == 0:
                return i + 1 if c == ferme else -1
        i += 1
    return -1


def _morceaux(src: str) -> list[str]:
    """Les morceaux de `src` séparés par les virgules de premier niveau."""
    out, prof, debut, i, n = [], 0, 0, 0, len(src)
    while i < n:
        c = src[i]
        if c in "'\"`":
            i += 1
            while i < n and src[i] != c:
                i += 2 if src[i] == "\\" else 1
        elif c in "([{":
            prof += 1
        elif c in ")]}":
            prof -= 1
        elif c == "," and prof == 0:
            out.append(src[debut:i])
            debut = i + 1
        i += 1
    out.append(src[debut:])
    return [m for m in out if m.strip()]


def _objet(src: str) -> Optional[dict[str, str]]:
    """Un littéral objet `{a: …, "b": …, c}` → {clé: texte de la valeur} ; None si
    `src` n'en est pas un (une variable, un appel)."""
    s = src.strip()
    if not s.startswith("{") or _fin(s, 0, "}") != len(s):
        return None
    out: dict[str, str] = {}
    for m in _morceaux(s[1:-1]):
        if m.strip().startswith("..."):
            continue
        k = _CLE.match(m)
        if k:
            cle = k.group(2) or k.group(3)
            out[cle] = m[m.find(":") + 1:] if ":" in m[k.start():k.end()] else cle
    return out


def _chaine(src: Optional[str]) -> Optional[str]:
    m = _CHAINE.match(src or "")
    return m.group(2) if m else None


def _litteral(src: str) -> tuple[bool, object]:
    """`(vrai, la valeur)` d'une chaîne, d'un nombre, d'un booléen ou de `null` écrits en
    clair ; `(faux, None)` pour tout le reste."""
    s = src.strip()
    texte = _chaine(s)
    if texte is not None:
        return True, texte
    if s in _MOTS:
        return True, _MOTS[s]
    if _NOMBRE.fullmatch(s):
        return True, float(s) if "." in s else int(s)
    return False, None


def _ecriture(quoi: str, alias: str, t: dict, args: list[str], imposes: set) -> list[str]:
    """Ce que l'appel `oto.<quoi>("<alias>", …)` se verrait refuser."""
    from .apps_appel import _valeur_permise

    sets, cols = t.get("set") or {}, t.get("add") or []
    ou_set, ou_add = f"tables.{alias}.set", f"tables.{alias}.add"
    if any(a.strip().startswith("...") for a in args):
        return []
    # {champ: texte de la valeur} ; `sures` = aucune clé calculée ni `...` ne peut
    # remplacer une valeur lue.
    valeurs: dict[str, str] = {}
    sures = True
    if quoi == "set":
        champ = _chaine(args[2]) if len(args) > 2 else None
        if champ is not None:
            valeurs = {champ: args[3] if len(args) > 3 else ""}
    else:
        i = _ECRITURES[quoi] - 1
        brut = args[i].strip() if len(args) > i else ""
        valeurs = {k: v for k, v in (_objet(brut) or {}).items() if v.strip() != "undefined"}
        sures = not any(m.strip().startswith(("...", "[")) for m in _morceaux(brut[1:-1]))

    out: list[str] = []
    if quoi in ("add", "upsert"):
        hors = [k for k in valeurs if k not in cols and k not in imposes]
        if hors:
            out.append(f'oto.{quoi}("{alias}") fills {", ".join(hors)}, which {ou_add} doesn\'t '
                       f"declare (declared: {', '.join(cols) or 'none'}). Add them to {ou_add}.")
        if quoi == "add":
            return out          # un ajout ne juge pas ses valeurs contre `set`
        sans_set = [k for k in valeurs if k in cols and k not in imposes and not sets.get(k)]
        if len(sans_set) > 1:
            out.append(f'oto.upsert("{alias}") writes {", ".join(sans_set)}, which {ou_set} '
                       "doesn't declare: an upsert may change a row, so every field but the "
                       f"table's unique key must be in {ou_add} and in {ou_set}.")
        valeurs = {k: v for k, v in valeurs.items() if k in cols and k not in imposes}
    else:
        hors = [k for k in valeurs if not sets.get(k)]
        if hors:
            out.append(f'oto.{quoi}("{alias}") changes {", ".join(hors)}, which {ou_set} doesn\'t '
                       f"declare (declared: {', '.join(k for k in sets if sets[k]) or 'none'}). "
                       f"Add them to {ou_set} with their allowed values, or \"text\", "
                       "\"number\", \"boolean\" or \"date\".")
    for champ, brut in valeurs.items():
        permis = sets.get(champ)
        if not permis:
            continue
        if quoi == "set" and isinstance(permis, str) and permis in TYPES_LIBRES:
            out.append(f'oto.set("{alias}") writes "{champ}", a {permis} in {ou_set}: oto.set '
                       "only writes text. Use oto.update(table, rowId, {field: value}).")
            continue
        clair, valeur = _litteral(brut)
        if not (sures and clair):
            continue
        try:
            _valeur_permise(permis, champ, valeur)
        except AuthzDenied as e:
            attendu = (f"allowed: {', '.join(permis)}" if isinstance(permis, list)
                       else f"declared as {permis}")
            out.append(f'oto.{quoi}("{alias}"): {e.message} Fix the value or '
                       f"{ou_set}.{champ} ({attendu}).")
    return out


def avertissements(manifest: dict, html: Optional[str],
                   ponts: Iterable[str] = ()) -> list[str]:
    """Les écarts entre ce que `html` demande et ce que `manifest` (normalisé par
    `apps_manifeste.forme`, ou tel que rangé) déclare. Vide = rien vu. `ponts` : les
    noms du pont en plus d'`oto` ; ce qui n'est pas un identifiant est ignoré."""
    if not html:
        return []
    html = _code(html)
    tables: dict[str, dict] = manifest.get("tables") or {}
    out: list[str] = []
    lus: list[tuple[int, int]] = []
    sauts = [m.start() for m in re.finditer("\n", html)]

    def ligne(i: int) -> int:
        return bisect_right(sauts, i) + 1

    def dire(i: int, msg: str) -> None:
        phrase = f"Line {ligne(i)}: {msg}"
        if phrase not in out:
            out.append(phrase)

    def champs(alias: str) -> str:
        f = tables[alias].get("fields")
        return ", ".join(f) if f else "none"

    imposes = champs_de_perimetre(manifest)
    directs = {PONT, *(p for p in ponts if _IDENTIFIANT.fullmatch(p))}
    noms = set(directs)
    # `const T = window.oto` : le pont sous un nom choisi par la page.
    renomme = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:window\s*\.\s*)?(?:"
                         + "|".join(map(re.escape, sorted(directs))) + r")(?![\w$]|\s*\.)")
    for m in renomme.finditer(html):
        if len(noms) > MAX_ALIAS:
            break
        noms.add(m.group(1))
    appel = re.compile(r"(?<![\w$.])(?:window\s*\.\s*)?(" + "|".join(map(re.escape, sorted(noms)))
                       + r")\s*\.\s*(rows|aggregate|set|update|add|upsert)\s*\(")
    for k, m in enumerate(appel.finditer(html)):
        if k >= MAX_APPELS:
            break
        nom, quoi, ouvre = m.group(1), m.group(2), m.end() - 1
        # Les arguments sur `MAX_ARGS` caractères au plus : un `(` jamais fermé ne fait
        # pas relire le reste du texte à chaque appel.
        fenetre = html[ouvre:ouvre + MAX_ARGS]
        ferme = _fin(fenetre, 0, ")")
        if ferme < 0:
            continue
        ferme += ouvre
        args = _morceaux(html[ouvre + 1:ferme - 1])
        alias = _chaine(args[0]) if args else None
        if alias is None:
            continue
        if quoi in _ECRITURES and nom not in directs and len(args) != _ECRITURES[quoi]:
            continue
        if alias not in tables:
            dire(m.start(), f'oto.{quoi}("{alias}") names a table the manifest doesn\'t '
                            f"declare (declared: {', '.join(tables) or 'none'}): add it under "
                            "`tables`, or use one of those names.")
            continue
        t = tables[alias]
        if quoi in _ECRITURES:
            # Un champ écrit peut s'appeler `orderBy` : ce n'est pas un tri libre.
            lus.append((ouvre, ferme))
            if not _REGEX.search(html, ouvre, ferme):
                for msg in _ecriture(quoi, alias, t, args, imposes.get(alias, set())):
                    dire(m.start(), msg)
            if len(out) >= MAX_WARNINGS:
                return out[:MAX_WARNINGS]
            continue
        o = _objet(args[1]) if len(args) > 1 else None
        if o is None:
            continue
        lus.append((ouvre, ferme))
        avec = f"tables.{alias}.fields"
        if quoi == "rows":
            tri = _chaine(o.get("orderBy"))
            if tri is not None and tri not in DATES and not lisible(t, tri):
                dire(m.start(), f'sorts "{alias}" on "{tri}", which {avec} doesn\'t declare '
                                f"(declared: {champs(alias)}). Add \"{tri}\" to {avec}, or sort "
                                "on a declared field or on _created_at / _updated_at — "
                                "otherwise the app is refused when it opens.")
            if "q" in o and t.get("fields") is not None:
                dire(m.start(), f'searches "{alias}" (`q`), but search runs over every field: '
                                f"it needs {avec} left out. Drop `q`, or filter on declared "
                                "fields instead.")
        else:
            groupe = _chaine(o.get("groupBy"))
            if groupe is not None and not lisible(t, groupe):
                dire(m.start(), f'groups "{alias}" by "{groupe}", which {avec} doesn\'t '
                                f"declare (declared: {champs(alias)}). Add \"{groupe}\" to {avec}.")
            for metrique in _morceaux((o.get("metrics") or "").strip()[1:-1]):
                mo = _objet(metrique) or {}
                f = _chaine(mo.get("field"))
                if f is not None and not lisible(t, f):
                    dire(m.start(), f'measures "{f}" on "{alias}", which {avec} doesn\'t '
                                    f"declare (declared: {champs(alias)}). Add \"{f}\" to {avec}.")
        filtre = _objet(o["filter"]) if "filter" in o else None
        caches = [k for k in (filtre or {}) if k not in DATES and not lisible(t, k)]
        if caches:
            dire(m.start(), f'filters "{alias}" on {", ".join(caches)}, which {avec} doesn\'t '
                            f"declare (declared: {champs(alias)}). Add them to {avec}.")
        if len(out) >= MAX_WARNINGS:
            return out[:MAX_WARNINGS]

    # Un tri ou un regroupement écrit hors d'un appel lu : jugé contre tous les tableaux.
    # Au plus MAX_APPELS tris libres contre au plus MAX_APPELS appels lus (qui peuvent
    # s'emboîter) : le produit reste borné.
    for k, m in enumerate(_LIBRE.finditer(html)):
        if k >= MAX_APPELS:
            break
        if any(a < m.start() < b for a, b in lus):
            continue
        quoi, champ = m.group(1), m.group(3)
        if quoi == "orderBy" and champ in DATES:
            continue
        if tables and not any(lisible(t, champ) for t in tables.values()):
            dire(m.start(), f'{quoi}: "{champ}" isn\'t a declared field of any table in the '
                            "manifest: add it to the `fields` of the table this call reads"
                            + (", or sort on _created_at / _updated_at." if quoi == "orderBy"
                               else "."))
        if len(out) >= MAX_WARNINGS:
            break
    return out[:MAX_WARNINGS]
