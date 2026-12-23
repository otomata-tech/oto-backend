"""Le passage quotidien retire les invitations SANS org restées sans réponse à leur échéance
(`org_store.retirer_echues_sans_org`, `oto-mcp maintenance invitations-echues`).

Un partage en attente reçu d'un compte d'ailleurs porte l'adresse de l'invité sans désigner
aucun compte : effacer cette personne ne le trouve pas. Sous le rôle applicatif.
"""
from __future__ import annotations

import pytest

psycopg = pytest.importorskip("psycopg")

# jeton → (org ?, accepté ?, refusé ?, échéance)
ECHUES = {"plateforme-echue": (False, False, False, "-1 minute"),
          "partage-echu": (False, False, False, "-1 day")}
AUTRES = {"en-cours": (False, False, False, "1 day"),
          "acceptee": (False, True, False, "-1 day"),
          "refusee": (False, False, True, "-1 day"),
          "d-une-org": (True, False, False, "-1 day")}


@pytest.fixture
def lignes(dsn_role_applicatif, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        org = c.execute("INSERT INTO orgs (name) VALUES ('o') RETURNING id").fetchone()[0]
        for jeton, (dans_l_org, accepte, refuse, echeance) in {**ECHUES, **AUTRES}.items():
            c.execute(
                "INSERT INTO org_invitations (token_hash, org_id, email, invited_by, "
                "resource_kind, resource_id, accepted_at, accepted_sub, declined_at, "
                "declined_sub, expires_at) VALUES (%(j)s, %(o)s, 'invite@exemple.test', "
                "'ailleurs', %(k)s, %(k)s, CASE WHEN %(a)s THEN NOW() END, "
                "CASE WHEN %(a)s THEN 'x' END, CASE WHEN %(r)s THEN NOW() END, "
                "CASE WHEN %(r)s THEN 'x' END, NOW() + %(e)s::interval)",
                {"j": jeton, "o": org if dans_l_org else None, "a": accepte, "r": refuse,
                 "e": echeance, "k": "project" if jeton.startswith("partage") else None})

    def restent() -> set[str]:
        with psycopg.connect(pg_module_dsn) as c:
            return {r[0] for r in c.execute("SELECT token_hash FROM org_invitations")}
    return restent


def test_seules_partent_les_echues_sans_org_et_sans_reponse(lignes):
    from oto_mcp import maintenance
    assert "invitations-echues" in maintenance._ALL
    travail = maintenance._TRAVAUX["invitations-echues"]
    assert travail(dry_run=True) == {"purgeables": len(ECHUES)}
    assert lignes() == {*ECHUES, *AUTRES}                      # à blanc : rien d'écrit
    assert travail() == {"purged": len(ECHUES)}
    assert lignes() == set(AUTRES)
    assert travail() == {"purged": 0}
