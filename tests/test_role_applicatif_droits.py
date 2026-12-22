"""La table des droits du rôle applicatif, sur une vraie base (docs/role-applicatif.md).

L'étape des migrations (`oto-mcp base preparer`, rôle déclaré) rejoue la table dans la
transaction du schéma : retrait total, puis `db/droits_du_role.DROITS`. Le service, sous le
rôle, ne peut que du DML ; son démarrage refuse un rôle trop puissant ou incomplet, et la
sonde (`maintenance role-applicatif`) voit tout écart."""
from __future__ import annotations

import uuid

import pytest

from oto_mcp import preparer_base, role_applicatif
from oto_mcp.db import droits_du_role

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

ROLE_ENV, URL_ENV = role_applicatif.REGIME, role_applicatif.URL_DES_MIGRATIONS
EXIGE_ENV = role_applicatif.EXIGE
MOT_DE_PASSE = "role-applicatif-de-test"


def test_la_table_ne_donne_rien_au_registre_ni_rien_au_dela_du_dml():
    assert not set(droits_du_role.NON_ACCORDES) & set(droits_du_role.DROITS)
    permis = {"SELECT", "INSERT", "UPDATE", "DELETE", "USAGE"}
    assert {p for ps in droits_du_role.DROITS.values() for p in ps} <= permis


@pytest.fixture(scope="module")
def base(pg_module_dsn, pg_dsn):
    """Une base neuve, un rôle applicatif sans aucun droit, et le schéma posé par l'étape des
    migrations sous le propriétaire. Rend (DSN du propriétaire, DSN du rôle, nom du rôle)."""
    role = "oto_test_app_" + uuid.uuid4().hex[:8]
    with psycopg.connect(pg_dsn, autocommit=True) as root:
        root.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{MOT_DE_PASSE}'")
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


def _sous_le_role(base):
    return psycopg.connect(base[1], row_factory=dict_row)


def test_apres_la_livraison_les_droits_sont_exactement_la_table(base):
    with _proprio(base) as conn:
        assert role_applicatif.ecarts(conn, base[2]) == (set(), set())


def test_le_role_fait_du_dml_et_rien_d_autre(base):
    with _sous_le_role(base) as conn:
        role_applicatif.verifier_le_role(conn, base[2])
        conn.execute("SELECT count(*) FROM orgs").fetchone()
        conn.execute("SELECT system_identifier FROM pg_control_system()").fetchone()
    for ordre in ("CREATE TABLE intrus (i int)", "TRUNCATE orgs",
                  "ALTER TABLE orgs ADD COLUMN intrus int",
                  "CREATE INDEX intrus ON orgs (id)", "SELECT * FROM alembic_version",
                  "CREATE TEMPORARY TABLE intrus (i int)"):
        with _sous_le_role(base) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(ordre)


def test_le_demarrage_passe_sous_le_role(base, monkeypatch):
    from oto_mcp.db import _conn
    monkeypatch.setenv(ROLE_ENV, base[2])
    monkeypatch.setenv("DATABASE_URL", base[1])
    monkeypatch.delenv(URL_ENV, raising=False)
    monkeypatch.setattr(_conn, "_pool", None)
    try:
        role_applicatif.controler_le_demarrage()
        assert role_applicatif.sonde()["role"] == base[2]
    finally:
        if _conn._pool is not None:
            _conn._pool.close()


def test_le_demarrage_refuse_le_proprietaire(base, monkeypatch):
    from oto_mcp.db import _conn
    monkeypatch.setenv(ROLE_ENV, base[2])
    monkeypatch.setenv("DATABASE_URL", base[0])
    monkeypatch.setattr(_conn, "_pool", None)
    try:
        with pytest.raises(role_applicatif.RegimeIncoherent, match="pas sous le rôle"):
            role_applicatif.controler_le_demarrage()
    finally:
        if _conn._pool is not None:
            _conn._pool.close()
    with _proprio(base) as conn, pytest.raises(role_applicatif.RegimeIncoherent):
        # Sous son propre nom, le propriétaire n'est pas un rôle applicatif non plus.
        role_applicatif.verifier_le_role(conn, conn.execute(
            "SELECT current_user AS u").fetchone()["u"])


def _sous_le_service(base, monkeypatch, fn, *, dsn=None, role=True, exige=False):
    """Joue `fn` avec la connexion du service (le pool) : sous le rôle applicatif par
    défaut, sous `dsn` sinon ; rôle déclaré ou non ; instance déclarée basculée ou non."""
    from oto_mcp.db import _conn
    if role:
        monkeypatch.setenv(ROLE_ENV, base[2])
    else:
        monkeypatch.delenv(ROLE_ENV, raising=False)
    if exige:
        monkeypatch.setenv(EXIGE_ENV, "1")
    else:
        monkeypatch.delenv(EXIGE_ENV, raising=False)
    monkeypatch.setenv("DATABASE_URL", dsn or base[1])
    monkeypatch.delenv(URL_ENV, raising=False)
    monkeypatch.setattr(_conn, "_pool", None)
    try:
        return fn()
    finally:
        if _conn._pool is not None:
            _conn._pool.close()
        monkeypatch.setattr(_conn, "_pool", None)


def _livrer(base, monkeypatch):
    monkeypatch.setenv(ROLE_ENV, base[2])
    monkeypatch.setenv("DATABASE_URL", "postgresql://role-applicatif.invalid:1/nope")
    monkeypatch.setenv(URL_ENV, base[0])
    from oto_mcp.db import _conn
    try:
        return preparer_base.main(["preparer"])
    finally:
        if _conn._pool is not None:
            _conn._pool.close()
        monkeypatch.setattr(_conn, "_pool", None)


def test_un_droit_manquant_refuse_le_demarrage_puis_la_livraison_le_rattrape(base, monkeypatch):
    role = base[2]
    with _proprio(base) as conn:
        conn.execute(f"REVOKE DELETE ON projects FROM {role}")
        conn.execute(f"GRANT SELECT (name) ON tenants TO {role}")
        conn.commit()
        manquants, en_trop = role_applicatif.ecarts(conn, role)
    assert manquants == {("projects", "DELETE", None)}
    assert en_trop == {("tenants", "SELECT", "name")}
    with pytest.raises(role_applicatif.RegimeIncoherent, match="projects:DELETE"):
        _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)
    with pytest.raises(role_applicatif.RegimeIncoherent, match="tenants.name:SELECT"):
        _sous_le_service(base, monkeypatch, role_applicatif.sonde)
    assert _livrer(base, monkeypatch) == 0
    with _proprio(base) as conn:
        assert role_applicatif.ecarts(conn, role) == (set(), set())


@pytest.mark.parametrize("geste,motif", [
    ("GRANT TRUNCATE ON orgs TO {role}", "orgs:TRUNCATE"),
    ("GRANT REFERENCES (id) ON orgs TO {role}", "orgs.id:REFERENCES"),
    ("GRANT TRIGGER ON orgs TO PUBLIC", r"orgs:TRIGGER \(PUBLIC\)"),
])
def test_un_droit_hors_dml_refuse_le_demarrage(base, monkeypatch, geste, motif):
    """Hors SELECT, INSERT, UPDATE, DELETE, USAGE : refus au démarrage, au rôle comme à
    PUBLIC. La livraison retire ce qui est au rôle ; un droit à PUBLIC la fait échouer."""
    role = base[2]
    with _proprio(base) as conn:
        conn.execute(geste.format(role=role))
        conn.commit()
    try:
        with pytest.raises(role_applicatif.RegimeIncoherent, match=motif):
            _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)
        assert _livrer(base, monkeypatch) == (1 if "PUBLIC" in geste else 0)
    finally:
        with _proprio(base) as conn:
            conn.execute("REVOKE TRIGGER ON orgs FROM PUBLIC")
            conn.commit()
        assert _livrer(base, monkeypatch) == 0


def test_sans_lecture_de_la_conservation_la_sonde_nomme_l_ecart(base, monkeypatch):
    """La sonde lit les baisses en attente APRÈS ses contrôles : SELECT retiré sur la
    table de conservation, elle nomme le droit manquant, pas une erreur SQL."""
    role = base[2]
    with _proprio(base) as conn:
        conn.execute(f"REVOKE SELECT ON lectures_sensibles_conservation FROM {role}")
        conn.commit()
    try:
        with pytest.raises(role_applicatif.RegimeIncoherent,
                           match=r"manquants \[.*lectures_sensibles_conservation:SELECT"):
            _sous_le_service(base, monkeypatch, role_applicatif.sonde)
    finally:
        assert _livrer(base, monkeypatch) == 0


@pytest.mark.parametrize("geste,motif", [
    ("ALTER ROLE {role} CREATEDB", "CREATEDB"),
    ("GRANT CREATE ON SCHEMA public TO {role}", "CREATE sur le schéma public"),
    ("CREATE SCHEMA annexe_{suffixe}; GRANT CREATE ON SCHEMA annexe_{suffixe} TO {role}",
     "CREATE sur le schéma annexe_"),
    ("GRANT CREATE ON DATABASE {base} TO {role}", "CREATE sur la base"),
    ("CREATE ROLE groupe_{suffixe} NOINHERIT; GRANT groupe_{suffixe} TO {role}",
     "membre de groupe_"),
    ("CREATE FUNCTION f_{suffixe}() RETURNS int LANGUAGE sql AS 'SELECT 1'; "
     "ALTER FUNCTION f_{suffixe}() OWNER TO {role}", "propriétaire d'objets"),
    ("CREATE TYPE t_{suffixe} AS (i int); ALTER TYPE t_{suffixe} OWNER TO {role}",
     "propriétaire d'objets"),
    ("GRANT SELECT ON alembic_version TO PUBLIC",
     r"droits à PUBLIC dans le schéma alembic_version:SELECT"),
    ("GRANT INSERT (name) ON tenants TO PUBLIC",
     r"droits à PUBLIC dans le schéma tenants.name:INSERT"),
    ("CREATE SCHEMA annexe_{suffixe}; CREATE TABLE annexe_{suffixe}.t (i int); "
     "GRANT SELECT ON annexe_{suffixe}.t TO {role}", r"droits hors du schéma annexe_\w+\.t:SELECT"),
    ("CREATE SCHEMA annexe_{suffixe}; GRANT USAGE ON SCHEMA annexe_{suffixe} TO {role}",
     r"droits hors du schéma annexe_\w+:USAGE"),
    ("CREATE FUNCTION f_{suffixe}() RETURNS int LANGUAGE sql SECURITY DEFINER "
     "AS 'SELECT 1'", r"fonctions SECURITY DEFINER f_\w+\(\)"),
    ("CREATE SCHEMA annexe_{suffixe}; CREATE FUNCTION annexe_{suffixe}.f() RETURNS int "
     "LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'",
     r"exécutables par PUBLIC hors du schéma annexe_\w+\.f\(\)"),
    ("CREATE SCHEMA annexe_{suffixe}; CREATE TABLE annexe_{suffixe}.t (i int); "
     "GRANT SELECT ON annexe_{suffixe}.t TO PUBLIC",
     r"droits à PUBLIC hors du schéma annexe_\w+\.t:SELECT"),
    ("GRANT USAGE ON SCHEMA public TO {role} WITH GRANT OPTION",
     r"GRANT OPTION\) public:USAGE"),
    ("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {role}",
     r"privilèges par défaut public:r"),
])
def test_un_role_trop_puissant_est_refuse_par_le_demarrage_et_la_livraison(
        base, pg_dsn, monkeypatch, geste, motif):
    """Le même prédicat (`exces_du_role`) au démarrage et à la livraison."""
    role, suffixe = base[2], uuid.uuid4().hex[:6]
    nom_base = base[0].rsplit("/", 1)[1].split("?")[0]
    ordres = geste.format(role=role, suffixe=suffixe, base=nom_base).split("; ")
    defaire = []
    with psycopg.connect(pg_dsn, autocommit=True) as root, \
            psycopg.connect(base[0], autocommit=True) as proprio:
        for ordre in ordres:
            # Rôles et attributs de rôle : par le superutilisateur du banc.
            (root if ordre.startswith(("ALTER ROLE", "CREATE ROLE", "GRANT groupe"))
             else proprio).execute(ordre)
    try:
        with pytest.raises(role_applicatif.RegimeIncoherent, match=motif):
            _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)
        assert _livrer(base, monkeypatch) == 1
    finally:
        with psycopg.connect(pg_dsn, autocommit=True) as root, \
                psycopg.connect(base[0], autocommit=True) as proprio:
            proprio.execute(f"DROP FUNCTION IF EXISTS f_{suffixe}()")
            proprio.execute(f"DROP TYPE IF EXISTS t_{suffixe}")
            proprio.execute(f"DROP SCHEMA IF EXISTS annexe_{suffixe} CASCADE")
            proprio.execute("REVOKE SELECT ON alembic_version FROM PUBLIC")
            proprio.execute("REVOKE INSERT (name) ON tenants FROM PUBLIC")
            proprio.execute(f"REVOKE CREATE ON SCHEMA public FROM {role}")
            proprio.execute(f"REVOKE USAGE ON SCHEMA public FROM {role}")
            proprio.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                            f"REVOKE SELECT ON TABLES FROM {role}")
            proprio.execute(f"REVOKE CREATE ON DATABASE {nom_base} FROM {role}")
            root.execute(f"ALTER ROLE {role} NOCREATEDB")
            root.execute(f"DROP ROLE IF EXISTS groupe_{suffixe}")
        assert _livrer(base, monkeypatch) == 0


def test_les_objets_d_extension_hors_du_schema_n_entrent_pas_dans_le_controle(
        base, monkeypatch):
    """Une vue ou une fonction d'extension ouverte à PUBLIC hors du schéma (le cas de
    `pg_stat_statements`) : ni le démarrage ni la livraison ne la refusent. Le banc
    rattache ses objets à une extension présente partout (`plpgsql`)."""
    annexe = "annexe_" + uuid.uuid4().hex[:6]
    with psycopg.connect(base[0], autocommit=True) as proprio:
        proprio.execute(f"CREATE SCHEMA {annexe}")
        proprio.execute(f"CREATE TABLE {annexe}.t (i int)")
        proprio.execute(f"GRANT SELECT ON {annexe}.t TO PUBLIC")
        proprio.execute(f"CREATE FUNCTION {annexe}.f() RETURNS int LANGUAGE sql "
                        "SECURITY DEFINER AS 'SELECT 1'")
        proprio.execute(f"ALTER EXTENSION plpgsql ADD TABLE {annexe}.t")
        proprio.execute(f"ALTER EXTENSION plpgsql ADD FUNCTION {annexe}.f()")
    try:
        _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)
        assert _livrer(base, monkeypatch) == 0
    finally:
        with psycopg.connect(base[0], autocommit=True) as proprio:
            proprio.execute(f"ALTER EXTENSION plpgsql DROP TABLE {annexe}.t")
            proprio.execute(f"ALTER EXTENSION plpgsql DROP FUNCTION {annexe}.f()")
            proprio.execute(f"DROP SCHEMA {annexe} CASCADE")


def test_un_droit_transmissible_refuse_le_demarrage(base, monkeypatch):
    """Reçu avec GRANT OPTION : refus au démarrage ; la livraison le retire."""
    role = base[2]
    with _proprio(base) as conn:
        conn.execute(f"GRANT SELECT ON orgs TO {role} WITH GRANT OPTION")
        conn.commit()
    with pytest.raises(role_applicatif.RegimeIncoherent, match=r"GRANT OPTION\) orgs:SELECT"):
        _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)
    assert _livrer(base, monkeypatch) == 0
    _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)


# --- la fonction SECURITY DEFINER admise, telle que posée -------------------------------

def _poser_la_purge(base):
    from oto_mcp.db import lectures_sensibles as journal
    with psycopg.connect(base[0], autocommit=True) as proprio:
        proprio.execute(journal.FONCTION_PURGE)


def test_la_purge_posee_telle_quelle_est_admise(base, monkeypatch):
    _poser_la_purge(base)
    with _proprio(base) as conn:
        r = conn.execute("SELECT proconfig, prosecdef FROM pg_proc "
                         "WHERE proname = 'lectures_sensibles_purger'").fetchone()
    assert r["prosecdef"] and r["proconfig"] == ["search_path=public, pg_temp"]
    _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)


@pytest.mark.parametrize("geste", [
    "GRANT EXECUTE ON FUNCTION lectures_sensibles_purger() TO PUBLIC",
    "ALTER FUNCTION lectures_sensibles_purger() RESET search_path",
    "ALTER FUNCTION lectures_sensibles_purger() SET search_path = public",
    "ALTER FUNCTION lectures_sensibles_purger() SET work_mem = '1MB'",
    "CREATE OR REPLACE FUNCTION lectures_sensibles_purger() RETURNS bigint "
    "LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp "
    "AS $$BEGIN RETURN 0; END$$",
])
def test_la_purge_n_est_admise_que_telle_que_posee(base, monkeypatch, geste):
    """L'admission est nommée : corps, réglages et droits de la fonction posée."""
    _poser_la_purge(base)
    with psycopg.connect(base[0], autocommit=True) as proprio:
        proprio.execute(geste)
    try:
        with pytest.raises(role_applicatif.RegimeIncoherent,
                           match=r"SECURITY DEFINER lectures_sensibles_purger\(\)"):
            _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)
    finally:
        _poser_la_purge(base)
    _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)


def test_la_purge_d_un_autre_proprietaire_n_est_pas_admise(base, pg_dsn, monkeypatch):
    _poser_la_purge(base)
    autre = "oto_test_autre_" + uuid.uuid4().hex[:6]
    with psycopg.connect(pg_dsn, autocommit=True) as root:
        root.execute(f"CREATE ROLE {autre} NOLOGIN")
    with psycopg.connect(base[0], autocommit=True) as proprio:
        proprio.execute(f"ALTER FUNCTION lectures_sensibles_purger() OWNER TO {autre}")
    try:
        with pytest.raises(role_applicatif.RegimeIncoherent,
                           match=r"SECURITY DEFINER lectures_sensibles_purger\(\)"):
            _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)
    finally:
        with psycopg.connect(base[0], autocommit=True) as proprio:
            proprio.execute("ALTER FUNCTION lectures_sensibles_purger() OWNER TO "
                            "CURRENT_USER")
        _poser_la_purge(base)
        with psycopg.connect(pg_dsn, autocommit=True) as root:
            root.execute(f"DROP ROLE IF EXISTS {autre}")


def _temporary(conn, role):
    return conn.execute("SELECT has_database_privilege(%s, current_database(), 'TEMPORARY') "
                        "AS t", (role,)).fetchone()["t"]


def test_la_livraison_retire_temporary_au_role_et_a_public(base, pg_dsn, monkeypatch):
    role = base[2]
    nom_base = base[0].rsplit("/", 1)[1].split("?")[0]
    with _proprio(base) as conn:
        assert _temporary(conn, role) is False
        assert _temporary(conn, "public") is False
    with psycopg.connect(base[0], autocommit=True) as proprio:
        proprio.execute(f"GRANT TEMPORARY ON DATABASE {nom_base} TO PUBLIC")
    with pytest.raises(role_applicatif.RegimeIncoherent, match="TEMPORARY sur la base"):
        _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)
    assert _livrer(base, monkeypatch) == 0
    with _proprio(base) as conn:
        assert _temporary(conn, role) is False


def test_la_sonde_refuse_le_proprietaire_dans_tous_les_cas(base, monkeypatch):
    """Rôle non déclaré (régime d'avant) : la sonde refuse encore une connexion sous le
    propriétaire du schéma, et passe sous un autre rôle."""
    with pytest.raises(role_applicatif.RegimeIncoherent, match="propriétaire du schéma"):
        _sous_le_service(base, monkeypatch, role_applicatif.sonde, dsn=base[0], role=False)
    assert _sous_le_service(base, monkeypatch, role_applicatif.sonde,
                            role=False)["regime"] == "avant la bascule"


def test_l_instance_declaree_basculee_exige_la_connexion_du_role(base, monkeypatch):
    for fn in (role_applicatif.controler_le_demarrage, role_applicatif.sonde):
        with pytest.raises(role_applicatif.RegimeIncoherent):
            _sous_le_service(base, monkeypatch, fn, dsn=base[0], exige=True)
        with pytest.raises(role_applicatif.RegimeIncoherent, match=ROLE_ENV):
            _sous_le_service(base, monkeypatch, fn, role=False, exige=True)
    _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage, exige=True)
    assert _sous_le_service(base, monkeypatch, role_applicatif.sonde,
                            exige=True)["role"] == base[2]


def test_la_session_doit_etre_ouverte_sous_le_role(base, monkeypatch):
    """`session_user` ET `current_user` doivent être le rôle déclaré."""
    with _proprio(base) as conn:
        with pytest.raises(role_applicatif.RegimeIncoherent, match="jointe sous"):
            role_applicatif.verifier_le_role(conn, base[2])


@pytest.mark.parametrize("cas", ["public", "pg_monitor", "inconnu", "proprietaire"])
def test_le_role_a_accorder_doit_etre_un_role_applicatif(base, cas):
    with _proprio(base) as conn:
        nom = {"inconnu": "oto_test_role_absent",
               "proprietaire": conn.execute("SELECT current_user AS u").fetchone()["u"]
               }.get(cas, cas)
        with pytest.raises(role_applicatif.RegimeIncoherent):
            role_applicatif.appliquer(conn, nom)


def test_un_objet_sans_droits_declares_fait_echouer_la_livraison(base):
    with _proprio(base) as conn:
        conn.execute("CREATE TABLE table_sans_droits (i int)")
        with pytest.raises(role_applicatif.RegimeIncoherent, match="table_sans_droits"):
            role_applicatif.appliquer(conn, base[2])
        conn.rollback()
        # Rien n'a été appliqué : la transaction est annulée avec la table intruse.
        assert role_applicatif.ecarts(conn, base[2]) == (set(), set())


def test_migrer_rejoue_la_table_sous_le_proprietaire(base, monkeypatch):
    """Une migration lancée à la main est suivie du rejeu : un écart posé avant
    disparaît sans `base preparer`."""
    role = base[2]
    with _proprio(base) as conn:
        conn.execute(f"REVOKE DELETE ON projects FROM {role}")
        conn.execute(f"GRANT TRUNCATE ON orgs TO {role}")
        conn.commit()
    monkeypatch.setenv(ROLE_ENV, role)
    monkeypatch.setenv(URL_ENV, base[0])
    monkeypatch.setenv("DATABASE_URL", base[0])
    assert role_applicatif.rejouer_les_droits() is True
    with _proprio(base) as conn:
        assert role_applicatif.ecarts(conn, role) == (set(), set())


# --- le journal des lectures sensibles sous le rôle du service --------------------------

def _org() -> int:
    return int(uuid.uuid4().int % 1_000_000_000)


def _vieilles(base, org_id: int, ages: list[int]) -> None:
    """Des lignes datées, posées par le propriétaire (il garde ses valeurs)."""
    with _proprio(base) as conn:
        for jours in ages:
            conn.execute(
                "INSERT INTO lectures_sensibles (org_id, utilisateur_id, outil, connecteur, "
                "nature, patient, call_uid, lu_le) VALUES (%s, 'u', 'o', 'c', 'n', %s, 'x', "
                "now() - make_interval(days => %s))", (org_id, f"j{jours}", jours))
        conn.commit()


def _restants(base, org_id: int) -> list[str]:
    with _proprio(base) as conn:
        return [r["patient"] for r in conn.execute(
            "SELECT patient FROM lectures_sensibles WHERE org_id = %s ORDER BY lu_le DESC",
            (org_id,))]


def test_seul_le_role_du_service_execute_la_purge(base, pg_dsn):
    tiers = "oto_test_tiers_" + uuid.uuid4().hex[:6]
    with psycopg.connect(pg_dsn, autocommit=True) as root:
        root.execute(f"CREATE ROLE {tiers} NOLOGIN")
    try:
        with _proprio(base) as conn:
            droit = "SELECT has_function_privilege(%s, 'lectures_sensibles_purger()', 'EXECUTE') AS p"
            assert conn.execute(droit, ("public",)).fetchone()["p"] is False
            assert conn.execute(droit, (base[2],)).fetchone()["p"] is True
            conn.execute(f"SET ROLE {tiers}")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT lectures_sensibles_purger()")
    finally:
        with psycopg.connect(pg_dsn, autocommit=True) as root:
            root.execute(f"DROP ROLE IF EXISTS {tiers}")


def test_la_purge_garde_180_jours_meme_sous_une_duree_plus_courte(base, monkeypatch):
    """La base refuse une durée sous 180 jours (CHECK) ; le plancher de la fonction tient
    même si une durée plus courte, en vigueur, s'y trouve."""
    from oto_mcp.db import lectures_sensibles as journal
    courte, longue, sans = _org(), _org(), _org()
    _vieilles(base, courte, [100, 179, 181, 400])
    _vieilles(base, longue, [181, 199, 201])
    _vieilles(base, sans, [200, 364, 366])
    with _proprio(base) as conn:
        conn.execute("ALTER TABLE lectures_sensibles_conservation "
                     "DROP CONSTRAINT lectures_sensibles_conservation_jours_check")
        conn.execute("INSERT INTO lectures_sensibles_conservation (org_id, jours, pose_par, "
                     "jours_avant, baisse_effective_le) VALUES "
                     "(%s, 30, 't', 365, now() - interval '1 day'), "
                     "(%s, 200, 't', 365, now() - interval '1 day')", (courte, longue))
        conn.commit()
    try:
        _sous_le_service(base, monkeypatch, journal.purger)
    finally:
        with _proprio(base) as conn:
            conn.execute("DELETE FROM lectures_sensibles_conservation WHERE org_id = %s",
                         (courte,))
            conn.execute("ALTER TABLE lectures_sensibles_conservation ADD CONSTRAINT "
                         "lectures_sensibles_conservation_jours_check "
                         "CHECK (jours BETWEEN 180 AND 3650)")
            conn.commit()
    assert _restants(base, courte) == ["j100", "j179"]
    assert _restants(base, longue) == ["j181", "j199"]
    assert _restants(base, sans) == ["j200", "j364"]


def test_une_baisse_de_la_conservation_attend_son_delai(base, monkeypatch):
    from oto_mcp.db import lectures_sensibles as journal
    org = _org()
    _vieilles(base, org, [250, 380])

    def poser(jours):
        return lambda: journal.poser_conservation(org, jours, "u-plateforme")
    # Sans ligne, un an : 200 est une baisse, qui attend.
    r = _sous_le_service(base, monkeypatch, poser(200))
    assert (r["jours"], r["en_vigueur"]) == (200, journal.JOURS_DEFAUT)
    assert r["baisse_effective_le"] is not None
    _sous_le_service(base, monkeypatch, journal.purger)
    assert _restants(base, org) == ["j250"]
    # Le service n'écrit pas lui-même la date d'effet.
    with _sous_le_role(base) as conn:
        conn.execute("UPDATE lectures_sensibles_conservation SET baisse_effective_le = "
                     "now() - interval '1 day', jours_avant = NULL WHERE org_id = %s", (org,))
        conn.commit()
    assert _sous_le_service(base, monkeypatch,
                            lambda: journal.conservation(org))["en_vigueur"] == 365
    # Une hausse prend effet tout de suite ; une nouvelle baisse repart de la durée en vigueur.
    r = _sous_le_service(base, monkeypatch, poser(400))
    assert (r["en_vigueur"], r["baisse_effective_le"]) == (400, None)
    r = _sous_le_service(base, monkeypatch, poser(300))
    assert r["en_vigueur"] == 400 and r["baisse_effective_le"] is not None
    # La sonde la liste, pour information, sans écart.
    baisses = _sous_le_service(base, monkeypatch, role_applicatif.sonde)["baisses_conservation"]
    assert [(b["jours"], b["en_vigueur"]) for b in baisses if b["org_id"] == org] == [(300, 400)]
    # Le délai échu (geste du propriétaire), la durée posée s'applique.
    with _proprio(base) as conn:
        conn.execute("UPDATE lectures_sensibles_conservation SET baisse_effective_le = "
                     "now() - interval '1 day' WHERE org_id = %s", (org,))
        conn.commit()
    _sous_le_service(base, monkeypatch, journal.purger)
    assert _restants(base, org) == ["j250"]
    r = _sous_le_service(base, monkeypatch, poser(200))
    assert r["en_vigueur"] == 300
    with _proprio(base) as conn:
        conn.execute("UPDATE lectures_sensibles_conservation SET baisse_effective_le = "
                     "now() - interval '1 day' WHERE org_id = %s", (org,))
        conn.commit()
    _sous_le_service(base, monkeypatch, journal.purger)
    assert _restants(base, org) == []


def test_le_service_ne_supprime_ni_ne_deplace_une_conservation(base, monkeypatch):
    from oto_mcp.db import lectures_sensibles as journal
    org = _org()
    _sous_le_service(base, monkeypatch,
                     lambda: journal.poser_conservation(org, 400, "u-plateforme"))
    for ordre in ("DELETE FROM lectures_sensibles_conservation WHERE org_id = %s",
                  "UPDATE lectures_sensibles_conservation SET org_id = org_id + 1 "
                  "WHERE org_id = %s"):
        with _sous_le_role(base) as conn, \
                pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(ordre, (org,))
    assert _sous_le_service(base, monkeypatch,
                            lambda: journal.conservation(org))["jours"] == 400


def test_l_insertion_du_service_recoit_ses_valeurs_de_la_base(base):
    org = _org()
    with _sous_le_role(base) as conn:
        xact = conn.execute("SELECT pg_current_xact_id()::text AS x").fetchone()["x"]
        r = conn.execute(
            "INSERT INTO lectures_sensibles (id, lu_le, xact_id, org_id, utilisateur_id, "
            "outil, connecteur, nature, patient, call_uid) VALUES (987654321, "
            "'2000-01-01', '1', %s, 'u', 'o', 'c', 'n', 'p', 'x') "
            "RETURNING id, lu_le > now() - interval '1 minute' AS recent, xact_id::text AS x",
            (org,)).fetchone()
        conn.commit()
    assert r["id"] != 987654321 and r["recent"] and r["x"] == xact


def test_le_service_n_a_que_select_et_insert_sur_le_journal(base):
    org = _org()
    _vieilles(base, org, [1])
    for drapeau in (False, True):
        for ordre in ("DELETE FROM lectures_sensibles WHERE org_id = %s",
                      "UPDATE lectures_sensibles SET patient = 'autre' WHERE org_id = %s"):
            with _sous_le_role(base) as conn, \
                    pytest.raises(psycopg.errors.InsufficientPrivilege):
                if drapeau:
                    conn.execute("SELECT set_config('oto.purge_lectures_sensibles', 'on', "
                                 "true)")
                conn.execute(ordre, (org,))
    assert _restants(base, org) == ["j1"]


def test_un_droit_retire_rendu_au_journal_est_en_trop_pour_la_sonde(base, monkeypatch):
    role = base[2]
    with _proprio(base) as conn:
        conn.execute(f"GRANT DELETE ON lectures_sensibles TO {role}")
        conn.commit()
    try:
        with pytest.raises(role_applicatif.RegimeIncoherent,
                           match="en trop \\[lectures_sensibles:DELETE\\]"):
            _sous_le_service(base, monkeypatch, role_applicatif.sonde)
    finally:
        assert _livrer(base, monkeypatch) == 0


def test_le_code_du_premier_tag_tourne_et_purge_sous_les_droits_resserres(base, monkeypatch):
    """Le code qui tolérait encore UPDATE et DELETE sur le journal (`TOLERES`) démarre,
    passe la sonde, écrit et purge sous les droits de cette version."""
    from oto_mcp.db import droits_du_role
    from oto_mcp.db import lectures_sensibles as journal
    org = _org()
    _vieilles(base, org, [10, 400])
    monkeypatch.setattr(droits_du_role, "TOLERES",
                        {"lectures_sensibles": ("UPDATE", "DELETE")})
    _sous_le_service(base, monkeypatch, role_applicatif.controler_le_demarrage)
    assert _sous_le_service(base, monkeypatch, role_applicatif.sonde)["role"] == base[2]
    _sous_le_service(base, monkeypatch, lambda: journal.ecrire([{
        "org_id": org, "utilisateur_id": "u", "courriel": None, "token_kind": "oauth",
        "voie": "mcp", "compte": None, "outil": "o", "connecteur": "c", "nature": "n",
        "dossier": None, "patient": "neuf", "call_uid": "x"}]))
    _sous_le_service(base, monkeypatch, journal.purger)
    assert _restants(base, org) == ["neuf", "j10"]
