"""Les séquences dans la table des droits du rôle applicatif (docs/role-applicatif.md).

Une séquence possédée par une colonne (SERIAL, `OWNED BY`, identité) se déclare
« table.colonne » : son nom suit la table à sa naissance, pas à son renommage. Une base
historique garde donc l'ancien nom (`tool_calls` née `tool_call_log` garde
`tool_call_log_id_seq`), qu'une base neuve n'a jamais. La comparaison passe par la
colonne propriétaire, le GRANT vise le nom réel. Une séquence autonome garde son nom.

La base historique est montée ici par le chemin réel : l'ancienne table `tool_call_log`
(DDL d'avant le 13/06/2026), puis l'étape des migrations (`oto-mcp base preparer`), dont
le démarrage renomme la table (`db._init._migrate_tool_call_log`)."""
from __future__ import annotations

import uuid

import pytest

from oto_mcp import preparer_base, role_applicatif
from oto_mcp.db import droits_du_role

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

ROLE_ENV, URL_ENV = role_applicatif.REGIME, role_applicatif.URL_DES_MIGRATIONS
MOT_DE_PASSE = "role-applicatif-de-test"

# La table du journal des appels avant son renommage en `tool_calls` (commit du
# 13/06/2026) : sa séquence est née `tool_call_log_id_seq`.
_TOOL_CALL_LOG_D_AVANT = """
CREATE TABLE tool_call_log (
    id BIGSERIAL PRIMARY KEY,
    sub TEXT,
    tool_name TEXT NOT NULL,
    called_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    duration_ms INTEGER,
    ok BOOLEAN NOT NULL DEFAULT TRUE,
    error TEXT
);
INSERT INTO tool_call_log (sub, tool_name) VALUES ('sub-historique', 'outil_d_avant');
"""


def test_une_sequence_declaree_par_sa_colonne_vise_une_table_declaree():
    """« table.colonne » : une séquence, dont la table est elle-même déclarée."""
    for objet, privileges in droits_du_role.DROITS.items():
        if "." in objet:
            assert privileges == droits_du_role.SEQUENCE, objet
            assert objet.split(".", 1)[0] in droits_du_role.DROITS, objet


@pytest.fixture(scope="module")
def base(pg_module_dsn, pg_dsn):
    """Une base historique (l'ancienne `tool_call_log`, une ligne), un rôle applicatif sans
    droit, et l'étape des migrations jouée sous le propriétaire. Rend (DSN du
    propriétaire, DSN du rôle, nom du rôle)."""
    role = "oto_test_app_" + uuid.uuid4().hex[:8]
    with psycopg.connect(pg_dsn, autocommit=True) as root:
        root.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{MOT_DE_PASSE}'")
    with psycopg.connect(pg_module_dsn, autocommit=True) as proprio:
        proprio.execute(_TOOL_CALL_LOG_D_AVANT)
    hote_et_base = pg_module_dsn.split("@", 1)[1]
    dsn_role = f"postgresql://{role}:{MOT_DE_PASSE}@{hote_et_base}"
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid:1/nope")
    mp.setenv(ROLE_ENV, role)
    mp.setenv(URL_ENV, pg_module_dsn)
    try:
        assert preparer_base.main(["preparer"]) == 0
        yield pg_module_dsn, dsn_role, role
    finally:
        mp.undo()
        with psycopg.connect(pg_module_dsn, autocommit=True) as proprio:
            proprio.execute(f"DROP OWNED BY {role}")
        with psycopg.connect(pg_dsn, autocommit=True) as root:
            root.execute(f"DROP ROLE IF EXISTS {role}")


def _proprio(base):
    return psycopg.connect(base[0], row_factory=dict_row)


def _usage(conn, role: str, sequence: str) -> bool:
    return conn.execute("SELECT has_sequence_privilege(%s, %s, 'USAGE') AS u",
                        (role, sequence)).fetchone()["u"]


def test_la_base_historique_garde_l_ancien_nom_de_la_sequence(base):
    """Le cas à reproduire : la table renommée, sa séquence non."""
    with _proprio(base) as conn:
        assert conn.execute("SELECT pg_get_serial_sequence('tool_calls', 'id') AS s"
                            ).fetchone()["s"] == "public.tool_call_log_id_seq"
        assert conn.execute("SELECT to_regclass('tool_calls_id_seq') AS s"
                            ).fetchone()["s"] is None
        objets = role_applicatif.objets_du_schema(conn)
    assert objets["tool_calls.id"] == ("tool_call_log_id_seq", True)


def test_sur_la_base_historique_les_droits_sont_exactement_la_table(base):
    with _proprio(base) as conn:
        assert role_applicatif.ecarts(conn, base[2]) == (set(), set())
        assert _usage(conn, base[2], "tool_call_log_id_seq")


def test_le_role_ecrit_dans_la_table_renommee(base):
    """Le GRANT a visé le nom réel : `nextval` passe sous le rôle."""
    with psycopg.connect(base[1], row_factory=dict_row) as conn:
        role_applicatif.verifier_le_role(conn, base[2])
        nouvel_id = conn.execute(
            "INSERT INTO tool_calls (tool) VALUES ('outil_d_aujourd_hui') RETURNING id"
        ).fetchone()["id"]
        assert nouvel_id == 2  # la ligne d'avant a pris 1 sur la même séquence


def test_la_sequence_autonome_reste_declaree_par_son_nom(base):
    """`resource_grants_share_id_seq` n'a pas de colonne propriétaire : son nom fait foi."""
    with _proprio(base) as conn:
        objets = role_applicatif.objets_du_schema(conn)
        assert objets["resource_grants_share_id_seq"] == ("resource_grants_share_id_seq", True)
        assert _usage(conn, base[2], "resource_grants_share_id_seq")
    assert "resource_grants_share_id_seq" in droits_du_role.DROITS


def _tables_hors_nom(conn) -> None:
    """Une séquence SERIAL renommée, une séquence d'identité renommée, une SERIAL au nom
    de sa naissance : aucune ne porte le nom `<table>_<colonne>_seq` sauf la dernière."""
    conn.execute("CREATE TABLE seq_serie (id bigserial PRIMARY KEY, n int)")
    conn.execute("ALTER SEQUENCE seq_serie_id_seq RENAME TO seq_d_un_autre_nom")
    conn.execute("CREATE TABLE seq_identite (id bigint GENERATED BY DEFAULT AS IDENTITY)")
    conn.execute("ALTER SEQUENCE seq_identite_id_seq RENAME TO seq_identite_d_avant")


def test_une_sequence_au_nom_d_une_autre_table_passe_par_sa_colonne(base, monkeypatch):
    """Déclarée « table.colonne », la séquence passe la comparaison sous n'importe quel
    nom, et le GRANT vise ce nom réel. Rien n'est commité."""
    role = base[2]
    for objet, droits in (("seq_serie", droits_du_role.DML),
                          ("seq_serie.id", droits_du_role.SEQUENCE),
                          ("seq_identite", droits_du_role.DML),
                          ("seq_identite.id", droits_du_role.SEQUENCE)):
        monkeypatch.setitem(droits_du_role.DROITS, objet, droits)
    with _proprio(base) as conn:
        _tables_hors_nom(conn)
        role_applicatif.appliquer(conn, role)
        assert role_applicatif.ecarts(conn, role) == (set(), set())
        assert _usage(conn, role, "seq_d_un_autre_nom")
        assert _usage(conn, role, "seq_identite_d_avant")
        conn.rollback()


def test_une_sequence_possedee_declaree_par_son_nom_est_refusee(base, monkeypatch):
    """Une séquence possédée n'a qu'une désignation : sa colonne. Déclarée par son nom,
    elle fait échouer la comparaison, et les deux côtés de l'écart sont nommés."""
    monkeypatch.setitem(droits_du_role.DROITS, "seq_serie", droits_du_role.DML)
    monkeypatch.setitem(droits_du_role.DROITS, "seq_d_un_autre_nom", droits_du_role.SEQUENCE)
    monkeypatch.setitem(droits_du_role.DROITS, "seq_identite", droits_du_role.DML)
    monkeypatch.setitem(droits_du_role.DROITS, "seq_identite.id", droits_du_role.SEQUENCE)
    with _proprio(base) as conn:
        _tables_hors_nom(conn)
        with pytest.raises(role_applicatif.RegimeIncoherent,
                           match=r"sans droits déclarés \['seq_serie\.id'\], objets déclarés "
                                 r"absents \['seq_d_un_autre_nom'\]"):
            role_applicatif.appliquer(conn, base[2])
        conn.rollback()
