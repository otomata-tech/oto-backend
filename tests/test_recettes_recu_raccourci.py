"""Le reçu d'une recette-code trop long (`recipes/code.py`) : une exécution le rend
raccourci — comptes intacts, manque nommé, borne tenue —, une épreuve le refuse."""
from __future__ import annotations

import asyncio
import json

import pytest

from oto_mcp.recipes import code


def _long(v) -> int:
    return len(json.dumps(v, ensure_ascii=False))


def _executer(monkeypatch, resultat, *, ecrire: bool) -> dict:
    async def faux_pont(**_):
        return {"ok": True, "result": resultat, "calls": 1, "units": 1.0, "refused": 0,
                "stopped": None, "journal": ""}
    monkeypatch.setattr(code.pont_bac, "executer_avec_pont", faux_pont)
    monkeypatch.setattr(code.outils_du_travail, "manquants", lambda _: None)
    corps = {"kind": "code", "sources": {"r.py": "async def run(oto, params):\n    return 1\n"},
             "entrypoint": "r:run", "params": {},
             "limits": {"max_units": 1, "max_seconds": 10}}
    return asyncio.run(code.executer(corps, {}, fastmcp=None, sub="s", ecrire=ecrire))


@pytest.mark.parametrize("ecrire", [True, False])
def test_un_accent_compte_pour_un_caractere(monkeypatch, ecrire):
    juste = "é" * (code.MAX_RECU - 2)   # + les deux guillemets
    recu = _executer(monkeypatch, juste, ecrire=ecrire)
    assert recu["ok"] and recu["result"] == juste and "receipt_truncated" not in recu


def test_l_epreuve_refuse_un_recu_trop_long(monkeypatch):
    recu = _executer(monkeypatch, {"n": 1, "l": ["x" * 50] * 200}, ecrire=False)
    assert recu["ok"] is False and recu["done"] is False
    assert recu["error"].startswith("receipt_too_large")
    assert "result" not in recu and "receipt_truncated" not in recu


def test_l_execution_garde_ok_et_ses_comptes(monkeypatch):
    resultat = {"ecrites": 75, "par_pays": {"Belgique": "4/229"},
                "domaines": [f"marque-{i}.test" for i in range(1000)], "erreurs": ["une"]}
    recu = _executer(monkeypatch, resultat, ecrire=True)
    assert recu["ok"] is True and recu["done"] is True and "error" not in recu
    r = recu["result"]
    assert (r["ecrites"], r["par_pays"], r["erreurs"]) == (75, {"Belgique": "4/229"}, ["une"])
    n = len(r["domaines"])
    assert r["domaines"] == resultat["domaines"][:n]
    assert recu["receipt_truncated"]["omitted_items"] == {"domaines": 1000 - n}
    # La plus grande coupe qui tient : la borne est tenue, et presque atteinte.
    rendu = {k: recu[k] for k in ("result", "receipt_truncated")}
    assert code.MAX_RECU - 60 < _long(rendu) <= code.MAX_RECU


def test_les_elements_d_une_meme_liste_se_cumulent():
    rendu = code.raccourcir([{"id": i, "tags": ["t" * 20] * 50} for i in range(5)])
    manque = rendu["receipt_truncated"]["omitted_items"]
    assert [x["id"] for x in rendu["result"]] == list(range(5))
    assert manque == {"[].tags": sum(50 - len(x["tags"]) for x in rendu["result"])}


def test_une_chaine_demesuree_est_coupee():
    rendu = code.raccourcir("x" * 100_000)
    assert rendu["result"] == "x" * 500 + "…"
    assert rendu["receipt_truncated"]["omitted_characters"] == {"(result)": 99_500}


def test_un_objet_aux_milliers_de_cles_garde_ses_valeurs_simples():
    rendu = code.raccourcir({"ecrites": 3, "par_marque": {f"m{i}": i for i in range(5000)}})
    assert rendu["result"] == {"ecrites": 3}
    assert rendu["receipt_truncated"]["omitted_fields"] == 1


@pytest.mark.parametrize("resultat", [
    {f"cle-{i}": i for i in range(5000)},
    {"k" * 10_000: 1},
])
def test_rien_ne_tient_le_recu_le_dit(monkeypatch, resultat):
    recu = _executer(monkeypatch, resultat, ecrire=True)
    assert recu["ok"] is True and "result" not in recu
    assert "could not be shortened" in recu["receipt_truncated"]["message"]


@pytest.mark.parametrize("profondeur", [600, 3000, 200_000])
def test_une_imbrication_profonde_ne_leve_pas(monkeypatch, profondeur):
    fond: list = ["x" * 5000]
    for _ in range(profondeur):
        fond = [fond]
    recu = _executer(monkeypatch, {"n": 1, "fond": fond}, ecrire=True)
    assert recu["ok"] is True and recu["result"]["n"] == 1 and recu["receipt_truncated"]
    epreuve = _executer(monkeypatch, {"n": 1, "fond": fond}, ecrire=False)
    assert epreuve["ok"] is False and epreuve["error"].startswith("receipt_too_large")
    while fond and isinstance(fond, list):  # défait sans récursion du ramasse-miettes
        fond = fond[0]


@pytest.mark.parametrize("resultat", [
    ["é\"\\\n" * 300] * 300,
    {f"liste-{i}-{'n' * 80}": list(range(100)) for i in range(20)},
    {f"c{i}": "y" * 300 for i in range(30)},
    [[[i] * 40 for i in range(40)] for _ in range(40)],
    [None] * 1_000_000,
    {"a" * 3000: list(range(5000))},
])
def test_la_borne_tient_toujours(resultat):
    rendu = code.raccourcir(resultat)
    assert _long(rendu) <= code.MAX_RECU
    assert rendu["receipt_truncated"]["message"]
