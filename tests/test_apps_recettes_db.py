"""`db.apps.recipe_jobs_in_flight` et `db.apps.app_recipe_job` — sur une vraie base.

Un lancement de recette d'app est un travail marqué `app_id` / `app_recipe` par le
serveur (`apps_appel._geste_recette`). En vol = `pending`, `held` ou `claimed`, du même
lecteur, de la même app, sous le même nom. `app_recipe_job` ne rend qu'un travail ainsi
marqué, de l'org demandée, avec ce que le worker a déclaré (`result`).
"""
from __future__ import annotations

ORG = 8417


def _travail(db, sub="lecteur", app_id=5, alias="brouillons", org=ORG, marque=True):
    payload = {"recipe": {"slug": "s", "version": 1, "scope": "org", "params": {}},
               "model_family": "recette"}
    if marque:
        payload.update(app_id=app_id, app_recipe=alias)
    return db.enqueue_job(org, "start", payload=payload, sub=sub)["id"]


def _statut(db, job_id, statut, result=None):
    import json
    with db._connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = %s, result = %s::jsonb WHERE id = %s",
                     (statut, json.dumps(result) if result is not None else None, job_id))


def test_en_vol_par_lecteur_app_et_nom(live):
    from oto_mcp import db
    assert db.apps.recipe_jobs_in_flight(ORG, 5, "brouillons", "lecteur") == 0
    j = _travail(db)
    _travail(db, sub="autre")
    _travail(db, app_id=6)
    _travail(db, alias="export")
    assert db.apps.recipe_jobs_in_flight(ORG, 5, "brouillons", "lecteur") == 1
    _statut(db, j, "claimed")
    assert db.apps.recipe_jobs_in_flight(ORG, 5, "brouillons", "lecteur") == 1
    _statut(db, j, "done")
    assert db.apps.recipe_jobs_in_flight(ORG, 5, "brouillons", "lecteur") == 0


def test_le_travail_d_une_recette_d_app(live):
    from oto_mcp import db
    j = _travail(db, alias="export")
    _statut(db, j, "done", {"outcome": "done", "recipe_receipt": {"ok": True}})
    lu = db.apps.app_recipe_job(ORG, j)
    assert (lu["app_id"], lu["app_recipe"], lu["sub"], lu["status"]) == ("5", "export", "lecteur", "done")
    assert lu["result"]["recipe_receipt"] == {"ok": True}
    assert db.apps.app_recipe_job(ORG + 1, j) is None, "une autre org"
    assert db.apps.app_recipe_job(ORG, _travail(db, marque=False)) is None, "pas d'une app"


def test_deux_accords_simultanes_n_enfilent_qu_un_travail(live):
    """Chaque accord est jugé avant le premier lancement : c'est l'enfilage qui tranche."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from oto_mcp import db
    n = 6
    depart = Barrier(n)
    charge = {"recipe": {"slug": "s", "version": 1, "scope": "org", "params": {}},
              "model_family": "recette", "app_id": 9, "app_recipe": "calcul"}

    def lancer(i):
        depart.wait()
        return db.apps.enqueue_recipe_job(ORG, 9, "calcul", "lecteur", charge, 10_000 + i)

    with ThreadPoolExecutor(n) as pool:
        ids = list(pool.map(lancer, range(n)))
    assert len([i for i in ids if i is not None]) == 1
    assert db.apps.recipe_jobs_in_flight(ORG, 9, "calcul", "lecteur") == 1
    # Un autre lecteur, une autre recette : leur propre file.
    assert db.apps.enqueue_recipe_job(ORG, 9, "calcul", "autre", {**charge}, 1)
    assert db.apps.enqueue_recipe_job(ORG, 9, "export", "lecteur",
                                      {**charge, "app_recipe": "export"}, 1)
