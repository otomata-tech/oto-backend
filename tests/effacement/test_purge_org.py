"""L'effacement d'une org, sur une vraie base à plusieurs orgs (docs/effacement-d-org.md).

Le banc de l'export (`perimetre_banc`) sème deux propriétaires, chacun avec son
MARQUEUR dans une valeur texte de chaque ligne (`A7d1e` pour l'org effacée, `B9f3c`
pour le voisin). Deux propriétés se vérifient alors par un second chemin, sans passer
par les règles qu'on éprouve :

- **rien d'autrui** : pas une ligne du voisin ne bouge ;
- **rien d'oublié** : après la purge, le marqueur de l'org effacée ne survit QUE dans les
  tables où l'effacement le garde à dessein (pièces comptables), et dans ce qui
  appartient à un membre qui GARDE son compte (il est aussi membre d'une autre org).

Le banc de l'export fait d'`alice` un membre de deux orgs (l'org et son ex-org perso) et
de `bob` un membre de la seule org : `alice` reste, `bob` part avec l'org.

Tout ce qui est éprouvé se joue sous le RÔLE APPLICATIF (`dsn_role_applicatif`), celui du
service et de `oto-mcp maintenance effacements` ; le propriétaire ne sert qu'à semer et à
chercher les marqueurs dans toutes les tables.
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

# Le banc de l'export vit à côté de ses tests ; l'effacement le partage tel quel.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "export_perimetre"))

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from oto_mcp.effacement import disposition as dp, purge  # noqa: E402
from oto_mcp.effacement.perimetre import EffacementRefuse, Instantane, figer  # noqa: E402
from oto_mcp.export_perimetre.classement import CLASSEMENT, regle_de_purge  # noqa: E402
from oto_mcp.export_perimetre.decouverte import lire_schema  # noqa: E402
from oto_mcp.export_perimetre.regles import Ou, ParSubSansOrg  # noqa: E402
from perimetre_banc import A, B, membre, org, semer, semer_cas_du_role  # noqa: E402

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def _tables(c) -> list[str]:
    return sorted(lire_schema(c).colonnes)


def _marquees(dsn: str, m: str) -> dict[str, int]:
    """Par table, les lignes dont le TEXTE porte le marqueur `m` (second chemin), lues
    sous le propriétaire (`dsn`) : toutes les tables, droits du rôle ou non."""
    out = {}
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as c:
        for t in _tables(c):
            n = c.execute(f"SELECT count(*) AS n FROM {t} x "
                          "WHERE row_to_json(x)::text LIKE %s", (f"%{m}%",)).fetchone()["n"]
            if n:
                out[t] = n
    return out


# Des lignes SANS org au nom d'alice, qui garde son compte : une par table où une telle ligne
# suit son compte. Le marqueur est à part (`RESTE`) : elles se comptent seules.
RESTE = "reste-chez-alice"
SANS_ORG = {
    "copilot_threads": "(id, sub, system, model) VALUES (%(m)s, %(s)s, 'c', 'fictif')",
    "copilot_attachments": "(id, sub, s3_key, name, media_type, size) "
                           "VALUES (%(m)s, %(s)s, %(m)s, 'f', 'text/plain', 1)",
    "apify_runs": "(apify_run_id, sub, outil, actor_id, plafond_usd) "
                  "VALUES (%(m)s, %(s)s, 'fictif', 'acteur', 1)",
    "higgsfield_jobs": "(request_id, sub, model, prix_microdollars, approximatif) "
                       "VALUES (%(m)s, %(s)s, 'fictif', 1, false)",
    "process_shares": "(instruction_id, token_hash, created_by) VALUES (0, %(m)s, %(s)s)",
    "org_invitations": "(token_hash, invited_by, accepted_sub, expires_at) "
                       "VALUES (%(m)s, %(s)s, %(s)s, NOW())",
    "org_entitlements": "(sub, right_key, value, source) VALUES (%(s)s, 'banc', 1, %(m)s)",
    "tool_calls": "(server, kind, sub, tool) VALUES ('oto', 'tool', %(s)s, %(m)s)",
    "runs": "(run_id, sub, label) VALUES (%(m)s, %(s)s, 'r')",
    "usage_signals": "(sub, signal, kind) VALUES (%(s)s, %(m)s, 'gap')",
    "scheduled_emails": "(created_by, to_email, subject, body_html, transport, scheduled_at) "
                        "VALUES (%(s)s, 'a@exemple.test', %(m)s, '', 'fictif', NOW())",
    "portee_elargissements": "(acteur_sub, ressource_type, ressource_id, vers, geste) "
                             "VALUES (%(s)s, 'doc', %(m)s, 'org', 'fictif')",
    "jev_jobs": "(sub, adresse, model_column, params) VALUES (%(s)s, %(m)s, 'c', '{}')",
    "apollo_phone_reveals": "(token_hash, sub, cle_portee) VALUES (%(m)s, %(s)s, 'platform')",
}


def _sans_org(c, sub: str) -> None:
    for t, valeurs in SANS_ORG.items():
        c.execute(f"INSERT INTO {t} {valeurs}", {"m": RESTE, "s": sub})


@pytest.fixture(scope="module")
def base(dsn_role_applicatif, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
        a, b = semer(c, A), semer(c, B)
        # Une membre PARTAGÉE entre les deux orgs : elle garde son compte, et seule sa
        # ligne dans l'org effacée part.
        carol = f"partagee-{A}"
        membre(c, a["org"], carol)
        membre(c, b["org"], carol)
        # Un appel de bob hors de toute org, et une acceptation légale de bob.
        c.execute("INSERT INTO legal_acceptance_events (sub, doc_slug, version, ip, user_agent) "
                  "VALUES (%s, 'cgu', '1', '203.0.113.7', %s)", (a["bob"], f"navigateur {A}"))
        # carol travaille DANS l'org effacée : elle doit basculer sur l'autre.
        c.execute("UPDATE org_members SET is_active = (org_id = %s) WHERE sub = %s",
                  (a["org"], carol))
        # Un partage accordé par l'org, et un partage DÉRIVÉ accordé par le voisin : le
        # dérivé ne doit pas survivre à son parent (il élargirait un accès).
        racine = c.execute(
            "INSERT INTO grants (resource_id, grantor_kind, grantor_id, grantee_kind, "
            "grantee_id) VALUES ('1', 'org', %s, 'org', %s) RETURNING id",
            (str(a["org"]), str(b["org"]))).fetchone()["id"]
        derive = c.execute(
            "INSERT INTO grants (resource_id, grantor_kind, grantor_id, grantee_kind, "
            "grantee_id, parent_id) VALUES ('1', 'org', %s, 'user', %s, %s) RETURNING id",
            (str(b["org"]), b["alice"], racine)).fetchone()["id"]
        # Une lecture sensible et sa durée : la preuve reste (`disposition.EXCEPTIONS`),
        # seule sa purge datée la retire. Une règle d'accès, des lignes sans org.
        for m, s in ((A, a), (B, b)):
            semer_cas_du_role(c, s, m)
        _sans_org(c, a["alice"])
        avant_b = _marquees(pg_module_dsn, B)
        yield {"dsn": dsn_role_applicatif, "proprietaire": pg_module_dsn, A: a, B: b, "carol": carol, "avant_b": avant_b,
               "derive": derive}


def _conn(base, autocommit=True):
    return psycopg.connect(base["dsn"], autocommit=autocommit, row_factory=dict_row)


def test_la_disposition_couvre_le_schema_reel(base):
    with _conn(base) as c:
        schema, classement = purge.preparer(c)
    assert set(classement) == set(schema.colonnes)


def test_le_banc_joue_sous_le_role_applicatif(base):
    """Sans quoi tout ce qui suit ne dirait rien de ce que le service sait faire."""
    from oto_mcp import role_applicatif
    with _conn(base) as c:
        role_applicatif.verifier_le_role(c, c.execute("SELECT current_user AS u").fetchone()["u"])


def test_la_disposition_mord_sur_une_table_non_tranchee(base, monkeypatch):
    sans = dict(dp.NON_EXPORTEES)
    del sans["billing_invoices"]
    monkeypatch.setattr(dp, "NON_EXPORTEES", sans)
    with _conn(base) as c, pytest.raises(dp.DispositionIncomplete) as e:
        purge.preparer(c)
    assert "billing_invoices" in str(e.value)


def test_le_perimetre_separe_qui_part_de_qui_reste(base):
    with _conn(base) as c:
        inst = figer(c, base[A]["org"])
    assert inst.partants == (base[A]["bob"],)
    assert set(inst.restants) == {base[A]["alice"], base["carol"]}
    assert len(inst.groupes) == 1


def test_le_plan_compte_sans_rien_ecrire(base):
    with _conn(base) as c:
        inst = figer(c, base[A]["org"])
        avant = _marquees(base["proprietaire"], A)
        p = purge.plan(c, inst)
        assert _marquees(base["proprietaire"], A) == avant
    effacees = p["tables"][dp.EFFACER]
    assert effacees["org_members"] == 3          # alice, bob, carol
    assert effacees["users"] == 1                # bob seul
    assert effacees["docs"] == 2
    assert p["tables"][dp.CONSERVER]["billing_contracts"] == 1
    assert p["tables"][dp.ANONYMISER]["legal_acceptance_events"] == 1
    assert p["tables"][dp.PIERRE_TOMBALE] == {"orgs": 1}


def test_un_partant_qui_rejoint_une_autre_org_garde_son_compte(base):
    from oto_mcp.effacement.perimetre import rafraichir
    with _conn(base) as c:
        inst = figer(c, base[A]["org"])
        c.execute("INSERT INTO org_members (org_id, sub, org_role) VALUES (%s, %s, "
                  "'org_member')", (base[B]["org"], base[A]["bob"]))
        try:
            revu = rafraichir(c, inst)
        finally:
            c.execute("DELETE FROM org_members WHERE org_id = %s AND sub = %s",
                      (base[B]["org"], base[A]["bob"]))
    assert revu.partants == () and base[A]["bob"] in revu.restants


def test_un_partant_fusionne_dans_un_autre_compte_garde_son_compte(base):
    """Un partant devenu alias (fusion de comptes pendant le délai de grâce) n'est plus
    un compte à lui : supprimer son compte de connexion couperait la personne qui reste."""
    from oto_mcp.effacement.perimetre import rafraichir
    with _conn(base) as c:
        inst = figer(c, base[A]["org"])
        c.execute("INSERT INTO sub_aliases (old_sub, new_sub) VALUES (%s, 'fusion-cible')",
                  (base[A]["bob"],))
        try:
            revu = rafraichir(c, inst)
        finally:
            c.execute("DELETE FROM sub_aliases WHERE old_sub = %s", (base[A]["bob"],))
    assert revu.partants == () and base[A]["bob"] in revu.restants


def test_les_objets_de_l_org_sont_tous_trouves_et_rien_du_voisin(base):
    from perimetre_banc import BASE_SOURCE
    with _conn(base) as c:
        cles = purge.cles_d_objet(c, figer(c, base[A]["org"]), BASE_SOURCE)
    a, b = set(base[A]["objets"]), set(base[B]["objets"])
    # Les objets de l'org partent (logo, fichier de projet, audio) ; ce qui est à alice,
    # qui GARDE son compte, reste — son avatar, et ses images citées par URL (une ligne
    # qui reste pourrait les citer aussi).
    a_alice = {k for k in a if k.startswith(("avatars/", "images/"))}
    # La pièce jointe que bob, qui part, a déposée hors de toute org part aussi.
    piece = {k for k in cles if k.startswith("copilot-attachments/")}
    assert len(piece) == 1 and piece.pop().endswith(f"/{A}.txt")
    assert {k for k in cles if not k.startswith("copilot-attachments/")} == a - a_alice
    assert not cles & b


def test_les_fichiers_de_ligne_partent_sans_leur_app_ni_leur_tableau(base):
    """Trouvés par leur clé, l'app d'arrivée et même le tableau supprimés ; ceux du voisin
    restent ; et leurs lignes sont du périmètre de la purge."""
    from perimetre_banc import BASE_SOURCE, fichiers_de_ligne
    with _conn(base, autocommit=False) as c:
        a, b = fichiers_de_ligne(c, base[A], A), fichiers_de_ligne(c, base[B], B)
        inst = figer(c, base[A]["org"])
        cles = purge.cles_d_objet(c, inst, BASE_SOURCE)
        assert len(a) == 2 and a <= cles and not b & cles
        assert purge.plan(c, inst)["tables"]["effacer"]["app_row_files"] == 2
        c.rollback()


def test_la_trace_des_retraits_part_avec_l_org(base):
    with _conn(base, autocommit=False) as c:
        for m in (A, B):
            c.execute("INSERT INTO app_row_file_deletions (org_id, file_id, ns_id, row_id, "
                      "uploaded_by, deleted_by) VALUES (%s, 1, 1, 'l', %s, %s)",
                      (base[m]["org"], base[m]["bob"], base[A]["bob"]))
        purge.purger(c, figer(c, base[A]["org"]))
        (l,) = c.execute("SELECT org_id, uploaded_by, deleted_by "
                         "FROM app_row_file_deletions").fetchall()
        # Celle du voisin reste, sans le compte parti avec l'org effacée.
        assert (l["org_id"], l["uploaded_by"]) == (base[B]["org"], base[B]["bob"])
        assert l["deleted_by"] is None
        c.rollback()


def test_un_tableau_cede_puis_supprime_ne_laisse_rien_a_l_ancienne_org(base):
    """A cède son tableau à B, B le supprime : l'export de A n'a pas ses fichiers,
    l'effacement de B les prend."""
    from oto_mcp import db
    from oto_mcp.export_perimetre import extraction
    a, b, cle = base[A]["org"], base[B]["org"], f"app-files/9999/{uuid.uuid4().hex}"
    ns = db.create_datastore("org", str(a), "cede")
    with _conn(base) as c:
        c.execute("INSERT INTO app_row_files (ns_id, row_id, org_id, s3_key, name, media_type, "
                  "size) VALUES (%s, 'l', %s, %s, 'f.pdf', 'application/pdf', 3)", (ns, a, cle))
        db.reparent_datastore(ns, "org", str(b))
        db.delete_datastore_by_id(ns)
        try:
            assert cle not in purge.cles_d_objet(c, figer(c, a), None)
            assert cle in purge.cles_d_objet(c, figer(c, b), None)
            exportees = {}
            for o in (a, b):
                with c.transaction(force_rollback=True):
                    # L'export refuse un compte membre des deux : hors de propos ici.
                    c.execute("DELETE FROM org_members WHERE sub = %s", (f"partagee-{A}",))
                    lu = extraction.ouvrir(c, [o])
                    exportees[o] = {r["s3_key"] for r in c.execute(
                        f"SELECT s3_key FROM app_row_files WHERE {lu.pred('app_row_files')}",
                        lu.params)}
            assert cle not in exportees[a] and cle in exportees[b]
        finally:
            c.execute("DELETE FROM app_row_files WHERE s3_key = %s", (cle,))


def test_l_org_d_arrivee_d_un_tableau_cede_s_efface_fichiers_compris(base):
    """A cède son tableau à B, l'app par laquelle un fichier est arrivé reste chez A :
    l'effacement de B prend la ligne et l'objet, et laisse l'app ; celui de A, l'inverse."""
    from oto_mcp import db
    a, b = base[A]["org"], base[B]["org"]
    ns = db.create_datastore("org", str(a), "cede-vivant")
    app = db.apps.create(("org", str(a)), a, title="Z", manifest={}, html="", thumbnail=None,
                         by=base[A]["alice"])["id"]
    cle = f"app-files/{app}/{uuid.uuid4().hex}/f.pdf"
    try:
        with _conn(base) as c:
            c.execute("INSERT INTO app_row_files (ns_id, row_id, org_id, app_id, s3_key, name, "
                      "media_type, size) VALUES (%s, 'l', %s, %s, %s, 'f.pdf', "
                      "'application/pdf', 3)", (ns, a, app, cle))
        db.reparent_datastore(ns, "org", str(b))
        for efface, reste in ((a, {"fichier": 1, "app": 0}), (b, {"fichier": 0, "app": 1})):
            with _conn(base, autocommit=False) as c:
                inst = figer(c, efface)
                assert (cle in purge.cles_d_objet(c, inst, None)) is (efface == b)
                purge.purger(c, inst)
                assert c.execute(
                    "SELECT (SELECT count(*) FROM app_row_files WHERE s3_key = %s) AS fichier, "
                    "(SELECT count(*) FROM apps WHERE id = %s) AS app",
                    (cle, app)).fetchone() == reste
                c.rollback()
    finally:
        db.delete_datastore_by_id(ns)
        with _conn(base) as c:
            c.execute("DELETE FROM app_row_files WHERE s3_key = %s", (cle,))
            c.execute("DELETE FROM apps WHERE id = %s", (app,))


def test_la_repetition_ne_laisse_aucune_trace(base):
    with _conn(base) as c:
        avant = _marquees(base["proprietaire"], A)
        assert purge.repeter(c, figer(c, base[A]["org"]))["lignes"] > 0
        assert _marquees(base["proprietaire"], A) == avant


def test_un_abonnement_ne_retient_plus_l_effacement(base):
    """Le cœur ne connaît ni plan ni paiement : résilier est l'affaire du back de
    l'exploitant. Une ligne d'abonnement, même « active », ne refuse rien."""
    with _conn(base) as c:
        o = org(c, f"payante {A}", base[A]["tenant"])
        membre(c, o, f"payeur-{A}")
        c.execute("INSERT INTO org_subscriptions (org_id, plan, status) VALUES (%s, 'pro', "
                  "'active')", (o,))
        assert figer(c, o).org_id == o


def test_un_compte_d_operateur_qui_partirait_refuse(base):
    with _conn(base) as c:
        o = org(c, f"opérée {A}", base[A]["tenant"])
        membre(c, o, f"operateur-{A}")
        c.execute("UPDATE users SET role = 'super_admin' WHERE sub = %s", (f"operateur-{A}",))
        with pytest.raises(EffacementRefuse) as e:
            figer(c, o)
    assert e.value.code == "operator_account"


def test_la_purge_efface_l_org_et_rien_d_autre(base):
    a = base[A]
    with _conn(base) as c:
        inst = figer(c, a["org"])
        ecrit = purge.purger(c, inst)
        assert ecrit["tool_calls"] >= 2 and ecrit["users"] == 1
        assert purge.residu(c, inst) == {}
        # Rien d'autrui : le voisin est intact, ligne pour ligne — son partage DÉRIVÉ
        # d'un partage de l'org effacée reste, révoqué (vérifié plus bas).
        assert _marquees(base["proprietaire"], B) == base["avant_b"]
        # Rien d'oublié : le marqueur ne survit que là où on le garde à dessein.
        reste = _marquees(base["proprietaire"], A)
        # Les lignes sans org d'alice, une par table (le compte d'alice porte le marqueur) :
        # `test_une_ligne_sans_org_d_un_membre_qui_reste_survit`.
        for t in SANS_ORG:
            reste[t] -= 1
        reste = {t: n for t, n in reste.items() if n}
        # Le contrat du voisin porte le marqueur du voisin seulement ; celui de l'org reste.
        assert reste.pop("billing_contracts") == 1
        # La preuve d'acceptation de bob reste, sous son seul identifiant (qui porte le
        # marqueur), sans IP ni navigateur (`test_l_acceptation_legale_reste…`).
        assert reste.pop("legal_acceptance_events") == 1
        # Le journal des lectures sensibles et sa durée restent, entiers (#2029).
        assert reste.pop("lectures_sensibles") == 1
        assert reste.pop("lectures_sensibles_conservation") == 1
        # Ce qui est à alice, qui garde son compte : sa fiche, son ex-org perso, son projet
        # personnel, son droit « partout », son statut d'admin de tenant — et le tenant.
        attendu = {"users", "orgs", "projects", "org_entitlements", "tenant_admins",
                   "tenants", "tenant_legal_docs", "connector_availability", "org_members",
                   "connector_instances"}
        # Les partages en attente que bob a émis, acceptés ou refusés ; pas celui des autres.
        assert ecrit["org_invitations"] == 3
        assert reste.pop("org_invitations") == 1
        assert set(reste) <= attendu, set(reste) - attendu
        # La règle posée sur le compte d'alice part, et avec elle ses DEUX événements : sa
        # pose, et la suppression que le déclencheur a écrite pendant la purge.
        assert ecrit["connector_account_rules"] == 1
        assert ecrit["connector_account_share_events"] == 2
        # Le lien d'une procédure personnelle de bob part avec lui, et son lecteur.
        assert ecrit["process_shares"] == ecrit["process_share_readers"] == 1
        assert c.execute("SELECT count(*) AS n FROM users WHERE sub = %s",
                         (a["bob"],)).fetchone()["n"] == 0
        assert c.execute("SELECT count(*) AS n FROM users WHERE sub = ANY(%s)",
                         ([a["alice"], base["carol"]],)).fetchone()["n"] == 2
        # carol reste membre de l'AUTRE org, qui devient son org active.
        assert c.execute("SELECT org_id, is_active FROM org_members WHERE sub = %s",
                         (base["carol"],)).fetchall() == [{"org_id": base[B]["org"],
                                                            "is_active": True}]
        # Le partage dérivé du voisin reste, RÉVOQUÉ et détaché : il n'ouvre plus rien,
        # et un partage s'archive, il ne se supprime pas.
        assert ecrit.get("grants.descendants") == 1
        r = c.execute("SELECT revoked_at, parent_id FROM grants WHERE id = %s",
                      (base["derive"],)).fetchone()
        assert r["revoked_at"] is not None and r["parent_id"] is None


def test_une_ligne_sans_org_d_un_membre_qui_reste_survit(base):
    """Jouée après la purge : ce qui n'a pas d'org est au compte, et le compte reste."""
    assert _marquees(base["proprietaire"], RESTE) == dict.fromkeys(SANS_ORG, 1)


def test_le_banc_couvre_chaque_regle_d_une_ligne_sans_org():
    def feuilles(r):
        return [f for x in r.regles for f in feuilles(x)] if isinstance(r, Ou) else [r]
    assert set(SANS_ORG) == {t for t, e in CLASSEMENT.items() if any(
        isinstance(f, ParSubSansOrg) for f in feuilles(regle_de_purge(e) or Ou(())))}


def test_la_pierre_tombale_ne_garde_rien_de_personnel(base):
    with _conn(base) as c:
        r = c.execute("SELECT * FROM orgs WHERE id = %s", (base[A]["org"],)).fetchone()
    assert r["name"] == dp.PIERRE_TOMBALE_NOM
    assert r["logo_url"] is None and r["created_by"] is None
    assert r["archived_at"] is not None and r["suspended_at"] is not None
    assert A not in json.dumps(r, default=str)


def test_l_acceptation_legale_reste_sans_ip_ni_navigateur(base):
    with _conn(base) as c:
        r = c.execute("SELECT ip, user_agent FROM legal_acceptance_events WHERE sub = %s",
                      (base[A]["bob"],)).fetchone()
    assert r == {"ip": None, "user_agent": None}


def test_la_purge_se_rejoue_sans_rien_faire(base):
    with _conn(base) as c:
        inst = Instantane(base[A]["org"], (), (base[A]["bob"],), ())
        assert purge.purger(c, inst) == {"orgs": 1}       # la pierre tombale se repose
        assert purge.residu(c, inst) == {}
