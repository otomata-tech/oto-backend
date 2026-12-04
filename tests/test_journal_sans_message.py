"""Le texte d'un journal ne recopie pas le message d'une exception.

Le message d'une erreur peut porter ce qu'on ne journalise pas : une donnée lue, un
argument d'outil, une URL signée, un jeton. Dans un bloc `except … as e`, un appel de
journal ne nomme `e` que par son type (`journal_erreurs.type_de(e)`,
`type(e).__name__`), par un attribut qui ne porte pas de texte libre (un code, un
statut), ou par un assistant qui n'en garde que cela ; la trace (`exc_info`) porte le
reste, et `journal_erreurs` la rend sans message.
"""
from __future__ import annotations

import ast
import pathlib

RACINE = pathlib.Path(__file__).resolve().parent.parent / "oto_mcp"
NIVEAUX = {"debug", "info", "warning", "error", "exception", "critical", "log"}
#: Des attributs d'exception qui ne portent pas de texte libre.
ATTRIBUTS = {"code", "error", "status_code", "status", "errno", "returncode", "slug",
             "raison"}
#: Des assistants qui ne gardent de l'exception que son type ou son statut.
ASSISTANTS = {"type_de", "type", "_motif", "_cause"}


def _est_un_journal(appel: ast.Call) -> bool:
    f = appel.func
    if not (isinstance(f, ast.Attribute) and f.attr in NIVEAUX):
        return False
    cible = f.value
    nom = cible.id if isinstance(cible, ast.Name) else getattr(cible, "attr", "")
    return "log" in nom.lower()


def _admis(nom_: ast.Name, parents: dict) -> bool:
    p = parents[nom_]
    if isinstance(p, ast.Attribute):
        return p.attr in ATTRIBUTS
    if isinstance(p, ast.Call) and isinstance(p.func, ast.Name):
        if p.func.id in ASSISTANTS:
            return True
        if p.func.id == "getattr" and len(p.args) >= 2:
            cle = p.args[1]
            return isinstance(cle, ast.Constant) and cle.value in ATTRIBUTS
    return False


def _sites() -> list[str]:
    sites = []
    for chemin in sorted(RACINE.rglob("*.py")):
        arbre = ast.parse(chemin.read_text(encoding="utf-8"))
        parents = {e: n for n in ast.walk(arbre) for e in ast.iter_child_nodes(n)}
        for bloc in ast.walk(arbre):
            if not (isinstance(bloc, ast.ExceptHandler) and bloc.name):
                continue
            for appel in ast.walk(bloc):
                if not (isinstance(appel, ast.Call) and _est_un_journal(appel)):
                    continue
                for arg in appel.args:
                    for n in ast.walk(arg):
                        if isinstance(n, ast.Name) and n.id == bloc.name \
                                and not _admis(n, parents):
                            sites.append(f"{chemin.relative_to(RACINE.parent)}:{appel.lineno}")
    return sites


def test_aucun_journal_ne_recopie_le_message_d_une_exception():
    assert _sites() == [], (
        "écrire `type_de(e)` (oto_mcp.journal_erreurs) au lieu de l'exception, et "
        "laisser `exc_info` porter la trace")


def test_le_garde_fou_voit_les_formes_interdites(tmp_path, monkeypatch):
    """Sentinelle : le garde-fou refuse le nom nu, `str(e)`, une f-string et `e.args`,
    et admet le type, un code et `exc_info`."""
    paquet = tmp_path / "oto_mcp"
    paquet.mkdir()
    (paquet / "m.py").write_text(
        "def f():\n"
        "    try:\n        pass\n"
        "    except Exception as e:\n"
        "        logger.warning('a %s', e)\n"
        "        logger.warning('b %s', str(e))\n"
        "        logger.warning(f'c {e}')\n"
        "        logger.warning('d %s', e.args)\n"
        "        logger.warning('ok %s %s', type_de(e), e.code, exc_info=e)\n"
        "        logger.warning('ok %s', type(e).__name__)\n", encoding="utf-8")
    monkeypatch.setattr(__import__(__name__), "RACINE", paquet, raising=False)
    import sys
    monkeypatch.setattr(sys.modules[__name__], "RACINE", paquet)
    assert [s.split(":")[1] for s in _sites()] == ["5", "6", "7", "8"]
