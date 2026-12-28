"""`db.apps` et la révision `20261026_1256_apps`, joués sur une vraie base.

Ce qu'on vérifie, c'est ce que le STOCKAGE porte : l'ETag de contenu, la révision
écrite AVANT chaque mise à jour, le conflit qui n'écrit rien, la liste sans HTML,
la révision d'une autre app qui ne se lit pas, la rétention des révisions, et la
migration aller-retour.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from oto_mcp import db

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261024_1101_default_sharing"
_REVISION = "20261026_1256_apps"
MOI = "sub-apps-test"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


@pytest.fixture(scope="module")
def projet(live):
    return int(db.create_project("user", MOI, "Apps", created_by=MOI))


def test_creer_lire_mettre_a_jour_avec_revision(projet):
    app = db.apps.create(("user", MOI), None, project_id=projet, title="Leads", manifest={"tables": {}}, html="<p>1</p>",
                         thumbnail=None, by=MOI)
    assert app["rev"] == db.apps.app_rev("Leads", {"tables": {}}, "<p>1</p>", None)
    lu = db.apps.get(app["id"])
    assert lu["rev"] == app["rev"] and lu["html"] == "<p>1</p>"

    v2 = db.apps.update(app["id"], by="autre", expected_rev=app["rev"], html="<p>2</p>",
                        thumbnail={"color": "#123", "emoji": "x"})
    assert v2["html"] == "<p>2</p>" and v2["updated_by"] == "autre"
    assert v2["thumbnail"] == {"color": "#123", "emoji": "x"}

    # L'état d'AVANT est dans les révisions, avec son auteur.
    (rev,) = db.apps.revisions(app["id"])
    old = db.apps.revision(app["id"], rev["id"])
    assert old["html"] == "<p>1</p>" and old["edited_by"] == MOI

    # Vignette omise : gardée ; None : effacée.
    v3 = db.apps.update(app["id"], by=MOI, title="Leads 2")
    assert v3["thumbnail"] == {"color": "#123", "emoji": "x"}
    v4 = db.apps.update(app["id"], by=MOI, thumbnail=None)
    assert v4["thumbnail"] is None


def test_conflit_n_ecrit_rien(projet):
    app = db.apps.create(("user", MOI), None, project_id=projet, title="C", manifest={}, html="a", thumbnail=None, by=MOI)
    with pytest.raises(db.apps.AppConflict) as e:
        db.apps.update(app["id"], by=MOI, expected_rev="0" * 16, html="b")
    assert e.value.current_rev == app["rev"]
    assert db.apps.get(app["id"])["html"] == "a"
    assert db.apps.revisions(app["id"]) == []


def test_revision_d_une_autre_app_illisible(projet):
    a = db.apps.create(("user", MOI), None, project_id=projet, title="A", manifest={}, html="a", thumbnail=None, by=MOI)
    b = db.apps.create(("user", MOI), None, project_id=projet, title="B", manifest={}, html="b", thumbnail=None, by=MOI)
    db.apps.update(a["id"], by=MOI, html="a2")
    (rev,) = db.apps.revisions(a["id"])
    assert db.apps.revision(b["id"], rev["id"]) is None


def test_liste_cartes_sans_html_et_archives(projet):
    app = db.apps.create(("user", MOI), None, project_id=projet, title="L", manifest={}, html="x" * 100, thumbnail=None, by=MOI)
    cartes = db.apps.list_for_projects([projet])
    assert app["id"] in {c["id"] for c in cartes}
    assert all("html" not in c and "manifest" not in c for c in cartes)
    db.apps.set_archived(app["id"], True)
    assert app["id"] not in {c["id"] for c in db.apps.list_for_projects([projet])}
    assert app["id"] in {c["id"] for c in db.apps.list_for_projects([projet], archived=True)}
    assert db.apps.project_owners([projet, 999999]) == {str(projet): ("user", MOI)}


#: La plus haute révision d'où l'on peut descendre jusqu'aux apps.
_SOUS_LA_DERNIERE_IRREVERSIBLE = "20261109_2120_alertes_slack"


def test_migration_aller_retour(live, pg_module_dsn):
    import psycopg
    from alembic import command

    def tables():
        with psycopg.connect(pg_module_dsn) as c:
            return {r[0] for r in c.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_name IN ('apps', 'app_revisions')").fetchall()}

    # Depuis la TÊTE : des tables nées après (`app_consents`…) pointent `apps`, et le
    # démarrage les a posées — descendre la seule révision des apps ne pourrait pas
    # retirer une table dont d'autres dépendent.
    # Pas tout à fait la tête : `20261111_0920_jetons_echeance` (données seules, aucune
    # table) est irréversible et le dit (`RetourImpossible`) ; on part juste sous elle,
    # au-dessus de toutes les tables qui pointent `apps`.
    command.stamp(_alembic(), _SOUS_LA_DERNIERE_IRREVERSIBLE)
    # Les tables nées AU-DESSUS de ce point qui pointent `apps` (`app_table_access`,
    # `app_reads`, `20261209_0852_app_roles`) ne descendent pas avec lui : on les retire à la main,
    # comme leur propre révision le ferait (`app_row_files` aussi,
    # `20261223_1513_app_row_files`).
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS app_reads")
        c.execute("DROP TABLE IF EXISTS app_row_files")
        c.execute("DROP TABLE IF EXISTS app_table_access")
    command.downgrade(_alembic(), _PRECEDENTE)
    assert tables() == set()
    command.upgrade(_alembic(), "head")
    assert tables() == {"apps", "app_revisions"}
    # Rejouée sur une base que le démarrage a servie : rien à faire.
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), "head")
    assert tables() == {"apps", "app_revisions"}


def test_seules_les_dernieres_revisions_sont_gardees(projet, monkeypatch):
    """Un agent qui réécrit son app en boucle ne remplit pas la base : chaque mise à
    jour purge, dans sa transaction, ce qui dépasse `MAX_REVISIONS`."""
    monkeypatch.setattr(db.apps, "MAX_REVISIONS", 3)
    app = db.apps.create(("user", MOI), None, project_id=projet, title="R", manifest={}, html="0", thumbnail=None, by=MOI)
    for i in range(1, 6):
        db.apps.update(app["id"], by=MOI, html=str(i))
    gardees = db.apps.revisions(app["id"], limit=100)
    assert [db.apps.revision(app["id"], r["id"])["html"] for r in gardees] == ["4", "3", "2"]


def _htmls(app_id: int) -> list[str]:
    return [db.apps.revision(app_id, r["id"])["html"][:2]
            for r in db.apps.revisions(app_id, limit=500)]


def test_le_budget_en_octets_retire_les_plus_anciennes(projet, monkeypatch):
    """Au-delà de `BUDGET_REVISIONS` octets de HTML, les révisions les plus anciennes
    tombent, même sous le compte : une app qui grandit ne pèse pas 250 copies."""
    monkeypatch.setattr(db.apps, "BUDGET_REVISIONS", 1000)
    monkeypatch.setattr(db.apps, "PLANCHER_ORDINAIRES", 1)
    app = db.apps.create(("user", MOI), None, project_id=projet, title="B", manifest={},
                         html="00" + "x" * 298, thumbnail=None, by=MOI)
    for i in range(1, 7):
        db.apps.update(app["id"], by=MOI, html=f"{i:02d}" + "x" * 298)
    # 300 octets chacune : trois tiennent dans 1000 (900), la quatrième passerait.
    assert _htmls(app["id"]) == ["05", "04", "03"]


def test_le_budget_garde_les_planchers_et_compte_les_publiees(projet, monkeypatch):
    """Les publiées entrent dans le budget (une app à brouillon n'écrit qu'elles), mais
    les plus récentes de chaque sorte restent, quel que soit leur poids."""
    monkeypatch.setattr(db.apps, "BUDGET_REVISIONS", 1)
    monkeypatch.setattr(db.apps, "PLANCHER_ORDINAIRES", 1)
    monkeypatch.setattr(db.apps, "PLANCHER_PUBLIEES", 2)
    app = db.apps.create(("user", MOI), None, project_id=projet, title="P", manifest={},
                         html="S0", thumbnail=None, by=MOI)
    for n in ("P1", "P2", "P3", "P4"):
        db.apps.update(app["id"], by=MOI, html=n, published=True, note=n)
    for n in ("O1", "O2"):
        db.apps.update(app["id"], by=MOI, html=n)
    # Révisions : S0 (ordinaire), P1..P4 (publiées), O1 (ordinaire). Budget nul :
    # restent la dernière ordinaire et les deux dernières publiées.
    assert _htmls(app["id"]) == ["O1", "P4", "P3"]
    publiees = [r["published_at"] is not None for r in db.apps.revisions(app["id"], limit=10)]
    assert publiees == [False, True, True]


def test_sous_le_budget_rien_ne_change(projet):
    app = db.apps.create(("user", MOI), None, project_id=projet, title="U", manifest={},
                         html="u0", thumbnail=None, by=MOI)
    for i in range(1, 5):
        db.apps.update(app["id"], by=MOI, html=f"u{i}")
    assert _htmls(app["id"]) == ["u3", "u2", "u1", "u0"]


def test_proprietaire_partages_et_rangement(projet):
    """Une app à elle : listée par son propriétaire, partagée avec la meilleure
    permission, rangée dans un projet sans que cela donne quoi que ce soit."""
    from oto_mcp import ownership

    autre = "sub-apps-test-autre"
    a = db.apps.create(("user", MOI), None, title="Mine", manifest={}, html="", thumbnail=None, by=MOI)
    b = db.apps.create(("user", autre), None, title="Theirs", manifest={}, html="",
                       thumbnail=None, by=autre)
    assert a["id"] in {r["id"] for r in db.apps.list_for_owners([("user", MOI)])}
    ownership.grant("app", str(b["id"]), "user", MOI, role="viewer")
    ownership.grant("app", str(b["id"]), "group", "999999", role="editor")
    vues = {r["id"]: r["permission"] for r in
            db.apps.list_granted_to([("user", MOI), ("group", "999999")])}
    assert vues[b["id"]] == "write"
    assert db.apps.owner(b["id"])["owner_id"] == autre
    db.apps.file(b["id"], projet, MOI)
    assert db.apps.projects_of([b["id"]]) == {b["id"]: [projet]}
    assert b["id"] in {r["id"] for r in db.apps.list_for_projects([projet])}
    assert db.apps.unfile(b["id"], projet) is True
    assert db.apps.projects_of([b["id"]]) == {b["id"]: []}


_PLAFONDS = {"max_app_bytes": 10 ** 9, "max_viewer_bytes": 5 * 10 ** 9}


def test_les_fichiers_de_plus_de_30_jours_sont_purges(projet, monkeypatch):
    from oto_mcp import maintenance, media_store
    from oto_mcp.db._conn import _connect

    app = db.apps.create(("user", MOI), None, title="F", manifest={"files": True}, html="",
                         thumbnail=None, by=MOI)
    vieux = db.apps.file_add(app["id"], MOI, "app-files/x/vieux.pdf", "vieux.pdf", "application/pdf", 3,
                             **_PLAFONDS)
    neuf = db.apps.file_add(app["id"], MOI, "app-files/x/neuf.pdf", "neuf.pdf", "application/pdf", 3,
                            **_PLAFONDS)
    with _connect() as conn:
        conn.execute("UPDATE app_files SET created_at = now() - interval '31 days' WHERE id = %s",
                     (vieux["id"],))
    supprimes = []
    monkeypatch.setattr(media_store, "delete_by_key", supprimes.append)
    assert maintenance.app_files(dry_run=True)["purgeables"] == 1
    assert maintenance.app_files()["purged"] == 1
    assert supprimes == ["app-files/x/vieux.pdf"]
    assert db.apps.file_of(app["id"], MOI, vieux["id"]) is None
    assert db.apps.file_of(app["id"], MOI, neuf["id"]) is not None
    assert db.apps.bytes_of(app["id"], MOI) == 3


def test_le_plafond_se_juge_a_l_insertion(projet):
    """Compte et insertion dans la même transaction : au-delà du plafond, rien n'est
    inséré — par app, et toutes apps confondues."""
    sub = "sub-apps-plafond"
    a = db.apps.create(("user", sub), None, title="A", manifest={"files": True}, html="",
                       thumbnail=None, by=sub)
    b = db.apps.create(("user", sub), None, title="B", manifest={"files": True}, html="",
                       thumbnail=None, by=sub)
    db.apps.file_add(a["id"], sub, "app-files/p/1", "1.pdf", "application/pdf", 6,
                     max_app_bytes=10, max_viewer_bytes=15)
    with pytest.raises(db.apps.StorageFull) as e:
        db.apps.file_add(a["id"], sub, "app-files/p/2", "2.pdf", "application/pdf", 5,
                         max_app_bytes=10, max_viewer_bytes=15)
    assert e.value.scope == "app"
    db.apps.file_add(b["id"], sub, "app-files/p/3", "3.pdf", "application/pdf", 8,
                     max_app_bytes=10, max_viewer_bytes=15)
    with pytest.raises(db.apps.StorageFull) as e:
        db.apps.file_add(b["id"], sub, "app-files/p/4", "4.pdf", "application/pdf", 2,
                         max_app_bytes=10, max_viewer_bytes=15)
    assert e.value.scope == "viewer"
    assert db.apps.bytes_of(a["id"], sub) == 6 and db.apps.bytes_of_viewer(sub) == 14


def test_supprimer_une_app_ne_laisse_pas_d_objet_orphelin(projet, monkeypatch):
    """`ON DELETE SET NULL` : la ligne survit à son app, invisible, et la purge suivante
    retire son objet puis la ligne — sans attendre 30 jours."""
    from oto_mcp import maintenance, media_store
    from oto_mcp.db._conn import _connect

    app = db.apps.create(("user", MOI), None, title="G", manifest={"files": True}, html="",
                         thumbnail=None, by=MOI)
    f = db.apps.file_add(app["id"], MOI, "app-files/y/recent.pdf", "recent.pdf",
                         "application/pdf", 3, **_PLAFONDS)
    with _connect() as conn:
        conn.execute("DELETE FROM apps WHERE id = %s", (app["id"],))
    assert db.apps.file_of(app["id"], MOI, f["id"]) is None
    supprimes = []
    monkeypatch.setattr(media_store, "delete_by_key", supprimes.append)
    assert maintenance.app_files()["purged"] >= 1
    assert "app-files/y/recent.pdf" in supprimes
    with _connect() as conn:
        assert conn.execute("SELECT 1 FROM app_files WHERE id = %s", (f["id"],)).fetchone() is None


def test_la_chaine_des_revisions_d_apps_suit_le_modele_du_copilote():
    """Les révisions de la série d'apps se suivent, à partir de la tête d'avant
    (`20261030_1000_copilot_model`) — une seule tête (`test_migrations_registre`)."""
    from alembic.script import ScriptDirectory
    script = ScriptDirectory.from_config(_alembic())
    attendu = {"20261030_1100_app_consents": "20261030_1000_copilot_model",
               "20261030_1200_apps_owned": "20261030_1100_app_consents",
               "20261030_1300_app_files": "20261030_1200_apps_owned",
               "20261030_1400_app_files_origin": "20261030_1300_app_files"}
    assert {r: script.get_revision(r).down_revision for r in attendu} == attendu
    assert len(script.get_heads()) == 1


def test_l_origine_d_un_fichier_s_ajoute_sans_reecrire_le_fragment_joue():
    """`origin` arrive par une colonne AJOUTÉE (révision et démarrage), pas en réécrivant
    le `CREATE TABLE` de `FICHIERS` — déjà joué là où elle manque."""
    from alembic.script import ScriptDirectory

    from oto_mcp.db import _schema
    from oto_mcp.db.schema import apps as schema_apps
    assert "origin" not in schema_apps.FICHIERS
    assert "ADD COLUMN IF NOT EXISTS origin" in schema_apps.FICHIERS_ORIGINE
    assert _schema.ASSEMBLAGE.index(schema_apps.FICHIERS_ORIGINE) == \
        _schema.ASSEMBLAGE.index(schema_apps.FICHIERS) + 1
    rev = ScriptDirectory.from_config(_alembic()).get_revision(
        "20261030_1400_app_files_origin").module
    assert rev.FICHIERS_ORIGINE is schema_apps.FICHIERS_ORIGINE
    # Une app supprimée laisse ses fichiers à la purge, jamais d'orphelin.
    assert "ON DELETE SET NULL" in schema_apps.FICHIERS


def test_qui_voit_chaque_app(projet, pg_module_dsn):
    """`visibilites` : UNE requête pour toute la liste des apps — le rôle du partage
    VIVANT à une org, et le nombre de personnes ou d'équipes nommées. L'écran des apps
    en tire « Vous seul », comme les tableaux et les agents."""
    import psycopg

    def nouvelle(titre):
        return db.apps.create(("user", MOI), None, project_id=projet, title=titre,
                              manifest={}, html="", thumbnail=None, by=MOI)["id"]
    a, b, c, d = nouvelle("A"), nouvelle("B"), nouvelle("C"), nouvelle("D")
    db.grant_resource("app", str(a), "org", "8311", role="viewer")
    db.grant_resource("app", str(a), "user", "x", role="viewer")
    db.grant_resource("app", str(a), "group", "9", role="editor")
    db.grant_resource("app", str(b), "org", "8311", role="editor")
    db.grant_resource("app", str(c), "user", "y", role="viewer")
    with psycopg.connect(pg_module_dsn, autocommit=True) as conn:
        conn.execute("UPDATE resource_grants SET expires_at = NOW() - interval '1 day' "
                     "WHERE resource_type = 'app' AND resource_id = %s", (str(c),))
    # Un partage d'un AUTRE type au même id ne compte pas.
    db.grant_resource("runner_trigger", str(d), "user", "z", role="viewer")
    # Un partage à une AUTRE org que celle de l'app n'est pas « toute l'org ».
    e = nouvelle("E")
    db.grant_resource("app", str(e), "org", "9999", role="editor")
    orgs = {a: 8311, b: 8311, c: 8311, d: 8311, e: 8311}
    assert db.apps.visibilites(orgs) == {
        a: {"org": "viewer", "people": 2},
        b: {"org": "editor", "people": 0},
        c: {"org": None, "people": 0},   # échu : ne donne plus rien
        d: {"org": None, "people": 0},
        e: {"org": None, "people": 0},   # partagée à une autre org
    }
    # Une app sans org connue : aucun partage d'org ne compte.
    assert db.apps.visibilites({b: None}) == {b: {"org": None, "people": 0}}
    assert db.apps.visibilites({}) == {}


_PLAFONDS_LIGNE = {"max_row_files": 2, "max_table_bytes": 10}


def test_fichiers_de_ligne_plafonds_a_l_insertion(projet):
    """Fichiers joints à une ligne : compte et insertion sous le verrou du TABLEAU —
    par ligne (en nombre), par tableau (en octets) ; rien d'inséré au-delà."""
    ns = db.create_datastore("user", MOI, "row-files-plafonds")
    app = db.apps.create(("user", MOI), None, title="R", manifest={}, html="", thumbnail=None, by=MOI)
    db.apps.row_file_add(ns, "a", app["id"], MOI, "app-files/r/1", "1.pdf", "application/pdf", 4,
                         **_PLAFONDS_LIGNE)
    db.apps.row_file_add(ns, "a", app["id"], MOI, "app-files/r/2", "2.pdf", "application/pdf", 4,
                         **_PLAFONDS_LIGNE)
    with pytest.raises(db.apps.StorageFull) as e:
        db.apps.row_file_add(ns, "a", app["id"], MOI, "app-files/r/3", "3.pdf", "application/pdf", 1,
                             **_PLAFONDS_LIGNE)
    assert e.value.scope == "row"
    with pytest.raises(db.apps.StorageFull) as e:
        db.apps.row_file_add(ns, "b", app["id"], MOI, "app-files/r/4", "4.pdf", "application/pdf", 3,
                             **_PLAFONDS_LIGNE)
    assert e.value.scope == "table"
    assert db.apps.row_files_count(ns, "a") == 2 and db.apps.row_files_bytes(ns) == 8
    assert [f["name"] for f in db.apps.row_files_of(ns, "a", 10)] == ["2.pdf", "1.pdf"]
    assert db.apps.row_files_of(ns, "b", 10) == []


def test_fichiers_de_ligne_la_purge_attend_la_grace_et_epargne_les_lignes_vivantes(projet, monkeypatch):
    """Un fichier d'une ligne VIVANTE ne part jamais, quel que soit son âge ; celui d'une
    ligne supprimée est marqué, puis purgé après la grâce ; la ligne qui revient le
    démarque. La purge des 30 jours (`app-files`) ne le voit pas."""
    from oto_mcp import maintenance, media_store
    from oto_mcp.db._conn import _connect

    ns = db.create_datastore("user", MOI, "row-files-purge")
    db.datastore_insert_row(ns, "vive", {})
    db.datastore_insert_row(ns, "partie", {})
    app = db.apps.create(("user", MOI), None, title="P", manifest={}, html="", thumbnail=None, by=MOI)
    grand = {"max_row_files": 10, "max_table_bytes": 10 ** 6}
    vive = db.apps.row_file_add(ns, "vive", app["id"], MOI, "app-files/p/vive", "v.pdf",
                                "application/pdf", 3, **grand)
    partie = db.apps.row_file_add(ns, "partie", app["id"], MOI, "app-files/p/partie", "p.pdf",
                                  "application/pdf", 3, **grand)
    with _connect() as conn:
        conn.execute("UPDATE app_row_files SET created_at = now() - interval '400 days' "
                     "WHERE ns_id = %s", (ns,))
        conn.execute("DELETE FROM datastore_rows WHERE ns_id = %s AND row_id = 'partie'", (ns,))
    supprimes = []
    monkeypatch.setattr(media_store, "delete_by_key", supprimes.append)
    maintenance.app_files()
    out = maintenance.app_row_files()
    assert out["marked"] >= 1 and supprimes == []
    with _connect() as conn:
        lus = {r["id"]: r["orphaned_at"] for r in conn.execute(
            "SELECT id, orphaned_at FROM app_row_files WHERE ns_id = %s", (ns,))}
    assert lus[vive["id"]] is None and lus[partie["id"]] is not None
    # La ligne revient : démarquée.
    db.datastore_insert_row(ns, "partie", {})
    maintenance.app_row_files()
    with _connect() as conn:
        assert conn.execute("SELECT orphaned_at FROM app_row_files WHERE id = %s",
                            (partie["id"],)).fetchone()["orphaned_at"] is None
        conn.execute("DELETE FROM datastore_rows WHERE ns_id = %s AND row_id = 'partie'", (ns,))
    maintenance.app_row_files()
    with _connect() as conn:
        conn.execute("UPDATE app_row_files SET orphaned_at = now() - interval '31 days' "
                     "WHERE id = %s", (partie["id"],))
    assert maintenance.app_row_files()["purged"] >= 1
    assert supprimes == ["app-files/p/partie"]
    assert db.apps.row_file_of(ns, "vive", vive["id"]) is not None
    assert db.apps.row_file_of(ns, "partie", partie["id"]) is None


def test_fichiers_de_ligne_survivent_a_l_app_et_partent_apres_le_tableau(projet, monkeypatch):
    """L'app de provenance supprimée : le fichier reste à sa ligne. Le TABLEAU supprimé :
    plus personne ne le lit, il attend la grâce, puis son objet et sa ligne partent."""
    from oto_mcp import maintenance, media_store
    from oto_mcp.db._conn import _connect

    ns = db.create_datastore("user", MOI, "row-files-tableau")
    db.datastore_insert_row(ns, "l", {})
    app = db.apps.create(("user", MOI), None, title="T", manifest={}, html="", thumbnail=None, by=MOI)
    f = db.apps.row_file_add(ns, "l", app["id"], MOI, "app-files/t/l", "l.pdf", "application/pdf",
                             3, max_row_files=10, max_table_bytes=10 ** 6)
    with _connect() as conn:
        conn.execute("DELETE FROM apps WHERE id = %s", (app["id"],))
    vu = db.apps.row_file_of(ns, "l", f["id"])
    assert vu is not None and vu["app_id"] is None
    supprimes = []
    monkeypatch.setattr(media_store, "delete_by_key", supprimes.append)
    with _connect() as conn:
        conn.execute("DELETE FROM user_datastores WHERE id = %s", (ns,))
    assert db.apps.row_file_of(ns, "l", f["id"]) is None
    maintenance.app_row_files()
    assert "app-files/t/l" not in supprimes
    with _connect() as conn:
        conn.execute("UPDATE app_row_files SET orphaned_at = now() - interval '31 days' "
                     "WHERE id = %s", (f["id"],))
    maintenance.app_row_files()
    assert "app-files/t/l" in supprimes
    with _connect() as conn:
        assert conn.execute("SELECT 1 FROM app_row_files WHERE id = %s", (f["id"],)).fetchone() is None
