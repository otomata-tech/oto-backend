"""Le total d'un `read_rows` d'app est BORNÉ (`apps_appel.TOTAL_MAX_APP`), contre un
PostgreSQL réel.

Une app pagine en boucle : chaque page recomptait tout le jeu (avec `q`, le compte coûte
autant que de lignes trouvées). La borne passe en `total_max` au store ; elle GLISSE avec
la page (`offset + limit + 1`), pour qu'un lecteur séquentiel (`offset >= total`) aille
jusqu'au bout ; au-delà, `total_capped: true` le DIT — jamais un total tronqué qui se
lirait exact. La route `/rows` du tableau, elle, garde son total exact par défaut.

Données 100 % fictives.
"""
from __future__ import annotations

import uuid

import pytest

from oto_mcp.capabilities import apps_appel as C
from oto_mcp.capabilities._types import ResolvedCtx


@pytest.fixture
def monde(live):
    """Une org, son auteur et un lecteur membres, un tableau de 30 lignes, une app qui le
    déclare sans liste de champs (la recherche `q` y est permise)."""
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
        {"key": "nom", "type": "text"}, {"key": "score", "type": "number"}]})
    store.write_rows(str(ns), [{"nom": f"fiche{i}", "score": i} for i in range(30)],
                     key="nom")
    app = db.apps.create(("org", str(org)), org, title="Cockpit", by=auteur,
                         manifest={"tables": {"t": {"table": str(ns),
                                                    "set": {}, "add": []}},
                                   "agents": {}},
                         html="", thumbnail=None)
    return {"lecteur": lecteur, "org": org, "app": int(app["id"])}


def _lire(m, **options):
    return C._call(ResolvedCtx(sub=m["lecteur"], org_id=m["org"]),
                   C.AppCallInput(app_id=m["app"], action="read_rows", table="t",
                                  options=options))


def test_sous_la_borne_le_total_est_exact(monde):
    out = _lire(monde, limit=10)
    assert out["total"] == 30 and out["total_capped"] is False


def test_au_dela_de_la_borne_le_total_le_dit(monde, monkeypatch):
    monkeypatch.setattr(C, "TOTAL_MAX_APP", 12)
    out = _lire(monde, limit=5)
    assert len(out["rows"]) == 5
    assert out["total"] == 12 and out["total_capped"] is True


@pytest.mark.parametrize("order_by", ["nom", "jamais_ecrite"])
def test_un_tri_de_texte_ou_non_declare_borne_repond_comme_les_autres(
        monde, monkeypatch, order_by):
    """Ce tri compte exactement en base (il a déjà lu chaque ligne) : la RÉPONSE reste
    bornée, et un tri sans type n'annonce aucun `order_health`, colonne vide comprise."""
    monkeypatch.setattr(C, "TOTAL_MAX_APP", 12)
    out = _lire(monde, limit=5, order_by=order_by, order_dir="asc")
    assert len(out["rows"]) == 5
    assert (out["total"], out["total_capped"]) == (12, True)
    assert "order_health" not in out
    if order_by == "nom":
        assert [r["nom"] for r in out["rows"]] == sorted(f"fiche{i}" for i in range(30))[:5]


@pytest.mark.parametrize("order_by", [None, "score", "nom"])
def test_la_borne_glisse_un_lecteur_sequentiel_lit_tout(monde, monkeypatch, order_by):
    """`offset >= total` n'arrête jamais la boucle avant la dernière ligne — au tri par
    défaut (page mince + compte séparé) comme au tri typé (page et compte combinés)."""
    monkeypatch.setattr(C, "TOTAL_MAX_APP", 3)
    lus, offset = [], 0
    while True:
        page = _lire(monde, limit=7, offset=offset,
                     **({"order_by": order_by} if order_by else {}))
        lus += page["rows"]
        offset += len(page["rows"])
        if offset >= page["total"] or len(page["rows"]) < 7:
            break
    assert len(lus) == 30 and page["total"] == 30 and page["total_capped"] is False


def test_la_recherche_a_sa_propre_borne(monde, monkeypatch):
    monkeypatch.setattr(C, "TOTAL_MAX_APP_RECHERCHE", 4)
    out = _lire(monde, limit=2, q="fiche")
    assert out["total"] == 4 and out["total_capped"] is True
    assert _lire(monde, limit=2)["total"] == 30, "sans `q`, l'autre borne"


def test_le_lot_porte_total_capped(monde, monkeypatch):
    monkeypatch.setattr(C, "TOTAL_MAX_APP", 6)
    out = C._call(ResolvedCtx(sub=monde["lecteur"], org_id=monde["org"]),
                  C.AppCallInput(app_id=monde["app"], action="batch", reads=[
                      {"id": "a", "action": "read_rows", "table": "t",
                       "options": {"limit": 2}}]))
    (r,) = out["results"]
    assert r["ok"] and r["total"] == 6 and r["total_capped"] is True
    assert C.AppBatchResult(**r).total_capped is True


def test_la_route_rows_garde_son_total_exact():
    from oto_mcp.capabilities.datastore import rows as R
    assert R.ListRowsInput(datastore="1").total_max is None
