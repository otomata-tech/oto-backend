"""Qui voit un agent, et le partage par défaut d'une org — en base.

1. `visibilites_d_agents` dit, en UNE requête, qui voit chaque agent au-delà de son
   propriétaire : le rôle du partage VIVANT à l'org, et le nombre de personnes nommées.
2. `orgs.default_sharing` se pose et se relit tel quel (la validation est au module de
   capacité, `test_partage_par_defaut.py` ; un agent n'en a plus depuis le 01/12/2026,
   une app oui).
Joué sur une vraie base.
"""
from __future__ import annotations

import psycopg

ORG = 8310


def _agent(db, org=ORG, **kw):
    return db.create_trigger(org, "proprio", procedure="veille", tz="UTC", tools=["a"],
                             cron="0 8 * * *", **kw)


def test_qui_voit_chaque_agent(live, pg_module_dsn):
    from oto_mcp import db
    a, b, c, d = _agent(db), _agent(db), _agent(db), _agent(db)
    db.grant_resource("runner_trigger", str(a["id"]), "org", str(ORG), role="editor")
    db.grant_resource("runner_trigger", str(a["id"]), "user", "x", role="viewer")
    db.grant_resource("runner_trigger", str(b["id"]), "org", str(ORG), role="viewer")
    db.grant_resource("runner_trigger", str(c["id"]), "org", str(ORG), role="editor")
    with psycopg.connect(pg_module_dsn, autocommit=True) as conn:
        conn.execute("UPDATE resource_grants SET expires_at = NOW() - interval '1 day' "
                     "WHERE resource_id = %s", (str(c["id"]),))
    assert db.visibilites_d_agents([a["id"], b["id"], c["id"], d["id"]], ORG) == {
        a["id"]: {"org": "editor", "people": 1},
        b["id"]: {"org": "viewer", "people": 0},
        c["id"]: {"org": None, "people": 0},   # échu : ne donne plus rien
        d["id"]: {"org": None, "people": 0},
    }
    # Un partage à une AUTRE org ne rend pas l'agent visible dans la sienne.
    assert db.visibilites_d_agents([b["id"]], ORG + 1)[b["id"]]["org"] is None
    assert db.visibilites_d_agents([], ORG) == {}


def test_le_reglage_se_pose_et_se_relit(live, pg_module_dsn):
    from oto_mcp import db
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        org = c.execute("INSERT INTO orgs (name) VALUES ('Réglage') RETURNING id"
                        ).fetchone()[0]
    assert db.partage_par_defaut_stocke(org) is None, "une org d'avant : rien de posé"
    assert db.poser_partage_par_defaut(org, {"app": "lecture"})
    assert db.partage_par_defaut_stocke(org) == {"app": "lecture"}
    assert db.poser_partage_par_defaut(org, None)
    assert db.partage_par_defaut_stocke(org) is None
    assert db.poser_partage_par_defaut(10**12, {"app": "lecture"}) is False
