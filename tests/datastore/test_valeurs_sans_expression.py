"""La révision `20261201_2100_valeurs_sans_expr` : l'index des lignes vides d'abord, puis
le retrait des deux GIN d'expression de la recherche `values`.

```
base servie AVANT   deux GIN d'expression, pas d'index des lignes vides
                    → le code garde l'ancien chemin (`pretes` faux), servi par eux
la révision         pose l'index des lignes vides, le VÉRIFIE, puis retire les deux GIN
table trop grosse   refus AVANT tout retrait : les GIN restent, le geste est manuel
```
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent.parent
_PRECEDENTE = "20261129_1200_lectures_sensibles"
_REVISION = "20261201_2100_valeurs_sans_expr"
_RETIRES = ("idx_datastore_rows_valeurs_fts", "idx_datastore_rows_valeurs_trgm")


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _present(nom: str) -> bool:
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        ligne = conn.execute("SELECT to_regclass(%s) IS NOT NULL AS ok", (nom,)).fetchone()
    return bool(ligne["ok"])


@pytest.fixture
def base_d_avant(live, pg_module_dsn):
    """La base servie d'avant ce lot : les deux GIN d'expression, sans l'index des
    lignes vides, estampillée à la révision précédente. Reposée avant chaque test (une
    base NEUVE, elle, porte l'index et pas les GIN : `test_recherche_q_307`)."""
    import psycopg
    from alembic import command

    from oto_mcp.db import search, valeurs_servies as vs
    from oto_mcp.db.paths import ROW_SERVED_VALUES_TEXT_SQL

    formes = {_RETIRES[0]: f"USING GIN ({search._vec(ROW_SERVED_VALUES_TEXT_SQL)})",
              _RETIRES[1]: f"USING GIN ({search._trgm(ROW_SERVED_VALUES_TEXT_SQL)})"}
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute(vs.INDEX_A_REMPLIR.ddl_retrait)
        for nom, forme in formes.items():
            c.execute(f"CREATE INDEX IF NOT EXISTS {nom} ON datastore_rows {forme}")
    command.stamp(_alembic(), _PRECEDENTE)
    vs.oublier()
    yield pg_module_dsn
    vs.oublier()


def test_sans_l_index_des_lignes_vides_le_code_garde_l_ancien_chemin(base_d_avant):
    from oto_mcp.db import valeurs_servies as vs
    assert vs.pretes() is False


def test_la_revision_pose_puis_retire(base_d_avant):
    from alembic import command

    from oto_mcp.db import valeurs_servies as vs

    command.upgrade(_alembic(), _REVISION)
    assert _present(vs.INDEX_A_REMPLIR.nom)
    assert not any(_present(n) for n in _RETIRES)
    vs.oublier()
    assert vs.pretes() is True
    command.upgrade(_alembic(), _REVISION)        # rejouée : rien à faire, rien ne lève


def test_table_trop_grosse_refus_avant_tout_retrait(base_d_avant, monkeypatch):
    from alembic import command

    from oto_mcp.db import index_concurrent as ic, valeurs_servies as vs

    # Seuil négatif : la table compte toujours « trop » de lignes, base vide comprise.
    monkeypatch.setattr(vs, "INDEX_A_REMPLIR", replace(vs.INDEX_A_REMPLIR, max_lignes=-1))
    with pytest.raises(ic.ConstructionManuelleRequise):
        command.upgrade(_alembic(), _REVISION)
    assert all(_present(n) for n in _RETIRES), "rien n'est retiré avant l'index"
    assert not _present(vs.INDEX_A_REMPLIR.nom)


def test_le_retour_arriere_leve(base_d_avant):
    from alembic import command
    command.upgrade(_alembic(), _REVISION)
    with pytest.raises(RuntimeError, match="irréversible"):
        command.downgrade(_alembic(), _PRECEDENTE)
