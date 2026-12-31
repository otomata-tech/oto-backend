"""Un effacement arrêté après cinq échecs prévient l'équipe au passage même qui l'arrête, une
fois, par les courriels d'équipe du minuteur de maintenance (`effacement.alerte`)."""
from __future__ import annotations

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from oto_mcp import alertes_equipe, email_templates, maintenance  # noqa: E402
from oto_mcp.effacement import demandes, travail  # noqa: E402

EQUIPE = ["a@exemple.test", "b@exemple.test"]
SECRET = "contenu-qui-ne-se-cite-pas"


@pytest.fixture
def conn(dsn_role_applicatif, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
        c.execute("DELETE FROM org_erasures")
        yield c
        c.execute("DELETE FROM org_erasures")


@pytest.fixture
def envoi(monkeypatch):
    """Les courriels partis ; `refus` : les adresses que l'envoi refuse."""
    class Envoi:
        partis: list = []
        refus: set = set()
    e = Envoi()
    e.partis, e.refus = [], set()
    monkeypatch.setenv(travail.ENV_ACTIF, "1")
    monkeypatch.setattr(alertes_equipe, "destinataires", lambda: list(EQUIPE))
    monkeypatch.setattr(email_templates, "send_effacement_arrete_email",
                        lambda to, **kw: to not in e.refus and not e.partis.append((to, kw)))

    def panne(_d):
        raise RuntimeError(f"clé en double : {SECRET}")
    monkeypatch.setattr(travail, "avancer", panne)
    return e


def _demande(conn, essais: int, recu: str = "{}") -> int:
    org = conn.execute("INSERT INTO orgs (name) VALUES ('arret') RETURNING id").fetchone()["id"]
    return conn.execute(
        "INSERT INTO org_erasures (org_id, state, via, requested_by, attempts, receipt) "
        "VALUES (%s, 'running', 'owner', 'x', %s, %s) RETURNING id",
        (org, essais, recu)).fetchone()["id"]


def test_le_cinquieme_echec_previent_l_equipe_au_meme_passage_une_fois(conn, envoi):
    i = _demande(conn, 3, '{"base": {"total": 1}}')
    assert travail.passer()["echecs"] == 1                  # le quatrième : rejoué, pas d'alerte
    assert envoi.partis == [] and demandes.lire(i)["state"] == "running"
    assert travail.passer()["echecs"] == 1
    d = demandes.lire(i)
    assert d["state"] == "failed" and "base" in d["receipt"]
    assert [to for to, _ in envoi.partis] == EQUIPE
    assert envoi.partis[0][1] == {"id_effacement": i, "org_id": d["org_id"], "essais": 5,
                                  "erreur": "RuntimeError", "base_purgee": True}
    travail.passer()
    assert len(envoi.partis) == 2


def test_un_envoi_refuse_partout_repart_au_passage_suivant(conn, envoi, caplog):
    i = _demande(conn, 4)
    envoi.refus = set(EQUIPE)
    travail.passer()
    assert envoi.partis == [] and "alerte refusée" in caplog.text
    envoi.refus = {EQUIPE[0]}                               # une seule adresse suffit
    travail.passer()
    travail.passer()
    assert [to for to, _ in envoi.partis] == [EQUIPE[1]]
    assert demandes.MARQUE_ALERTE in demandes.lire(i)["receipt"]


def test_une_demande_remise_en_file_puis_arretee_a_nouveau_previent_a_nouveau(conn, envoi):
    i = _demande(conn, 4)
    travail.passer()
    conn.execute("UPDATE org_erasures SET state = 'running', attempts = 4 WHERE id = %s", (i,))
    travail.passer()
    assert len(envoi.partis) == 4


def test_sans_personne_a_prevenir_le_journal_le_dit(conn, envoi, monkeypatch, caplog):
    i = _demande(conn, 4)
    monkeypatch.setattr(alertes_equipe, "destinataires", lambda: [])
    travail.passer()
    assert "aucun admin de plateforme actif" in caplog.text
    assert demandes.MARQUE_ALERTE not in (demandes.lire(i)["receipt"] or {})


def test_une_alerte_en_panne_n_arrete_pas_le_minuteur(conn, envoi, monkeypatch, caplog):
    _demande(conn, 4)

    def panne():
        raise RuntimeError(SECRET)
    monkeypatch.setattr(alertes_equipe, "destinataires", panne)
    assert maintenance.run(["effacements"], strict=True) == 0
    assert "alerte d'arrêt NON envoyée (RuntimeError)" in caplog.text


def test_a_blanc_ou_sans_l_interrupteur_rien_ne_part(conn, envoi, monkeypatch):
    i = _demande(conn, 5)
    conn.execute("UPDATE org_erasures SET state = 'failed' WHERE id = %s", (i,))
    travail.passer(dry_run=True)
    monkeypatch.delenv(travail.ENV_ACTIF)
    travail.passer()
    assert envoi.partis == []


@pytest.mark.parametrize("base_purgee, dit", [(True, "déjà purgée"), (False, "pas purgée")])
def test_le_courriel_dit_ou_il_en_est(monkeypatch, base_purgee, dit):
    partis = []
    monkeypatch.setattr(email_templates._email, "_send",
                        lambda to, subject, html, **kw: partis.append((subject, html)) or True)
    assert email_templates.send_effacement_arrete_email(
        "a@exemple.test", id_effacement=7, org_id=42, essais=5, erreur="<b>x</b>",
        base_purgee=base_purgee)
    sujet, html = partis[0]
    assert "Effacement 7 arrêté après 5 échecs" in sujet and dit in html and "org 42" in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html and "<b>x</b>" not in html
