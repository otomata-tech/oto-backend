"""Le réglage d'installation `OTO_CONTENUS_REDUITS` contre un VRAI PostgreSQL : éteint, les
emails planifiés et les travaux de transcription gardent tout ; allumé plus tard, rien de ce
qui a fini avant ne se réduit sans son réglage à lui ; l'audio s'efface dans tous les cas.

Allumé : `test_conservation_emails_live.py`, `test_conservation_transcriptions_live.py`,
`test_transcription_audio_live.py`. Toutes les valeurs sont inventées.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from oto_mcp import db, maintenance, media_store, org_store
from oto_mcp.db._conn import _connect

TOURS = [{"speaker": "Locuteur 1", "start": 0.0, "end": 4.5, "text": "Le muret est bleu."}]
RESULTAT = {"words": 4, "vocabulary_dropped": ["x"],
            "page": {"id": 1, "project_id": 1, "title": "Transcription — a.mp3", "url": "u"}}


def _exec(sql, params=()):
    with _connect() as conn:
        return conn.execute(sql, params)


@pytest.fixture
def base(live, monkeypatch):
    for nom in ("OTO_CONTENUS_REDUITS", "OTO_EMAILS_PLANIFIES_ANCIENS",
                "OTO_TRANSCRIPTIONS_ANCIENNES"):
        monkeypatch.delenv(nom, raising=False)
    for table in ("scheduled_emails", "transcription_jobs", "objets_a_retirer"):
        _exec(f"DELETE FROM {table}")
    return monkeypatch


def _lignes(table):
    return [dict(r) for r in _exec(f"SELECT * FROM {table} ORDER BY id").fetchall()]


# ── Emails planifiés ───────────────────────────────────────────────────────────────

ERREURS = {"sent": None, "failed": "SMTPError: a@exemple.test refusé", "cancelled": None,
           "cancelled après un essai": "ConnectError", "failed sans texte": ""}


@pytest.fixture
def emails(base):
    """Un email par fin possible, finis réglage éteint."""
    org = org_store.create_org("contenus", created_by="logto:c")
    ids = {}
    for cas in ERREURS:
        ids[cas] = sid = db.enqueue_scheduled_email(
            org_id=org, created_by="logto:c", from_email="h@org.test", from_name=None,
            transport="mailer", scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            to_email="a@exemple.test", cc=["b@exemple.test"], subject="objet",
            body_html="<p>corps</p>", reply_to="r@exemple.test")
    db.mark_scheduled_sent(ids["sent"])
    _exec("UPDATE scheduled_emails SET attempts = 3 WHERE id = ANY(%s)",
          ([ids["failed"], ids["failed sans texte"]],))
    for cas in ("failed", "failed sans texte", "cancelled après un essai"):
        db.mark_scheduled_failed(ids[cas], ERREURS[cas])
    for cas in ("cancelled", "cancelled après un essai"):
        assert db.cancel_scheduled_email(org, ids[cas])
    _exec("UPDATE scheduled_emails SET sent_at = sent_at - interval '90 days', "
          "created_at = NOW() - interval '90 days', scheduled_at = NOW() - interval '90 days'")
    return org, ids


def test_eteint_un_email_fini_garde_tout(emails):
    org, ids = emails
    avant = _lignes("scheduled_emails")
    assert {cas: next(r["error"] for r in avant if r["id"] == i)
            for cas, i in ids.items()} == ERREURS
    assert maintenance.emails_planifies() == {"contenus_reduits": False, "anciens": 5}
    assert _lignes("scheduled_emails") == avant
    servis = {r["id"]: r for r in db.list_scheduled_emails(org, status="all")}
    for cas, sid in ids.items():
        assert (servis[sid]["to_email"], servis[sid]["subject"], servis[sid]["error"]) == (
            "a@exemple.test", "objet", ERREURS[cas])


def test_les_emails_finis_eteint_attendent_leur_reglage(emails):
    avant = _lignes("scheduled_emails")
    emails_planifies = maintenance.emails_planifies
    with pytest.MonkeyPatch.context() as m:
        m.setenv("OTO_EMAILS_PLANIFIES_ANCIENS", "1")       # sans effet à lui seul
        emails_planifies()
        assert _lignes("scheduled_emails") == avant
    with pytest.MonkeyPatch.context() as m:
        m.setenv("OTO_CONTENUS_REDUITS", "1")
        out = emails_planifies()
        assert (out["anciens"], out["reduits"]) == (5, 0) and _lignes("scheduled_emails") == avant
        m.setenv("OTO_EMAILS_PLANIFIES_ANCIENS", "1")
        out = emails_planifies()
        assert (out["anciens_repris"], out["reduits"]) == (5, 5)


def test_eteint_apres_avoir_ete_allume_plus_rien_ne_se_reduit(emails):
    org, ids = emails
    with pytest.MonkeyPatch.context() as m:
        m.setenv("OTO_CONTENUS_REDUITS", "1")
        m.setenv("OTO_EMAILS_PLANIFIES_ANCIENS", "1")
        from oto_mcp.db import conservation_emails
        assert conservation_emails.reprendre_anciens() == 5     # marqués, échus, non réduits
    maintenance.emails_planifies()
    assert {r["to_email"] for r in _lignes("scheduled_emails")} == {"a@exemple.test"}
    servis = {r["id"]: r["error"] for r in db.list_scheduled_emails(org, status="all")}
    assert servis[ids["failed"]] == ERREURS["failed"], "la marque ne se sert jamais"


# ── Travaux de transcription ───────────────────────────────────────────────────────


@pytest.fixture
def travaux(base):
    """Un travail réussi (sa page) et deux échecs, finis réglage éteint il y a trente jours."""
    from oto_mcp import transcription_worker as w
    pid = int(db.create_project("user", "u1", "transcriptions"))
    from oto_mcp import transcript
    page = db.create_doc(pid, "Transcription — a.mp3", kind="source",
                         body_md=transcript.render(TOURS, filename="a.mp3", duration_s=5))
    ids = {}
    for cas in ("reussi", "echoue", "orphelin"):
        ids[cas] = db.create_transcription_job(
            project_id=pid, sub="u1", audio_key=f"transcription-jobs/1/{cas}/a",
            filename="a.mp3", mime="audio/mpeg", language="fr", vocabulary="muret",
            api_key_enc="x", key_mode="org")
    marque, garde = w._a_garder(page, TOURS)
    db.mark_transcription_job_done(ids["reussi"], page_id=page, transcript=garde,
                                   result={**RESULTAT, "conservation": marque})
    db.mark_transcription_job_failed(ids["echoue"], error="Illisible : a.mp3")
    _exec("UPDATE transcription_jobs SET status = 'running', updated_at = NOW() - interval "
          "'1 hour' WHERE id = %s", (ids["orphelin"],))
    db.fail_orphaned_transcription_jobs()
    _exec("UPDATE transcription_jobs SET updated_at = NOW() - interval '30 days'")
    return ids, page


def _entiers(ids):
    lus = {cas: next(j for j in _lignes("transcription_jobs") if j["id"] == i)
           for cas, i in ids.items()}
    return (all(j["filename"] == "a.mp3" and j["vocabulary"] == "muret"
                and j["api_key_enc"] is None for j in lus.values())
            and lus["reussi"]["transcript"] == TOURS and lus["echoue"]["error"] == "Illisible : a.mp3"
            and {k: v for k, v in lus["reussi"]["result"].items() if k != "conservation"}
            == RESULTAT)


def test_eteint_un_travail_garde_tout_meme_sa_page_supprimee(travaux):
    from oto_mcp.capabilities import transcription as cap
    ids, page = travaux
    with pytest.MonkeyPatch.context() as m:
        m.setenv("OTO_TRANSCRIPTIONS_ANCIENNES", "1")       # sans effet à lui seul
        assert maintenance.transcriptions() == {"contenus_reduits": False, "anciens": 3}
    db.delete_doc(page)
    maintenance.transcriptions()
    assert _entiers(ids)
    lu = cap.relire("u1", ids["reussi"], transcript=True)
    assert lu == {"job_id": ids["reussi"], "project_id": lu["project_id"], "status": "done",
                  "filename": "a.mp3", **RESULTAT, "transcript": TOURS}


def test_les_travaux_finis_eteint_attendent_leur_reglage(travaux):
    ids, _ = travaux
    with pytest.MonkeyPatch.context() as m:
        m.setenv("OTO_CONTENUS_REDUITS", "1")
        out = maintenance.transcriptions()
        assert (out["anciens"], out["a_terme"], out["sans_page"]) == (3, 0, 0) and _entiers(ids)
        m.setenv("OTO_TRANSCRIPTIONS_ANCIENNES", "1")
        out = maintenance.transcriptions()
        assert (out["anciens_repris"]["texte_dans_la_page"], out["a_terme"]) == (1, 3)
        assert not any(j["filename"] for j in _lignes("transcription_jobs"))


@pytest.mark.parametrize("ensuite", [None, "1"], ids=["resté éteint", "allumé depuis"])
def test_la_nuit_retrouve_l_audio_d_un_travail_fini_eteint(travaux, ensuite):
    """Un arrêt entre la fin du travail et l'effacement : l'audio part, l'ancien reste."""
    ids, _ = travaux
    ancien = "transcription-jobs/1/ancien/a"
    _exec("INSERT INTO transcription_jobs (project_id, sub, status, audio_key, filename) "
          "SELECT project_id, sub, 'done', %s, 'a.mp3' FROM transcription_jobs LIMIT 1", (ancien,))
    cles = [f"transcription-jobs/1/{cas}/a" for cas in ids] + [ancien]
    with pytest.MonkeyPatch.context() as m:
        if ensuite:
            m.setenv("OTO_CONTENUS_REDUITS", ensuite)
        m.setattr(media_store, "cles_sous", lambda p: list(cles))
        out = maintenance.transcriptions_audio(dry_run=True)
    assert (out["fini"], out["ancien"], out["a_retirer"], out["echecs_a_terme"]) == (3, 1, 3, 2)
