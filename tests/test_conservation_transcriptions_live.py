"""La durée de conservation des travaux de transcription contre un VRAI PostgreSQL.

Ce qui se prouve ici : la suppression d'une page emporte ce que ses travaux gardaient, le
détail part à terme, et rien de ce qui est fini AVANT la règle ne bouge sans le réglage.

`pg_dsn` (conftest) : `OTO_TEST_PG_DSN`, sinon un conteneur jetable, sinon skip.
"""
from __future__ import annotations

import json
import os
import uuid

import pytest

pytestmark = pytest.mark.usefixtures("contenus_reduits")

TOURS = [{"speaker": "Locuteur 1", "start": 0.0, "end": 4.5, "text": "Le muret est bleu."},
         {"speaker": "Locuteur 2", "start": 5.0, "end": 9.0, "text": "Entendu."}]
RESULTAT = {"page": {"id": 1, "project_id": 1, "title": "Transcription — a.mp3", "url": "u"},
            "words": 5, "vocabulary_dropped": ["muret"]}


@pytest.fixture(scope="module")
def live(pg_dsn):
    psycopg = pytest.importorskip("psycopg")
    from oto_mcp.db import _conn as dbconn

    name = "oto_conserv_" + uuid.uuid4().hex[:8]
    root = psycopg.connect(pg_dsn, autocommit=True)
    root.execute(f'CREATE DATABASE "{name}"')
    avant, pool = os.environ.get("DATABASE_URL"), dbconn._pool
    os.environ["DATABASE_URL"] = pg_dsn.rsplit("/", 1)[0] + "/" + name
    dbconn._pool = None
    try:
        from oto_mcp.db import init_db
        init_db()
        yield
    finally:
        if dbconn._pool is not None:
            dbconn._pool.close()
        dbconn._pool = pool
        if avant is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = avant
        root.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        root.close()


def _exec(sql, params=()):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return conn.execute(sql, params)


@pytest.fixture
def projet(live, monkeypatch):
    from oto_mcp import db
    monkeypatch.delenv("OTO_TRANSCRIPTIONS_ANCIENNES", raising=False)
    _exec("DELETE FROM transcription_jobs")
    return db.create_project("user", "u1", "transcriptions")


def _page(projet, tours=TOURS, parent=None):
    from oto_mcp import db, transcript
    return db.create_doc(projet, "Transcription — a.mp3", parent_id=parent, kind="source",
                         body_md=transcript.render(tours, filename="a.mp3", duration_s=9))


def _travail(projet, *, page=None, status="done", jours=0, marque="page", tours=TOURS,
             audio="k"):
    from oto_mcp import transcript
    resultat = dict(RESULTAT) if status == "done" else {}
    if marque:
        resultat["conservation"] = marque
    garde = tours if marque != "page" or tours is None else transcript.reperes(tours)
    return _exec(
        "INSERT INTO transcription_jobs (project_id, sub, status, audio_key, filename, "
        "  vocabulary, page_id, result, transcript, error, updated_at) "
        "VALUES (%s, 'u1', %s, %s, 'a.mp3', 'muret', %s, %s::jsonb, %s::jsonb, %s, "
        "  NOW() - make_interval(days => %s)) RETURNING id",
        (projet, status, audio, page, json.dumps(resultat) if resultat else None,
         json.dumps(garde) if garde is not None and status == "done" else None,
         "Illisible : a.mp3" if status == "failed" else None, jours)).fetchone()["id"]


def _lu(jid):
    return dict(_exec("SELECT * FROM transcription_jobs WHERE id = %s", (jid,)).fetchone())


def _vide(jid):
    """Plus rien de la transcription ni de son fichier sur le travail."""
    j = _lu(jid)
    texte = json.dumps([j["transcript"], j["filename"], j["vocabulary"], j["error"],
                        j["result"]], ensure_ascii=False)
    return not any(mot in texte for mot in ("muret", "Entendu", "a.mp3"))


def _maintenance(**kw):
    from oto_mcp import maintenance
    return maintenance.transcriptions(**kw)


def test_la_fin_d_un_travail_vide_son_vocabulaire_et_le_marque(projet):
    from oto_mcp import db
    for fin in ("done", "failed"):
        jid = _travail(projet, status="pending", marque=None)
        if fin == "done":
            db.mark_transcription_job_done(jid, page_id=1, transcript=[],
                                           result={"conservation": "page"})
        else:
            db.mark_transcription_job_failed(jid, error="refusé")
        j = _lu(jid)
        assert j["vocabulary"] is None and "conservation" in j["result"]
    with pytest.raises(ValueError, match="conservation"):
        db.mark_transcription_job_done(jid, page_id=1, transcript=[], result={})


@pytest.mark.parametrize("marque", ["page", "copie", None])
def test_supprimer_la_page_vide_ses_travaux_et_ceux_de_ses_sous_pages(projet, marque):
    from oto_mcp import db
    mere = _page(projet)
    fille = _page(projet, parent=mere)
    autre = _page(projet)
    a, b = (_travail(projet, page=p, marque=marque) for p in (mere, fille))
    c = _travail(projet, page=autre, marque=marque)
    fin = _lu(a)["updated_at"]
    db.delete_doc(mere)
    assert _vide(a) and _vide(b) and not _vide(c)
    assert _lu(a)["result"]["words"] == 5 and _lu(a)["updated_at"] == fin


def test_le_detail_part_a_terme_le_texte_d_une_page_incomplete_reste(projet, monkeypatch):
    from oto_mcp.db import conservation_transcriptions as c
    monkeypatch.setattr(c, "LOT", 2)
    page = _page(projet)
    vieux = [_travail(projet, page=page, jours=c.RETENTION_JOURS + 1) for _ in range(5)]
    echec = _travail(projet, status="failed", marque="echec", jours=c.RETENTION_JOURS + 1)
    copie = _travail(projet, page=page, marque="copie", jours=c.RETENTION_JOURS + 1)
    recent = _travail(projet, page=page, jours=c.RETENTION_JOURS - 1)
    en_file = _travail(projet, status="pending", marque=None, jours=c.RETENTION_JOURS + 1)
    assert _maintenance(dry_run=True)["a_terme"] == 7
    assert not _vide(vieux[0]), "à blanc, rien n'est écrit"
    assert _maintenance()["a_terme"] == 7
    assert all(_vide(j) for j in (*vieux, echec))
    assert _lu(echec)["error"] == c.ERREUR_ECHUE
    assert _lu(copie)["filename"] == "" and _lu(copie)["transcript"] == TOURS
    assert _lu(recent)["filename"] == "a.mp3" and _lu(en_file)["vocabulary"] == "muret"
    assert _maintenance()["a_terme"] == 0


def test_une_page_partie_avant_la_fin_du_travail_est_rattrapee(projet):
    orphelin = _travail(projet, page=987654, marque="copie")
    assert _maintenance(dry_run=True)["sans_page"] == 1
    assert _maintenance()["sans_page"] == 1 and _vide(orphelin)
    assert _maintenance()["sans_page"] == 0


@pytest.fixture
def anciens(projet):
    page, retouchee = _page(projet), _page(projet, tours=TOURS[:1])
    return {"texte_dans_la_page": _travail(projet, page=page, marque=None, jours=90),
            "copie_gardee": _travail(projet, page=retouchee, marque=None, jours=90),
            "page_supprimee": _travail(projet, page=987654, marque=None, jours=90),
            "sans_texte": _travail(projet, page=page, marque=None, tours=None, jours=90),
            "echecs": _travail(projet, status="failed", marque=None, jours=90)}


def test_sans_reglage_les_anciens_travaux_se_comptent_et_ne_bougent_pas(anciens, monkeypatch):
    from oto_mcp.db import conservation_transcriptions as c
    monkeypatch.setattr(c, "LOT", 2)
    avant = {j: _lu(j) for j in anciens.values()}
    a_blanc = _maintenance(dry_run=True)
    assert a_blanc["detail_anciens"] == {nom: 1 for nom in anciens}
    out = _maintenance()
    assert out["anciens"] == 5 and out["anciens_ouvert"] is False
    assert "anciens_repris" not in out
    assert out["a_terme"] == out["sans_page"] == 0
    assert {j: _lu(j) for j in anciens.values()} == avant


def test_le_reglage_pose_les_anciens_entrent_dans_la_regle(anciens, monkeypatch):
    from oto_mcp.db import conservation_transcriptions as c
    monkeypatch.setattr(c, "LOT", 2)
    monkeypatch.setenv("OTO_TRANSCRIPTIONS_ANCIENNES", "1")
    _maintenance(dry_run=True)
    assert not _vide(anciens["page_supprimee"]), "à blanc, réglage posé ou non"
    assert _maintenance()["anciens_repris"] == {nom: 1 for nom in anciens}
    garde = anciens.pop("copie_gardee")
    assert _lu(garde)["transcript"] == TOURS and _lu(garde)["filename"] == ""
    assert all(_vide(j) for j in anciens.values())
    rejoue = _maintenance()
    assert rejoue["anciens"] == rejoue["a_terme"] == 0


def test_l_audio_reste_apres_la_fin_est_retire_sauf_l_ancien_et_le_vivant(
        projet, monkeypatch):
    from oto_mcp import maintenance, media_store
    _travail(projet, audio="transcription-jobs/1/f/a")
    _travail(projet, audio="transcription-jobs/1/v/a", status="running", marque=None)
    _travail(projet, audio="transcription-jobs/1/o/a", marque=None)
    objets = [f"transcription-jobs/1/{x}/a" for x in "fvos"]
    retires: list[str] = []
    monkeypatch.setattr(media_store, "cles_sous", lambda p: list(objets))
    monkeypatch.setattr(media_store, "delete_by_key", retires.append)
    a_blanc = maintenance.transcriptions_audio(dry_run=True)
    assert a_blanc["a_retirer"] == 1 and not retires
    assert (a_blanc["vivant"], a_blanc["ancien"], a_blanc["sans_travail"]) == (1, 1, 1)
    maintenance.transcriptions_audio()
    assert retires == ["transcription-jobs/1/f/a"]
    monkeypatch.setenv("OTO_TRANSCRIPTIONS_ANCIENNES", "1")
    retires.clear()
    maintenance.transcriptions_audio()
    assert sorted(retires) == ["transcription-jobs/1/f/a", "transcription-jobs/1/o/a"]

    # Un refus est compté et gardé dans la file ; il n'arrête pas le suivant.
    def refuse_le_premier(cle):
        if cle.endswith("f/a"):
            raise media_store.MediaError(500, "delete_failed", "AccessDenied")
    monkeypatch.setattr(media_store, "delete_by_key", refuse_le_premier)
    out = maintenance.transcriptions_audio()
    assert (out["retires"], out["refuses"], out["non_essayes"]) == (1, 1, 0)
    from oto_mcp import db
    assert db.objets_a_retirer.compter()["deja_refuses"] == 1


def test_sans_travail_le_stockage_n_est_pas_interroge(projet, monkeypatch):
    from oto_mcp import maintenance, media_store

    def _jamais(prefix):
        raise AssertionError("aucun travail : rien à lister")

    monkeypatch.setattr(media_store, "cles_sous", _jamais)
    assert maintenance.transcriptions_audio() == {"objets": 0}


def test_les_cles_se_listent_page_par_page_et_un_refus_leve(monkeypatch):
    from oto_mcp import media_store

    class _S3:
        def get_paginator(self, nom):
            assert nom == "list_objects_v2"
            return self

        def paginate(self, *, Bucket, Prefix):
            assert Prefix == "transcription-jobs/"
            return [{"Contents": [{"Key": "a"}]}, {}, {"Contents": [{"Key": "b"}]}]

    monkeypatch.setattr(media_store, "_get_client", lambda: _S3())
    monkeypatch.setattr(media_store, "_bucket", lambda: "essai")
    assert media_store.cles_sous("transcription-jobs") == ["a", "b"]
    monkeypatch.setattr(_S3, "get_paginator", lambda self, nom: 1 / 0)
    with pytest.raises(media_store.MediaError):
        media_store.cles_sous("transcription-jobs")


def test_les_deux_travaux_sont_au_timer(live):
    from oto_mcp import maintenance
    assert {"transcriptions", "transcriptions-audio"} <= set(maintenance._ALL)
