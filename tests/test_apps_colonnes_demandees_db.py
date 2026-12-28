"""Une app demande les colonnes d'UNE lecture (`read_rows`, `options.fields`).

Un manifeste borne les colonnes d'un tableau pour toute l'app ; un écran de liste n'en
affiche que quelques-unes, et téléchargeait les autres — un texte lourd compris. À tenir,
sur la base réelle : les lignes ne portent que les colonnes demandées et les métadonnées ;
la demande ne fait que RESSERRER (manifeste, rôle) ; filtre, tri et recherche lisent
toujours la ligne entière ; `fields` absent ne change rien. Le prêt et le périmètre de
lignes sont tenus dans leurs bancs (`test_apps_pret_db.py`, `test_apps_lignes_db.py`).
"""
from __future__ import annotations

import uuid

import psycopg
import pytest

from oto_mcp.capabilities import apps_appel as C
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

META = {"_id", "_revision", "_created_at", "_updated_at"}


@pytest.fixture
def monde(live):
    """Un tableau de l'org à 12 lignes, déclaré sous trois champs (`t`) et en entier
    (`tout`) ; un lecteur membre de l'org."""
    from oto_mcp import db, org_store
    from oto_mcp.datastore.core import make_store
    u = uuid.uuid4().hex[:8]
    auteur, lecteur = f"auteur_{u}", f"lecteur_{u}"
    for sub in (auteur, lecteur):
        db.upsert_user(sub, email=f"{sub}@example.test")
    org = int(org_store.create_org(f"o_{u}"))
    for sub in (auteur, lecteur):
        org_store.add_org_member(org, sub)
        org_store.set_active_org(sub, org)
    ns = db.create_datastore("org", str(org), f"t_{u}")
    store = make_store(auteur)
    store.set_schema(str(ns), {"key": "nom", "fields": [
        {"key": "nom", "type": "text"}, {"key": "score", "type": "number"},
        {"key": "corps", "type": "text"}, {"key": "secret", "type": "text"}]})
    store.write_rows(str(ns), [
        {"nom": {"valeur": f"n{i}", "comment": "vu"}, "score": i, "corps": f"lourd{i} " * 200,
         "secret": "x"} for i in range(12)], key="nom")
    app = db.apps.create(("org", str(org)), org, title="Cockpit", by=auteur, manifest={
        "tables": {"t": {"table": str(ns), "fields": ["nom", "score", "corps"], "set": {},
                         "add": []},
                   "tout": {"table": str(ns), "fields": None, "set": {}, "add": []}},
        "agents": {}}, html="", thumbnail=None)
    return {"lecteur": lecteur, "org": org, "ns": int(ns), "app": int(app["id"])}


def _appel(m, **kw):
    return C._call(ResolvedCtx(sub=m["lecteur"], org_id=m["org"]),
                   C.AppCallInput(app_id=m["app"], **kw))


def _lire(m, table="t", **options):
    return _appel(m, action="read_rows", table=table, options=options)


def _refus(m, table="t", **options):
    with pytest.raises(AuthzDenied) as e:
        _lire(m, table, **options)
    return e.value.status, e.value.code


@pytest.mark.parametrize("table", ["t", "tout"])
def test_les_lignes_ne_portent_que_les_colonnes_demandees(monde, table):
    entier = _lire(monde, table, limit=5, order_by="score")
    out = _lire(monde, table, limit=5, order_by="score", fields=["nom", "score"])
    assert out["total"] == entier["total"] == 12
    assert out["rows"] == [{k: v for k, v in r.items() if k in META | {"nom", "score"}}
                           for r in entier["rows"]]
    assert all(set(r) == META | {"nom", "score"} for r in out["rows"])


def test_fields_absent_ou_null_ne_change_rien(monde):
    entier = _lire(monde, limit=5)
    assert set(entier["rows"][0]) == META | {"nom", "score", "corps"}
    assert _lire(monde, limit=5, fields=None) == entier
    assert "nom.comment" in _lire(monde, "tout", limit=1)["rows"][0]


def test_dans_un_lot_chaque_lecture_a_ses_colonnes_et_son_refus(monde):
    lectures = [("a", "t", {"fields": ["nom"]}), ("b", "t", {"fields": ["secret"]}),
                ("c", "t", {"fields": []}), ("d", "tout", {"fields": ["secret"]}), ("e", "t", {})]
    r = {x["id"]: x for x in _appel(monde, action="batch", reads=[
        {"id": i, "action": "read_rows", "table": t, "options": {"limit": 3, **o}}
        for i, t, o in lectures])["results"]}
    assert all(set(x) == META | {"nom"} for x in r["a"]["rows"])
    assert (r["b"]["status"], r["b"]["code"]) == (403, "undeclared_field")
    assert (r["c"]["status"], r["c"]["code"]) == (400, "invalid_fields")
    assert all(set(x) == META | {"secret"} for x in r["d"]["rows"])
    assert all(set(x) == META | {"nom", "score", "corps"} for x in r["e"]["rows"])


def test_un_champ_que_le_manifeste_n_ouvre_pas_est_refuse_comme_au_tri(monde):
    assert _refus(monde, fields=["nom", "secret"]) == _refus(monde, order_by="secret") \
        == _refus(monde, filter={"secret": "x"}) == (403, "undeclared_field")
    assert _refus(monde, fields=["*"]) == (403, "undeclared_field")


@pytest.mark.parametrize("fields", [[], "nom", {"nom": True}, ["nom", 3], [None], [["nom"]],
                                    [""], 0, False])
def test_une_forme_invalide_est_nommee(monde, fields):
    assert _refus(monde, fields=fields) == (400, "invalid_fields")


def test_la_demande_ne_donne_rien_de_plus_que_le_manifeste(monde):
    """Une couche d'un champ déclaré se nomme comme au filtre, mais ne se lit pas plus
    qu'avant sous une liste de champs ; `*` n'est jamais « toute la ligne »."""
    assert set(_lire(monde, limit=1, fields=["nom.comment"])["rows"][0]) == META
    assert _lire(monde, "tout", limit=1, fields=["nom.comment"])["rows"][0]["nom.comment"] == "vu"
    assert set(_lire(monde, "tout", limit=1, fields=["*", "inconnue"])["rows"][0]) == META
    assert set(_lire(monde, limit=1, fields=["_id", "_updated_at"])["rows"][0]) == META


def test_filtre_tri_et_recherche_lisent_ce_qui_n_est_pas_demande(monde):
    out = _lire(monde, fields=["nom"], filter={"score": {"gte": 9}}, order_by="score",
                order_dir="asc")
    assert [r["nom"] for r in out["rows"]] == ["n9", "n10", "n11"] and out["total"] == 3
    out = _lire(monde, fields=["nom"], order_by=["-score", "nom"], limit=2)
    assert [r["nom"] for r in out["rows"]] == ["n11", "n10"]
    out = _lire(monde, "tout", fields=["nom"], q="lourd7")
    assert [r["nom"] for r in out["rows"]] == ["n7"] and set(out["rows"][0]) == META | {"nom"}
    # La règle de `q` ne bouge pas : un tableau à liste de champs ne se cherche pas.
    assert _refus(monde, fields=["nom"], q="lourd7") == (403, "search_needs_all_fields")


def test_une_colonne_non_demandee_ne_quitte_pas_la_base(monde, monkeypatch):
    recus: list[str] = []
    reel = psycopg.Cursor.fetchone

    def _releve(self, *a, **k):
        r = reel(self, *a, **k)
        recus.append(repr(r))
        return r
    monkeypatch.setattr(psycopg.Cursor, "fetchone", _releve)
    _lire(monde, "tout", limit=5)
    assert any("lourd" in r for r in recus), "le relevé ne voit pas la page"
    recus.clear()
    _lire(monde, "tout", limit=5, fields=["nom"])
    assert recus and not any("lourd" in r for r in recus)


def test_un_lot_lit_une_fois_le_proprietaire_et_le_schema_d_un_tableau(monde, monkeypatch):
    """Les FAITS d'un tableau se lisent une fois par lot (`lecture_d_appel`, un emprunt) ;
    son ouverture au lecteur (`resolve_datastore_ns`) est rejugée à chaque lecture."""
    vues: list[str] = []
    reel = psycopg.Cursor.execute

    def _releve(self, query, params=None, *a, **k):
        vues.append(" ".join(str(query).split()))
        return reel(self, query, params, *a, **k)
    monkeypatch.setattr(psycopg.Cursor, "execute", _releve)
    _appel(monde, action="batch", reads=[
        {"id": str(i), "action": "read_rows", "table": "t", "options": {"limit": 2 + i}}
        for i in range(4)])
    faits = [q for q in vues if q.endswith("FROM user_datastores WHERE id = %s")]
    assert faits and len(faits) == len(set(faits)), faits
    assert sum("FROM user_datastores d WHERE" in q for q in vues) == 4
