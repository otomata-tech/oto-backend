"""La page des fichiers d'un projet, contre un vrai PostgreSQL (`db.page_project_files`).

Filtre, tri et découpe se font EN BASE : sur un projet d'un millier de fichiers, la
liste entière rendait plus d'un million de caractères à l'agent, que son client coupait
— il ne retrouvait jamais l'URL du fichier cherché. Un double rendrait ce qu'on lui a
appris à rendre ; ce qu'on garde ici, c'est le SQL :

1. le `total` compte le jeu FILTRÉ, pas la page ;
2. le tri est le plus récent d'abord, stable sur un même instant (id décroissant) ;
3. `name_contains` vise le nom ET le titre, sans casse ni accents, et ses jokers LIKE
   sont des caractères comme les autres ;
4. un autre projet ne fuit pas dans la page.
"""
from __future__ import annotations

import uuid

import pytest


@pytest.fixture
def projets(live):
    from oto_mcp import db

    def _projet() -> int:
        p = db.create_project("org", "1", "Projet " + uuid.uuid4().hex[:6])
        return int(p["id"] if isinstance(p, dict) else p)
    return _projet(), _projet()


def _fichier(projet: int, nom: str, titre: str | None = None) -> int:
    from oto_mcp import db
    return int(db.add_project_file(projet, f"s3/{uuid.uuid4().hex}", nom,
                                   mime="application/pdf", title=titre)["id"])


def test_page_total_et_ordre(projets):
    from oto_mcp import db
    p, autre = projets
    ids = [_fichier(p, f"doc-{i}.pdf") for i in range(7)]
    _fichier(autre, "doc-autre.pdf")
    # Même instant pour tous (une seule transaction de test ne le garantit pas) : on le
    # force, pour prouver que l'id départage.
    with db._connect() as conn:
        conn.execute("UPDATE project_files SET created_at = '2026-12-01' WHERE project_id = %s",
                     (p,))
    rows, total = db.page_project_files(p, limit=3, offset=0)
    assert total == 7
    assert [r["id"] for r in rows] == sorted(ids, reverse=True)[:3]
    rows, total = db.page_project_files(p, limit=3, offset=6)
    assert total == 7 and [r["id"] for r in rows] == [min(ids)]
    rows, total = db.page_project_files(p, limit=3, offset=50)
    assert (rows, total) == ([], 7)
    rows, total = db.page_project_files(p)
    assert total == 7 and len(rows) == 7, "sans limit : tout le jeu (la face du tableau de bord)"
    assert all(r["project_id"] == p for r in rows)


def test_filtre_par_nom_et_titre_sans_casse_ni_accents(projets):
    from oto_mcp import db
    p, autre = projets
    vise_nom = _fichier(p, "Compte-Rendu_Comité.pdf")
    vise_titre = _fichier(p, "scan-0042.pdf", titre="Compte rendu du comité")
    _fichier(p, "facture.pdf")
    _fichier(autre, "compte-rendu-comite.pdf")
    rows, total = db.page_project_files(p, name_contains="COMITE")
    assert total == 2 and {r["id"] for r in rows} == {vise_nom, vise_titre}


def test_les_jokers_like_sont_des_caracteres(projets):
    from oto_mcp import db
    p, _ = projets
    vise = _fichier(p, "rapport_2026.pdf")
    _fichier(p, "rapport-2026.pdf")
    _fichier(p, "taux 100%.pdf")
    rows, total = db.page_project_files(p, name_contains="rapport_2026")
    assert total == 1 and rows[0]["id"] == vise
    rows, total = db.page_project_files(p, name_contains="%")
    assert total == 1 and rows[0]["filename"] == "taux 100%.pdf"
