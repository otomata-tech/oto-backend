"""`scripts/slack_sans_tag.py` : les orgs existantes passent à « sans tag », un choix connu
est gardé, un choix invérifiable n'est pas deviné.

Base réelle. Les écritures du réglage passent par les DEUX vrais chemins — la route REST
sous `RestCallLogger`, l'outil MCP sous `ToolCallLogger` — pour que la forme de leur ligne
au journal soit celle du serveur, pas celle que le script suppose.
"""
from __future__ import annotations

import asyncio
import pathlib
import sys
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

ADMIN = "usr_sans_tag_admin"
APPLIQUER = ["--appliquer", "--abonnements-verifies"]


class _Verifier:
    async def verify_token(self, token: str):
        return SimpleNamespace(claims={"sub": token, "email": f"{token}@t.invalid",
                                       "name": token})


@pytest.fixture
def base(live):
    """Une base vidée de ses orgs et de son journal, dont le journal en ligne commence il y
    a 30 jours (une ouverture de run, plus vieille, n'en dit rien)."""
    from oto_mcp import db
    db.upsert_user(ADMIN, email=f"{ADMIN}@t.invalid", name=ADMIN)
    with db._connect() as c:
        c.execute("TRUNCATE orgs CASCADE")
        c.execute("DELETE FROM tool_calls")
        c.execute("INSERT INTO tool_calls (tool, created_at) VALUES "
                  "('serper_search', NOW() - interval '30 days'), "
                  "('run_start', NOW() - interval '200 days')")
    return db


def _org(db, nom: str, *, jours: int, valeur: bool = True) -> int:
    from oto_mcp import org_store
    oid = org_store.create_org(nom, created_by=ADMIN)
    org_store.add_org_member(oid, ADMIN, "org_admin")
    with db._connect() as c:
        c.execute("UPDATE orgs SET slack_mention_only = %s, "
                  "created_at = NOW() - %s * interval '1 day' WHERE id = %s",
                  (valeur, jours, oid))
    return oid


def _lignes(db, outil: str) -> list[dict]:
    with db._connect() as c:
        return c.execute("SELECT * FROM tool_calls WHERE tool = %s", (outil,)).fetchall()


def _regler_rest(db, oid: int, valeur, *, entete: bool = True, statut: int = 200) -> None:
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.testclient import TestClient

    from oto_mcp.api import routes as api_routes
    from scripts.slack_sans_tag import OUTIL_REST
    avant = len(_lignes(db, OUTIL_REST))
    h = {"Authorization": f"Bearer {ADMIN}"}
    if entete:
        h["X-Oto-Org"] = str(oid)
    with TestClient(Starlette(
            routes=api_routes.make_routes(_Verifier(), mcp_instance=None),
            middleware=[Middleware(api_routes.RestCallLogger)])) as client:
        r = client.put(f"/api/orgs/{oid}/slack-settings", json={"mention_only": valeur},
                       headers=h)
        assert r.status_code == statut, r.text
        limite = time.monotonic() + 5
        while len(_lignes(db, OUTIL_REST)) == avant and time.monotonic() < limite:
            time.sleep(0.02)
    assert len(_lignes(db, OUTIL_REST)) == avant + 1, "la route journalisée a changé de nom"


def _regler_mcp(oid: int, valeur: bool, *, op: str = "set") -> None:
    from starlette.concurrency import run_in_threadpool

    from oto_mcp import calllog
    from oto_mcp.capabilities import org_console as OC
    from oto_mcp.capabilities._types import ResolvedCtx
    from scripts.slack_sans_tag import OUTIL_MCP
    cap = next(c for c in OC.CAPABILITIES if c.key == "org.settings.console")
    assert cap.mcp == OUTIL_MCP
    args = {"op": op, "domain": "slack", "org_id": oid, "mention_only": valeur}

    async def suite(_):
        await run_in_threadpool(OC._org_settings, ResolvedCtx(sub=ADMIN, org_id=oid),
                                OC.OrgSettingsInput(**args))
        return SimpleNamespace(content=[], structured_content={})

    async def tout():
        journal = calllog.ToolCallLogger(calllog.ecrire_ligne, "oto")
        await journal.on_call_tool(
            SimpleNamespace(message=SimpleNamespace(name=OUTIL_MCP, arguments=args)), suite)
        await asyncio.gather(*list(calllog._PENDING))

    asyncio.run(tout())


def _jouer(capsys, *argv: str) -> dict[str, str]:
    from scripts import slack_sans_tag
    assert slack_sans_tag.main(list(argv)) == 0
    return dict(ligne.split(": ", 1) for ligne in capsys.readouterr().out.splitlines()
                if ": " in ligne)


def _valeurs(db, *oids: int) -> list[bool]:
    return [db.slack_reglage.mention_seule(o) for o in oids]


def test_un_choix_au_journal_est_garde_le_defaut_passe_l_incertain_reste(base, capsys):
    rest, mcp = _org(base, "choix REST", jours=90), _org(base, "choix MCP", jours=90)
    sans_tag = _org(base, "choix sans tag", jours=90)
    jamais, vieille = _org(base, "jamais choisi", jours=5), _org(base, "vieille", jours=90)
    neuve = _org(base, "née après la révision", jours=0, valeur=False)
    _regler_rest(base, rest, True)
    _regler_mcp(mcp, True)
    _regler_mcp(sans_tag, False)
    toutes = (rest, mcp, sans_tag, jamais, vieille, neuve)
    avant = _valeurs(base, *toutes)
    assert avant == [True, True, False, True, True, False]

    vu = _jouer(capsys)
    assert (vu["orgs_choisies"], vu["orgs_sans_choix"], vu["orgs_incertaines"],
            vu["orgs_a_changer"], vu["ecritures_sans_org"]) == ("2", "1", "1", "1", "0")
    assert _valeurs(base, *toutes) == avant, "à blanc : rien n'est écrit"

    assert _jouer(capsys, *APPLIQUER)["orgs_changees"] == "1"
    assert _valeurs(base, *toutes) == [True, True, False, False, True, False]
    assert _jouer(capsys, *APPLIQUER)["orgs_changees"] == "0", "rejoué : rien"

    assert _jouer(capsys, *APPLIQUER, "--inclure-incertaines")["orgs_changees"] == "1"
    assert _valeurs(base, *toutes) == [True, True, False, False, False, False]


def test_garder_protege_un_choix_connu_par_ailleurs(base, capsys):
    connue, autre = _org(base, "connue", jours=90), _org(base, "autre", jours=90)
    vu = _jouer(capsys, *APPLIQUER, "--inclure-incertaines", "--garder", str(connue))
    assert (vu["orgs_gardees"], vu["orgs_changees"]) == ("1", "1")
    assert _valeurs(base, connue, autre) == [True, False]


def test_une_ecriture_sans_org_rend_tout_incertain(base, capsys):
    oid = _org(base, "sans en-tête", jours=5)
    _regler_rest(base, oid, True, entete=False)
    vu = _jouer(capsys, *APPLIQUER)
    assert (vu["ecritures_sans_org"], vu["orgs_incertaines"], vu["orgs_changees"]) == (
        "1", "1", "0")
    assert _valeurs(base, oid) == [True]


def test_une_lecture_ou_un_refus_n_est_pas_un_choix(base, capsys):
    lue, refusee = _org(base, "lue", jours=5), _org(base, "refusée", jours=5)
    _regler_mcp(lue, True, op="get")
    _regler_rest(base, refusee, "peut-être", statut=400)
    assert _jouer(capsys, *APPLIQUER)["orgs_changees"] == "2"


def test_un_journal_vide_ne_prouve_rien(base, capsys):
    oid = _org(base, "neuve", jours=0)
    with base._connect() as c:
        c.execute("DELETE FROM tool_calls")
    vu = _jouer(capsys, *APPLIQUER)
    assert (vu["journal_en_ligne_depuis"], vu["orgs_incertaines"]) == ("vide", "1")
    assert _valeurs(base, oid) == [True]


def test_appliquer_exige_les_abonnements_slack():
    from scripts import slack_sans_tag
    with pytest.raises(SystemExit) as e:
        slack_sans_tag.main(["--appliquer"])
    assert e.value.code == 2
