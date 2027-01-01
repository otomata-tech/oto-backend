"""`apps_js.avertissements` — le JavaScript d'une app se compile-t-il ?

Le vrai `node` de `patchright` juge (aucun double) : une montée de version qui le retire
ou change la forme de ses erreurs rougit ici, au lieu d'éteindre le contrôle sans bruit.
"""
import subprocess
import time

import pytest

from oto_mcp.capabilities import apps as A
from oto_mcp.capabilities import apps_js as J


def _page(code, attrs=""):
    return f"<!doctype html>\n<title>x</title>\n<script{attrs}>{code}</script>\n<p>fin</p>"


def test_le_node_de_patchright_est_la():
    assert J._node().is_file()


MODERNE = r"""
  class A { #x = 1; static { this.y = 2; } get z() { return this.#x ?? 0; } has(o) { return #x in o; } }
  const a = window.b?.c?.[0] ?? {}; let n = 1_000n; n ||= 2n;
  const r = /[/'"`]+(?<nom>x)/giu, v = /[\p{L}--[a-z]]/v;
  const t = `a${`b${[1].map((x) => `${x}`)}`}`;
  let i = n
  ++i
  if (t) /re['"]/.test(t);
  const s = "it's <b>fine</b> // not a comment";
"""


def test_syntaxe_moderne_rien_a_dire():
    assert J.avertissements(_page(MODERNE)) == []
    assert J.avertissements(_page(
        'import x from "./a.js"; const r = await fetch("/x"); for await (const y of x) {}'
        " export { r };", ' type="module"')) == []


def test_accolade_manquante_nomme_la_ligne_du_html_et_du_script():
    (w,) = J.avertissements(_page("\nfunction f() {\n  if (a) {\n}\nlet x = 1;"))
    assert w.startswith("Line 7: the <script> opened on line 3 ")
    assert "Unexpected end of input" in w


@pytest.mark.parametrize("attrs", ["", " type=module"])
@pytest.mark.parametrize("fin", ["\n", "\r\n"])
def test_la_ligne_est_celle_du_html(attrs, fin):
    code = fin.join(["", "let a = 1;", "let u = '\u2028';", "let b = 1 2;", "let c;"])
    (w,) = J.avertissements(_page(code, attrs))
    assert w.startswith("Line 6: ")


def test_sans_ligne_la_balise_est_nommee(monkeypatch):
    monkeypatch.setattr(J, "_juger", lambda lot: [["boom", None]])
    (w,) = J.avertissements(_page("\n\nx"))
    assert w.startswith("Line 3: ")


def test_module_et_classique_ne_se_jugent_pas_pareil():
    code = 'const r = await fetch("/x");'
    assert J.avertissements(_page(code, ' type="module"')) == []
    assert len(J.avertissements(_page(code))) == 1
    assert J.avertissements(_page("with (a) {}")) == []
    assert len(J.avertissements(_page("with (a) {}", " type=MODULE"))) == 1


@pytest.mark.parametrize("code", ["let a = 1; let a = 2;", "const a;", "let s = 'it's';",
                                  "let r = /(/;", "return 1", "let a = <div>x</div>;"])
def test_ce_qui_tue_la_page(code):
    assert len(J.avertissements(_page(code))) == 1


def test_un_avertissement_par_script_casse():
    w = J.avertissements(_page("foo(") + _page("let ok = 1;") + _page("let x = ;"))
    assert len(w) == 2


@pytest.mark.parametrize("html", [
    _page("{ ,", ' type="application/json"'),
    _page("{ ,", ' type="importmap"'),
    _page("{{#if}} <b>", ' type="text/template"'),
    _page("a: number", ' type="text/typescript"'),
    _page("foo(", ' src="/x.js"'),
    _page("foo(", " nomodule"),
    f"<!-- {_page('foo(')} -->".replace("<!doctype html>", ""),
    f"<template><div>{_page('foo(')}</div></template>",
    f"<textarea>{_page('foo(')}</textarea>",
    f"<noscript>{_page('foo(')}</noscript>",
    "<svg><script>foo(</script></svg>",
    """<iframe srcdoc="<script>let a = &quot;x&quot;;</script>"></iframe>""",
    "<p>foo(</p>", "", None,
])
def test_ce_qui_ne_tourne_pas_n_est_pas_juge(html):
    assert J.avertissements(html) == []


def test_rien_ne_s_execute(tmp_path):
    temoin = tmp_path / "temoin"
    code = (f"require('fs').writeFileSync({str(temoin)!r}, 'x'); process.exit(3); "
            "for (;;) {}")
    assert J.avertissements(_page(code) + _page(code, " type=module")) == []
    assert not temoin.exists()
    # Le voisin est jugé quand même : le premier script n'a pas arrêté le processus.
    assert len(J.avertissements(_page(code) + _page("foo("))) == 1


@pytest.mark.parametrize("html", [
    _page("(" * 999_000),
    _page("function f(){" * 70_000),
    _page("a" + "+a" * 499_000),
    _page("/" + "(?:a|b)*" * 120_000 + "/"),
    _page("(a=" * 1000 + "1" + ")=>1" * 1000),
    _page("a;" * 2_400_000),
    "<script>" * 600_000,
    "<script><!--" * 400_000,
    "<a>" * 1_600_000 + _page("foo("),
    "<a " + "a " * 2_400_000,
    "<!--" * 1_200_000 + "<script>",
], ids=["parens", "fonctions", "sommes", "regex", "fleches", "trop-gros", "balises", "echappes",
        "liens", "attributs", "commentaires"])
def test_hostile_ou_enorme_reste_borne(html):
    debut = time.monotonic()
    assert len(J.avertissements(html)) <= 1
    # La borne du processus et de l'attente, plus la lecture : large pour une CI chargée.
    assert time.monotonic() - debut < J.DELAI_S + 7


def test_trop_gros_n_est_pas_juge_le_voisin_si():
    assert len(J.avertissements(_page("(" + " " * J.MAX_SCRIPT) + _page("foo("))) == 1


class _Lent(subprocess.Popen):
    def communicate(self, *a, **k):
        raise subprocess.TimeoutExpired("node", 3)


@pytest.mark.parametrize("panne", ["absent", "delai", "sortie", "reponse"])
def test_un_juge_en_panne_se_tait_et_le_journal_le_dit(monkeypatch, caplog, panne):
    if panne == "absent":
        monkeypatch.setattr(J, "_node", lambda: J.Path("/nulle/part/node"))
    elif panne == "delai":
        monkeypatch.setattr(J.subprocess, "Popen", _Lent)
    elif panne == "sortie":
        monkeypatch.setattr(J, "_JUGE", "process.exit(7)")
    else:
        monkeypatch.setattr(J, "_JUGE", "process.stdout.write('pas du json')")
    assert J.avertissements(_page("foo(")) == []
    assert "non jugée" in caplog.text
    monkeypatch.undo()
    assert len(J.avertissements(_page("foo("))) == 1     # la place a été rendue


def test_toutes_les_places_prises_se_tait(monkeypatch):
    monkeypatch.setattr(J, "ATTENTE_S", 0.01)
    for _ in range(J.PLACES):
        assert J._places.acquire(timeout=1)
    try:
        assert J.avertissements(_page("foo(")) == []
    finally:
        for _ in range(J.PLACES):
            J._places.release()


def test_beaucoup_de_scripts_casses_laissent_de_la_place():
    w = J.avertissements(_page("foo(") * 20)
    assert len(w) == J.MAX_AVERTISSEMENTS + 1 < A.MAX_WARNINGS
    assert w[-1].startswith("12 more ")


def test_la_borne_commune_ne_le_coupe_pas():
    tables = {f"users{i}": {"table": str(i), "fields": ["email"], "set": {"email": None}}
              for i in range(40)}
    hors = ";".join(f'oto.rows("users1", {{orderBy: "f{i}"}})' for i in range(40))
    w = A._avertir({"tables": tables}, _page(hors + "; foo("), expose=[])["warnings"]
    assert len(w) == A.MAX_WARNINGS
    assert sum("JavaScript syntax error" in x for x in w) == 1
