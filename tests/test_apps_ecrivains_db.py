"""Qui a écrit le MANIFESTE en ligne, et de qui vient son HTML (`db/app_ecrivains.py`,
`docs/apps.md` § Partager prête les données), contre un PostgreSQL réel : ce que chaque
écriture en dit, et qui peut prêter en partageant sans nommer la version."""
from __future__ import annotations

from copy import deepcopy

import pytest

import _apps_partage as P


@pytest.fixture
def m(live, monkeypatch):
    """Marc modifie l'app et lit ses deux tableaux, qu'il ne peut pas partager."""
    from oto_mcp import db
    m = P.creer_monde(monkeypatch)
    db.grant_resource("app", str(m["app"]), "user", m["marc"], role="editor",
                      granted_by=m["julie"])
    for ns in m["ns"].values():
        db.grant_resource("datastore_namespace", str(ns), "user", m["marc"], role="viewer",
                          granted_by=m["julie"])
    return m


def _ecrit(m, sub, **kw):
    return P.app_op(m, m[sub], op="update", **kw)


def _elargi(m, *champs):
    out = deepcopy(P.ligne(m)["manifest"])
    out["tables"]["fiches"]["fields"] += list(champs or ("secret",))
    return out


def noms(m):
    r = P.ligne(m)
    inverse = {m[q]: q for q in ("julie", "marc")}
    return tuple(inverse.get(r[c]) for c in ("manifest_by", "html_by"))


def retient(m, sub="julie"):
    """Partager sans `expected_rev` : ce qui empêche de prêter."""
    return P.partager(m, m[sub])["data"]["reason"]


def _patch(m, sub, avant, apres):
    P.app_op(m, m[sub], op="patch", edits=[{"find": avant, "replace": apres}])


# ── Partager ne prête que ce qu'on connaît ──────────────────────────────────

@pytest.mark.parametrize("ensuite", ["patch", "html", "titre_et_html", "split", "tel_quel"])
def test_retoucher_le_html_n_approuve_pas_le_manifeste_d_un_autre(m, ensuite):
    _ecrit(m, "marc", manifest=_elargi(m))
    if ensuite == "patch":
        _patch(m, "julie", "v1", "v2")
    elif ensuite == "html":
        _ecrit(m, "julie", html="<p>tout neuf</p>")
    elif ensuite == "titre_et_html":
        _ecrit(m, "julie", html="<p>tout neuf</p>", title="Autre")
    elif ensuite == "split":
        P.app_op(m, m["julie"], op="split", parts=[{"path": "a.html", "from_line": 1}])
    else:                       # le manifeste de Marc, renvoyé sans y toucher
        _ecrit(m, "julie", manifest=deepcopy(P.ligne(m)["manifest"]))
    r = P.ligne(m)
    assert (r["updated_by"], r["edited_by"]) == (m["julie"], m["julie"])
    assert noms(m)[0] == "marc" and retient(m) == "version_not_seen"
    assert P.refus(P.lire, m) == "app_author_not_lending"
    assert P.partager(m, expected_rev=P.rev(m))["data"]["status"] == "shared"


def test_ecrire_le_manifeste_soi_meme_le_fait_connaitre(m):
    _ecrit(m, "marc", manifest=_elargi(m))
    moins = deepcopy(P.ligne(m)["manifest"])
    moins["tables"]["fiches"]["fields"] = ["name"]
    _ecrit(m, "julie", manifest=moins)
    assert noms(m)[0] == "julie" and retient(m) is None


# ── Le HTML : le nom de la seule personne dont il vient ─────────────────────

def test_le_html_ne_change_pas_de_nom_en_changeant_de_main(m):
    assert noms(m) == ("julie", "julie")
    _patch(m, "julie", "v1", "v2")
    assert noms(m) == ("julie", "julie")
    _patch(m, "marc", "v2", "v3")
    assert noms(m) == ("julie", None)
    _patch(m, "julie", "v3", "v4")
    assert noms(m) == ("julie", None)
    _ecrit(m, "julie", html=P.ligne(m)["html"])          # renvoyé tel quel
    assert noms(m) == ("julie", None)
    _ecrit(m, "julie", html="<p>v5</p>")                 # envoyé entier
    assert noms(m) == ("julie", "julie")
    _ecrit(m, "marc", html="<p>v6</p>")
    assert noms(m) == ("julie", "marc")
    P.app_op(m, m["julie"], op="split", parts=[{"path": "a.html", "from_line": 1}])
    P.app_op(m, m["julie"], op="put_source", path="a.html", content="<p>v7</p>")
    assert noms(m) == ("julie", None)
    _ecrit(m, "marc", title="Seul le titre")
    assert noms(m) == ("julie", None)


# ── Publier, restaurer ──────────────────────────────────────────────────────

def _publie(m, sub):
    r = P.app_op(m, m[sub], op="get", draft=True)["app"]["rev"]
    P.app_op(m, m[sub], op="publish", expected_rev=r)


def test_publier_le_brouillon_d_un_autre_ne_le_fait_pas_sien(m):
    P.app_op(m, m["julie"], op="set_drafts", enabled=True)
    _ecrit(m, "marc", manifest=_elargi(m))
    _patch(m, "julie", "v1", "v2")          # elle retouche le brouillon
    _publie(m, "julie")
    r = P.ligne(m)
    assert (r["updated_by"], r["edited_by"]) == (m["julie"], m["julie"])
    assert noms(m) == ("marc", "julie") and retient(m) == "version_not_seen"


def test_publier_le_sien_oui(m):
    P.app_op(m, m["julie"], op="set_drafts", enabled=True)
    _ecrit(m, "julie", manifest=_elargi(m), html="<p>2</p>")
    _publie(m, "julie")
    assert noms(m) == ("julie", "julie") and retient(m) is None


@pytest.mark.parametrize("au_brouillon", [False, True])
def test_restaurer_rend_la_version_a_qui_l_avait_ecrite(m, au_brouillon):
    from oto_mcp import db
    _ecrit(m, "marc", manifest=_elargi(m), html="<p>marc</p>")
    _ecrit(m, "julie", manifest=P.manifeste(m), html="<p>julie</p>")
    if au_brouillon:
        P.app_op(m, m["julie"], op="set_drafts", enabled=True)
    marc, julie = [r["id"] for r in db.apps.revisions(m["app"])][:2]
    for rid, attendu in ((marc, ("marc", "marc")), (julie, ("julie", "julie"))):
        P.app_op(m, m["julie"], op="restore", revision_id=rid, to_draft=au_brouillon)
        if au_brouillon:
            _publie(m, "julie")
        assert noms(m) == attendu
        assert (retient(m) == "version_not_seen") is (attendu[0] == "marc")


# ── Pas su ──────────────────────────────────────────────────────────────────

def _ancien(m, sql, *params):
    """Une écriture par le code d'AVANT ces colonnes : il ne les connaît pas."""
    from oto_mcp import db
    with db._connect() as c:
        c.execute(sql, params)


def _anonyme(m):
    """La même app, écrite avant les colonnes : aucun nom, révisions comprises."""
    _ancien(m, "UPDATE apps SET manifest_by = NULL, html_by = NULL, writers_at = NULL "
               "WHERE id = %s", m["app"])
    _ancien(m, "UPDATE app_revisions SET manifest_by = NULL, html_by = NULL "
               "WHERE app_id = %s", m["app"])


def test_un_ancien_code_a_cote_perime_les_noms(m):
    """Il élargit le manifeste sous le nom de Julie (l'auteur gardé, puis l'écrivaine) :
    les noms restés en place ne la disent plus."""
    from psycopg.types.json import Jsonb
    _ancien(m, "INSERT INTO app_revisions (app_id, title, manifest, html, edited_by, author, "
               "saved_at) SELECT id, title, manifest, html, %s, %s, updated_at FROM apps "
               "WHERE id = %s", m["marc"], m["marc"], m["app"])
    _ancien(m, "UPDATE apps SET manifest = %s, updated_at = NOW() WHERE id = %s",
            Jsonb(_elargi(m)), m["app"])
    assert noms(m) == (None, None) and retient(m) == "version_not_seen"
    _patch(m, "julie", "v1", "v2")              # et ils ne reviennent pas
    assert noms(m) == (None, None) and retient(m) == "version_not_seen"


def test_un_brouillon_de_l_ancien_code_est_sans_nom(m):
    from psycopg.types.json import Jsonb
    P.app_op(m, m["julie"], op="set_drafts", enabled=True)
    _ecrit(m, "julie", html="<p>b</p>")
    _ancien(m, "UPDATE apps SET draft_manifest = %s, draft_at = NOW() WHERE id = %s",
            Jsonb(_elargi(m)), m["app"])
    _publie(m, "julie")
    assert noms(m) == (None, None) and retient(m) == "version_not_seen"


@pytest.mark.parametrize("ecritures", [0, 1, 3])
def test_une_app_que_son_createur_seul_a_ecrite_se_prete_sans_nom(m, ecritures):
    for i in range(ecritures):
        _ecrit(m, "julie", html=f"<p>{i}</p>", title=f"T{i}")
    _anonyme(m)
    assert noms(m) == (None, None) and retient(m) is None
    _patch(m, "julie", "<p>", "<p>a")           # la prochaine écriture les retrouve
    assert noms(m) == ("julie", "julie")


@pytest.mark.parametrize("au_brouillon", [False, True])
def test_restaurer_une_version_sans_nom_de_son_seul_createur(m, au_brouillon):
    from oto_mcp import db
    _ecrit(m, "julie", html="<p>2</p>")
    if au_brouillon:
        P.app_op(m, m["julie"], op="set_drafts", enabled=True)
    _anonyme(m)
    P.app_op(m, m["julie"], op="restore", to_draft=au_brouillon,
             revision_id=db.apps.revisions(m["app"])[0]["id"])
    if au_brouillon:
        _publie(m, "julie")
    assert noms(m) == ("julie", "julie") and retient(m) is None


@pytest.mark.parametrize("doute", ["revision_d_un_autre", "auteur_garde", "titre", "publiee",
                                   "purgee", "sans_auteur"])
def test_au_moindre_doute_l_app_n_est_pas_de_son_seul_createur(m, doute):
    from oto_mcp import db
    if doute == "revision_d_un_autre":
        _ecrit(m, "marc", manifest=_elargi(m))
    elif doute == "auteur_garde":
        db.apps.update(m["app"], by=m["julie"], edited_by=m["marc"], manifest=_elargi(m))
    elif doute == "titre":
        _ecrit(m, "marc", title="T")
    _ecrit(m, "julie", html="<p>a</p>")
    _ecrit(m, "julie", html="<p>b</p>")
    if doute == "publiee":
        P.app_op(m, m["julie"], op="set_drafts", enabled=True)
        _ecrit(m, "julie", html="<p>c</p>")
        _publie(m, "julie")
    elif doute == "purgee":                     # la révision de naissance est partie
        _ancien(m, "DELETE FROM app_revisions WHERE id = (SELECT min(id) FROM "
                   "app_revisions WHERE app_id = %s)", m["app"])
        _ancien(m, "UPDATE apps SET created_at = created_at - interval '1 day' "
                   "WHERE id = %s", m["app"])
    elif doute == "sans_auteur":
        _ancien(m, "UPDATE app_revisions SET author = NULL WHERE app_id = %s", m["app"])
    _anonyme(m)
    assert db.app_ecrivains.seul(m["app"]) is None
    assert retient(m) == "version_not_seen"


@pytest.mark.parametrize("dernier", [
    dict(by="marc"), dict(by="julie", edited_by="marc"), dict(by="marc", edited_by="julie")])
def test_la_derniere_ecriture_compte_autant_que_les_revisions(m, dernier):
    from oto_mcp import db
    _ecrit(m, "julie", html="<p>a</p>")
    db.apps.update(m["app"], html="<p>b</p>", **{k: m[v] for k, v in dernier.items()})
    _anonyme(m)
    assert db.app_ecrivains.seul(m["app"]) is None


def test_une_version_publiee_puis_remplacee_laisse_le_doute(m):
    """Publiée au nom de Julie par du code d'avant, le brouillon était de Marc."""
    from oto_mcp import db
    P.app_op(m, m["julie"], op="set_drafts", enabled=True)
    _ecrit(m, "marc", manifest=_elargi(m))
    _publie(m, "julie")
    P.app_op(m, m["julie"], op="set_drafts", enabled=False)
    _ecrit(m, "julie", html="<p>b</p>")
    _anonyme(m)
    assert P.ligne(m)["published_at"] is None and db.app_ecrivains.seul(m["app"]) is None


def test_la_purge_reelle_leve_le_doute(m, monkeypatch):
    from oto_mcp import db
    monkeypatch.setattr(db.apps, "MAX_REVISIONS", 2)
    _ancien(m, "UPDATE apps SET created_at = created_at - interval '1 day', "
               "updated_at = updated_at - interval '1 day' WHERE id = %s", m["app"])
    for i in range(2):
        _ecrit(m, "julie", html=f"<p>{i}</p>")
    assert db.app_ecrivains.seul(m["app"]) == m["julie"]
    _ecrit(m, "julie", html="<p>x</p>")
    assert db.app_ecrivains.seul(m["app"]) is None


# ── La fusion de comptes ────────────────────────────────────────────────────

def test_la_fusion_de_comptes_emmene_les_noms(m):
    from oto_mcp import db
    P.app_op(m, m["julie"], op="set_drafts", enabled=True)
    _ecrit(m, "marc", manifest=_elargi(m))
    _publie(m, "marc")
    _ecrit(m, "marc", html="<p>b</p>")
    neuf = m["marc"] + "b"
    db.upsert_user(neuf, email=f"{neuf}@example.test")
    db.migrate_sub(m["marc"], neuf)
    with db._connect() as c:
        r = c.execute("SELECT manifest_by, draft_manifest_by, writers_at = updated_at AS v "
                      "FROM apps WHERE id = %s", (m["app"],)).fetchone()
    assert (r["manifest_by"], r["draft_manifest_by"], r["v"]) == (neuf, neuf, True)


def test_l_app_changee_de_main_pendant_le_partage_n_est_pas_pretee(m):
    """Même version, même écrivain : seul le nom du manifeste a changé."""
    from oto_mcp import db
    juge = P.ligne(m)
    _ancien(m, "UPDATE apps SET manifest_by = %s WHERE id = %s", m["marc"], m["app"])
    with pytest.raises(db.apps.PretChange):
        db.apps.set_acts_as(m["app"], m["julie"], juge["rev"], juge=juge)
