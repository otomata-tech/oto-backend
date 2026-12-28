"""Les comptes d'un lot d'app réunis en une lecture (`capabilities/apps_fusion.py`), contre
un PostgreSQL réel. La règle unique : un lot rend EXACTEMENT ce que ses lectures rendent
seules — et ce que le même lot rend, fusion coupée. S'y ajoutent ce qui se réunit et ce qui
ne se réunit jamais, les pannes de la requête réunie, le journal, le débit, la connexion.

Aucune durée : ce qui se mesure est le nombre de requêtes sur les lignes."""
from __future__ import annotations

import json
import logging
import random
import re
import uuid

import psycopg
import pytest

from datastore.test_agregat_lecture_unique import BIZARRE, CASES, _ligne
from oto_mcp.capabilities import apps_appel as C, apps_fusion as F
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from test_apps_appel_lot import _debite, monde, rest       # noqa: F401 — fixtures
from test_apps_lignes_db import monde as monde_lignes      # noqa: F401
from test_apps_pret_db import _ecran, _preter, monde as monde_pret   # noqa: F401

_N = 1500


@pytest.fixture(autouse=True)
def _fusion_allumee(monkeypatch):
    monkeypatch.delenv(F.ENV_SANS_FUSION, raising=False)


@pytest.fixture
def riche(live):
    """Un tableau de 1 500 lignes aux valeurs tordues (vide, NULL, absente, à couches,
    nombres, booléens, dates, égalités, une colonne à plus de 1 000 valeurs), déclaré sous
    trois alias — entier, resserré, un autre resserrement — et un second tableau."""
    from oto_mcp import db, org_store
    from oto_mcp.db._conn import _connect
    u = uuid.uuid4().hex[:8]
    auteur, lecteur = f"auteur_{u}", f"lecteur_{u}"
    for s in (auteur, lecteur):
        db.upsert_user(s, email=f"{s}@example.test")
    org = int(org_store.create_org(f"o_{u}"))
    for s in (auteur, lecteur):
        org_store.add_org_member(org, s)
        org_store.set_active_org(s, org)
    ns, autre = (db.create_datastore("org", str(org), f"{n}_{u}") for n in ("a", "b"))
    with _connect() as conn:
        conn.cursor().executemany(
            "INSERT INTO datastore_rows (ns_id, row_id, data, created_at, updated_at) "
            "VALUES (%s, %s, %s::jsonb, timestamptz '2026-01-01Z' + %s * interval '1 hour', now())",
            [(t, f"r-{i:04d}", json.dumps({**_ligne(i + k), "secret": f"s{i % 3}"}), i % 50)
             for k, (t, n) in enumerate(((ns, _N), (autre, 90))) for i in range(n)])

    def table(t, fields):
        return {"table": str(t), "fields": fields, "set": {}, "add": []}
    app = db.apps.create(("org", str(org)), org, title="Cockpit", by=auteur, manifest={
        "tables": {"tout": table(ns, None), "t": table(ns, ["etat", "jour", "unique", "contacts"]),
                   "u": table(ns, ["etat", "montant"]), "autre": table(autre, None)},
        "agents": {}}, html="", thumbnail=None)
    return {"lecteur": lecteur, "org": org, "app": int(app["id"]), "ns": ns, "autre": autre}


# ── Appeler, comparer, compter ───────────────────────────────────────────────────

def _appeler(m, ctx=None, **corps):
    return C._call(ctx or ResolvedCtx(sub=m["lecteur"], org_id=m["org"]),
                   C.AppCallInput(app_id=m["app"], **corps))


def _lot(m, reads, ctx=None) -> list[dict]:
    return _appeler(m, ctx, action="batch", reads=reads)["results"]


def _seul(m, read, ctx=None) -> dict:
    corps = {k: read[k] for k in ("action", "table", "options") if k in read}
    try:
        return {"id": read["id"], "ok": True, **_appeler(m, ctx, **corps)}
    except AuthzDenied as d:
        return {"id": read["id"], "ok": False, "status": d.status, "code": d.code,
                "detail": d.message or None, **({"details": d.details} if d.details else {})}


def _comptes(*reads) -> list[dict]:
    """Des `read_aggregate` : `(alias, colonne)` ou `(alias, colonne, options en plus)`."""
    return [{"id": f"r{i}", "action": "read_aggregate", "table": t,
             "options": {"group_by": g, **(plus[0] if plus else {})}}
            for i, (t, g, *plus) in enumerate(reads)]


@pytest.fixture
def lectures(monkeypatch):
    """Les requêtes qui COMPTENT des lignes de tableau, telles que la base les reçoit."""
    vues: list[str] = []
    reel = psycopg.Cursor.execute

    def _releve(self, query, *a, **k):
        q = query if isinstance(query, str) else repr(query)
        if "FROM datastore_rows" in q and "COUNT(*)" in q:
            vues.append(q)
        return reel(self, query, *a, **k)
    monkeypatch.setattr(psycopg.Cursor, "execute", _releve)
    return vues


def _identiques(m, reads, monkeypatch, ctx=None) -> list[dict]:
    """Le lot = ses lectures seules = le même lot sans fusion, au type et à l'ordre près."""
    rendu = _lot(m, reads, ctx)
    # `repr` : `1`, `1.0` et `True` sont égaux en Python ; l'ordre des clés compte aussi.
    assert repr(rendu) == repr([_seul(m, r, ctx) for r in reads])
    monkeypatch.setenv(F.ENV_SANS_FUSION, "1")
    assert repr(rendu) == repr(_lot(m, reads, ctx))
    monkeypatch.delenv(F.ENV_SANS_FUSION)
    return rendu


# ── La même réponse ──────────────────────────────────────────────────────────────

_FILTRES = [None, None, None, {"etat": "gagné"}, {"etat": {"empty": True}},
            {"etat": {"not_empty": True}}, {"etat": ""}, {"etat": "aucune"},
            {"montant": {"gte": 5}}, {"montant": 1}, {"montant": True},
            {"_created_at": {"gte": "2026-01-02"}}, {"etat.origine": {"empty": True}},
            [{"any": [{"etat": "ouvert"}, {"jour": {"contains": "2026"}}]}],
            {"secret": "s1"}, {"etat": {"zz": 1}}, "etat"]
_METRIQUES = [None, None, [], [{"op": "count_rows"}], [{"op": "count", "label": "n"}],
              [{"op": "count", "label": "n"}, {"op": "count_rows", "label": "etat"}],
              [{"op": "count_rows", "label": "n"}, {"op": "count", "label": "n"}],
              [{"op": "count", "field": "montant"}], [{"op": "sum", "field": "montant"}],
              [{"op": "mediane"}], "count"]
_COLONNES = ["unique", "absente", "secret", None, "", "_id", "etat.origine", "contacts[].role",
             ["etat"], *CASES, *CASES, *CASES]


def _lot_au_hasard(graine: int) -> list[dict]:
    d = random.Random(graine)
    filtres = d.sample(_FILTRES, 2)                       # peu de filtres : des groupes
    reads = []
    for i in range(10):
        o = {"group_by": d.choice(_COLONNES), "filter": d.choice(filtres),
             "metrics": d.choice(_METRIQUES)}
        read = {"id": f"r{i}", "action": "read_aggregate",
                "table": d.choice(["tout", "tout", "tout", "t", "u", "autre", "absente"]),
                "options": {k: v for k, v in o.items() if v is not None}}
        if d.random() < 0.1:
            read = {**read, "action": "read_rows", "options": {"limit": 3}}
        reads.append(read)
    return reads


def test_un_lot_au_hasard_rend_ce_que_ses_lectures_rendent_seules(riche, lectures, monkeypatch):
    servies = refusees = reunies = 0
    for graine in range(60):
        reads = _lot_au_hasard(graine)
        del lectures[:]
        _lot(riche, reads)
        reunies += sum("GROUPING SETS" in q for q in lectures)
        for r in _identiques(riche, reads, monkeypatch):
            servies, refusees = servies + r["ok"], refusees + (not r["ok"])
    assert min(servies, refusees) > 100 and reunies > 40, "le banc ne mêle plus les cas"


@pytest.mark.parametrize("filtre", [None, {"etat": "gagné"}, {"etat": "aucune"}])
def test_six_comptes_d_un_tableau_font_une_lecture(riche, lectures, monkeypatch, filtre):
    plus = {"filter": filtre} if filtre else {}
    reads = _comptes(*[("tout", c, plus) for c in (*CASES, "unique", "absente")])
    rendu = _lot(riche, reads)
    assert len(lectures) == 1 and lectures[0].count("FROM datastore_rows") == 1
    assert rendu == _identiques(riche, reads, monkeypatch)
    if filtre is None:
        groupes = {r["options"]["group_by"]: x["groups"] for r, x in zip(reads, rendu)}
        assert len(groupes["unique"]) == 1000, "le banc ne coupe plus la liste des groupes"
        # Vide et NULL restent deux groupes ; une colonne absente partout, un seul, NULL.
        assert {None, ""} <= {g["etat"] for g in groupes["etat"]}
        assert groupes["absente"] == [{"absente": None, "count": _N}]


def test_deux_alias_du_meme_tableau_gardent_chacun_leurs_champs(riche, lectures, monkeypatch):
    reads = _comptes(("t", "etat"), ("u", "etat"), ("t", "montant"), ("u", "montant"),
                     ("t", "jour"))
    rendu = _lot(riche, reads)
    assert [r.get("code") for r in rendu] == [None, None, "undeclared_field", None, None]
    assert len(lectures) == 1
    # La colonne refusée à un alias ne part pas à la base pour lui.
    _identiques(riche, reads, monkeypatch)


def test_un_refus_au_milieu_reste_a_sa_place(riche, lectures, monkeypatch):
    reads = _comptes(("tout", "etat"), ("absente", "etat"), ("tout", "jour", {"filter": "x"}),
                     ("tout", "jour", {"filter": {"etat": {"zz": 1}}}), ("t", "secret"),
                     ("tout", "montant"))
    rendu = _lot(riche, reads)
    assert [r["ok"] for r in rendu] == [True, False, False, False, False, True]
    assert len(lectures) == 1
    _identiques(riche, reads, monkeypatch)


# ── Ce qui ne se réunit pas ──────────────────────────────────────────────────────

@pytest.mark.parametrize("a, b", [
    (("tout", "etat"), ("autre", "etat")),
    (("tout", "etat"), ("tout", "etat", {"filter": {"etat": "gagné"}})),
    (("tout", "etat", {"filter": {"montant": 1}}), ("tout", "jour", {"filter": {"montant": True}})),
    (("tout", "etat"), ("tout", "etat.origine")),
    (("tout", "etat"), ("tout", "contacts[].role")),
    (("tout", "etat"), ("tout", None)),
    (("tout", "etat"), ("tout", "jour", {"metrics": [{"op": "count", "field": "montant"}]})),
    (("tout", "etat"), ("tout", "jour", {"metrics": [{"op": "max", "field": "montant"}]})),
])
def test_deux_lectures_differentes_restent_deux_requetes(riche, lectures, monkeypatch, a, b):
    reads = _comptes(a, b)
    _lot(riche, reads)
    assert not any("GROUPING" in q for q in lectures)
    _identiques(riche, reads, monkeypatch)


def test_une_lecture_sans_compagne_garde_l_ancien_chemin(riche):
    app = {"manifest": {"tables": {"a": {"table": "1"}, "b": {"table": "1"}, "c": {"table": "2"}}}}
    assert F.candidates(app, _comptes(("a", "x"), ("c", "x"))) == frozenset()
    assert F.candidates(app, _comptes(("a", "x"), ("c", "x"), ("b", "y"))) == {0, 2}
    # Une forme invalide n'est pas jugée ici : elle suit le chemin qui la refuse.
    assert F.candidates(app, [{"id": "1"}, {"id": "2", "table": ["a"], "options": 3},
                              *_comptes(("a", "x"), ("a", ["x"]))]) == frozenset()


def test_l_interrupteur_rend_l_ancien_chemin(riche, lectures, monkeypatch):
    from oto_mcp.capabilities.datastore import rows as R
    reads = _comptes(*[("tout", c) for c in CASES])
    monkeypatch.setenv(F.ENV_SANS_FUSION, "on")
    monkeypatch.setattr(R, "_preparer_aggregate", lambda *a: pytest.fail("lecture différée"))
    assert all(r["ok"] for r in _lot(riche, reads))
    assert len(lectures) == len(reads)


def test_une_valeur_illisible_de_l_interrupteur_refuse_le_demarrage(monkeypatch):
    monkeypatch.setenv(F.ENV_SANS_FUSION, "peut-être")
    with pytest.raises(Exception, match=F.ENV_SANS_FUSION):
        F.verifier_reglages()


# ── Qui lit, et quelles lignes ───────────────────────────────────────────────────

def test_le_perimetre_de_lignes_borne_la_lecture_reunie(monde_lignes, lectures, monkeypatch):
    """Tableau tenu par l'app SEULE, borné à la fiche du lecteur : deux partenaires
    comptent chacun la leur, et qui n'a pas de périmètre résolu n'en compte aucune."""
    m = monde_lignes
    reads = _comptes(("fiches", "name"), ("fiches", "status"), ("fiches", "partner_id"))
    vus = {}
    for p in ("p1", "p2", "p3"):
        ctx = ResolvedCtx(sub=m[p], org_id=m["orgs"][m[p]], channel="rest")
        del lectures[:]
        vus[p] = [r["groups"] for r in _lot(m, reads, ctx)]
        assert len(lectures) == 1
        _identiques(m, reads, monkeypatch, ctx)
    assert vus["p1"][0] == [{"name": "Alpha", "count": 1}]
    assert vus["p2"][0] == [{"name": "Beta", "count": 1}]
    assert vus["p3"] == [[], [], []]


def test_une_lecture_par_l_acces_prete(monde_pret, lectures, monkeypatch):
    m = monde_pret
    ctx = ResolvedCtx(sub=m["lecteur"], org_id=m["autre"], channel="rest")
    reads = _comptes(("leads", "name"), ("leads", "secret"), ("leads", "status"))
    with _ecran(m["lecteur"], m["autre"]):
        sans = _identiques(m, reads, monkeypatch, ctx)
        assert [r["code"] for r in sans] == ["app_author_not_lending"] * 3
    _preter(m)
    with _ecran(m["lecteur"], m["autre"]):
        del lectures[:]
        assert [r["ok"] for r in _lot(m, reads, ctx)] == [True, False, True]
        assert len(lectures) == 1
        _identiques(m, reads, monkeypatch, ctx)


def test_deux_identites_de_lecture_ne_se_reunissent_pas(lectures, live, riche):
    from oto_mcp.db import agregats
    prets = [agregats.preparer(riche["ns"], group_by=c) for c in ("etat", "jour")]
    F.executer({i: F.Differee(p, ("un", 1, None, False)) for i, p in enumerate(prets)})
    assert len(lectures) == 1
    for autre in (("deux", 1, None, False), ("un", 2, None, False), ("un", 1, "p", False),
                  ("un", 1, None, True)):
        del lectures[:]
        F.executer({0: F.Differee(prets[0], ("un", 1, None, False)),
                    1: F.Differee(prets[1], autre)})
        assert len(lectures) == 2, autre


# ── La requête réunie échoue ─────────────────────────────────────────────────────

def _en_panne(monkeypatch, sqlstate: str) -> None:
    """La PREMIÈRE requête réunie échoue au serveur, sur la connexion du lot."""
    from oto_mcp.db import agregats
    reel, vues = agregats._sql_ensemble, []

    def _casse(pret, colonnes):
        vues.append(colonnes)
        if len(vues) > 1:
            return reel(pret, colonnes)
        return f"DO $$ BEGIN RAISE EXCEPTION 'panne' USING ERRCODE = '{sqlstate}'; END $$", []
    monkeypatch.setattr(agregats, "_sql_ensemble", _casse)


_DEUX_GROUPES = _comptes(("tout", "etat"), ("tout", "etat", {"filter": {"etat": "gagné"}}),
                         ("tout", "jour"), ("tout", "jour", {"filter": {"etat": "gagné"}}),
                         ("tout", "etat.origine"))


def test_coupee_par_la_borne_toutes_ses_lectures_le_disent_les_autres_sont_servies(
        riche, lectures, monkeypatch):
    attendu = _lot(riche, _DEUX_GROUPES)
    _en_panne(monkeypatch, "57014")                       # query_canceled
    del lectures[:]
    rendu = _lot(riche, _DEUX_GROUPES)
    assert [(r["ok"], r.get("status"), r.get("code")) for r in rendu] == [
        (False, 503, C.READ_TIMEOUT), (True, None, None),
        (False, 503, C.READ_TIMEOUT), (True, None, None), (True, None, None)]
    assert [rendu[i] for i in (1, 3, 4)] == [attendu[i] for i in (1, 3, 4)]
    assert len(lectures) == 2, "une lecture coupée a été relancée"


def test_la_vraie_borne_du_serveur_coupe_la_lecture_reunie(riche, monkeypatch):
    """Sans double : la requête réunie part sous le `statement_timeout` de la connexion."""
    from oto_mcp.db import agregats
    from oto_mcp.db._conn import _connect
    reel = agregats._sql_ensemble

    def _lente(pret, colonnes):
        with _connect() as conn:                          # celle du lot
            conn.execute("SET statement_timeout = 50")
        sql, params = reel(pret, colonnes)
        return f"WITH lente AS MATERIALIZED (SELECT pg_sleep(20)) {sql.replace('WITH g', ', g', 1)}" \
            .replace("FROM datastore_rows", "FROM lente, datastore_rows"), params
    monkeypatch.setattr(agregats, "_sql_ensemble", _lente)
    from oto_mcp import db
    with db.reuse_connection():
        try:
            rendu = _lot(riche, _comptes(("tout", "etat"), ("tout", "jour")))
        finally:
            with _connect() as conn:
                conn.execute("RESET statement_timeout")
    assert [r["code"] for r in rendu] == [C.READ_TIMEOUT] * 2


def test_un_defaut_de_la_requete_reunie_relit_chacune_et_se_voit(
        riche, lectures, monkeypatch, caplog):
    attendu = _lot(riche, _DEUX_GROUPES)
    _en_panne(monkeypatch, "22P02")                       # donnée qu'elle ne sait pas lire
    del lectures[:]
    with caplog.at_level(logging.ERROR, logger=F.logger.name):
        assert _lot(riche, _DEUX_GROUPES) == attendu
    assert len(lectures) == 4                             # deux relues, un groupe, la couche
    assert [r.levelno for r in caplog.records if r.name == F.logger.name] == [logging.ERROR]


def test_une_panne_du_serveur_remonte_sans_etre_rejouee(riche, lectures, monkeypatch):
    _en_panne(monkeypatch, "53200")                       # out_of_memory
    with pytest.raises(psycopg.OperationalError):
        _lot(riche, _DEUX_GROUPES)
    assert lectures == []


# ── Le journal, le débit, la connexion ───────────────────────────────────────────

def test_le_journal_note_les_memes_lectures_dans_le_meme_ordre(riche, monkeypatch):
    notes = []
    monkeypatch.setattr(C, "_journaliser", lambda app, sub, lues: notes.append((app, sub, lues)))
    reads = [*_comptes(("tout", "etat"), ("autre", "etat"), ("t", "secret"), ("tout", "jour")),
             {"id": "l", "action": "read_rows", "table": "tout", "options": {"limit": 4}}]
    ctx = ResolvedCtx(sub=riche["lecteur"], org_id=riche["org"])
    entree = C.AppCallInput(app_id=riche["app"], action="batch", reads=reads)
    C._call_journalise(ctx, entree)
    monkeypatch.setenv(F.ENV_SANS_FUSION, "1")
    C._call_journalise(ctx, entree)
    assert notes[0] == notes[1]
    assert notes[0][2] == [(riche["ns"], "own", False, 0), (riche["autre"], "own", False, 0),
                           (riche["ns"], "own", False, 0), (riche["ns"], "own", True, 4)]


def test_le_journal_dit_l_acces_par_l_app(monde_lignes, monkeypatch):
    m, notes = monde_lignes, []
    monkeypatch.setattr(C, "_journaliser", lambda app, sub, lues: notes.append(lues))
    C._call_journalise(ResolvedCtx(sub=m["p1"], org_id=m["orgs"][m["p1"]], channel="rest"),
                       C.AppCallInput(app_id=m["app"], action="batch",
                                      reads=_comptes(("fiches", "name"), ("fiches", "status"))))
    assert notes == [[(m["ns_id"], "app", False, 0)] * 2]


def test_des_comptes_reunis_coutent_chacun_un_appel_au_debit(rest, lectures):
    r = rest.post(rest.chemin, json={"action": "batch", "reads": _comptes(
        *[("t", c) for c in ("nom", "score", "etat", "nom", "etat", "score", "etat")])})
    assert r.status_code == 200, r.text
    assert len(lectures) == 1 and _debite(rest) == 7


def test_une_seule_connexion_et_aucun_reglage_de_session(riche, monkeypatch):
    from oto_mcp.db import _conn
    reads = _comptes(*[("tout", c) for c in CASES], ("tout", "etat", {"filter": {"etat": ""}}))
    _lot(riche, reads)                                    # caches de processus chauffés
    pool, emprunts, vues = _conn._get_pool(), [], []
    connexion, execute = pool.connection, psycopg.Cursor.execute
    monkeypatch.setattr(pool, "connection",
                        lambda *a, **k: emprunts.append(1) or connexion(*a, **k))
    monkeypatch.setattr(psycopg.Cursor, "execute", lambda self, q, *a, **k: vues.append(str(q))
                        or execute(self, q, *a, **k))
    assert all(r["ok"] for r in _lot(riche, reads))
    assert len(emprunts) == 1
    # La borne `statement_timeout` est posée par le pool : rien ne la touche ici.
    assert vues and not [q for q in vues if re.match(r"\s*(SET|RESET|BEGIN|SAVEPOINT)\b", q)]


def test_les_filtres_bizarres_restent_des_parametres(riche, lectures):
    _lot(riche, _comptes(("tout", BIZARRE), ("tout", "etat")))
    assert len(lectures) == 1 and BIZARRE not in lectures[0]
