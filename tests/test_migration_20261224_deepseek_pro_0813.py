"""La révision `20261224_1230_deepseek_pro_0813`, jouée sur une vraie base : les agents et
les flottes sur V4 Pro 0423 passent à 0813, un modèle éteint le reste, les autres modèles et
les travaux enfilés ne bougent pas, et le retour arrière rend l'état d'avant."""
from __future__ import annotations

import json
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261222_1200_lect_purge_definer"
_REVISION = "20261224_1230_deepseek_pro_0813"
_ORG = 8392
AVANT, APRES = "deepseek/deepseek-v4-pro", "deepseek/deepseek-v4-pro-0813"
FLASH = "deepseek/deepseek-v4.1-flash-1017"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def test_aller_et_retour(live, pg_module_dsn):
    import psycopg
    from alembic import command
    command.stamp(_alembic(), _PRECEDENTE)
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        def un(sql, *args):
            return c.execute(sql, args).fetchone()[0]
        agents = [un("INSERT INTO runner_triggers (org_id, sub, procedure, tools, tz, model, "
                     "enabled) VALUES (%s, 'p', 'v', '[]'::jsonb, 'UTC', %s, false) "
                     "RETURNING id", _ORG, m) for m in (AVANT, FLASH, None)]
        flotte = un("INSERT INTO runner_fleets (id, org_id, sub, label, procedure, tools, "
                    "model) VALUES (92001, %s, 'p', 'f', 'p', '[]'::jsonb, %s) RETURNING id",
                    _ORG, AVANT)
        orgs = [un("INSERT INTO orgs (name, disabled_models) VALUES (%s, %s) RETURNING id",
                   f"banc-0813-{i}", m) for i, m in enumerate(([AVANT], [FLASH], []))]
        travail = un("INSERT INTO runner_jobs (org_id, kind, status, payload) VALUES "
                     "(%s, 'start', 'pending', %s::jsonb) RETURNING id", _ORG,
                     json.dumps({"model": AVANT, "model_family": "openrouter"}))

        def etat():
            return ([un("SELECT model FROM runner_triggers WHERE id = %s", a) for a in agents],
                    un("SELECT model FROM runner_fleets WHERE id = %s", flotte),
                    [un("SELECT disabled_models FROM orgs WHERE id = %s", o) for o in orgs],
                    un("SELECT payload->>'model' FROM runner_jobs WHERE id = %s", travail))
        avant = etat()
        command.upgrade(_alembic(), _REVISION)
        assert etat() == ([APRES, FLASH, None], APRES, [[AVANT, APRES], [FLASH], []], AVANT)
        command.downgrade(_alembic(), _PRECEDENTE)
        assert etat() == avant


def test_les_deux_versions_sont_au_catalogue():
    """Ce que la révision écrit, et ce qu'elle remplace : la base nomme 0423 jusqu'au geste."""
    from oto_mcp import runner_models
    assert runner_models.famille(AVANT) == runner_models.famille(APRES) == "openrouter"
