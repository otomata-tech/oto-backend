"""Un outil qui lit un fichier par la bibliothèque passe `max_bytes`.

Les méthodes sont reconnues à leur SIGNATURE dans la bibliothèque installée (une méthode
publique qui prend `max_bytes`) : une méthode neuve est gardée dès qu'elle existe, sans
liste à tenir. Un nom porté aussi par un client qui n'a pas de `max_bytes` n'est écarté que
si le fichier est celui de ce client.

⚠️ Ne voit pas : un nom de méthode construit (`getattr`), ni une méthode de la bibliothèque
qui rend un fichier sans prendre `max_bytes`."""
from __future__ import annotations

import ast
import importlib.util
from collections import defaultdict
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]

#: Un nom trop courant pour désigner la méthode d'un client à lui seul : gardé dans les
#: seuls fichiers de ce client.
NOMS_COURANTS = {"call"}

#: Signatures qui prennent `max_bytes` sans rendre de fichier dans notre usage : l'appel
#: demande un lien (`url_only=True`), aucun octet n'arrive.
LIEN_SEUL = "url_only"


def _paquet(chemin: Path, racine: Path) -> str:
    """`payfit/_api/people.py` → `payfit` ; `google/drive/lib/x.py` → `google.drive`."""
    parties = chemin.relative_to(racine).parts
    return ".".join(parties[:2]) if parties[0] == "google" else parties[0].removesuffix(".py")


def methodes(racine: Path) -> tuple[dict, dict]:
    """`{méthode: {paquets}}` : celles qui prennent `max_bytes`, et celles qui n'en ont pas."""
    avec, sans = defaultdict(set), defaultdict(set)
    for f in racine.rglob("*.py"):
        for classe in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if not isinstance(classe, ast.ClassDef):
                continue
            for m in classe.body:
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and not m.name.startswith("_"):
                    noms = {a.arg for a in m.args.args + m.args.kwonlyargs}
                    (avec if "max_bytes" in noms else sans)[m.name].add(_paquet(f, racine))
    return avec, sans


def _du_paquet(stem: str, imports: set, paquet: str) -> bool:
    return stem.startswith(paquet.rsplit(".", 1)[-1]) or any(
        i == f"oto.tools.{paquet}" or i.startswith(f"oto.tools.{paquet}.") for i in imports)


def sans_limite(source: str, stem: str, avec: dict, sans: dict) -> list[str]:
    """Les méthodes de `avec` que `source` appelle, ou passe à un autre appel
    (`asyncio.to_thread(c.lire, …)`), sans `max_bytes=`."""
    arbre = ast.parse(source)
    imports = {n.module for n in ast.walk(arbre) if isinstance(n, ast.ImportFrom) and n.module}
    juges = {}
    for appel in (n for n in ast.walk(arbre) if isinstance(n, ast.Call)):
        cles = {k.arg for k in appel.keywords}
        for vise in [appel.func, *appel.args]:
            if isinstance(vise, ast.Attribute):
                juges[id(vise)] = bool(cles & {"max_bytes", LIEN_SEUL})
    trouves = []
    for n in ast.walk(arbre):
        if not isinstance(n, ast.Attribute) or n.attr not in avec or juges.get(id(n)):
            continue
        ailleurs = any(_du_paquet(stem, imports, p) for p in sans.get(n.attr, ()))
        ici = any(_du_paquet(stem, imports, p) for p in avec[n.attr])
        if ici or not (ailleurs or n.attr in NOMS_COURANTS):
            trouves.append(n.attr)
    return trouves


@pytest.fixture(scope="module")
def signatures():
    lieu = next(iter(importlib.util.find_spec("oto.tools").submodule_search_locations))
    return methodes(Path(lieu))


def test_les_signatures_de_la_bibliotheque_sont_lues(signatures):
    avec, _ = signatures
    assert {"get_file_bytes", "get_attachment", "download", "get_attachment_content",
            "create_speech", "create_music", "create_sound",
            "create_voice_design", "get_document_text"} <= set(avec)


def test_un_fichier_se_lit_avec_max_bytes(signatures):
    vus = [(f.relative_to(RACINE).as_posix(), nom)
           for f in sorted((RACINE / "oto_mcp").rglob("*.py"))
           for nom in sans_limite(f.read_text(encoding="utf-8"), f.stem, *signatures)]
    assert not vus, ("passe `max_bytes=`, une limite de `oto_mcp/fichier_borne.py`, dans "
                     "`sous_plafond`, qui traduit le refus")


AVEC, SANS = {"lire": {"acme"}, "piece": {"acme"}, "call": {"acme"}}, {"piece": {"autre"}}


@pytest.mark.parametrize("source,stem,attendu", [
    ("c.lire('f')", "x", ["lire"]),
    ("c.lire('f', max_bytes=5)", "x", []),
    ("run(lambda: c.lire('f'))", "x", ["lire"]),
    ("to_thread(c.lire, 'f')", "x", ["lire"]),
    ("to_thread(c.lire, 'f', max_bytes=5)", "x", []),
    ("f = c.lire", "x", ["lire"]),
    ("c.lire('f', url_only=True)", "x", []),
    ("c.piece('f')", "autre_outil", []),
    ("c.piece('f')", "acme_outil", ["piece"]),
    ("c.piece('f')", "inconnu", ["piece"]),
    ("c.call('f')", "x", []),
    ("c.call('f')", "acme_outil", ["call"]),
    ("from oto.tools.autre import C\nc.piece('f')", "x", []),
])
def test_la_garde_mord(source, stem, attendu):
    assert sans_limite(source, stem, AVEC, SANS) == attendu


def test_une_methode_neuve_est_reconnue_a_sa_signature(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "client.py").write_text(
        "class C:\n    def neuve(self, i, *, max_bytes=None): ...\n    def autre(self, i): ...\n")
    avec, sans = methodes(tmp_path)
    assert (dict(avec), dict(sans)) == ({"neuve": {"acme"}}, {"autre": {"acme"}})
