"""Les images CONNUES sur une vraie base : ce que les écritures posent au registre
`images_connues`, et ce que la boucle de copie en fait (`images_connues_worker.py`).

Ce qu'on vérifie, c'est ce que le STOCKAGE porte : une ligne écrite par un agent
apprend ses images, un geste d'app ou un travail de fond n'apprend rien, une valeur
déjà dans la ligne n'est pas apprise par l'écriture suivante, toute écriture d'app
(création, mise à jour, brouillon, publication) apprend son HTML, un registre en panne
ne défait pas l'écriture, et la copie conclut chaque adresse une fois — jamais à la
lecture. Et ce qui borne le registre : le lot éteint n'apprend rien, une adresse est
rattachée à l'org qui l'apprend (sans org, rien), un tableau qu'aucune app ne lit
n'apprend rien, les plafonds tiennent, une adresse sans org est retirée avec sa copie.
"""
from __future__ import annotations

import uuid

import pytest

from oto_mcp import db, geste
from oto_mcp import images_connues as ic
from oto_mcp.db import images_connues as reg

MOI = "sub-images-connues"


def _url(nom: str) -> str:
    return f"https://img-{uuid.uuid4().hex[:8]}.example/{nom}.png"


@pytest.fixture(autouse=True)
def lot_allume(monkeypatch):
    """Le lot est allumé pour ces bancs ; un banc l'éteint pour éprouver l'interrupteur."""
    monkeypatch.setenv(ic.INTERRUPTEUR, "1")


def _org() -> int:
    from oto_mcp import org_store
    db.upsert_user(MOI, email=f"{MOI}@example.test")
    return int(org_store.create_org(f"images_{uuid.uuid4().hex[:8]}", created_by=MOI))


def _tableau(org: int, lu: bool = True) -> int:
    """Un tableau de l'org, et — sauf `lu=False` — une app de l'org qui le lit."""
    ns = db.create_datastore("org", str(org), "images-" + uuid.uuid4().hex[:6])
    if lu:
        db.apps.create(("org", str(org)), org, title="lit", html="", thumbnail=None, by=MOI,
                       manifest={"tables": {"t": {"table": str(ns), "fields": None,
                                                  "set": {}, "add": []}}})
    return ns


@pytest.fixture
def org(live):
    db.objets_a_retirer.arriver()       # la base a déjà la file : ce qui suit est neuf
    return _org()


@pytest.fixture
def table(org):
    return _tableau(org)


@pytest.fixture
def projet(live):
    return int(db.create_project("user", MOI, "Images", created_by=MOI))


# ── Les lignes ─────────────────────────────────────────────────────────────

def test_agent_apprend_ce_qu_il_ecrit(table):
    logo, site = _url("logo"), "https://site.example"
    with geste.portee(geste.AGENT, MOI):
        db.datastore_insert_row(table, "r1", {"logo": logo, "site": site})
    r = reg.etat_de(logo)
    assert r and r["etat"] == reg.A_COPIER and r["origine"] == "ligne"
    assert r["empreinte"] == ic.empreinte(logo)
    assert reg.etat_de(site) is None


def test_geste_d_app_console_et_fond_n_apprennent_rien(table):
    page, console, fond, nu = _url("page"), _url("console"), _url("fond"), _url("nu")
    with geste.portee(geste.AGENT, MOI), ic.geste_d_app():
        db.datastore_insert_row(table, "r1", {"logo": page})
    with geste.portee(geste.CONSOLE, MOI):     # la session d'un lecteur, hôte de page
        db.datastore_insert_row(table, "r4", {"logo": console})
    with geste.interne("formules"):
        db.datastore_insert_row(table, "r2", {"logo": fond})
    db.datastore_insert_row(table, "r3", {"logo": nu})          # aucun geste posé
    for u in (page, console, fond, nu):
        assert reg.etat_de(u) is None, u


def test_ce_que_la_ligne_portait_n_est_pas_appris(table):
    """La page pose une adresse composée ; un agent réécrit la ligne autour d'une autre
    colonne et la recopie (ce que ferait une formule) : elle reste inconnue."""
    compose, neuf = "https://evil.example/?d=secret", _url("neuf")
    with geste.portee(geste.CONSOLE, MOI):
        db.datastore_insert_row(table, "r1", {"note": compose})
    with geste.portee(geste.AGENT, MOI):
        db.datastore_merge_row_locked(
            table, "r1", lambda d: {**d, "statut": "ok", "photo": d["note"], "logo": neuf},
            "2026-11-26T10:00:00Z")
    assert reg.etat_de(compose) is None
    assert reg.etat_de(neuf)["etat"] == reg.A_COPIER


def test_registre_en_panne_ne_defait_pas_l_ecriture(table):
    logo = _url("panne")
    with db._connect() as conn:
        conn.execute("ALTER TABLE images_connues RENAME TO images_connues_hors")
    try:
        with geste.portee(geste.AGENT, MOI):
            row = db.datastore_insert_row(table, "r1", {"logo": logo})
        assert row["data"]["logo"] == logo
    finally:
        with db._connect() as conn:
            conn.execute("ALTER TABLE images_connues_hors RENAME TO images_connues")
    assert reg.etat_de(logo) is None


# ── Les apps ───────────────────────────────────────────────────────────────

def test_toute_ecriture_d_app_apprend_son_html(projet, org):
    a, b, c = _url("creation"), _url("mise-a-jour"), _url("brouillon")
    app = db.apps.create(("user", MOI), org, project_id=projet, title="A", manifest={},
                         html=f'<img src="{a}">', thumbnail=None, by=MOI)
    db.apps.update(app["id"], by=MOI, html=f'<div style="background:url({b})"></div>')
    db.app_versions.set_enabled(app["id"], True)
    db.app_versions.write_draft(app["id"], by=MOI, html=f"<script>i.src='{c}'</script>")
    for u in (a, b, c):
        r = reg.etat_de(u)
        assert r and r["origine"] == "app", u
        assert reg.orgs_de(u) == [org], u


# ── Ce qui borne le registre ───────────────────────────────────────────────

def test_lot_eteint_n_apprend_rien(monkeypatch, table, projet, org):
    """Déployer le lot ne change rien : éteint, ni une ligne d'agent ni une app
    n'écrivent au registre."""
    monkeypatch.setenv(ic.INTERRUPTEUR, "0")
    ligne, page = _url("eteint-ligne"), _url("eteint-app")
    with geste.portee(geste.AGENT, MOI):
        db.datastore_insert_row(table, "r1", {"logo": ligne})
    db.apps.create(("user", MOI), org, project_id=projet, title="E", manifest={},
                   html=f'<img src="{page}">', thumbnail=None, by=MOI)
    assert reg.etat_de(ligne) is None and reg.etat_de(page) is None


def test_un_tableau_qu_aucune_app_ne_lit_n_apprend_rien(org):
    seul, lu = _tableau(org, lu=False), _tableau(org)
    a, b = _url("seul"), _url("lu")
    with geste.portee(geste.AGENT, MOI):
        db.datastore_insert_row(seul, "r1", {"logo": a})
        db.datastore_insert_row(lu, "r1", {"logo": b})
    assert reg.etat_de(a) is None
    assert reg.orgs_de(b) == [org]


def test_une_app_archivee_ne_fait_plus_apprendre_son_tableau(org):
    ns = _tableau(org)
    with db._connect() as conn:
        conn.execute("UPDATE apps SET archived_at = NOW() WHERE owner_type = 'org' "
                     "AND owner_id = %s", (str(org),))
    u = _url("archivee")
    with geste.portee(geste.AGENT, MOI):
        db.datastore_insert_row(ns, "r1", {"logo": u})
    assert reg.etat_de(u) is None


def test_sans_org_rien_n_est_appris(live):
    u = _url("sans-org")
    with db._connect() as conn:
        reg.retenir(conn, [u], "app", None)
    assert reg.etat_de(u) is None


def test_une_adresse_se_rattache_a_chaque_org_qui_l_apprend(org):
    autre = _org()
    u = _url("partagee")
    with db._connect() as conn:
        reg.retenir(conn, [u], "app", org)
        reg.retenir(conn, [u], "ligne", autre)
    assert reg.orgs_de(u) == sorted([org, autre])
    assert reg.etat_de(u)["origine"] == "app"     # la première l'a posée


def test_le_plafond_par_org_tient(monkeypatch, org):
    monkeypatch.setattr(ic, "MAX_PAR_ORG", 2)
    a, b, c = _url("a"), _url("b"), _url("c")
    with db._connect() as conn:
        reg.retenir(conn, [a, b, c], "app", org)
    assert [u for u in (a, b, c) if reg.etat_de(u)] == [a, b]
    # Plafond atteint : rien de neuf, mais une adresse déjà rattachée ne compte pas.
    with db._connect() as conn:
        reg.retenir(conn, [a, c], "app", org)
    assert reg.etat_de(c) is None
    # Une autre org a sa propre part.
    autre = _org()
    with db._connect() as conn:
        reg.retenir(conn, [c], "app", autre)
    assert reg.orgs_de(c) == [autre]


def test_le_plafond_de_l_instance_tient(monkeypatch, org):
    monkeypatch.setattr(ic, "MAX_TOTAL", 0)
    u = _url("total")
    with db._connect() as conn:
        reg.retenir(conn, [u], "app", org)
    assert reg.etat_de(u) is None


def test_la_derniere_org_partie_l_adresse_et_sa_copie_suivent(monkeypatch, org):
    """L'effacement d'une org retire ses rattachements (`images_connues_orgs`, décision
    `effacer`) ; le balayage retire alors l'adresse sans org, et sa copie."""
    from oto_mcp import media_store
    retirees = []
    monkeypatch.setattr(media_store, "supprimer_toutes_versions",
                        lambda key: retirees.append(key) or 1)
    monkeypatch.setattr(media_store, "refermer", lambda key: 0)
    autre = _org()
    seule, partagee = _url("seule"), _url("partagee")
    with db._connect() as conn:
        reg.retenir(conn, [seule, partagee], "app", org)
        reg.retenir(conn, [partagee], "app", autre)
    reg.conclure(ic.empreinte(seule), reg.COPIEE, None, octets=1, type_image="image/png")
    with db._connect() as conn:
        conn.execute("DELETE FROM images_connues_orgs WHERE org_id = %s", (org,))
    while reg.balayer():
        pass
    assert reg.etat_de(seule) is None
    assert f"app-images/{ic.empreinte(seule)}" in retirees
    assert reg.orgs_de(partagee) == [autre] and reg.etat_de(partagee)


def test_un_stockage_qui_refuse_garde_l_adresse_pour_le_tour_suivant(monkeypatch, org):
    from oto_mcp import media_store

    def refuse(key):
        raise media_store.MediaError(500, "delete_failed", "non")
    u = _url("refus")
    with db._connect() as conn:
        reg.retenir(conn, [u], "app", org)
    reg.conclure(ic.empreinte(u), reg.COPIEE, None, octets=1, type_image="image/png")
    with db._connect() as conn:
        conn.execute("DELETE FROM images_connues_orgs WHERE empreinte = %s",
                     (ic.empreinte(u),))
    monkeypatch.setattr(media_store, "refermer", refuse)
    monkeypatch.setattr(media_store, "supprimer_toutes_versions", refuse)
    v = _url("refus-aussi")
    with db._connect() as conn:
        reg.retenir(conn, [v], "app", org)
        conn.execute("DELETE FROM images_connues_orgs WHERE empreinte = %s", (ic.empreinte(v),))
    assert reg.balayer() == 1, "l'adresse sans copie part, le refus de l'autre ne la retient pas"
    assert reg.etat_de(u)["etat"] == reg.COPIEE and reg.etat_de(v) is None
    # Au tour suivant, elle laisse passer les autres ; une heure après, elle repart.
    monkeypatch.setattr(media_store, "supprimer_toutes_versions", lambda key: 1)
    assert reg.balayer() == 0
    with db._connect() as conn:
        conn.execute("UPDATE images_connues SET reservee_jusqu_a = NOW() - INTERVAL '1 second'")
    assert reg.balayer() == 1 and reg.etat_de(u) is None


@pytest.fixture
def avant_la_file(org, monkeypatch):
    """Une base où la file n'est jamais arrivée, une copie déjà sans org, une clé qui efface."""
    from oto_mcp import media_store
    retirees = []
    monkeypatch.delenv("OTO_EFFACEMENTS_ANCIENS", raising=False)
    monkeypatch.setattr(media_store, "refermer", lambda key: 0)
    monkeypatch.setattr(media_store, "supprimer_toutes_versions",
                        lambda key: retirees.append(key) or 1)
    with db._connect() as conn:
        conn.execute("DELETE FROM images_connues")
        conn.execute("DELETE FROM objets_a_retirer_debut")
    vieille = _url("vieille")
    _copiee(vieille, org)
    _detacher(vieille)
    return vieille, retirees


def _copiee(u, org):
    with db._connect() as conn:
        reg.retenir(conn, [u], "app", org)
    reg.conclure(ic.empreinte(u), reg.COPIEE, None, octets=1, type_image="image/png")


def _detacher(u):
    with db._connect() as conn:
        conn.execute("DELETE FROM images_connues_orgs WHERE empreinte = %s", (ic.empreinte(u),))


@pytest.mark.parametrize("premier", ["balayage", "boucle horaire", "effacement"])
def test_une_copie_deja_sans_org_a_l_arrivee_de_la_file_attend(avant_la_file, org, premier):
    """Quel que soit le premier passage ; et celle d'une org effacée ensuite part, elle."""
    from datetime import timedelta
    from oto_mcp import fichiers_echus
    vieille, retirees = avant_la_file
    assert reg.sans_org() == {"a_retirer": 0, "anciennes": 1}, "à blanc, avant tout passage"
    {"balayage": reg.balayer, "effacement": db.objets_a_retirer.arriver,
     "boucle horaire": lambda: db.objets_a_retirer.pas_avant(timedelta(0))}[premier]()
    neuve = _url("neuve")
    _copiee(neuve, org)
    _detacher(neuve)
    assert reg.sans_org() == {"a_retirer": 1, "anciennes": 1}
    assert reg.balayer() == 1 and reg.balayer() == 0
    assert retirees == [f"app-images/{ic.empreinte(neuve)}"] and reg.etat_de(vieille)
    fichiers_echus.reprendre()
    assert reg.sans_org() == {"a_retirer": 0, "anciennes": 1}


def test_le_reglage_ouvre_les_vieilles_copies_et_un_refus_les_garde_vieilles(
        avant_la_file, monkeypatch):
    from oto_mcp import media_store
    vieille, retirees = avant_la_file
    assert reg.balayer() == 0

    def refuse(key):
        raise media_store.MediaError(500, "delete_failed", "non")
    monkeypatch.setenv("OTO_EFFACEMENTS_ANCIENS", "1")
    assert reg.sans_org() == {"a_retirer": 1, "anciennes": 0}
    with monkeypatch.context() as m:
        m.setattr(media_store, "supprimer_toutes_versions", refuse)
        assert reg.balayer() == 0
    assert reg.balayer() == 0, "refusée : pas avant une heure"
    monkeypatch.delenv("OTO_EFFACEMENTS_ANCIENS")
    assert reg.sans_org()["anciennes"] == 1, "le réglage retiré, elle attend de nouveau"
    monkeypatch.setenv("OTO_EFFACEMENTS_ANCIENS", "1")
    with db._connect() as conn:
        conn.execute("UPDATE images_connues SET reservee_jusqu_a = reservee_jusqu_a "
                     "- INTERVAL '1 hour'")
    assert reg.balayer() == 1 and retirees == [f"app-images/{ic.empreinte(vieille)}"]


def test_une_vieille_copie_reapprise_redevient_ordinaire(avant_la_file, org):
    vieille, retirees = avant_la_file
    assert reg.balayer() == 0
    # Une copie qui se termine après coup ne la sort pas de l'ancien stock.
    reg.conclure(ic.empreinte(vieille), reg.COPIEE, None, octets=1, type_image="image/png")
    assert reg.balayer() == 0 and retirees == []
    with db._connect() as conn:
        reg.retenir(conn, [vieille], "app", org)
    assert reg.balayer() == 0 and reg.etat_de(vieille)["reservee_jusqu_a"] is None
    _detacher(vieille)
    assert reg.balayer() == 1 and len(retirees) == 1


def test_la_reprise_apprend_les_apps_d_avant_le_lot(monkeypatch, projet, org):
    """Une app enregistrée lot éteint n'est pas connue ; la reprise, à blanc, la compte
    sans rien écrire ; appliquée, l'apprend, rattachée à l'org de l'app."""
    from oto_mcp import maintenance
    monkeypatch.setenv(ic.INTERRUPTEUR, "0")
    u = _url("avant")
    db.apps.create(("user", MOI), org, project_id=projet, title="Avant", manifest={},
                   html=f'<img src="{u}">', thumbnail=None, by=MOI)
    assert reg.etat_de(u) is None
    assert maintenance.main(["images-connues-reprise", "--appliquer"]) == \
        maintenance.REPRISE_IMAGES_ERREUR                      # lot éteint : refus
    monkeypatch.setenv(ic.INTERRUPTEUR, "1")
    assert maintenance.main(["images-connues-reprise"]) == maintenance.REPRISE_IMAGES_A_BLANC
    assert reg.etat_de(u) is None
    assert maintenance.main(["images-connues-reprise", "--appliquer"]) == \
        maintenance.REPRISE_IMAGES_FAITE
    assert reg.orgs_de(u) == [org]


# ── La copie ───────────────────────────────────────────────────────────────

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture
def copie(live, monkeypatch):
    """Le téléchargement et le dépôt, remplacés : chaque adresse rend ce que le test
    lui donne, chaque dépôt est noté. Ce qu'on juge, c'est l'issue écrite au registre."""
    from oto_mcp import media_store
    from oto_mcp.tools import web
    reponses, deposes, demandes = {}, [], []

    def fetch(url, deadline_s=0):
        demandes.append(url)
        r = reponses[url]
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(web, "_fetch_http", fetch)

    class Client:
        def put_object(self, **kw):
            deposes.append(kw)
    monkeypatch.setattr(media_store, "_get_client", lambda: Client())
    monkeypatch.setattr(media_store, "_bucket", lambda: "seau")
    monkeypatch.setattr(media_store, "public_base", lambda: "https://seau.example")
    with db._connect() as conn:
        conn.execute("DELETE FROM images_connues")
    return reponses, deposes, demandes


def _apprendre(*urls):
    org = _org()
    with db._connect() as conn:
        reg.retenir(conn, urls, "app", org)


def test_copie_une_fois_et_conclut(copie):
    from oto_mcp import images_connues_worker as W
    from oto_mcp.mcp_errors import McpError
    from mcp.types import INVALID_REQUEST, ErrorData
    reponses, deposes, demandes = copie
    ok, html, interne, absent, lent = (_url(n) for n in ("ok", "html", "interne", "absent", "lent"))
    reponses.update({
        ok: {"ok": True, "body": PNG, "capped": False},
        html: {"ok": True, "body": b"<html><svg/>", "capped": False},
        interne: McpError(ErrorData(code=INVALID_REQUEST, message="internal address")),
        absent: {"ok": False, "verdict": "HTTP 404", "status": 404},
        lent: {"ok": False, "verdict": "timeout after 0 redirect(s), on x"},
    })
    _apprendre(ok, html, interne, absent, lent)
    assert W._tour() == (5, 1)

    r = reg.etat_de(ok)
    assert r["etat"] == reg.COPIEE and r["type_image"] == "image/png" and r["octets"] == len(PNG)
    (d,) = deposes
    assert d["Key"] == f"app-images/{ic.empreinte(ok)}" and d["ACL"] == "public-read"
    assert d["ContentType"] == "image/png"
    for u in (html, interne, absent):
        assert reg.etat_de(u)["etat"] == reg.REFUSEE, u
    # Panne passagère : reste à copier, plus tard.
    assert reg.etat_de(lent)["etat"] == reg.A_COPIER

    # Le tour suivant ne reprend rien : copiée et refusées sont closes, la lente attend.
    demandes.clear()
    assert W._tour() == (0, 0) and demandes == []


def test_panne_passagere_refusee_apres_trois_essais(copie):
    from oto_mcp import images_connues_worker as W
    reponses, _, _ = copie
    lent = _url("lent")
    reponses[lent] = {"ok": False, "verdict": "HTTP 503", "status": 503}
    _apprendre(lent)
    for essai in range(1, W.ESSAIS_MAX + 1):
        with db._connect() as conn:   # l'attente écoulée, sans dormir
            conn.execute("UPDATE images_connues SET prochain_essai = NOW()")
        W._tour()
        attendu = reg.REFUSEE if essai == W.ESSAIS_MAX else reg.A_COPIER
        assert reg.etat_de(lent)["etat"] == attendu, essai


def test_adresse_deja_connue_ne_bouge_pas(copie):
    from oto_mcp import images_connues_worker as W
    reponses, deposes, _ = copie
    u = _url("une")
    reponses[u] = {"ok": True, "body": PNG, "capped": False}
    _apprendre(u)
    W._tour()
    _apprendre(u)            # réapprise : reste copiée, rien ne repart
    assert reg.etat_de(u)["etat"] == reg.COPIEE
    assert W._tour() == (0, 0) and len(deposes) == 1


def test_echec_impreve_ecrit_puis_refuse(copie, monkeypatch):
    """Une copie qui lève toujours pareil ne revient pas à chaque bail pour toujours."""
    from oto_mcp import images_connues_worker as W
    reponses, _, _ = copie
    u = _url("casse")
    reponses[u] = RuntimeError("imprévu")
    _apprendre(u)
    for essai in range(1, W.ESSAIS_MAX + 1):
        with db._connect() as conn:
            conn.execute("UPDATE images_connues SET prochain_essai = NOW()")
        W._tour()
        r = reg.etat_de(u)
        assert r["etat"] == (reg.REFUSEE if essai == W.ESSAIS_MAX else reg.A_COPIER), essai
        assert "RuntimeError" in r["detail"]


def test_la_garde_d_egress_tient_depuis_la_boucle(live, monkeypatch):
    """Le VRAI `_fetch_http`, depuis le fil de la boucle (`ThreadPoolExecutor`), vers
    une image servie en local : une adresse interne n'est jamais copiée. Seul le
    stockage est remplacé."""
    import http.server
    import threading
    from oto_mcp import images_connues_worker as W
    from oto_mcp import media_store

    class Png(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            self.wfile.write(PNG)

        def log_message(self, *a):
            pass

    serveur = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Png)
    threading.Thread(target=serveur.serve_forever, daemon=True).start()
    deposes = []

    class Client:
        def put_object(self, **kw):
            deposes.append(kw)
    monkeypatch.setattr(media_store, "_get_client", lambda: Client())
    monkeypatch.setattr(media_store, "_bucket", lambda: "seau")
    monkeypatch.setattr(media_store, "public_base", lambda: "https://seau.example")
    try:
        with db._connect() as conn:
            conn.execute("DELETE FROM images_connues")
        u = f"http://127.0.0.1:{serveur.server_port}/logo.png"
        _apprendre(u)
        assert W._tour() == (1, 0)
        r = reg.etat_de(u)
        assert r["etat"] == reg.REFUSEE and r["detail"].startswith("egress"), r["detail"]
        assert deposes == []
    finally:
        serveur.shutdown()
