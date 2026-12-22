"""Le journal des lectures sensibles contre PostgreSQL (#2029, `docs/lectures-sensibles.md`).

Le point qui ne se juge que sur une vraie base : le curseur de la route de service est
SANS PERTE. Deux transactions concurrentes tirent leurs `id` dans un ordre et valident
dans l'autre ; une ligne validée en retard n'est jamais sautée. On joue aussi le cas qui
condamne un curseur à l'`id` seul, pour que ce banc échoue si on y revenait.
"""
from __future__ import annotations

import uuid

import pytest

from oto_mcp.capabilities import lectures_sensibles as cap
from oto_mcp.db import lectures_sensibles as journal

psycopg = pytest.importorskip("psycopg")


@pytest.fixture
def org(live):
    """Une org à elle par test : la base du module est partagée par ses tests."""
    return int(uuid.uuid4().int % 1_000_000_000)


def _ligne(org_id: int, patient: str, call_uid: str = "c") -> dict:
    return {"org_id": org_id, "utilisateur_id": "u-admin", "courriel": "a@exemple.test",
            "token_kind": "oauth", "voie": "mcp", "compte": f"org:{org_id}:fictif:",
            "outil": "fictif_dossier", "connecteur": "fictif",
            "nature": "visits", "dossier": None, "patient": patient, "call_uid": call_uid}


def _ecrivain(dsn):
    """Une transaction d'écriture comme `journal.ecrire` les ouvre : annoncée d'abord."""
    conn = psycopg.connect(dsn)
    journal.annoncer_ecriture(conn)
    return conn


def _inserer(conn, org_id: int, patient: str) -> None:
    conn.execute(journal._INSERT, _ligne(org_id, patient))


def _tout_lire(org_id: int, curseur=None) -> tuple[list[str], object]:
    """Lit jusqu'à épuisement, page de 1 : rend les patients servis et le curseur."""
    servis = []
    while True:
        apres = cap.decoder_curseur(curseur, org_id) if curseur else None
        rows = journal.page(org_id, apres=apres, limite=1)
        if not rows:
            return servis, curseur
        servis += [r["patient"] for r in rows]
        curseur = cap.encoder_curseur(org_id, rows[-1]["xact_id"], rows[-1]["id"])


def test_ecrire_une_transaction_par_appel_et_lire(org):
    assert journal.ecrire([_ligne(org, "p1", "c-1"), _ligne(org, "p2", "c-1")]) == 2
    rows = journal.page(org, apres=None, limite=10)
    assert [r["patient"] for r in rows] == ["p1", "p2"]
    assert len({r["xact_id"] for r in rows}) == 1          # une seule transaction
    assert rows[0]["lu_le"].endswith("Z") and "T" in rows[0]["lu_le"]
    assert set(journal.COLONNES_SERVIES) <= set(rows[0])
    assert (rows[0]["voie"], rows[0]["compte"]) == ("mcp", f"org:{org}:fictif:")


def test_la_ligne_validee_en_retard_n_est_jamais_sautee(pg_module_dsn, org):
    """T_q obtient son xid APRÈS T_p, mais tire son `id` AVANT lui, et valide APRÈS.
    Un lecteur passe entre les deux validations.

    Pendant que Q est ouverte, l'horizon est le `xmin` du cluster : la ligne de P peut y
    être servie ou retenue (une transaction d'ailleurs peut tenir le `xmin` plus bas) ;
    celle de Q, jamais. Une fois tout validé, chaque ligne a été servie UNE fois."""
    t_p = _ecrivain(pg_module_dsn)
    t_q = _ecrivain(pg_module_dsn)
    try:
        t_p.execute("SELECT pg_current_xact_id()")      # xid P
        t_q.execute("SELECT pg_current_xact_id()")      # xid Q > P
        _inserer(t_q, org, "q-tot")                     # id plus PETIT, xid Q
        _inserer(t_p, org, "p-tard")                    # id plus GRAND, xid P
        t_p.commit()

        avant, curseur = _tout_lire(org)
        assert avant in ([], ["p-tard"])               # Q, encore ouverte, est retenue

        # Ce que verrait un curseur à l'`id` seul : il a déjà dépassé la ligne de Q.
        with psycopg.connect(pg_module_dsn) as c:
            id_servi = c.execute("SELECT max(id) FROM lectures_sensibles WHERE org_id = %s "
                                 "AND patient = 'p-tard'", (org,)).fetchone()[0]
        t_q.commit()
        with psycopg.connect(pg_module_dsn) as c:
            id_q = c.execute("SELECT id FROM lectures_sensibles WHERE org_id = %s "
                             "AND patient = 'q-tot'", (org,)).fetchone()[0]
        assert id_q < id_servi, "le scénario doit croiser les id et les validations"

        apres, _ = _tout_lire(org, curseur)
        assert avant + apres == ["p-tard", "q-tot"]    # rien de sauté, rien de doublé
    finally:
        t_p.close()
        t_q.close()


def test_une_transaction_ouverte_retient_les_suivantes(pg_module_dsn, org):
    """La première ouverte, la seconde validée d'abord : rien n'est servi avant que la
    première ne soit close, puis les deux dans l'ordre des transactions."""
    t1 = _ecrivain(pg_module_dsn)
    t2 = _ecrivain(pg_module_dsn)
    try:
        _inserer(t1, org, "a")
        _inserer(t2, org, "b")
        t2.commit()
        servis, curseur = _tout_lire(org)
        assert servis == [] and curseur is None
        t1.commit()
        servis, _ = _tout_lire(org)
        assert servis == ["a", "b"]
    finally:
        t1.close()
        t2.close()


def test_l_identite_du_cluster_se_lit_sans_privilege(pg_module_dsn, live):
    """Le rôle applicatif n'est pas superutilisateur : `pg_control_system()` doit lui
    rester lisible, sans quoi la route de service ne pourrait plus poser de curseur."""
    role = f"lecteur_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute(f"CREATE ROLE {role}")
        try:
            c.execute(f"SET ROLE {role}")
            k = c.execute("SELECT system_identifier::text FROM pg_control_system()"
                          ).fetchone()[0]
        finally:
            c.execute("RESET ROLE")
            c.execute(f"DROP ROLE {role}")
    assert k and k == journal.identite_du_cluster()


def test_le_curseur_nomme_son_org(org):
    journal.ecrire([_ligne(org, "p1")])
    _, curseur = _tout_lire(org)
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as r:
        cap.decoder_curseur(curseur, org + 1)
    assert r.value.code == "invalid_cursor"
    with pytest.raises(AuthzDenied):
        cap.decoder_curseur("pas-un-curseur", org)


def test_le_filtre_connecteur(org):
    autre = {**_ligne(org, "x"), "connecteur": "autre"}
    journal.ecrire([_ligne(org, "p1"), autre])
    rows = journal.page(org, apres=None, limite=10, connecteur="autre")
    assert [r["patient"] for r in rows] == ["x"]


def test_une_transaction_longue_d_ailleurs_ne_gele_pas_la_lecture(pg_module_dsn, org):
    """Une transaction qui n'écrit pas dans le journal (une autre table, une autre base du
    cluster) tient le `xmin` : elle ne doit pas retenir ce qui est validé."""
    ailleurs = psycopg.connect(pg_module_dsn)
    try:
        ailleurs.execute("SELECT pg_current_xact_id()")
        journal.ecrire([_ligne(org, "p1")])
        assert [r["patient"] for r in journal.page(org, apres=None, limite=10)] == ["p1"]
    finally:
        ailleurs.close()


def _vieille(dsn, org_id: int, patient: str, jours: int) -> None:
    """Une ligne écrite il y a `jours` jours — par INSERT : la table refuse tout UPDATE."""
    with _ecrivain(dsn) as c:
        c.execute("INSERT INTO lectures_sensibles (org_id, utilisateur_id, token_kind, outil, "
                  "connecteur, nature, patient, call_uid, lu_le) VALUES (%s, 'u-admin', "
                  "'oauth', 'fictif_dossier', 'fictif', 'visits', %s, 'c', "
                  "now() - make_interval(days => %s))", (org_id, patient, jours))


def test_la_purge_suit_la_duree_de_l_org(pg_module_dsn, org):
    sans_duree = org + 1
    _vieille(pg_module_dsn, org, "vieux", 200)
    _vieille(pg_module_dsn, sans_duree, "vieux", 200)
    _vieille(pg_module_dsn, sans_duree, "plus d'un an", journal.JOURS_DEFAUT + 1)
    journal.ecrire([_ligne(org, "recent")])
    r = journal.poser_conservation(org, 180, "u-plateforme")
    assert (r["avant"], r["jours"]) == (None, 180)
    r = journal.poser_conservation(org, 190, "u-plateforme")
    assert (r["avant"], r["en_vigueur"]) == (180, journal.JOURS_DEFAUT)
    # Une baisse attend son délai : on le tient pour échu.
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("UPDATE lectures_sensibles_conservation SET baisse_effective_le = "
                  "now() - interval '1 day' WHERE org_id = %s", (org,))
    assert journal.conservation(org)["en_vigueur"] == 190
    assert journal.compter_purgeables() >= 1
    journal.purger()
    assert [r["patient"] for r in journal.page(org, apres=None, limite=10)] == ["recent"]
    # Une org sans durée posée garde un an (`JOURS_DEFAUT`) : au-delà, la ligne part.
    assert [r["patient"] for r in journal.page(sans_duree, apres=None, limite=10)] == ["vieux"]


def test_une_duree_sous_180_jours_est_refusee_par_la_base(org):
    with pytest.raises(psycopg.errors.CheckViolation):
        journal.poser_conservation(org, 179, "u-plateforme")


# ── l'ajout seul, tenu par la base ───────────────────────────────────────────

def test_la_base_refuse_un_update(pg_module_dsn, org):
    journal.ecrire([_ligne(org, "p1")])
    with psycopg.connect(pg_module_dsn) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("UPDATE lectures_sensibles SET patient = 'autre' WHERE org_id = %s",
                      (org,))


def test_la_base_refuse_un_delete_hors_purge(pg_module_dsn, org):
    journal.ecrire([_ligne(org, "p1")])
    with psycopg.connect(pg_module_dsn) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("DELETE FROM lectures_sensibles WHERE org_id = %s", (org,))
    # Le drapeau n'ouvre rien hors de SA transaction : posé en session, il est local.
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("SELECT set_config('oto.purge_lectures_sensibles', 'on', true)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("DELETE FROM lectures_sensibles WHERE org_id = %s", (org,))
    assert [r["patient"] for r in journal.page(org, apres=None, limite=10)] == ["p1"]


def test_la_base_refuse_un_truncate(pg_module_dsn, org):
    """Un `TRUNCATE` ne passe par aucun déclencheur de ligne : le sien le refuse, même
    sous le drapeau de la purge, qui n'ouvre qu'un DELETE."""
    journal.ecrire([_ligne(org, "p1")])
    with psycopg.connect(pg_module_dsn) as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("TRUNCATE lectures_sensibles")
    with psycopg.connect(pg_module_dsn) as c:
        c.execute("SELECT set_config('oto.purge_lectures_sensibles', 'on', true)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("TRUNCATE lectures_sensibles")
    assert [r["patient"] for r in journal.page(org, apres=None, limite=10)] == ["p1"]


def test_le_declencheur_se_pose_une_fois(pg_module_dsn):
    """Le démarrage les repose sans rien faire : ils existent déjà (aucun verrou pris)."""
    with psycopg.connect(pg_module_dsn, row_factory=psycopg.rows.dict_row) as c:
        assert journal.poser_ajout_seul(c) is False
        n = c.execute("SELECT count(*) AS n FROM pg_trigger WHERE tgrelid = "
                      "'lectures_sensibles'::regclass AND NOT tgisinternal").fetchone()["n"]
    assert n == 3
