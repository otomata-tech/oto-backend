"""Les formulaires publics — la LOGIQUE, sans base (`datastore/formulaires.py`).

1. `definir` : seules des colonnes déclarées, de premier niveau, écrivables et d'un
   type saisissable entrent ; les valeurs cachées aussi ;
2. `juger` : la ligne est CONSTRUITE depuis les champs du formulaire — une clé reçue
   hors formulaire (`_id`, une couche, une autre colonne) est refusée, jamais transmise ;
3. la page : celle de l'auteur, enveloppée — sa politique et le pont D'ABORD, le
   jeton jamais dans le cadre, la CSP de l'hôte n'appelle que l'adresse du formulaire ;
4. le seau par adresse refuse au-delà de sa rafale.
"""
from __future__ import annotations

import pytest

from oto_mcp.datastore import formulaires as fm

SCHEMA = {"fields": [
    {"key": "nom", "type": "text", "label": "Nom complet"},
    {"key": "email", "type": "email"},
    {"key": "ca", "type": "number"},
    {"key": "forme", "type": "enum", "options": ["SAS", "SARL"]},
    {"key": "rgpd", "type": "bool"},
    {"key": "source", "type": "text"},
    {"key": "score", "type": "number", "readonly": True},
    {"key": "brut", "type": "json"},
    {"key": "statut", "type": "text"},
]}


def _form(fields, hidden=None):
    champs, caches = fm.definir(SCHEMA, fields, hidden)
    return {"fields": champs, "hidden": caches}


# ── 1. definir ─────────────────────────────────────────────────────────────────

def test_definir_normalise_les_champs_et_reprend_le_libelle_de_la_colonne():
    champs, caches = fm.definir(SCHEMA, ["nom", {"key": "email", "required": True}],
                                {"source": "site"})
    assert champs[0] == {"key": "nom", "label": "Nom complet", "required": False}
    assert champs[1]["required"] is True and champs[1]["label"] == "email"
    assert caches == {"source": "site"}


@pytest.mark.parametrize("fields, motif", [
    ([], "non-empty"),
    (["inconnue"], "not a declared column"),
    (["score"], "readonly"),
    (["brut"], "type `json`"),
    (["_id"], "reserved"),
    (["nom.comment"], "layer"),
    (["nom", "nom"], "twice"),
    ([{"key": "nom", "script": 1}], "Unknown field attribute"),
    ([{"key": "nom", "min": 1}], "number column"),
    ([{"key": "ca", "max_length": 3}], "text column"),
    ([{"key": "ca", "min": "1"}], "must be a number"),
])
def test_definir_refuse_ce_qu_un_formulaire_ne_doit_pas_remplir(fields, motif):
    with pytest.raises(ValueError, match=motif):
        fm.definir(SCHEMA, fields)


def test_une_valeur_cachee_suit_les_memes_regles():
    with pytest.raises(ValueError, match="readonly"):
        fm.definir(SCHEMA, ["nom"], {"score": 3})
    with pytest.raises(ValueError, match="both shown and hidden"):
        fm.definir(SCHEMA, ["nom"], {"nom": "x"})
    with pytest.raises(ValueError, match="scalar"):
        fm.definir(SCHEMA, ["nom"], {"source": {"a": 1}})


def test_la_page_est_exigee_et_bornee():
    for v in (None, "", "   ", 3):
        with pytest.raises(ValueError, match="required"):
            fm.page(v)
    with pytest.raises(ValueError, match="longer"):
        fm.page("x" * (fm.MAX_PAGE + 1))
    assert fm.page("<h1>Libre</h1>") == "<h1>Libre</h1>"


def test_les_regles_par_champ_sont_rejugees():
    f = _form([{"key": "ca", "min": 0, "max": 100}, {"key": "nom", "max_length": 3}])
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(f, SCHEMA, {"ca": "101", "nom": "Ada Lovelace"})
    assert e.value.champs == {"ca": "more than 100", "nom": "longer than 3 characters"}
    assert fm.juger(f, SCHEMA, {"ca": 5, "nom": "Ada"}) == {"ca": 5, "nom": "Ada"}


def test_plafond_borne():
    assert fm.borne_du_plafond(None) == fm.PLAFOND_DEFAUT
    with pytest.raises(ValueError):
        fm.borne_du_plafond(fm.PLAFOND_MAX + 1)


# ── 2. juger ───────────────────────────────────────────────────────────────────

def test_la_ligne_ne_porte_que_les_champs_du_formulaire_et_ses_valeurs_cachees():
    f = _form(["nom", "email", "ca", "forme", "rgpd"], {"source": "site"})
    ligne = fm.juger(f, SCHEMA, {"nom": " Ada ", "email": "a@b.fr", "ca": "1 200,5",
                                 "forme": "SAS", "rgpd": "on", fm.HONEYPOT: ""})
    assert ligne == {"nom": "Ada", "email": "a@b.fr", "ca": 1200.5, "forme": "SAS",
                     "rgpd": True, "source": "site"}


@pytest.mark.parametrize("cle", ["_id", "statut", "nom.comment", "score"])
def test_une_cle_hors_formulaire_est_refusee_jamais_transmise(cle):
    f = _form(["nom"])
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(f, SCHEMA, {"nom": "Ada", cle: "x"})
    assert e.value.code == "unknown_field" and cle in e.value.champs


def test_les_fautes_sont_nommees_par_champ():
    f = _form([{"key": "nom", "required": True}, "email", "ca", "forme"])
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(f, SCHEMA, {"nom": "", "email": "pas-un-email", "ca": "abc",
                             "forme": "SNC"})
    assert e.value.statut == 400 and e.value.code == "invalid_fields"
    assert e.value.champs == {"nom": "required", "email": "not an email address",
                              "ca": "not a number", "forme": "not one of the proposed choices"}


def test_valeur_trop_longue_ou_pas_texte_refusee():
    f = _form(["nom"])
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(f, SCHEMA, {"nom": "x" * (fm.MAX_VALEUR + 1)})
    assert "longer" in e.value.champs["nom"]
    with pytest.raises(fm.FormRefus):
        fm.juger(f, SCHEMA, {"nom": {"$gt": ""}})
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(f, SCHEMA, ["nom"])
    assert e.value.code == "invalid_body"


def test_reponse_vide_refusee():
    with pytest.raises(fm.FormRefus) as e:
        fm.juger(_form(["nom"]), SCHEMA, {"nom": "  "})
    assert e.value.code == "empty_answer"


def test_les_options_sont_relues_au_schema_du_moment():
    f = _form(["forme"])
    plus = {"fields": [{"key": "forme", "type": "enum", "options": ["SAS", "SCI"]}]}
    assert fm.vue_publique(f, plus)[0]["options"] == ["SAS", "SCI"]
    assert fm.juger(f, plus, {"forme": "SCI"}) == {"forme": "SCI"}
    # Une colonne retirée du schéma n'est plus servie, ni acceptée.
    assert fm.vue_publique(f, {"fields": []}) == []


@pytest.mark.parametrize("v,ok", [
    ("https://exemple.invalid/a?b=c", True), ("exemple.invalid", True),
    ("HTTP://exemple.invalid", True), ("exemple.invalid:8080/x", True),
    ("javascript:alert(1)//a.b", False), ("data:text/html,a.b", False),
    ("\x01javascript:a.b", False), ("ftp://exemple.invalid", False),
    ("pas une adresse", False), ("sans-point", False), ("//exemple.invalid", False)])
def test_une_url_est_http_https_ou_un_domaine_nu(v, ok):
    f = {"fields": [{"key": "site"}]}
    schema = {"fields": [{"key": "site", "type": "url"}]}
    if ok:
        assert fm.juger(f, schema, {"site": v}) == {"site": v}
    else:
        with pytest.raises(fm.FormRefus) as e:
            fm.juger(f, schema, {"site": v})
        assert e.value.code == "invalid_fields"


# ── 3. la page ─────────────────────────────────────────────────────────────────

def test_l_hote_enveloppe_la_page_de_l_auteur_sans_lui_donner_le_jeton():
    import json as _json
    from oto_mcp.api import formulaire_page as page
    url = "https://instance.invalid/f/SECRET-TOKEN"
    out = page.hote({"title": "<b>T</b>", "page": "<script>alert('</script>')</script>"},
                    url, "fr", 65536)
    # La page de l'auteur n'est jamais du HTML de l'hôte : une chaîne JS sans `<` brut.
    assert "</script>')" not in out and "&lt;b&gt;T" in out
    assert out.count("<script>") == 1
    # Qui publie, dit HORS du cadre : l'auteur n'y touche pas.
    nomme = page.hote({"title": "T", "page": "x", "org_name": "<i>Org</i>"}, url, "fr", 1)
    assert "publié par &lt;i&gt;Org&lt;/i&gt;" in nomme and "mot de passe" in nomme
    assert nomme.index("publié par") < nomme.index("<iframe")
    doc = page.srcdoc("<p>libre</p>")
    assert doc.index("Content-Security-Policy") < doc.index("window.oto") < doc.index("libre")
    assert "SECRET-TOKEN" not in doc
    csp = page.csp_hote(url)
    assert f"connect-src {url}" in csp and "frame-src 'none'" in csp
    assert "form-action 'none'" in csp and "frame-ancestors 'none'" in csp
    assert "connect-src &#x27;none&#x27;" in doc
    assert _json.loads(page._js("a</script>b")) == "a</script>b"


# ── 4. débit ───────────────────────────────────────────────────────────────────

def test_le_seau_refuse_au_dela_de_la_rafale():
    s = fm._Seau(par_heure=1, rafale=3)
    assert [s.prendre("ip") for _ in range(4)] == [True, True, True, False]
    assert s.prendre("autre")
