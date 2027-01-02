"""Une clé de réglage que rien ne lit est refusée ; déjà posée, elle s'efface.

La table des clés (`connectors/cles_de_reglage.py`) est comparée aux constantes des modules
qui lisent un réglage, et un nouveau module lecteur doit se ranger ici."""
from __future__ import annotations

import ast
import base64
import os
import pathlib
import uuid

import pytest

from oto_mcp.connectors import cles_de_reglage

RACINE = pathlib.Path(__file__).resolve().parent.parent / "oto_mcp"
ENVOYEE = "cle-inventee-0123456789"


def _lues() -> dict:
    """{module lecteur: {connecteur, ou None pour tous: clés lues}}, par ses constantes."""
    from oto_mcp.auth import (hubspot, instagram_meta, jefacture, linkedin_ads, mento,
                              meta_ads, microsoft, sellsy, slack, stripe)
    from oto_mcp.capabilities import _cle_exigee
    from oto_mcp.connectors import access_levels, cardinality, cle_perso
    from oto_mcp.tools import apify, elevenlabs, forager, pipecorn_shared, planity_session
    return {
        "auth/hubspot.py": {"hubspot": hubspot._ALL_SETTINGS},
        "auth/instagram_meta.py": {"instagram_meta": instagram_meta._REGLAGES},
        "auth/jefacture.py": {"jefacture": jefacture._REGLAGES},
        "auth/linkedin_ads.py": {"linkedin_ads": linkedin_ads._REGLAGES},
        "auth/mento.py": {"mento": mento._REGLAGES},
        "auth/meta_ads.py": {"meta_ads": meta_ads._REGLAGES},
        "auth/microsoft.py": {"microsoft": microsoft._REGLAGES},
        "auth/sellsy.py": {"sellsy": sellsy._SETTINGS},
        "auth/slack.py": {"slack": (*slack._REGLAGES, slack.SIGNING_SECRET)},
        "auth/stripe.py": {"stripe": (*stripe._SETTINGS, stripe._AUTHORIZE_OVERRIDE)},
        "auth/ubersuggest.py": {},                   # par adresse : essai à part
        "tools/apify.py": {"apify": (apify.CLE_PLAFOND_DEFAUT, apify.CLE_PLAFOND_MAX,
                                     apify.CLE_PLAFOND_ORG, apify.CLE_BORNE_BYOK)},
        "capabilities/connectors/apify_charge_cap.py": {"apify": (apify.CLE_PLAFOND_ORG,)},
        "tools/elevenlabs.py": {"elevenlabs": (elevenlabs.PLATFORM_OPS_KEY,)},
        "tools/forager.py": {"forager": (forager.PLATFORM_OPS_KEY,)},
        "tools/pipecorn_shared.py": {"pipecorn": (pipecorn_shared.PLATFORM_OPS_KEY,)},
        "tools/planity_session.py": {"planity": planity_session._REGLAGES},
        "capabilities/_cle_exigee.py": {None: (_cle_exigee.CLE_REGLAGE,)},
        "connectors/access_levels.py": {None: (access_levels.KEY,)},
        "connectors/cardinality.py": {None: (cardinality.KEY,)},
        "connectors/cle_perso.py": {None: (cle_perso.CLE,)},
        # La console elle-même : elle liste, et ne lit aucune clé pour s'en servir.
        "capabilities/platform_connectors.py": {},
        # Le lecteur commun des applications d'instance, sous les clés qu'on lui passe.
        "auth/app_instance.py": {},
        # Le rangement au coffre des anciennes lignes, quelle que soit leur clé.
        "auth/app_instance_rangement.py": {},
    }


def test_la_table_est_celle_des_modules_qui_lisent():
    communes, propres = set(), {}
    for cles in _lues().values():
        for connecteur, lues in cles.items():
            (communes if connecteur is None
             else propres.setdefault(connecteur, set())).update(lues)
    assert communes == cles_de_reglage.COMMUNES
    assert propres == {c: set(k) for c, k in cles_de_reglage.PAR_CONNECTEUR.items()}


_LECTURES = {"get_connector_setting", "list_connector_settings", "org_settings_for_key",
             "scoped_settings_for_key", "get_app_secrets"}


def test_aucun_module_ne_lit_un_reglage_sans_etre_releve():
    trouves = set()
    for f in RACINE.rglob("*.py"):
        if f.name in ("connector_settings.py", "credentials_store.py"):
            continue
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and (
                    getattr(n.func, "attr", None) in _LECTURES
                    or (getattr(n.func, "attr", None) in ("reglages", "manquantes")
                        and getattr(getattr(n.func, "value", None), "id", None)
                        == "app_instance")):
                trouves.add(f.relative_to(RACINE).as_posix())
    assert trouves == set(_lues())


def test_la_cle_par_adresse():
    from oto_mcp.auth import ubersuggest
    for retour in (f"https://exemple.test{ubersuggest.CALLBACK_PATH}",
                   f"http://localhost:8000{ubersuggest.CALLBACK_PATH}"):
        assert cles_de_reglage.est_lue("ubersuggest", ubersuggest.cle_client(retour))
    for cle in ("client_id", "client_id@", f"client_id@{ENVOYEE}",
                f"client_id@https://exemple.test/{ENVOYEE}"):
        assert not cles_de_reglage.est_lue("ubersuggest", cle)


@pytest.fixture(scope="module")
def live(pg_dsn):
    psycopg = pytest.importorskip("psycopg")
    from oto_mcp.db import _conn as dbconn
    nom = "oto_cles_" + uuid.uuid4().hex[:8]
    root = psycopg.connect(pg_dsn, autocommit=True)
    root.execute(f'CREATE DATABASE "{nom}"')
    avant, pool = {k: os.environ.get(k) for k in ("DATABASE_URL", "OTO_MCP_MASTER_KEY")}, dbconn._pool
    os.environ["DATABASE_URL"] = pg_dsn.rsplit("/", 1)[0] + "/" + nom
    os.environ["OTO_MCP_MASTER_KEY"] = base64.b64encode(b"\x37" * 32).decode()
    dbconn._pool = None
    try:
        from oto_mcp.db import init_db
        init_db()
        yield
    finally:
        if dbconn._pool is not None:
            dbconn._pool.close()
        dbconn._pool = pool
        for k, v in avant.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        root.execute(f'DROP DATABASE IF EXISTS "{nom}" WITH (FORCE)')
        root.close()


def _console(op, connector, key, value=None, org_id=None, channel="rest"):
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.capabilities.platform_connectors import (ConnectorSettingInput,
                                                          _connector_setting)
    return _connector_setting(
        ResolvedCtx(sub=None, org_id=None, channel=channel),
        ConnectorSettingInput(op=op, connector=connector, key=key, value=value, org_id=org_id))


@pytest.mark.parametrize("channel", ["rest", "mcp"])
@pytest.mark.parametrize("op", ["set", "clear"])
@pytest.mark.parametrize("connector,key", [
    ("hubspot", ENVOYEE), ("hubspot", f"{ENVOYEE}-secret"), ("hubspot", "rest_api"),
    ("hubspot", "client_id "), ("hubspot", ""), ("attio", "client_id"),
    ("ubersuggest", "client_id"),
])
def test_une_cle_que_rien_ne_lit_est_refusee(live, channel, op, connector, key):
    from oto_mcp.capabilities._types import AuthzDenied
    from oto_mcp.db import connector_settings as store
    with pytest.raises(AuthzDenied) as e:
        _console(op, connector, key, value=ENVOYEE, channel=channel)
    texte = f"{e.value.code} {e.value}"
    assert "unknown_setting_key" in texte and "`cardinality`" in texte
    assert ENVOYEE not in texte
    if connector == "hubspot":
        assert "`user_client_secret`" in texte
    assert not [r for r in store.list_connector_settings() if r["connector"] == connector]


def test_chaque_cle_lue_se_pose_et_se_retire(live):
    from oto_mcp import credentials_store
    from oto_mcp.db import connector_settings as store
    valeurs = {"platform.ops": {"forager": "forager_person:phone_numbers",
                                "elevenlabs": "elevenlabs_act:create_speech",
                                "pipecorn": "pipecorn:company"}}
    paires = [(c, k) for c, cles in cles_de_reglage.PAR_CONNECTEUR.items() for k in cles]
    paires += [("ubersuggest", "client_id@https://exemple.test/api/ubersuggest/oauth/callback"),
               ("attio", "cardinality"), ("attio", "personal_key"), ("hubspot", "access_level"),
               ("mistral", "runner.org_key_required")]
    for connector, key in paires:
        valeur = {"cardinality": "mono", "runner.org_key_required": "false"}.get(key) or (
            valeurs.get(key, {}).get(connector, "v"))
        assert _console("set", connector, key, valeur)["changed"]
        assert _console("clear", connector, key)["changed"], (connector, key)
    assert store.list_connector_settings() == [] and credentials_store.app_secrets_set() == []


@pytest.mark.parametrize("org_id", [None, 7])
def test_une_cle_deja_posee_que_rien_ne_lit_s_efface(live, org_id):
    from oto_mcp.capabilities._types import AuthzDenied
    from oto_mcp.db import connector_settings as store
    portee = ("org", "7") if org_id else ("platform", "platform")
    store.set_connector_setting(*portee, "hubspot", "ancienne_cle", "v")
    assert _console("clear", "hubspot", "ancienne_cle", org_id=org_id)["changed"]
    assert store.get_connector_setting(*portee, "hubspot", "ancienne_cle") is None
    with pytest.raises(AuthzDenied):
        _console("clear", "hubspot", "ancienne_cle", org_id=org_id)


def test_un_ancien_secret_que_rien_ne_lit_s_efface_du_coffre(live):
    from oto_mcp import credentials_store
    credentials_store.set_app_secret("hubspot", "old_secret", "v")
    assert _console("clear", "hubspot", "old_secret")["changed"]
    assert credentials_store.app_secrets_set() == []
