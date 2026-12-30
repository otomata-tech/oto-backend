"""La file de transcription contre un VRAI PostgreSQL (signal oto #1370).

La clé d'API chiffrée d'un travail ne survit pas à sa fin : vidée dans la même écriture
que le statut final (succès, échec, orphelin clos), gardée tant que le travail est en
file ou en cours ; le stock d'avant se vide par `maintenance cles-transcription-finies`,
à blanc par défaut, sans jamais toucher un travail non fini. Un travail fini sans clé se
relit, s'exporte, et ne se déchiffre jamais.

Un agent qui dépose 20 fichiers relit le statut : il doit savoir combien de travaux
passent avant le sien, et ne jamais attendre un travail que plus aucun tour ne porte
(processus arrêté en plein appel). Ce qui se prouve ici, et qu'un banc à doublures ne
dirait pas : les deux requêtes de `db.transcription` sur la vraie table.

`pg_dsn` (conftest) : `OTO_TEST_PG_DSN`, sinon un conteneur jetable, sinon skip.
"""
from __future__ import annotations

import uuid

import pytest


@pytest.fixture(scope="module")
def live(pg_dsn):
    import os

    psycopg = pytest.importorskip("psycopg")
    from oto_mcp.db import _conn as dbconn

    name = "oto_transc_" + uuid.uuid4().hex[:8]
    root = psycopg.connect(pg_dsn, autocommit=True)
    root.execute(f'CREATE DATABASE "{name}"')
    dsn = pg_dsn.rsplit("/", 1)[0] + "/" + name
    previous_url, previous_pool = os.environ.get("DATABASE_URL"), dbconn._pool
    os.environ["DATABASE_URL"] = dsn
    dbconn._pool = None
    try:
        from oto_mcp.db import init_db
        init_db()
        yield
    finally:
        if dbconn._pool is not None:
            dbconn._pool.close()
        dbconn._pool = previous_pool
        if previous_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous_url
        root.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        root.close()


def _exec(sql, params=()):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return conn.execute(sql, params)


def _travail(pid, *, status="pending", age_s=0, fin_il_y_a_s=None, cle="x"):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        maj = age_s if fin_il_y_a_s is None else fin_il_y_a_s
        return conn.execute(
            "INSERT INTO transcription_jobs (project_id, sub, status, audio_key, "
            "  filename, api_key_enc, created_at, updated_at) "
            "VALUES (%s, 'u1', %s, 'k', 'a.mp3', %s, "
            "  NOW() - make_interval(secs => %s), NOW() - make_interval(secs => %s)) "
            "RETURNING id", (pid, status, cle, age_s, maj)).fetchone()["id"]


def _cle(job_id):
    return _exec("SELECT api_key_enc FROM transcription_jobs WHERE id = %s",
                 (job_id,)).fetchone()["api_key_enc"]


@pytest.fixture
def projet(live):
    from oto_mcp import db
    _exec("DELETE FROM transcription_jobs")
    return db.create_project("user", "u1", "transcriptions")


def test_la_place_en_file_compte_les_travaux_plus_anciens(projet):
    from oto_mcp import db
    _travail(projet, age_s=300)
    _travail(projet, age_s=200)
    moi = _travail(projet, age_s=100)
    _travail(projet, age_s=50)                          # après moi : ne compte pas
    _travail(projet, status="running", age_s=400)       # en cours : n'est plus devant
    assert db.transcription_queue(moi)["ahead"] == 2


def test_les_fins_recentes_mesurent_le_debit_plus_recente_d_abord(projet):
    from oto_mcp import db
    for il_y_a in (40, 100, 160):
        _travail(projet, status="done", age_s=600, fin_il_y_a_s=il_y_a)
    _travail(projet, status="failed", age_s=600, fin_il_y_a_s=220)
    _travail(projet, status="done", age_s=9000, fin_il_y_a_s=7200)   # hors de l'heure
    moi = _travail(projet)
    file = db.transcription_queue(moi)
    fins = file["finishes"]
    assert len(fins) == 4
    assert fins == sorted(fins, reverse=True)
    # Le chemin servi, de la base à l'estimation : des dates rendues en texte par la
    # fabrique de lignes faisaient lever « str - str » ici (signal #1381).
    from oto_mcp.capabilities.transcription import position_en_file
    out = position_en_file(file)
    assert out["queue_position"] == 0
    # 4 fins espacées de 60 s : un travail toutes les ~60 s, lui seul à passer.
    assert 55 <= out["estimated_wait_s"] <= 65


def test_un_travail_running_orphelin_est_clos_et_le_dit(projet):
    from oto_mcp import db
    orphelin = _travail(projet, status="running", age_s=900)
    vivant = _travail(projet, status="running", age_s=60)
    assert db.fail_orphaned_transcription_jobs() == [{"id": orphelin, "audio_key": "k"}]
    o = db.get_transcription_job(orphelin)
    assert o["status"] == "failed" and "relance transcription_create" in o["error"]
    assert _cle(orphelin) is None, "l'orphelin clos ne garde pas sa clé"
    assert db.get_transcription_job(vivant)["status"] == "running"
    assert _cle(vivant) == "x", "un travail en cours garde sa clé"
    assert db.fail_orphaned_transcription_jobs() == []


# ── La clé ne survit pas au travail ──────────────────────────────────────────────


def test_la_fin_en_succes_vide_la_cle_dans_la_meme_ecriture(projet):
    from oto_mcp import db
    _travail(projet)
    pris = db.claim_next_transcription_job()
    assert pris["api_key_enc"] == "x", "le worker reçoit la clé du travail réclamé"
    assert _cle(pris["id"]) == "x", "en cours : la clé reste"
    db.mark_transcription_job_done(pris["id"], page_id=1, result={"words": 3, "conservation": "page"},
                                   transcript=[{"text": "a"}])
    job = db.get_transcription_job(pris["id"])
    assert job["status"] == "done" and job["result"]["words"] == 3
    assert _cle(pris["id"]) is None


def test_la_fin_en_echec_vide_la_cle(projet):
    from oto_mcp import db
    _travail(projet)
    pris = db.claim_next_transcription_job()
    db.mark_transcription_job_failed(pris["id"], error="refusé")
    job = db.get_transcription_job(pris["id"])
    assert job["status"] == "failed" and job["error"] == "refusé"
    assert _cle(pris["id"]) is None


def test_un_travail_en_file_ou_en_cours_garde_sa_cle(projet):
    from oto_mcp import db
    en_file = _travail(projet, age_s=10)
    en_cours = _travail(projet, status="running", age_s=60)
    _travail(projet, age_s=20)
    pris = db.claim_next_transcription_job()          # le plus ancien en file
    db.mark_transcription_job_done(pris["id"], page_id=1, result={"conservation": "page"},
                                   transcript=[])
    assert db.fail_orphaned_transcription_jobs() == []
    assert _cle(en_file) == "x" and _cle(en_cours) == "x"


def _purge(*args):
    from oto_mcp import maintenance
    return maintenance.cles_transcription_finies(dry_run="--apply" not in args)


def test_la_purge_compte_a_blanc_puis_vide_par_lots_sans_toucher_le_non_fini(
        projet, monkeypatch):
    from oto_mcp import maintenance
    from oto_mcp.db import transcription as tr
    finis = [_travail(projet, status=s) for s in ("done", "done", "done", "failed")]
    deja_vide = _travail(projet, status="done", cle=None)
    en_file = _travail(projet)
    en_cours = _travail(projet, status="running")

    assert "cles-transcription-finies" in maintenance._ACTES
    assert "cles-transcription-finies" not in maintenance._ALL
    a_blanc = _purge()
    assert a_blanc == {"applied": False, "a_vider": {"done": 3, "failed": 1}}
    assert all(_cle(j) == "x" for j in finis), "à blanc, rien n'est écrit"

    monkeypatch.setattr(tr, "LOT_PURGE_CLES", 3)
    out = _purge("--apply")
    assert out["videes"] == {"done": 3, "failed": 1} and out["lots"] == 2
    assert out["reste"] == {"done": 0, "failed": 0}
    assert all(_cle(j) is None for j in (*finis, deja_vide))
    assert _cle(en_file) == "x" and _cle(en_cours) == "x"
    # Le rapport ne porte que des comptes.
    assert set(out) == {"applied", "a_vider", "videes", "lots", "reste"}
    assert all(isinstance(n, int) for k in ("a_vider", "videes", "reste")
               for n in out[k].values())

    rejouee = _purge("--apply")
    assert rejouee["videes"] == {"done": 0, "failed": 0} and rejouee["lots"] == 0


def test_la_purge_par_la_ligne_de_commande(projet, capsys):
    from oto_mcp import maintenance
    fini = _travail(projet, status="failed")
    assert maintenance.main(["cles-transcription-finies"]) == 0
    assert _cle(fini) == "x", "sans --apply, à blanc"
    assert maintenance.main(["cles-transcription-finies", "--apply"]) == 0
    assert _cle(fini) is None


def test_la_purge_ne_bouge_pas_la_date_de_fin(projet):
    """`updated_at` date la fin : la file en mesure son débit."""
    fini = _travail(projet, status="done", age_s=600, fin_il_y_a_s=120)
    avant = _exec("SELECT updated_at FROM transcription_jobs WHERE id = %s",
                  (fini,)).fetchone()["updated_at"]
    _purge("--apply")
    assert _exec("SELECT updated_at FROM transcription_jobs WHERE id = %s",
                 (fini,)).fetchone()["updated_at"] == avant


def test_un_travail_fini_sans_cle_se_relit_et_ne_se_dechiffre_jamais(projet, monkeypatch):
    from oto_mcp import db
    from oto_mcp.capabilities import transcription as cap
    from oto_mcp.capabilities.docs import common as docs_common
    from oto_mcp.db._conn import _connect
    from oto_mcp.export_perimetre import rechiffrement

    fini = _travail(projet, status="done", cle=None)
    _exec("UPDATE transcription_jobs SET result = %s::jsonb, transcript = '[]'::jsonb "
          "WHERE id = %s", ('{"words": 2}', fini))
    echoue = _travail(projet, status="failed", cle=None)
    _exec("UPDATE transcription_jobs SET error = 'refusé' WHERE id = %s", (echoue,))
    monkeypatch.setattr(docs_common, "can", lambda sub, pid, want: True)
    lu = cap.relire("u1", fini, transcript=True)
    assert lu["status"] == "done" and lu["words"] == 2 and lu["transcript"] == []
    assert cap.relire("u1", echoue, transcript=False)["error"] == "refusé"

    # L'export de périmètre : un NULL n'est ni déchiffré, ni rechiffré, ni compté.
    def _jamais(*a, **kw):
        raise AssertionError("un NULL ne se déchiffre pas")

    monkeypatch.setattr(rechiffrement.crypto, "decrypt", _jamais)
    monkeypatch.setattr(rechiffrement, "decrypt_with_key", _jamais)
    ligne = dict(_exec("SELECT * FROM transcription_jobs WHERE id = %s",
                       (fini,)).fetchone())
    assert rechiffrement.rechiffrer("transcription_jobs", ligne, ligne, b"\0" * 32) is None
    assert rechiffrement.lisible("transcription_jobs", ligne, b"\0" * 32)
    with _connect() as conn:
        assert rechiffrement.compter_key_refs(conn)["transcription_jobs.api_key_enc"] == {}
    assert db.get_transcription_job(fini)["status"] == "done"


def test_une_ligne_verrouillee_laisse_un_reste_et_la_purge_sort_en_erreur(projet):
    """Une ligne tenue par une autre écriture est sautée (`SKIP LOCKED`) : `--apply`
    n'est pas allé au bout, il le dit — `ActeInacheve`, et sortie 1 même sans
    `--strict`."""
    import os

    import psycopg

    from oto_mcp import maintenance
    tenue = _travail(projet, status="done")
    libre = _travail(projet, status="failed")
    with psycopg.connect(os.environ["DATABASE_URL"]) as autre:
        autre.execute("SELECT id FROM transcription_jobs WHERE id = %s FOR UPDATE",
                      (tenue,))
        with pytest.raises(maintenance.ActeInacheve, match="reste"):
            _purge("--apply")
        assert _cle(libre) is None and _cle(tenue) == "x"
        assert maintenance.main(["cles-transcription-finies", "--apply"]) == 1
        autre.rollback()
    assert maintenance.main(["cles-transcription-finies", "--apply"]) == 0
    assert _cle(tenue) is None
