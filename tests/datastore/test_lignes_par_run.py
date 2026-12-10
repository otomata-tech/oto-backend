"""Les lignes que tient un run se trouvent par l'index, pas en parcourant la table.

`datastore_active_leases_of` et `datastore_release_by_run` filtrent sur
`claimed_run = %s`. Sans index sur cette colonne, chaque appel (une résolution de
tableau sous un run, chaque `run_finish`) parcourait toute la table des lignes : sur une
base servie, plusieurs fois par minute, la table entière pour quelques lignes réservées.

Jugé au PLAN, sur un PostgreSQL réel et un tableau assez gros pour que le planificateur
ait le choix : un index partiel ne se simule pas.
"""
from __future__ import annotations

import uuid


def _plan(conn, sql: str, params: tuple) -> str:
    return "\n".join(r["QUERY PLAN"] for r in conn.execute(
        "EXPLAIN " + sql, params).fetchall())


def test_les_lignes_d_un_run_passent_par_l_index(live):
    from oto_mcp import db
    from oto_mcp.db import rowlock
    from oto_mcp.db._conn import _connect

    ns_id = db.create_datastore("user", "sub-agent", "run-" + uuid.uuid4().hex[:6])
    with _connect() as conn:
        conn.execute(
            "INSERT INTO datastore_rows (ns_id, row_id, data) "
            "SELECT %s, 'r' || lpad(g::text, 6, '0'), jsonb_build_object('n', g) "
            "FROM generate_series(1, 20000) g", (ns_id,))
        # Quelques lignes réservées, comme en production : une poignée sur la table.
        conn.execute(
            "UPDATE datastore_rows SET claimed_by = 'w', claimed_run = 'run-' || row_id, "
            "claimed_until = NOW() + interval '5 minutes' "
            "WHERE ns_id = %s AND row_id <= 'r000020'", (ns_id,))
        conn.execute("ANALYZE datastore_rows")

        # Les deux formes servies, mot pour mot (`rowlock.datastore_active_leases_of`,
        # `rowlock._relacher("claimed_run = %s", …)`).
        baux = _plan(conn,
                     "SELECT ns_id, row_id, claimed_by, claimed_until FROM datastore_rows "
                     "WHERE claimed_run = %s AND claimed_until IS NOT NULL "
                     "AND claimed_until > NOW() ORDER BY claimed_until ASC",
                     ("run-r000007",))
        relache = _plan(conn,
                        "SELECT ns_id, row_id FROM datastore_rows "
                        "WHERE claimed_run = %s AND claimed_by IS NOT NULL "
                        "ORDER BY ns_id, row_id FOR UPDATE",
                        ("run-r000007",))

    for plan in (baux, relache):
        assert rowlock.INDEX_PAR_RUN.nom in plan, plan
        assert "Seq Scan on datastore_rows" not in plan, plan


def test_l_index_par_run_est_au_registre_du_geste_manuel():
    """Le geste manuel (`oto-mcp maintenance index-concurrents <révision>`) ne sait poser
    que ce que le registre déclare."""
    from oto_mcp.db import index_concurrent, rowlock
    assert index_concurrent.index_de_revision(rowlock.REVISION_LIGNES_PAR_RUN) == (
        rowlock.INDEX_PAR_RUN,)
