"""La durée de conservation des emails planifiés contre un VRAI PostgreSQL : 7 jours après un
envoi, 30 après un échec définitif ou une annulation, rien avant l'envoi, et rien de ce qui
est fini AVANT la règle sans le réglage.

`pg_dsn` (conftest) : `OTO_TEST_PG_DSN`, sinon un conteneur jetable, sinon skip.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.usefixtures("contenus_reduits")

CONTENU = ("to_email", "cc", "subject", "body_html", "reply_to")
VIDE = {"to_email": "", "cc": None, "subject": "", "body_html": "", "reply_to": None}
PLEIN = {"to_email": "a@exemple.test", "cc": ["b@exemple.test"], "subject": "objet",
         "body_html": "<p>corps</p>", "reply_to": "r@exemple.test"}


@pytest.fixture(scope="module")
def live(pg_dsn):
    psycopg = pytest.importorskip("psycopg")
    from oto_mcp.db import _conn as dbconn

    name = "oto_consmail_" + uuid.uuid4().hex[:8]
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
def org(live, monkeypatch):
    from oto_mcp import org_store
    monkeypatch.delenv("OTO_EMAILS_PLANIFIES_ANCIENS", raising=False)
    _exec("DELETE FROM scheduled_emails")
    return org_store.create_org(f"cons-{uuid.uuid4().hex[:8]}", created_by="logto:cons")


def _planifier(org):
    from oto_mcp import db
    return db.enqueue_scheduled_email(
        org_id=org, created_by="logto:cons", from_email="hello@org.test", from_name=None,
        transport="mailer", scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        **PLEIN)


def _finir(sid, org, comment):
    from oto_mcp import db
    if comment == "sent":
        db.mark_scheduled_sent(sid)
    elif comment == "cancelled":
        assert db.cancel_scheduled_email(org, sid)
    else:
        for _ in range(3):
            db.claim_due_scheduled_emails()
            db.mark_scheduled_failed(sid, "SMTPError: a@exemple.test refusé")


def _vieillir(sid, jours):
    """L'instant de fin reculé de `jours` : la marque est la seule date d'une fin."""
    from oto_mcp.db import conservation_emails as c
    _exec(f"UPDATE scheduled_emails SET error = regexp_replace(error, '{c._FORME}', '') || "
          + c._marque("(NOW() - make_interval(days => %s))") + " WHERE id = %s", (jours, sid))


def _ligne(sid):
    return dict(_exec("SELECT * FROM scheduled_emails WHERE id = %s", (sid,)).fetchone())


def _contenu(sid):
    return {k: v for k, v in _ligne(sid).items() if k in CONTENU}


def _servi(org, sid):
    from oto_mcp import db
    return next(r for r in db.list_scheduled_emails(org, status="all") if r["id"] == sid)


@pytest.mark.parametrize("statut, jours", [("sent", 7), ("failed", 30), ("cancelled", 30)])
def test_le_contenu_part_a_terme_et_pas_avant(org, statut, jours):
    from oto_mcp import maintenance
    from oto_mcp.capabilities.scheduled_emails import ScheduledEmail
    sid = _planifier(org)
    _finir(sid, org, statut)
    assert _ligne(sid)["status"] == statut
    servi = _servi(org, sid)["error"]
    assert servi == ("SMTPError: a@exemple.test refusé" if statut == "failed" else None)
    _vieillir(sid, jours - 1)
    assert maintenance.emails_planifies()["reduits"] == 0 and _contenu(sid) == PLEIN
    _vieillir(sid, jours + 1)
    avant = _ligne(sid)
    assert maintenance.emails_planifies(dry_run=True)["a_terme"] == 1
    assert _contenu(sid) == PLEIN
    assert maintenance.emails_planifies()["reduits"] == 1
    apres = _ligne(sid)
    assert _contenu(sid) == VIDE and "exemple.test" not in str(apres)
    change = {k for k in apres if apres[k] != avant[k]}
    assert change <= {*CONTENU, "error"}
    ligne = _servi(org, sid)
    assert ligne["status"] == statut
    assert ligne["error"] == ("détail effacé" if statut == "failed" else None)
    ScheduledEmail.model_validate(
        {k: (str(v) if hasattr(v, "isoformat") else v) for k, v in ligne.items()})
    assert maintenance.emails_planifies() == {
        "jours": {"sent": 7, "failed": 30, "cancelled": 30}, "anciens_ouvert": False,
        "anciens": 0, "reduits": 0}


def test_rien_ne_change_avant_l_envoi(org):
    from oto_mcp import db, maintenance
    neuf, repris = _planifier(org), _planifier(org)
    db.claim_due_scheduled_emails()
    db.mark_scheduled_failed(repris, "ConnectError")
    _exec("UPDATE scheduled_emails SET created_at = NOW() - interval '90 days', "
          "scheduled_at = NOW() - interval '60 days'")
    out = maintenance.emails_planifies()
    assert out["anciens"] == out["reduits"] == 0
    assert _contenu(neuf) == _contenu(repris) == PLEIN
    assert _ligne(repris)["error"] == "ConnectError"
    assert {r["id"] for r in db.claim_due_scheduled_emails()} == {neuf, repris}


def test_les_anciens_sont_comptes_et_attendent_le_reglage(org, monkeypatch):
    from oto_mcp import maintenance
    vieux, recent, annule = _planifier(org), _planifier(org), _planifier(org)
    _exec("UPDATE scheduled_emails SET status = 'sent', sent_at = NOW() - interval '60 days' "
          "WHERE id = %s", (vieux,))
    _exec("UPDATE scheduled_emails SET status = 'failed', error = 'a@exemple.test' "
          "WHERE id = %s", (recent,))
    _exec("UPDATE scheduled_emails SET status = 'cancelled', scheduled_at = NOW() "
          "- interval '40 days' WHERE id = %s", (annule,))
    out = maintenance.emails_planifies()
    assert out["anciens"] == 3 and out["reduits"] == 0 and "anciens_repris" not in out
    assert _contenu(vieux) == PLEIN and _servi(org, recent)["error"] == "a@exemple.test"
    monkeypatch.setenv("OTO_EMAILS_PLANIFIES_ANCIENS", "1")
    assert maintenance.emails_planifies(dry_run=True)["anciens"] == 3
    assert _contenu(vieux) == PLEIN
    out = maintenance.emails_planifies()
    assert out["anciens_repris"] == 3 and out["reduits"] == 2
    assert _contenu(vieux) == _contenu(annule) == VIDE and _contenu(recent) == PLEIN
    assert maintenance.emails_planifies()["anciens"] == 0


def test_par_lots(org, monkeypatch):
    from oto_mcp import maintenance
    from oto_mcp.db import conservation_emails as c
    monkeypatch.setattr(c, "LOT", 2)
    for _ in range(5):
        sid = _planifier(org)
        _finir(sid, org, "sent")
        _vieillir(sid, 8)
    assert maintenance.emails_planifies()["reduits"] == 5


def test_le_passage_quotidien_le_joue():
    from oto_mcp import maintenance
    assert "emails-planifies" in maintenance._ALL and "emails-planifies" not in maintenance._ACTES
