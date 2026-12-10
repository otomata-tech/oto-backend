"""La coupure du cœur (#1097) : le cœur ne pose plus aucun droit, oto-commerce les pose.

Depuis la bascule, le service de facturation (oto-commerce) pose SEUL les droits déclarés
(`org_entitlements`) par l'API de service. Ce fichier tient deux faces de la coupure :

1. **la réconciliation interne ne revient pas** — ni son module, ni un appel, ni son
   travail de maintenance ; seule l'API du commerce écrit les droits ;
2. **le code de facturation du cœur ne revient pas** (#1104) : ni module, ni capacité,
   ni route. Les refus `billing_moved` des gestes qui écriraient une clé du catalogue
   vivent avec leurs voisins (`test_option_compose.py`).
"""
from __future__ import annotations

import ast
import pathlib

import pytest

from oto_mcp import maintenance
from oto_mcp.capabilities.registry import CAPABILITIES

PKG = pathlib.Path(maintenance.__file__).parent
_NOMS_INTERDITS = {"reconcilier", "reconcilier_tout", "reconcilier_droits",
                   "billing_droits", "droits_voulus", "_reposer_droits"}


# ── 1. la réconciliation interne ne revient pas ──────────────────────────────

def _noms(arbre: ast.AST) -> set[str]:
    vus: set[str] = set()
    for n in ast.walk(arbre):
        if isinstance(n, ast.Name):
            vus.add(n.id)
        elif isinstance(n, ast.Attribute):
            vus.add(n.attr)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            vus.add(n.name)
        elif isinstance(n, ast.Import):
            vus |= {a.name.split(".")[-1] for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            vus.add((n.module or "").split(".")[-1])
            vus |= {a.name for a in n.names}
    return vus


def test_aucun_module_ne_reconcilie_les_droits():
    fautifs = {}
    for f in sorted(PKG.rglob("*.py")):
        lus = _noms(ast.parse(f.read_text(encoding="utf-8"))) & _NOMS_INTERDITS
        if lus:
            fautifs[str(f.relative_to(PKG))] = sorted(lus)
    assert not fautifs, (
        f"la réconciliation interne des droits revient : {fautifs}. Depuis la coupure "
        "du cœur (#1097), oto-commerce pose seul les droits déclarés, par l'API de "
        "service ; le cœur n'en écrit aucun.")
    assert not (PKG / "billing_droits.py").exists()


def test_le_garde_voit_un_import_tardif_et_un_appel():
    src = ("def f():\n    from . import billing_droits\n"
           "    billing_droits.reconcilier_tout()\n")
    assert {"billing_droits", "reconcilier_tout"} <= _noms(ast.parse(src))


# ── 1 bis. l'AXE : un seul écrivain des droits déclarés ──────────────────────
# Les noms bannis ci-dessus ne gardent que la FORME de l'ancien producteur. L'axe, c'est
# « qui écrit `org_entitlements` » : la pose et le retrait (`db/entitlements.grant` /
# `revoke`) ne s'appellent que depuis l'API de service d'oto-commerce, quel que soit le
# nom sous lequel le module est importé.

_ECRIVAIN_SEUL = "capabilities/service_commerce.py"
_MODULE_DES_DROITS = "oto_mcp.db.entitlements"
_ECRITURES = {"grant", "revoke"}


def _module_absolu(fichier: pathlib.Path, noeud: ast.ImportFrom) -> str:
    """Le module qu'un `from … import` désigne, relatif résolu depuis `fichier`."""
    if not noeud.level:
        return noeud.module or ""
    paquet = list(fichier.relative_to(PKG.parent).with_suffix("").parts[:-1])
    base = paquet[:len(paquet) - (noeud.level - 1)] if noeud.level > 1 else paquet
    return ".".join(base + ([noeud.module] if noeud.module else []))


def _ecritures_des_droits(fichier: pathlib.Path, arbre: ast.AST) -> list[str]:
    """Les appels à `grant` / `revoke` du module des droits dans ce fichier, quel que
    soit l'alias : `from ..db import entitlements as X` → `X.grant(…)` ;
    `from ..db.entitlements import grant as g` → `g(…)` ; `import
    oto_mcp.db.entitlements as X` ; et la forme longue `db.entitlements.grant(…)`."""
    alias_module: set[str] = set()
    alias_fonction: set[str] = set()
    for n in ast.walk(arbre):
        if isinstance(n, ast.ImportFrom):
            mod = _module_absolu(fichier, n)
            for a in n.names:
                if mod == _MODULE_DES_DROITS and a.name in _ECRITURES:
                    alias_fonction.add(a.asname or a.name)
                elif f"{mod}.{a.name}" == _MODULE_DES_DROITS:
                    alias_module.add(a.asname or a.name)
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.name == _MODULE_DES_DROITS and a.asname:
                    alias_module.add(a.asname)
    vus = []
    for n in ast.walk(arbre):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Name) and f.id in alias_fonction:
            vus.append(f"{f.id}() l.{n.lineno}")
        elif isinstance(f, ast.Attribute) and f.attr in _ECRITURES:
            porteur = f.value
            if isinstance(porteur, ast.Name) and porteur.id in alias_module:
                vus.append(f"{porteur.id}.{f.attr}() l.{n.lineno}")
            elif (isinstance(porteur, ast.Attribute) and porteur.attr == "entitlements"
                  and isinstance(porteur.value, ast.Name) and porteur.value.id == "db"):
                vus.append(f"db.entitlements.{f.attr}() l.{n.lineno}")
            elif (isinstance(porteur, ast.Attribute)
                  and ast.unparse(porteur) == _MODULE_DES_DROITS):
                vus.append(f"{_MODULE_DES_DROITS}.{f.attr}() l.{n.lineno}")
    return vus


def test_seule_l_api_du_commerce_ecrit_les_droits_declares():
    ecrivains = {}
    for f in sorted(PKG.rglob("*.py")):
        rel = str(f.relative_to(PKG))
        if rel == "db/entitlements.py":
            continue
        vus = _ecritures_des_droits(f, ast.parse(f.read_text(encoding="utf-8")))
        if vus:
            ecrivains[rel] = vus
    assert set(ecrivains) == {_ECRIVAIN_SEUL}, (
        f"écrivains de `org_entitlements` : {ecrivains}. Depuis la coupure du cœur "
        "(#1097), seule l'API de service d'oto-commerce pose ou retire un droit déclaré.")


@pytest.mark.parametrize("src", [
    "from ..db import entitlements as E\ndef f():\n    E.grant(1, 'unipile', 'trial', value=1)\n",
    "from ..db.entitlements import revoke as r\ndef f():\n    r(1, 'unipile', 'trial')\n",
    "import oto_mcp.db.entitlements as droits\ndef f():\n    droits.grant(1, 'x', 'y', value=1)\n",
    "from .. import db\ndef f():\n    db.entitlements.revoke(1, 'x', 'y')\n",
    "def f():\n    from ..db import entitlements\n    entitlements.grant(1, 'x', 'y', value=1)\n",
])
def test_le_garde_de_l_axe_voit_chaque_alias(src):
    fichier = PKG / "capabilities" / "exemple.py"
    assert _ecritures_des_droits(fichier, ast.parse(src)), src


def test_le_garde_de_l_axe_ne_confond_pas_un_autre_grant():
    fichier = PKG / "capabilities" / "exemple.py"
    src = ("from .. import ownership, credentials_store\n"
           "def f():\n    ownership.grant('t', 'r', 'user', 'u')\n"
           "    credentials_store.platform_grant('p', 'org:1')\n")
    assert _ecritures_des_droits(fichier, ast.parse(src)) == []


def test_plus_aucun_travail_de_maintenance_ne_realigne_les_droits():
    assert "droits" not in maintenance._TRAVAUX
    assert "droits" not in maintenance._ALL


# ── 2. le code de facturation ne revient pas (#1104) ─────────────────────────

def test_le_code_de_facturation_du_coeur_ne_revient_pas():
    """Retiré au lot 6 : ni module `billing*` au paquet (hors la lecture des tables
    figées, `db/billing.py`), ni capacité de facturation, ni route Mollie."""
    restes = {"db/billing.py", "db/schema/billing.py"}
    revenus = sorted(f.relative_to(PKG).as_posix() for f in PKG.rglob("billing*")
                     if "__pycache__" not in f.parts
                     and f.relative_to(PKG).as_posix() not in restes)
    assert not revenus, revenus
    cles = sorted(c.key for c in CAPABILITIES
                  if c.key.startswith(("billing.", "me.billing.", "admin.orgs.billing")))
    assert not cles, cles
    chemins = sorted(b.path for c in CAPABILITIES for b in c.rest_bindings()
                     if "/billing" in b.path and b.path != "/api/service/billing/export")
    assert not chemins, chemins
