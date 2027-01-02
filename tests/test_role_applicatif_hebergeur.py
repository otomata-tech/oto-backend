"""Le contrôle du rôle applicatif sur une base créée par l'hébergeur (docs/role-applicatif.md).

La base est au rôle de l'hébergeur, le schéma au propriétaire de l'application, et l'ouverture
de la base au service a posé TEMPORARY et des privilèges par défaut. Ces deux points sont
admis, rien d'autre : chaque ouverture voisine est refusée, avec le libellé exact attendu."""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from oto_mcp import preparer_base, role_applicatif

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

PASSE = "role-applicatif-de-test"
TEMPORARY = "TEMPORARY sur la base"
PAR_DEFAUT = "privilèges par défaut public:S, public:f, public:r"


@pytest.fixture(scope="module")
def base(pg_dsn):
    """Une base au rôle de l'hébergeur, le schéma posé par un propriétaire ordinaire, puis
    ouverte au rôle du service comme l'hébergeur l'ouvre."""
    suffixe = uuid.uuid4().hex[:8]
    b = SimpleNamespace(nom=f"oto_test_{suffixe}", hebergeur=f"oto_test_heb_{suffixe}",
                        proprio=f"oto_test_prop_{suffixe}", role=f"oto_test_app_{suffixe}",
                        tiers=f"oto_test_tiers_{suffixe}")
    hote = pg_dsn.split("@", 1)[1].rsplit("/", 1)[0]
    b.root = pg_dsn.rsplit("/", 1)[0] + "/" + b.nom
    b.dsn_proprio = f"postgresql://{b.proprio}:{PASSE}@{hote}/{b.nom}"
    b.dsn_role = f"postgresql://{b.role}:{PASSE}@{hote}/{b.nom}"
    with psycopg.connect(pg_dsn, autocommit=True) as root:
        root.execute(f"CREATE ROLE {b.hebergeur} SUPERUSER NOLOGIN")
        root.execute(f"CREATE ROLE {b.tiers} NOLOGIN")
        for role in (b.proprio, b.role):
            root.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{PASSE}'")
        root.execute(f"CREATE DATABASE {b.nom} OWNER {b.hebergeur}")
    mp = pytest.MonkeyPatch()
    try:
        with psycopg.connect(b.root, autocommit=True) as conn:
            conn.execute(f"SET ROLE {b.hebergeur}")
            for ordre in (
                    f"REVOKE ALL ON DATABASE {b.nom} FROM PUBLIC",
                    f"GRANT ALL ON DATABASE {b.nom} TO {b.proprio}",
                    f"GRANT ALL ON SCHEMA public TO {b.proprio}",
                    f"ALTER DEFAULT PRIVILEGES GRANT ALL ON TABLES TO {b.proprio}",
                    "CREATE EXTENSION vector", "CREATE EXTENSION pg_trgm"):
                conn.execute(ordre)
        mp.setenv("DATABASE_URL", b.dsn_proprio)
        mp.delenv(role_applicatif.REGIME, raising=False)
        mp.delenv(role_applicatif.URL_DES_MIGRATIONS, raising=False)
        assert _preparer() == 0
        with psycopg.connect(b.root, autocommit=True) as conn:
            conn.execute(f"SET ROLE {b.hebergeur}")
            for ordre in (
                    f"GRANT CONNECT, TEMPORARY ON DATABASE {b.nom} TO {b.role}",
                    f"GRANT USAGE ON SCHEMA public TO {b.role}",
                    f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {b.role}",
                    f"GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO {b.role}",
                    *(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT {droit} TO {b.role}"
                      for droit in ("SELECT ON TABLES", "SELECT ON SEQUENCES",
                                    "EXECUTE ON FUNCTIONS"))):
                conn.execute(ordre)
        mp.setenv(role_applicatif.REGIME, b.role)
        mp.setenv(role_applicatif.URL_DES_MIGRATIONS, b.dsn_proprio)
        assert _preparer() == 0
        yield b
    finally:
        mp.undo()
        with psycopg.connect(pg_dsn, autocommit=True) as root:
            root.execute(f"DROP DATABASE IF EXISTS {b.nom} WITH (FORCE)")
            for role in (b.role, b.proprio, b.tiers, b.hebergeur):
                root.execute(f"DROP ROLE IF EXISTS {role}")


def _preparer() -> int:
    """L'étape des migrations, sur un pool neuf."""
    from oto_mcp.db import _conn
    avant, _conn._pool = _conn._pool, None
    try:
        return preparer_base.main(["preparer"])
    finally:
        if _conn._pool is not None:
            _conn._pool.close()
        _conn._pool = avant


def _exces(base, *ordres: str, sous: str | None = None) -> list[str]:
    """Ce que le contrôle refuse après `ordres`, joués sous `sous` (l'hébergeur par défaut)
    dans une transaction annulée."""
    with psycopg.connect(base.root, row_factory=dict_row) as conn:
        conn.execute(f"SET LOCAL ROLE {sous or base.hebergeur}")
        for ordre in ordres:
            conn.execute(ordre)
        conn.execute("RESET ROLE")
        exces = role_applicatif.exces_du_role(conn, base.role)
        conn.rollback()
    return exces


def test_les_deux_points_de_l_hebergeur_sont_admis(base, monkeypatch):
    """Ils sont bien là ; la livraison (fixture), le démarrage et la sonde passent."""
    from oto_mcp.db import _conn
    with psycopg.connect(base.dsn_role, row_factory=dict_row) as conn:
        r = conn.execute(
            "SELECT has_database_privilege(current_database(), 'TEMPORARY') AS t, "
            "(SELECT count(*) FROM pg_default_acl d, aclexplode(d.defaclacl) a "
            " WHERE a.grantee = (SELECT oid FROM pg_roles WHERE rolname = current_user)) AS d"
        ).fetchone()
        assert r == {"t": True, "d": 3}
        assert role_applicatif.exces_du_role(conn, base.role) == []
    monkeypatch.setenv(role_applicatif.REGIME, base.role)
    monkeypatch.setenv("DATABASE_URL", base.dsn_role)
    monkeypatch.delenv(role_applicatif.URL_DES_MIGRATIONS, raising=False)
    monkeypatch.setattr(_conn, "_pool", None)
    try:
        role_applicatif.controler_le_demarrage()
        assert role_applicatif.sonde()["role"] == base.role
    finally:
        if _conn._pool is not None:
            _conn._pool.close()


def test_une_entree_globale_qui_recopie_le_defaut_de_postgresql_est_admise(base):
    """Hors schéma, l'entrée recopie le droit que PostgreSQL donne seul à PUBLIC."""
    assert _exces(base, "ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO "
                  + base.role, f"ALTER DEFAULT PRIVILEGES GRANT USAGE ON TYPES TO {base.role}"
                  ) == []


# --- le cas : la base est à un autre que le propriétaire du schéma ----------------------

def test_la_base_du_proprietaire_du_schema_garde_le_controle_entier(base):
    assert _exces(base, f"ALTER DATABASE {base.nom} OWNER TO {base.proprio}"
                  ) == [TEMPORARY, PAR_DEFAUT]


def test_un_proprietaire_du_schema_membre_de_l_hebergeur_garde_le_controle_entier(base):
    assert _exces(base, f"GRANT {base.hebergeur} TO {base.proprio}") == [TEMPORARY, PAR_DEFAUT]


def test_un_schema_sans_relation_garde_le_controle_entier(base):
    """Aucune relation, aucun propriétaire à comparer : rien n'est admis."""
    exces = _exces(base, "CREATE SCHEMA vide", "SET LOCAL search_path TO vide")
    assert TEMPORARY in exces and PAR_DEFAUT in exces


def test_un_role_membre_de_l_hebergeur_est_refuse(base):
    """Refusé comme membre, et aucun des deux points n'est admis pour lui."""
    exces = _exces(base, f"GRANT {base.hebergeur} TO {base.role}")
    assert any(e.startswith(f"membre de {base.hebergeur}") for e in exces)
    assert TEMPORARY in exces and PAR_DEFAUT in exces


# --- TEMPORARY, et rien d'autre sur la base ---------------------------------------------

@pytest.mark.parametrize("ordre,attendu", [
    ("GRANT CREATE ON DATABASE {nom} TO {role}", ["CREATE sur la base"]),
    ("GRANT CREATE ON DATABASE {nom} TO PUBLIC", ["CREATE sur la base"]),
    ("GRANT TEMPORARY ON DATABASE {nom} TO PUBLIC", [TEMPORARY]),
    ("GRANT TEMPORARY ON DATABASE {nom} TO {role} WITH GRANT OPTION",
     ["droits transmissibles (GRANT OPTION) {nom}:TEMPORARY"]),
])
def test_un_autre_droit_sur_la_base_est_refuse(base, ordre, attendu):
    assert _exces(base, ordre.format(**vars(base))) == [a.format(**vars(base)) for a in attendu]


# --- les privilèges par défaut ----------------------------------------------------------

def test_un_privilege_par_defaut_du_proprietaire_est_refuse(base):
    assert _exces(base, "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO "
                  + base.role, sous=base.proprio) == ["privilèges par défaut public:r"]


def test_un_privilege_par_defaut_d_un_tiers_est_refuse(base):
    """Un poseur qui ne possède rien, mais n'est pas le propriétaire de la base."""
    assert _exces(base, "ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO "
                  + base.role, sous=base.tiers) == ["privilèges par défaut *:r"]


@pytest.mark.parametrize("ordre", [
    "CREATE FUNCTION f_h() RETURNS int LANGUAGE sql AS 'SELECT 1'; "
    "REVOKE ALL ON FUNCTION f_h() FROM {role}",
    "CREATE TYPE t_h AS ENUM ('a')",
    "CREATE COLLATION c_h FROM \"C\"",
    "CREATE OPERATOR FAMILY of_h USING btree",
    "CREATE OPERATOR === (LEFTARG = int, RIGHTARG = int, FUNCTION = int4eq)",
    "CREATE OPERATOR CLASS oc_h FOR TYPE int USING btree AS OPERATOR 1 <; "
    "ALTER OPERATOR FAMILY oc_h USING btree OWNER TO {proprio}",
    "CREATE CONVERSION cv_h FOR 'LATIN1' TO 'UTF8' FROM iso8859_1_to_utf8",
    "CREATE TEXT SEARCH CONFIGURATION tc_h (COPY = pg_catalog.simple)",
    "CREATE TEXT SEARCH DICTIONARY td_h (TEMPLATE = pg_catalog.simple)",
    "CREATE STATISTICS st_h ON id, name FROM orgs",
], ids=lambda o: " ".join(o.split()[1:4]))
def test_un_poseur_qui_possede_un_objet_du_schema_est_refuse(base, ordre):
    assert _exces(base, *ordre.format(**vars(base)).split("; ")) == [PAR_DEFAUT]


def test_une_relation_de_l_hebergeur_dans_le_schema_ferme_les_deux_points(base):
    exces = _exces(base, "CREATE TABLE intruse (i int)", f"REVOKE ALL ON intruse FROM {base.role}")
    assert exces == [TEMPORARY, PAR_DEFAUT]


@pytest.mark.parametrize("ordre", [
    "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO PUBLIC",
    "ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO PUBLIC",
    "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT EXECUTE ON FUNCTIONS TO PUBLIC",
])
def test_un_privilege_par_defaut_a_public_en_plus_est_refuse(base, ordre):
    assert _exces(base, ordre) == [PAR_DEFAUT]
