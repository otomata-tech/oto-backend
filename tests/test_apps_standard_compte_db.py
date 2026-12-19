"""`oto-mcp maintenance apps-standard` sur une vraie base : le compte à blanc du
standard de sécurité des apps lit les apps, leurs partages vivants et en attente, et
n'imprime que des identifiants d'app et des comptes."""
from __future__ import annotations

import json
import uuid


def test_le_compte_lit_la_base_et_rend_3_quand_une_app_exposee_est_hors_standard(live,
                                                                                capsys):
    from oto_mcp import db, maintenance, org_store
    u = uuid.uuid4().hex[:8]
    auteur, lecteur = f"auteur_{u}", f"lecteur_{u}"
    for s in (auteur, lecteur):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"o_{u}", created_by=auteur)
    hors = {"tables": {"t": {"table": "1", "fields": ["x"], "add": ["x"]}}}
    app = int(db.apps.create(("user", auteur), org, title=f"A {u}", manifest={}, html="",
                             thumbnail=None, by=auteur)["id"])
    with db._connect() as conn:
        conn.execute("UPDATE apps SET manifest = %s::jsonb WHERE id = %s",
                     (json.dumps(hors), app))
    db.grant_resource("app", str(app), "user", lecteur, role="contributor",
                      granted_by=auteur)
    assert maintenance.main(["apps-standard"]) == 3
    sortie = capsys.readouterr().out
    ligne = next(l for l in sortie.splitlines() if f"app #{app} " in l)
    assert "use=1" in ligne and "writes_without_roles=1" in ligne
    assert lecteur not in sortie and "@" not in sortie and "A " + u not in sortie


def test_l_exposition_lue_en_sql_est_celle_du_jugement_servi(live):
    """Parité : pour chaque forme d'exposition (Utiliser à un autre, au propriétaire,
    Voir, échu, en attente, prêt), le compte lit ce que `apps.exposition` lit."""
    from oto_mcp import apps_standard_compte as K
    from oto_mcp import db, org_store, partage_en_attente
    from oto_mcp.capabilities import apps as A
    u = uuid.uuid4().hex[:8]
    auteur, autre = f"auteur_{u}", f"autre_{u}"
    for s in (auteur, autre):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"o_{u}", created_by=auteur)

    def app(n):
        return int(db.apps.create(("user", auteur), org, title=f"{n} {u}", manifest={},
                                  html="", thumbnail=None, by=auteur)["id"])

    ids = {n: app(n) for n in ("use", "proprio", "voir", "echu", "attente", "pret", "rien")}
    g = lambda n, pid, role, **k: db.grant_resource(  # noqa: E731
        "app", str(ids[n]), "user", pid, role=role, granted_by=auteur, **k)
    g("use", autre, "contributor")
    g("proprio", auteur, "contributor")
    g("voir", autre, "viewer")
    g("echu", autre, "contributor")
    with db._connect() as conn:
        conn.execute("UPDATE resource_grants SET expires_at = now() - interval '1 hour' "
                     "WHERE resource_type = 'app' AND resource_id = %s", (str(ids["echu"]),))
        conn.execute("UPDATE apps SET acts_as = %s WHERE id = %s", (auteur, ids["pret"]))
    partage_en_attente.creer(resource_type="app", kind="app",
                             resource_id=str(ids["attente"]), email=f"nouveau_{u}@example.test",
                             role="contributor", ttl_days=None, invited_by=auteur, nom="x")
    lignes = {x["app_id"]: x for x in K.compter() if x["app_id"] in ids.values()}
    for n, i in ids.items():
        row = db.apps.get(i)
        x = lignes[i]
        assert (x["use"] > 0) == A._partagee_au_dela(row), n
        assert (x["attente"] > 0) == A._en_attente_utiliser(row), n
        assert x["act_as"] == bool(row.get("acts_as")), n
        assert K.exposee(x) == bool(A.exposition(row)), n
