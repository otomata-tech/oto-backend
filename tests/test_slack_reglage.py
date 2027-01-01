"""Le réglage Slack d'une org, « mention seule » (`db/slack_reglage.py`,
`oto_org_settings domain=slack`).

1. Sans choix de l'org, le défaut de l'instance (`OTO_SLACK_MENTION_ONLY`) : non posé,
   l'app ne répond, hors d'un DM, qu'à qui la tague. Le choix d'une org prime.
2. La console : `get` rend le réglage, `set` exige `mention_only`, une org inconnue est
   un 404 nommé — jamais un « faux » deviné.
3. En base : le choix se pose et se relit ; une org absente se dit (None / False).
4. Les deux réglages d'instance : une valeur illisible lève, jamais un défaut en silence.
"""
from __future__ import annotations

import psycopg
import pytest

from oto_mcp import db
from oto_mcp.capabilities import org_console as OC
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx


@pytest.fixture
def stockage(monkeypatch):
    etat = {7: False}
    monkeypatch.setattr(db.slack_reglage, "mention_seule", lambda org: etat.get(org))

    def _poser(org, v):
        if org not in etat:
            return False
        etat[org] = v
        return True

    monkeypatch.setattr(db.slack_reglage, "poser_mention_seule", _poser)
    return etat


def _reglage(org_id=7, **kw):
    return OC._org_settings(ResolvedCtx(sub="admin", org_id=org_id),
                            OC.OrgSettingsInput(domain="slack", org_id=org_id, **kw))


def test_get_rend_le_defaut_sans_rien_poser(stockage):
    assert _reglage(op="get") == {"org_id": 7, "mention_only": False}
    assert stockage == {7: False}


def test_set_pose_puis_retire(stockage):
    assert _reglage(op="set", mention_only=True) == {"org_id": 7, "mention_only": True}
    assert stockage[7] is True
    assert _reglage(op="set", mention_only=False)["mention_only"] is False


@pytest.mark.parametrize("kw, statut, code", [
    ({"op": "set"}, 400, "missing_mention_only"),
    ({"op": "preview"}, 400, "unsupported_op"),
    ({"op": "get", "org_id": 8}, 404, "unknown_org"),
    ({"op": "set", "org_id": 8, "mention_only": True}, 404, "unknown_org"),
])
def test_les_refus_sont_nommes_et_n_ecrivent_rien(stockage, kw, statut, code):
    with pytest.raises(AuthzDenied) as e:
        _reglage(**kw)
    assert (e.value.status, e.value.code) == (statut, code)
    assert stockage == {7: False}


def test_la_description_servie_nomme_le_domaine():
    cap = next(c for c in OC.CAPABILITIES if c.key == "org.settings.console")
    assert "slack (the org's Slack app" in cap.description
    assert "mention_only" in cap.description
    assert "default: the platform's" in cap.description


def test_le_choix_se_pose_et_se_relit(live, pg_module_dsn, monkeypatch):
    from oto_mcp.db import slack_reglage
    monkeypatch.delenv(slack_reglage.ENV_MENTION_SEULE, raising=False)
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        org = c.execute("INSERT INTO orgs (name) VALUES ('Slack') RETURNING id"
                        ).fetchone()[0]
    assert slack_reglage.mention_seule(org) is True, "une org neuve : le défaut"
    assert slack_reglage.poser_mention_seule(org, False)
    assert slack_reglage.mention_seule(org) is False
    assert slack_reglage.poser_mention_seule(org, True)
    assert slack_reglage.mention_seule(org) is True
    assert slack_reglage.mention_seule(10**12) is None
    assert slack_reglage.poser_mention_seule(10**12, True) is False


def _org(dsn, avant=None):
    with psycopg.connect(dsn, autocommit=True) as c:
        org = c.execute("INSERT INTO orgs (name) VALUES ('Slack') RETURNING id").fetchone()[0]
        if avant is not None:   # écrit par le code d'avant : l'ancienne colonne seule
            c.execute("UPDATE orgs SET slack_mention_only = %s WHERE id = %s", (avant, org))
    return org


def _colonnes(dsn, org):
    with psycopg.connect(dsn) as c:
        return c.execute("SELECT slack_mention_only_choice, slack_mention_only FROM orgs "
                         "WHERE id = %s", (org,)).fetchone()


def test_le_defaut_de_l_instance_vaut_pour_qui_n_a_rien_choisi_et_se_retire(
        live, pg_module_dsn, monkeypatch):
    """Ouvrir l'instance puis revenir : aucune ligne n'est écrite, tout le monde revient."""
    from oto_mcp.db import slack_reglage as R
    monkeypatch.delenv(R.ENV_MENTION_SEULE, raising=False)
    orgs = {"neuve": _org(pg_module_dsn), "true d'avant": _org(pg_module_dsn, True),
            "false d'avant": _org(pg_module_dsn, False),
            "choisit true": _org(pg_module_dsn), "choisit false": _org(pg_module_dsn)}
    assert R.poser_mention_seule(orgs["choisit true"], True)
    assert R.poser_mention_seule(orgs["choisit false"], False)
    avant = {n: _colonnes(pg_module_dsn, o) for n, o in orgs.items()}
    assert avant["neuve"] == (None, True) and avant["false d'avant"] == (None, False)
    assert avant["choisit true"] == (True, True), "l'ancienne colonne suit le choix"
    assert avant["choisit false"] == (False, False)

    ferme = {"neuve": True, "true d'avant": True, "false d'avant": False,
             "choisit true": True, "choisit false": False}
    assert {n: R.mention_seule(o) for n, o in orgs.items()} == ferme
    monkeypatch.setenv(R.ENV_MENTION_SEULE, "false")
    assert {n: R.mention_seule(o) for n, o in orgs.items()} == {
        **ferme, "neuve": False, "true d'avant": False}
    assert _org(pg_module_dsn) and {
        n: _colonnes(pg_module_dsn, o) for n, o in orgs.items()} == avant
    monkeypatch.delenv(R.ENV_MENTION_SEULE)
    assert {n: R.mention_seule(o) for n, o in orgs.items()} == ferme


@pytest.mark.parametrize("brut, attendu", [(None, True), ("", True), ("true", True),
                                           ("1", True), (" False ", False), ("off", False)])
def test_le_defaut_de_l_instance_se_lit(monkeypatch, brut, attendu):
    from oto_mcp.db import slack_reglage as R
    monkeypatch.delenv(R.ENV_MENTION_SEULE, raising=False)
    if brut is not None:
        monkeypatch.setenv(R.ENV_MENTION_SEULE, brut)
    assert R.mention_seule_par_defaut() is attendu


@pytest.mark.parametrize("brut, attendu", [(None, 20), ("", 20), ("0", 0), (" 5 ", 5)])
def test_le_plafond_sans_mention_se_lit(monkeypatch, brut, attendu):
    from oto_mcp.db import slack_reglage as R
    monkeypatch.delenv(R.ENV_SANS_MENTION_PAR_JOUR, raising=False)
    if brut is not None:
        monkeypatch.setenv(R.ENV_SANS_MENTION_PAR_JOUR, brut)
    assert R.plafond_sans_mention() == attendu


@pytest.mark.parametrize("nom, brut", [("OTO_SLACK_MENTION_ONLY", "flase"),
                                       ("OTO_SLACK_UNTAGGED_REPLIES_PER_DAY", "-1"),
                                       ("OTO_SLACK_UNTAGGED_REPLIES_PER_DAY", "beaucoup")])
def test_un_reglage_ILLISIBLE_refuse_le_demarrage(monkeypatch, nom, brut):
    from oto_mcp.db import slack_reglage as R
    monkeypatch.setenv(nom, brut)
    with pytest.raises(R.ReglageInvalide, match=nom):
        R.verifier_configuration()


def test_la_colonne_posee_au_demarrage_a_le_defaut_du_schema():
    from oto_mcp.db import slack_reglage
    from oto_mcp.db.schema.orgs import ORGS
    fin = slack_reglage.DDL_COLONNE.split(slack_reglage.COLONNE, 1)[1].strip()
    assert fin.endswith("DEFAULT TRUE")
    assert f"{slack_reglage.COLONNE} {fin}," in ORGS
