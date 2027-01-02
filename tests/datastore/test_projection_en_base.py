"""`page_rows(fields=…)` ne fait sortir de PostgreSQL que les clés demandées.

La projection ne se faisait qu'en Python (`_row_to_dict`) : la page SQL rendait `data`
ENTIÈRE, et une colonne de texte lourd traversait la base, le réseau et le décodage JSON
pour être jetée. `cles_data` la descend dans `_page_en_un_message`, le point par lequel passent
les trois lectures d'une page.

Deux choses à tenir, sur la base réelle : la ligne servie est la MÊME, clé pour clé et
dans le même ordre, que projetée depuis `data` entière (cellules à couches, vides, vide
assumé, colonnes absentes, formules, listes, reliques pointées) ; et la base rend bien
moins — sans quoi la première preuve passerait sur une réduction qui ne réduit rien.

Données 100 % fictives.
"""
from __future__ import annotations

import json
import uuid

import pytest

SUB = "usr_projection_en_base"
LOURD = "z" * 5_000

SCHEMA = {"fields": [
    {"key": "nom", "type": "text"}, {"key": "score", "type": "number"},
    {"key": "email", "type": "email"}, {"key": "contacts", "type": "list", "fields": [
        {"key": "nom", "type": "text"}, {"key": "email", "type": "text"}]},
    {"key": "tags", "type": "json"}, {"key": "jamais", "type": "text"},
    {"key": "double", "type": "formula", "formula": "{score} * 2"},
    {"key": "note", "type": "text"}, {"key": "lourd", "type": "text"}]}

# Posées en SQL : la forme STOCKÉE, reliques comprises (l'écriture refuse aujourd'hui une
# clé pointée).
LIGNES = [
    {"nom": "A", "score": 1, "double": 2, "lourd": LOURD, "tags": ["x", "y"],
     "email": {"valeur": "a@example.test", "comment": "vue sur le site", "link": "https://example.test",
               "origine": {"valeur": "vieux@example.test", "comment": "fichier remis"}},
     "contacts": [{"nom": "Un", "email": {"valeur": "un@example.test", "comment": "source",
                                          "origine": "u@example.test"}}, {"nom": "Deux"}]},
    {"nom": "", "score": None, "lourd": LOURD, "tags": [],
     "email": {"valeur": "", "oto.vide_assume": True, "comment": "rien trouvé"}},
    {"nom": {"comment": "couche sans valeur"}, "score": 1.50, "lourd": LOURD, "contacts": [],
     "hors_schema": {"a": 1, "origine": "métier"}},
    # Reliques littérales : vide, puis portant une valeur, puis sans leur colonne.
    {"nom": "D", "note": {"valeur": "n", "comment": "couche"}, "note.comment": None,
     "lourd": LOURD},
    {"nom": "E", "note": "n", "note.comment": "relique", "lourd": LOURD},
    {"note.comment": "relique seule", "lourd": LOURD, "_id": "imposteur"},
    {},
]

PROJECTIONS = [
    ["nom"], ["nom", "score", "double"], ["email"], ["email", "email.comment"],
    ["email.comment"], ["email.origine", "email.origine.comment"], ["contacts", "tags"],
    ["jamais", "inconnue"], ["hors_schema", "hors_schema.origine"],
    ["note"], ["note", "note.comment"], ["note.comment"],
    ["contacts[].email", "nom"], ["_revision", "_created_at", "_updated_at"],
]
FORMES = [{}, {"versions": ("current", "origine")}, {"empties": "sentinel"},
          {"layers": "nested"}]

# Un appel par chemin de page : le nom de la fonction de `db` qui doit le servir.
CHEMINS = {
    "datastore_page_mince": {},
    "datastore_page_with_stats": {
        "order_by": "score", "order_dir": "asc",
        "filters": [{"field": "lourd", "op": "not_empty"}]},
    "datastore_list_rows": {"order_by": "nom", "then_by": ["-score"]},
}


@pytest.fixture(scope="module")
def tableau(live):
    from oto_mcp import db
    from oto_mcp.datastore.core import make_store
    from oto_mcp.db._conn import _connect

    db.upsert_user(SUB, email=f"{SUB}@example.test")
    ns_id = db.create_datastore("user", SUB, "proj-" + uuid.uuid4().hex[:6])
    # Un schéma dont une colonne déclarée porte un nom pointé : posé en SQL lui aussi.
    schema = {"fields": SCHEMA["fields"] + [{"key": "note.comment", "type": "text"}]}
    with _connect() as conn:
        conn.execute("UPDATE user_datastores SET schema = %s::jsonb WHERE id = %s",
                     (json.dumps(schema), ns_id))
        for i, d in enumerate(LIGNES):
            conn.execute("INSERT INTO datastore_rows (ns_id, row_id, data) "
                         "VALUES (%s, %s, %s::jsonb)", (ns_id, f"r-{i}", json.dumps(d)))
    return make_store(SUB), str(ns_id)


@pytest.fixture
def releve(monkeypatch):
    """Les lignes brutes que chaque lecture de page de `db` a rendues, par fonction ; et de
    quoi rejouer l'ancien comportement (`entiere`) en retirant `cles_data` au passage."""
    from oto_mcp import db

    etat: dict = {"vues": {}, "entiere": False}
    for nom in CHEMINS:
        reel = getattr(db, nom)

        def lire(*a, _nom=nom, _reel=reel, **kw):
            if etat["entiere"]:
                assert kw.pop("cles_data") is not None
            out = _reel(*a, **kw)
            lignes = out[0] if isinstance(out, tuple) else out
            if lignes is not None:
                etat["vues"][_nom] = lignes
            return out
        monkeypatch.setattr(db, nom, lire)
    return etat


def _page(tableau, etat, entiere, **kw):
    store, ns = tableau
    etat["vues"], etat["entiere"] = {}, entiere
    return store.page_rows(ns, limit=50, **kw)


@pytest.mark.parametrize("chemin", list(CHEMINS))
@pytest.mark.parametrize("forme", FORMES, ids=lambda f: next(iter(f), "defaut"))
@pytest.mark.parametrize("fields", PROJECTIONS, ids="+".join)
def test_la_ligne_servie_est_celle_projetee_depuis_data_entiere(
        tableau, releve, chemin, forme, fields):
    kw = {**CHEMINS[chemin], **forme, "fields": fields}
    avant = _page(tableau, releve, True, **kw)
    assert set(releve["vues"]) == {chemin}, "ce n'est pas le chemin qu'on croit prouver"
    assert any("lourd" in r["data"] for r in releve["vues"][chemin])
    apres = _page(tableau, releve, False, **kw)
    assert set(releve["vues"]) == {chemin}
    assert apres == avant and len(apres["rows"]) >= len(LIGNES) - 1
    assert [list(r) for r in apres["rows"]] == [list(r) for r in avant["rows"]]
    # La réduction réduit : rien que les noms demandés et leurs colonnes de base.
    permises = set(fields) | {f.partition(".")[0] for f in fields}
    assert all(set(r["data"]) <= permises for r in releve["vues"][chemin])


def test_les_cas_du_banc_disent_bien_quelque_chose(tableau):
    """Le contrôle : les projections comparées plus haut servent des couches, un vide
    assumé, une colonne absente à `null` — pas des lignes vides des deux côtés."""
    store, ns = tableau
    def lire(**kw):
        return {r["_id"]: r for r in store.page_rows(ns, limit=50, **kw)["rows"]}
    r = lire(fields=["email", "email.comment", "email.origine", "contacts", "jamais", "double"],
             versions=("current", "origine"))
    assert r["r-0"]["email"] == "a@example.test"
    assert r["r-0"]["email.comment"] == "vue sur le site"
    assert r["r-0"]["email.origine"] == "vieux@example.test"
    assert r["r-0"]["contacts"][0]["email.comment"] == "source"
    assert r["r-0"]["double"] == 2 and r["r-0"]["jamais"] is None
    assert lire(fields=["email"], empties="sentinel")["r-1"]["email"] == "@empty"
    # La relique empêche la complétion à `null` : la clé reste absente, comme avant.
    assert "note.comment" not in lire(fields=["note.comment"])["r-4"]
    assert lire(fields=["note.comment"])["r-0"]["note.comment"] is None


@pytest.mark.parametrize("chemin", list(CHEMINS))
def test_sans_projection_rien_n_est_reduit(tableau, releve, chemin):
    """`fields` absent ou `["*"]` : `cles_data` n'est pas passé, `data` sort entière."""
    for fields in (None, ["*"]):
        _page(tableau, releve, False, **CHEMINS[chemin], fields=fields)
        assert any(r["data"].get("lourd") == LOURD for r in releve["vues"][chemin])


def test_la_recherche_filtre_et_trie_sur_ce_qui_n_est_pas_rendu(tableau, releve):
    """`q`, le filtre et le tri lisent la ligne ENTIÈRE, projection ou pas."""
    page = _page(tableau, releve, False, q="relique", fields=["nom"])
    assert set(releve["vues"]) == {"datastore_list_rows"}
    assert {r["_id"] for r in page["rows"]} == {"r-4", "r-5"}
    page = _page(tableau, releve, False, fields=["nom"], order_by="score", order_dir="desc",
                 filters=[{"field": "score", "op": "gte", "value": 1}])
    assert [r["_id"] for r in page["rows"]] == ["r-2", "r-0"]
    assert all(set(r) == {"_id", "nom"} for r in page["rows"])


@pytest.mark.parametrize("chemin", list(CHEMINS))
def test_au_dela_de_la_derniere_ligne_la_page_est_vide_et_le_total_reste(
        tableau, releve, chemin):
    """La dernière lecture d'un lecteur séquentiel : `offset` au-delà du total."""
    kw = {**CHEMINS[chemin], "fields": ["nom"], "offset": 500}
    page = _page(tableau, releve, False, **kw)
    assert set(releve["vues"]) == {chemin}
    assert page["rows"] == [] and page["total"] >= len(LIGNES) - 1


def test_la_liste_par_la_cte_mince_reduit_aussi(tableau):
    """`datastore_list_rows` a DEUX requêtes de page ; celle de la CTE mince n'est pas
    atteinte par `page_rows` (`datastore_page_with_stats` la devance)."""
    from oto_mcp import db

    kw = {"limit": 50, "order_by": "_id", "order_dir": "asc",
          "filters": [{"field": "lourd", "op": "not_empty"}]}
    entieres = db.datastore_list_rows(int(tableau[1]), **kw)
    reduites = db.datastore_list_rows(int(tableau[1]), cles_data=["email", "nom"], **kw)
    assert len(entieres) == len(LIGNES) - 1
    assert reduites == [{**r, "data": {k: v for k, v in r["data"].items()
                                       if k in ("email", "nom")}} for r in entieres]
