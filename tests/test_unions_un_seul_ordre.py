"""The same union is written in ONE order across `oto_mcp`, so the served schemas do not depend on what ran first.

`typing` caches `Optional[...]` / `Union[...]` (`functools.lru_cache`, 128 entries), and two unions with the same
members compare and hash equal whatever their order: `Optional[list | dict]` returns the `Union[dict, list, None]`
built earlier by `Optional[Union[dict, list]]` if it is still in the cache. Pydantic then writes the `anyOf` in the
order of THAT object. On 01/12/2026 the input schema of `pennylane_invoice` (`Optional[list | dict]`) came out
object-first or array-first depending on whether a test had registered `nextmotion_catalogue`
(`Optional[Union[dict, list]]`) shortly before in the same process: the frozen surface went red on main, green on
the PR. In production (Python 3.10, where `get_type_hints` wraps every `= None` argument in `Optional`), the served
schema hung on the registration order and the cache size.

The guard: every annotation of `oto_mcp` that unions the same members lists them in the same order. The stock of
mixed orders found on 01/12/2026 (`_STOCK`) only shrinks.
"""
from __future__ import annotations

import ast
import asyncio
import collections
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts import surface_outils  # noqa: E402

PAQUET = pathlib.Path(__file__).resolve().parents[1] / "oto_mcp"

#: Member sets already written in several orders on 01/12/2026. Each one is a schema that may flip with the cache:
#: align its orders (a surface change, reviewed as such) and remove it from here.
_STOCK = {
    frozenset({"int", "str"}),
    frozenset({"list[str]", "str"}),
    frozenset({"bool", "float", "int", "str"}),
    frozenset({"dict", "str"}),
    frozenset({"dict", "list[str]"}),
}


def _membres(n: ast.expr) -> list[str]:
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr):
        return _membres(n.left) + _membres(n.right)
    if isinstance(n, ast.Subscript) and ast.unparse(n.value) in ("Union", "typing.Union"):
        elts = n.slice.elts if isinstance(n.slice, ast.Tuple) else [n.slice]
        return [m for e in elts for m in _membres(e)]
    if isinstance(n, ast.Subscript) and ast.unparse(n.value) in ("Optional", "typing.Optional"):
        return _membres(n.slice) + ["None"]
    return [ast.unparse(n)]


def _unions(annotation: ast.expr):
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        annotation = ast.parse(annotation.value, mode="eval").body
    for n in ast.walk(annotation):
        if isinstance(n, (ast.BinOp, ast.Subscript)):
            membres = tuple(m for m in _membres(n) if m != "None")
            if len(membres) > 1:
                yield membres


def _annotations(arbre: ast.AST):
    for n in ast.walk(arbre):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = n.args
            for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg):
                if arg is not None and arg.annotation is not None:
                    yield arg.annotation
            if n.returns is not None:
                yield n.returns
        elif isinstance(n, ast.AnnAssign):
            yield n.annotation


def _ordres_par_membres() -> dict[frozenset, set[tuple[tuple[str, ...], str]]]:
    vus = collections.defaultdict(set)
    for fichier in sorted(PAQUET.rglob("*.py")):
        arbre = ast.parse(fichier.read_text(encoding="utf-8"))
        for annotation in _annotations(arbre):
            for membres in _unions(annotation):
                vus[frozenset(membres)].add((membres, f"{fichier.relative_to(PAQUET.parent)}:{annotation.lineno}"))
    return vus


def test_une_union_s_ecrit_dans_un_seul_ordre():
    melanges = {k: v for k, v in _ordres_par_membres().items() if len({ordre for ordre, _ in v}) > 1}
    nouveaux = {k: sorted(v) for k, v in melanges.items() if k not in _STOCK}
    assert not nouveaux, (
        f"the same union written in several orders: its served schema depends on typing's cache — "
        f"write it in the order already used: {nouveaux}")
    resorbes = sorted(sorted(k) for k in _STOCK - set(melanges))
    assert not resorbes, f"aligned since 01/12/2026, remove from _STOCK: {resorbes}"


def test_la_garde_voit_un_ordre_melange():
    arbre = ast.parse("def f(a: Optional[Union[dict, list]] = None, b: Optional[list | dict] = None): ...")
    assert {m for ann in _annotations(arbre) for m in _unions(ann)} == {("dict", "list"), ("list", "dict")}


def test_pennylane_invoice_ne_depend_pas_de_nextmotion_catalogue():
    """The real path of the 01/12 failure: `nextmotion_catalogue` registered first, then `pennylane_invoice`."""
    from fastmcp import FastMCP
    from oto_mcp.tools import nextmotion_catalogue, pennylane

    nextmotion_catalogue.register(FastMCP("avant"))
    m = FastMCP("apres")
    pennylane.register(m)
    outil = asyncio.run(m.get_tool("pennylane_invoice"))
    attendu = next(ligne.split("\t")[2] for ligne in surface_outils.RELEVE.read_text(encoding="utf-8").splitlines()
                   if ligne.startswith("pennylane_invoice\t"))
    assert surface_outils.empreinte(outil.parameters) == attendu
