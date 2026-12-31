"""Un champ libre au journal des appels : ses noms et ses tailles, jamais ses valeurs
(`oto_mcp/journal_valeurs.py`). Toutes les valeurs sont inventées."""
from __future__ import annotations

import asyncio
import json

import pytest

from _mcp_app import static_mcp
from oto_mcp import calllog, journal_messages, journal_valeurs, providers, valeurs_secretes
from oto_mcp.mcp_errors import McpError

V = "valeur-inventee-4821"
LIBRE = {"nom": V, "montant": 48213377, "actif": True, "vide": None, "detail": {V: V},
         "liste": [V]}
CODE = f"async def run(oto, params):\n    return '{V}'\n"

#: (outil, arguments, ce qui reste lisible)
CAS = {
    "recette": ("oto_recipe", {"op": "run", "slug": "ma-recette", "version": 3, "params": LIBRE},
                ("ma-recette", "nom", "montant")),
    "code": ("oto_recipe", {"op": "propose", "slug": "ma-recette", "recipe": {
        "kind": "code", "entrypoint": "recipe:run", "sources": {"recipe.py": CODE},
        "params": {"q": {"default": V}}, "limits": {"max_units": 7}}},
        ("recipe.py", "recipe:run", "max_units", "'q'")),
    "fonction": ("oto_function", {"op": "run", "slug": "calcul", "input": LIBRE},
                 ("calcul", "nom", "montant")),
    "code-fonction": ("oto_function", {"op": "create", "slug": "calcul", "entrypoint": "a:b",
                                       "sources": {"a.py": CODE}}, ("a.py", "a:b")),
    "agent": ("oto_trigger", {"op": "create", "recipe": {"slug": "ma-recette", "params": LIBRE}},
              ("ma-recette", "montant")),
    "3cx": ("threecx_act", {"op": "update", "resource": "Users", "key": 12, "body": LIBRE},
            ("Users", "12", "nom")),
    "3cx-appel": ("threecx_act", {"op": "call", "operation": "Faire", "arguments": LIBRE},
                  ("Faire", "nom")),
    "3cx-lecture": ("threecx_config", {"op": "read", "resource": "Users",
                                       "filter": f"Name eq '{V}'"}, ("Users",)),
    "wordpress": ("wordpress_content", {"op": "create", "type": "posts", "data": LIBRE},
                  ("posts", "nom")),
    "article": ("wordpress_article", {"title": "Titre", "markdown": V}, ("Titre",)),
    "api": ("api_act", {"op": "call", "operation": "lire_fiche", "args": LIBRE},
            ("lire_fiche", "nom")),
    "api-brut": ("api_act", {"op": "request", "method": "POST", "path": "/fiches",
                             "body": [LIBRE], "params": {"q": V}, "headers": {"X-Version": V}},
                 ("/fiches", "X-Version")),
    "api-post": ("api_post", {"path": "/fiches", "body": LIBRE}, ("/fiches", "nom")),
    "champs-personnalises": ("skipcall_act", {"op": "create_contact", "custom_fields": LIBRE},
                             ("create_contact", "nom")),
    "filtres": ("skipcall", {"op": "list_calls", "filters": LIBRE}, ("list_calls", "nom")),
    "ancien-nom": ("http_act", {"op": "call", "operation": "lire_fiche", "args": LIBRE},
                   ("lire_fiche", "nom")),
}


def _propre(ligne) -> str:
    texte = json.dumps(ligne, ensure_ascii=False, default=str)
    assert V not in texte and "48213377" not in texte, texte
    return texte


def _en_texte(args: dict) -> dict:
    return {k: json.dumps(v) if isinstance(v, dict) else v for k, v in args.items()}


@pytest.mark.parametrize("reglage", ["0", "1"])
@pytest.mark.parametrize("cas", CAS)
def test_les_noms_et_les_tailles_seulement(monkeypatch, cas, reglage):
    monkeypatch.setenv("OTO_CONTENUS_REDUITS", reglage)
    outil, args, lisible = CAS[cas]
    formes = [(outil, args), (outil, _en_texte(args)),
              ("oto_call", {"name": outil, "arguments": args}),
              ("oto_call", {"name": outil, "arguments": json.dumps(args)}),
              ("oto_run_thread", {"op": "append", "content": {"tool_calls": [
                  {"id": "a", "function": {"name": outil, "arguments": json.dumps(args)}}]}})]
    for tool, recus in formes:
        texte = _propre(calllog.truncated_args(recus, tool=tool))
        if tool == outil:
            assert all(m in texte for m in lisible), texte


def test_ce_qui_reste_d_un_champ():
    garde = journal_valeurs.reduire("oto_function", {"input": {**LIBRE, V + " x": 1}})["input"]
    empreinte = next(k for k in garde if k.startswith("#"))
    assert garde == {"nom": f"[not kept: {len(V)} characters]", "montant": "[not kept: number]",
                     "actif": "[not kept: boolean]", "vide": None,
                     "detail": f"[not kept: {len(str({V: V}))} characters]",
                     "liste": f"[not kept: {len(str([V]))} characters]",
                     empreinte: "[not kept: number]"}
    assert journal_valeurs.reduire("oto_function", {"input": garde}) == {"input": garde}


def test_un_objet_aux_noms_innombrables_ne_laisse_que_sa_taille():
    table = {f"cle_{i}": V for i in range(200)}
    assert isinstance(journal_valeurs.reduire("oto_function", {"input": table})["input"], str)


@pytest.mark.parametrize("args, tool", [
    ({"op": "sample", "tool": "fr_search", "arguments": {"q": V}}, "oto_recipe"),
    ({"op": "list"}, "oto_recipe"),
    ({"op": "create", "recipe": {"slug": V}}, "oto_trigger"),
    ({"op": "list", "type": "posts", "search": V}, "wordpress_content"),
    ({"params": {"q": V}, "input": V, "body": V}, "un_autre_outil"),
])
def test_le_reste_s_ecrit_comme_avant(args, tool):
    assert calllog.truncated_args(args, tool=tool) == {
        k: v if isinstance(v, str) else str(v) for k, v in args.items()}


def test_l_erreur_garde_son_code_et_perd_les_valeurs():
    def refus(texte, args, tool="oto_recipe"):
        from mcp.types import ErrorData
        e = McpError(ErrorData(code=-32602, message=texte, data={"code": "invalid_params"}))
        return calllog.erreur_journalisable(tool, e, args)
    args = {"op": "run", "params": {"q": V}}
    for tool, recus in (("oto_recipe", args), ("oto_recipe", _en_texte(args)),
                        ("oto_call", {"name": "oto_recipe", "arguments": args}),
                        ("oto_call", {"name": "oto_recipe", "arguments": json.dumps(args)})):
        garde = _propre(refus(f"param q refuses {V} here", recus, tool))
        assert "invalid_params" in garde and "param q refuses #" in garde
    # Trop de valeurs à chercher : le texte est retenu, le code reste.
    lourd = {"op": "run", "params": {"q": [f"{V}-{i}" for i in range(300)]}}
    assert refus(f"refuses {V}", lourd) == "invalid_params: (message withheld)"
    # Le code d'une recette ne se cherche pas dans l'erreur.
    propose = {"op": "propose", "recipe": {"sources": {"recipe.py": "entrypoint " * 9000}}}
    assert "entrypoint" in refus("bad entrypoint", propose)


def test_des_params_ne_font_pas_un_message(monkeypatch):
    monkeypatch.setenv("OTO_CONTENUS_REDUITS", "0")
    assert not journal_messages.porte_un_message("oto_recipe", {"params": {"q": V}})
    assert journal_messages.porte_un_message("email_send", {"body": V})


def test_les_declarations_nomment_des_champs_servis():
    servis = {t.name: set(t.parameters.get("properties") or {})
              for t in asyncio.run(static_mcp().list_tools(run_middleware=False))}
    declares = {**providers.VALEURS_LIBRES_PAR_OUTIL,
                **{o: tuple(c.split()) for o, c in journal_valeurs.DE_LA_PLATEFORME.items()}}
    assert not {f"{o}.{c}" for o, noms in declares.items() for c in noms
                if c.split(".")[0] not in servis.get(o, set())}


def test_la_ligne_d_enveloppe_masque_avant_de_couper():
    args = {"name": "oto_recipe", "arguments": {"op": "run", "params": {"q": V}}}
    brut = "x" * (calllog.MAX_ERROR_CHARS - 8) + V
    garde = calllog._erreur_de_l_enveloppe(brut, args)
    assert len(garde) <= calllog.MAX_ERROR_CHARS and V[:8] not in garde
    assert calllog._erreur_de_l_enveloppe("y" * 900, {"name": "un_outil"}) == "y" * 500


@pytest.mark.parametrize("en_texte", [False, True])
def test_au_dela_de_la_profondeur_tout_le_texte_est_retenu(en_texte):
    def ranger(niveaux):
        v = "valeur-rangee-bas"
        for _ in range(niveaux):
            v = {"a": [v]}
        return {"params": {"p": json.dumps(v) if en_texte else v}}

    proche = valeurs_secretes.valeurs("oto_recipe", ranger(3))
    assert "valeur-rangee-bas" not in valeurs_secretes.masquer(
        "refus : valeur-rangee-bas", proche)
    loin = valeurs_secretes.valeurs("oto_recipe", ranger(5))
    assert valeurs_secretes.masquer(
        "refus : valeur-rangee-bas", loin) == valeurs_secretes.RETENU
