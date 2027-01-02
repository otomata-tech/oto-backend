"""Les formulaires publics par les VRAIES routes sur une VRAIE base.

1. gérer (`POST /api/me/forms`, l'outil `data_form`) : il faut GOUVERNER un tableau de
   l'ORG ; le lien public naît avec le formulaire et se relit ;
2. répondre (`/f/{token}`) sans aucun jeton : la page LIBRE de l'auteur servie dans
   son cadre, une ligne neuve signée `service:form:<id>`, rien hors des champs déclarés ;
3. le lien d'une LIGNE ne remplit qu'elle, une fois ; une réponse à corriger ne le
   brûle pas ;
4. les portes : fermé, révoqué, plafond du jour, pot de miel, clé métier (refus neutre),
   tableau fermé aux lignes neuves, org suspendue.
"""
from __future__ import annotations

import uuid

import pytest

ADMIN = "sub-formulaires-admin"
MEMBRE = "sub-formulaires-membre"


class _Claims:
    def __init__(self, sub: str):
        self.claims = {"sub": sub, "email": f"{sub}@formulaires.invalid", "name": sub}


class _Verifier:
    async def verify_token(self, token: str):
        return _Claims(token)


@pytest.fixture(scope="module")
def banc(live):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from oto_mcp import db, org_store
    from oto_mcp.api import routes as api_routes
    for sub in (ADMIN, MEMBRE):
        db.upsert_user(sub, email=f"{sub}@formulaires.invalid", name=sub)
    org = org_store.create_org(f"Formulaires {uuid.uuid4().hex[:6]}", created_by=ADMIN)
    org_store.add_org_member(org, ADMIN, "org_admin")
    org_store.add_org_member(org, MEMBRE)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("OTO_PUBLIC_FORMS", "1")   # la route ne se monte qu'ouverte
        app = Starlette(routes=api_routes.make_routes(_Verifier(), mcp_instance=None))
    return TestClient(api_routes.RestCallLogger(app)), org


@pytest.fixture(autouse=True)
def _cle(cle_maitre, monkeypatch):
    # Tous les appels du banc viennent de la même adresse : des seaux neufs par
    # test, sinon le débit par adresse d'un test refuse le suivant.
    from oto_mcp.datastore import formulaires as fm
    monkeypatch.setenv("OTO_PUBLIC_FORMS", "1")   # fermé par défaut
    monkeypatch.setattr(fm, "_PAR_ADRESSE", fm._Seau(20, 50))
    monkeypatch.setattr(fm, "_PAR_ADRESSE_FORM", fm._Seau(10, 50))
    return cle_maitre


def _h(org: int, sub: str = ADMIN) -> dict:
    return {"Authorization": f"Bearer {sub}", "X-Oto-Org": str(org)}


def _tableau(org: int, schema: dict | None = None) -> int:
    from oto_mcp import db
    ns_id = db.create_datastore("org", str(org), f"form-{uuid.uuid4().hex[:6]}")
    db.set_datastore_schema(ns_id, schema or {"fields": [
        {"key": "nom", "type": "text"}, {"key": "email", "type": "email"},
        {"key": "source", "type": "text"}, {"key": "statut", "type": "text"}]})
    return ns_id


def _op(client, org, sub=ADMIN, **corps):
    return client.post("/api/me/forms", headers=_h(org, sub), json=corps)


PAGE = "<main id=libre><h1>Dites-nous tout</h1><button>Étape 2</button></main>"


def _creer(client, org, ns_id, *, publier=True, **extra):
    """Crée le formulaire et — sauf `publier=False` — publie sa page (elle naît
    brouillon : sans publication, le lien ne sert rien)."""
    extra.setdefault("page", PAGE)
    r = _op(client, org, op="create", datastore=str(ns_id), title="Questionnaire",
            fields=[{"key": "nom", "required": True}, "email"],
            hidden={"source": "formulaire"}, **extra)
    assert r.status_code == 200, r.text
    f = r.json()["form"]
    if publier:
        r = _op(client, org, op="publish", form=f["id"], expected_rev=f["draft_rev"])
        assert r.status_code == 200, r.text
        f = {**r.json()["form"], "public_url": f["public_url"]}
    return f


def _jeton(url: str) -> str:
    return url.rsplit("/f/", 1)[1]


def _lignes(ns_id: int) -> list[dict]:
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT row_id, data FROM datastore_rows WHERE ns_id = %s ORDER BY row_id",
            (ns_id,)).fetchall()]


# ── 1. gérer ───────────────────────────────────────────────────────────────────

def test_il_faut_gouverner_un_tableau_de_l_org(banc):
    from oto_mcp import db
    client, org = banc
    ns_id = _tableau(org)
    r = _op(client, org, MEMBRE, op="create", datastore=str(ns_id), title="x",
            fields=["nom"], page=PAGE)
    assert r.status_code == 403, r.text
    perso = db.create_datastore("user", ADMIN, f"perso-{uuid.uuid4().hex[:6]}")
    db.set_datastore_schema(perso, {"fields": [{"key": "nom", "type": "text"}]})
    r = _op(client, org, op="create", datastore=str(perso), title="x", fields=["nom"],
            page=PAGE)
    assert r.status_code == 400 and r.json()["error"] == "not_an_org_table", r.text


def test_creer_rend_un_lien_public_qui_se_relit(banc):
    client, org = banc
    ns_id = _tableau(org)
    f = _creer(client, org, ns_id)
    assert f["public_url"] and "/f/" in f["public_url"]
    r = _op(client, org, op="get", form=f["id"])
    assert r.json()["form"]["public_url"] == f["public_url"]
    assert [x["id"] for x in _op(client, org, op="list").json()["forms"]].count(f["id"]) == 1
    # Un membre qui ne gouverne pas le tableau ne le voit ni ne le lit.
    assert f["id"] not in [x["id"] for x in
                           _op(client, org, MEMBRE, op="list").json()["forms"]]
    assert _op(client, org, MEMBRE, op="get", form=f["id"]).status_code == 403


GERANT = "sub-formulaires-gerant"


def test_ouvrir_un_formulaire_est_reserve_a_un_admin_de_l_org(banc):
    """Un membre qui GOUVERNE le tableau n'ouvre ni n'élargit rien ; il lit, ferme et
    révoque."""
    from oto_mcp import db, org_store
    client, org = banc
    db.upsert_user(GERANT, email=f"{GERANT}@formulaires.invalid", name=GERANT)
    org_store.add_org_member(org, GERANT)
    ns_id = _tableau(org)
    db.grant_resource("datastore_namespace", str(ns_id), "user", GERANT, role="manager",
                      granted_by=ADMIN)
    f = _creer(client, org, ns_id)
    _op(client, org, op="update", form=f["id"], page=PAGE)
    gestes = [dict(op="create", datastore=str(ns_id), title="x", fields=["nom"], page=PAGE),
              dict(op="update", form=f["id"], fields=["nom", "statut"]),
              dict(op="publish", form=f["id"], expected_rev=2),
              dict(op="reopen", form=f["id"]), dict(op="link", form=f["id"])]
    for corps in gestes:
        r = _op(client, org, GERANT, **corps)
        assert (r.status_code, r.json()["error"]) == (403, "org_admin_required"), corps["op"]
    vu = _op(client, org, GERANT, op="get", form=f["id"]).json()
    assert vu["form"]["public_url"] == f["public_url"]
    assert _op(client, org, GERANT, op="delete_draft", form=f["id"]).status_code == 200
    assert _op(client, org, GERANT, op="close", form=f["id"]).status_code == 200
    r = _op(client, org, GERANT, op="revoke_link", form=f["id"], link_id=vu["links"][0]["id"])
    assert r.status_code == 200, r.text


def _jours(iso: str) -> float:
    from datetime import datetime, timezone
    d = datetime.fromisoformat(iso)
    return ((d if d.tzinfo else d.replace(tzinfo=timezone.utc))
            - datetime.now(timezone.utc)).total_seconds() / 86400


def test_le_lien_public_a_une_echeance_de_30_jours_modifiable(banc):
    from oto_mcp.db._conn import _connect
    client, org = banc
    ns_id = _tableau(org)
    f = _creer(client, org, ns_id)
    url = f["public_url"]
    assert 29.9 < _jours(f["public_url_expires_at"]) <= 30
    court = _creer(client, org, ns_id, expires_in_days=7)
    assert 6.9 < _jours(court["public_url_expires_at"]) <= 7
    # Le redemander ne le déplace pas ; donner une durée, si, à la même adresse.
    lien = _op(client, org, op="link", form=court["id"]).json()["link"]
    assert 6.9 < _jours(lien["expires_at"]) <= 7
    lien = _op(client, org, op="link", form=f["id"], expires_in_days=90).json()["link"]
    assert lien["url"] == url and 89.9 < _jours(lien["expires_at"]) <= 90
    for jours in (0, 366):
        assert _op(client, org, op="link", form=f["id"],
                   expires_in_days=jours).json()["error"] == "invalid_form"
    # Échu : fermé au public ; redemandé, il repart pour 30 jours à la même adresse.
    with _connect() as conn:
        conn.execute("UPDATE datastore_form_links SET expires_at = now() - interval '1 hour' "
                     "WHERE id = %s", (lien["id"],))
    assert client.post(f"/f/{_jeton(url)}", json={"nom": "Ada"}).status_code == 410
    lien = _op(client, org, op="link", form=f["id"]).json()["link"]
    assert lien["url"] == url and 29.9 < _jours(lien["expires_at"]) <= 30
    assert client.post(f"/f/{_jeton(url)}", json={"nom": "Ada"}).status_code == 200


# ── 2. répondre ────────────────────────────────────────────────────────────────

def test_repondre_sans_compte_ecrit_une_ligne_signee_par_le_formulaire(banc):
    from oto_mcp.db import historique
    client, org = banc
    ns_id = _tableau(org)
    f = _creer(client, org, ns_id)
    jeton = _jeton(f["public_url"])
    page = client.get(f"/f/{jeton}")
    assert page.status_code == 200 and "Dites-nous tout" in page.text
    # La page de l'auteur, sans gabarit : aucun champ ni bouton ajouté par le serveur.
    assert "<form" not in page.text and "<input" not in page.text
    assert page.headers["cache-control"] == "no-store"
    csp = page.headers["content-security-policy"]
    assert f"connect-src {f['public_url']}" in csp and "frame-src 'none'" in csp
    apercu = client.get(f"/f/{jeton}", headers={"Accept": "application/json"}).json()
    assert [c["key"] for c in apercu["fields"]] == ["nom", "email"]
    assert apercu["values"] is None and "source" not in str(apercu)

    r = client.post(f"/f/{jeton}", json={"nom": "Ada", "email": "ada@exemple.fr"})
    assert r.status_code == 200 and r.json() == {"ok": True}, r.text
    # Plus de formulaire natif : JSON seul (ce qu'envoie `oto.submit`).
    r = client.post(f"/f/{jeton}", data={"nom": "Bob"})
    assert r.status_code == 415
    r = client.post(f"/f/{jeton}", json={"nom": "Bob", "email": ""})
    assert r.status_code == 200
    lignes = _lignes(ns_id)
    assert len(lignes) == 2
    ada = next(l for l in lignes if l["data"].get("nom") == "Ada")
    assert ada["data"]["source"] == "formulaire" and "statut" not in ada["data"]
    revs = historique.revisions_de_ligne(ns_id, ada["row_id"])
    assert revs and revs[-1]["acteur"] == f"service:form:{f['id']}"
    assert revs[-1]["source"] == "system"


def test_une_cle_hors_formulaire_n_ecrit_rien(banc):
    client, org = banc
    ns_id = _tableau(org)
    jeton = _jeton(_creer(client, org, ns_id)["public_url"])
    for extra in ({"_id": "x"}, {"statut": "payé"}, {"nom.comment": "x"}):
        r = client.post(f"/f/{jeton}", json={"nom": "Eve", **extra})
        assert r.status_code == 400 and r.json()["error"] == "unknown_field", r.text
    r = client.post(f"/f/{jeton}", json={"nom": "", "email": "<b>"})
    assert r.status_code == 400 and r.json()["fields"] == {
        "nom": "required", "email": "not an email address"}
    assert _lignes(ns_id) == []


def test_pot_de_miel_accepte_en_silence_sans_rien_ecrire(banc):
    from oto_mcp.datastore import formulaires as fm
    client, org = banc
    ns_id = _tableau(org)
    jeton = _jeton(_creer(client, org, ns_id)["public_url"])
    r = client.post(f"/f/{jeton}", json={"nom": "Robot", fm.HONEYPOT: "http://spam"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert _lignes(ns_id) == []


# ── 3. lien d'une ligne ────────────────────────────────────────────────────────

def test_le_lien_d_une_ligne_ne_remplit_qu_elle_et_une_fois(banc):
    client, org = banc
    ns_id = _tableau(org)
    r = client.post(f"/api/datastores/{ns_id}/rows", headers=_h(org),
                    json={"nom": "Dossier 1", "statut": "ouvert"})
    assert r.status_code == 201, r.text
    rid = r.json()["_id"]
    f = _creer(client, org, ns_id)
    r = _op(client, org, op="link", form=f["id"], row_id=rid)
    assert r.status_code == 200, r.text
    lien = r.json()["link"]
    jeton = _jeton(lien["url"])
    # Une réponse à corriger ne brûle pas le lien.
    r = client.post(f"/f/{jeton}", json={"nom": "", "email": "pas-un-email"})
    assert r.status_code == 400
    r = client.post(f"/f/{jeton}", json={"nom": "Dossier 1 bis", "email": "c@exemple.fr"})
    assert r.status_code == 200, r.text
    lignes = _lignes(ns_id)
    assert len(lignes) == 1 and lignes[0]["data"]["email"] == "c@exemple.fr"
    assert lignes[0]["data"]["statut"] == "ouvert"
    r = client.post(f"/f/{jeton}", json={"nom": "encore"})
    assert r.status_code == 410 and r.json()["error"] == "link_used"
    # Le lien d'une ligne n'est montré qu'une fois.
    liens = _op(client, org, op="get", form=f["id"]).json()["links"]
    assert all("url" not in l for l in liens if l["row_id"] == rid)


def test_lien_sur_une_ligne_inconnue_refuse(banc):
    client, org = banc
    ns_id = _tableau(org)
    f = _creer(client, org, ns_id)
    r = _op(client, org, op="link", form=f["id"], row_id="inconnue")
    assert r.status_code == 404


# ── 4. les portes ──────────────────────────────────────────────────────────────

def test_ferme_revoque_et_inconnu(banc):
    client, org = banc
    ns_id = _tableau(org)
    f = _creer(client, org, ns_id)
    jeton = _jeton(f["public_url"])
    assert _op(client, org, op="close", form=f["id"]).json()["form"]["closed"] is True
    r = client.post(f"/f/{jeton}", json={"nom": "x"})
    assert r.status_code == 410 and r.json()["error"] == "form_closed"
    assert client.get(f"/f/{jeton}").status_code == 410
    _op(client, org, op="reopen", form=f["id"])
    assert client.post(f"/f/{jeton}", json={"nom": "x"}).status_code == 200
    lien_id = _op(client, org, op="get", form=f["id"]).json()["links"][0]["id"]
    assert _op(client, org, op="revoke_link", form=f["id"], link_id=lien_id).status_code == 200
    assert client.post(f"/f/{jeton}", json={"nom": "x"}).status_code == 404
    assert client.get("/f/pas-un-jeton").status_code == 404


def test_plafond_du_jour(banc):
    client, org = banc
    ns_id = _tableau(org)
    f = _creer(client, org, ns_id, daily_cap=1)
    jeton = _jeton(f["public_url"])
    assert client.post(f"/f/{jeton}", json={"nom": "un"}).status_code == 200
    r = client.post(f"/f/{jeton}", json={"nom": "deux"})
    assert r.status_code == 429 and r.json()["error"] == "form_daily_cap"
    assert len(_lignes(ns_id)) == 1


def test_cle_metier_refus_neutre_et_tableau_ferme_sans_lien_public(banc):
    client, org = banc
    ns_id = _tableau(org, {"key": "email", "fields": [
        {"key": "nom", "type": "text"}, {"key": "email", "type": "email"},
        {"key": "source", "type": "text"}]})
    jeton = _jeton(_creer(client, org, ns_id)["public_url"])
    assert client.post(f"/f/{jeton}", json={"nom": "a", "email": "a@x.fr"}).status_code == 200
    r = client.post(f"/f/{jeton}", json={"nom": "b", "email": "a@x.fr"})
    assert r.status_code == 409 and r.json()["error"] == "duplicate_answer"
    assert "_id" not in r.text and "details" not in r.json()
    assert [l["data"]["nom"] for l in _lignes(ns_id)] == ["a"]


def test_une_reponse_en_double_garde_sa_place_du_jour(banc):
    """Rendue, le plafond ne bornerait pas qui essaie des valeurs une à une."""
    client, org = banc
    ns_id = _tableau(org, {"key": "email", "fields": [
        {"key": "nom", "type": "text"}, {"key": "email", "type": "email"},
        {"key": "source", "type": "text"}]})
    jeton = _jeton(_creer(client, org, ns_id, daily_cap=2)["public_url"])
    corps = {"nom": "a", "email": "a@x.invalid"}
    assert [client.post(f"/f/{jeton}", json=corps).status_code for _ in range(3)] == [
        200, 409, 429]


def test_instance_fermee_ni_outil_ni_route_et_les_liens_remis_se_taisent(banc, monkeypatch):
    from oto_mcp.api import routes as api_routes
    from oto_mcp.capabilities import registry
    client, org = banc
    ns_id = _tableau(org)
    jeton = _jeton(_creer(client, org, ns_id)["public_url"])
    cap = next(c for c in registry.CAPABILITIES if c.key == "me.datastore.form")
    assert cap.is_exposed()
    for valeur in (None, "0", "peut-etre"):
        if valeur is None:
            monkeypatch.delenv("OTO_PUBLIC_FORMS")
        else:
            monkeypatch.setenv("OTO_PUBLIC_FORMS", valeur)
        for r in (client.get(f"/f/{jeton}", headers={"Accept": "application/json"}),
                  client.post(f"/f/{jeton}", json={"nom": "x"})):
            assert (r.status_code, r.json()["error"]) == (404, "form_not_found")
        assert client.get(f"/f/{jeton}").status_code == 404
        assert not cap.is_exposed()
        assert "/api/me/forms" not in {
            getattr(r, "path", None) for r in api_routes.make_routes(_Verifier(), mcp_instance=None)}
    assert _lignes(ns_id) == []


def test_un_tableau_cede_ou_une_org_archivee_ferment_le_formulaire(banc, monkeypatch):
    from oto_mcp import org_store
    from oto_mcp.db._conn import _connect
    client, org = banc
    ns_id = _tableau(org)
    jeton = _jeton(_creer(client, org, ns_id)["public_url"])
    json_ = {"Accept": "application/json"}
    with monkeypatch.context() as m:
        m.setattr(org_store, "is_archived_org", lambda o: int(o) == org)
        assert client.get(f"/f/{jeton}", headers=json_).status_code == 410
    assert client.get(f"/f/{jeton}", headers=json_).status_code == 200
    with _connect() as conn:
        conn.execute("UPDATE user_datastores SET owner_type = 'user', owner_id = %s "
                     "WHERE id = %s", (ADMIN, ns_id))
    assert client.get(f"/f/{jeton}", headers=json_).status_code == 410
    r = client.post(f"/f/{jeton}", json={"nom": "x"})
    assert (r.status_code, r.json()["error"]) == (410, "form_closed")


def test_un_texte_que_la_base_ne_sait_pas_ecrire_est_une_faute_pas_une_panne(banc):
    client, org = banc
    ns_id = _tableau(org)
    jeton = _jeton(_creer(client, org, ns_id)["public_url"])
    json_ = {"Content-Type": "application/json"}
    for brut, code in ((b'{"nom": "a\\u0000b"}', "invalid_fields"),
                       (b'{"nom": "\\ud800"}', "invalid_fields"),
                       (b'{"\\ud800": "x"}', "unknown_field"),
                       (b"[" * 30_000, "invalid_body")):
        r = client.post(f"/f/{jeton}", content=brut, headers=json_)
        assert (r.status_code, r.json()["error"]) == (400, code), brut[:20]
    assert _lignes(ns_id) == []

    ferme = _tableau(org, {"key": "email", "new_rows": "reject", "fields": [
        {"key": "nom", "type": "text"}, {"key": "email", "type": "email"},
        {"key": "source", "type": "text"}]})
    r = _op(client, org, op="create", datastore=str(ferme), title="x", fields=["nom"],
            page=PAGE)
    assert r.status_code == 200 and r.json()["form"]["public_url"] is None
    assert "per-row" in r.json()["note"]


def test_org_suspendue_ferme_le_formulaire(banc, monkeypatch):
    from oto_mcp import org_suspension
    client, org = banc
    ns_id = _tableau(org)
    jeton = _jeton(_creer(client, org, ns_id)["public_url"])
    monkeypatch.setattr(org_suspension, "refus",
                        lambda org_id, *a, **k: "suspendue" if org_id == org else None)
    r = client.post(f"/f/{jeton}", json={"nom": "x"})
    assert r.status_code == 403 and r.json()["error"] == org_suspension.CODE
    assert _lignes(ns_id) == []


def test_le_debit_par_adresse_refuse_sans_ecrire(banc, monkeypatch):
    from oto_mcp.datastore import formulaires as fm
    client, org = banc
    monkeypatch.setattr(fm, "_PAR_ADRESSE_FORM", fm._Seau(10, 2))
    ns_id = _tableau(org)
    jeton = _jeton(_creer(client, org, ns_id)["public_url"])
    codes = [client.post(f"/f/{jeton}", json={"nom": str(i)}).status_code for i in range(3)]
    assert codes == [200, 200, 429]
    assert len(_lignes(ns_id)) == 2


def test_des_fautes_corrigees_ne_coutent_pas_le_debit(banc, monkeypatch):
    from oto_mcp.datastore import formulaires as fm
    client, org = banc
    # Les seaux de PRODUCTION : trois réponses à corriger, puis la bonne passe.
    monkeypatch.setattr(fm, "_PAR_ADRESSE", fm._Seau(20, 5))
    monkeypatch.setattr(fm, "_PAR_ADRESSE_FORM", fm._Seau(10, 3))
    ns_id = _tableau(org)
    jeton = _jeton(_creer(client, org, ns_id)["public_url"])
    for _ in range(3):
        assert client.post(f"/f/{jeton}", json={"nom": "", "email": "x"}).status_code == 400
    assert client.post(f"/f/{jeton}", json={"nom": "Ada"}).status_code == 200


# ── 5. l'agent prévenu, l'expiration, la mise à jour, le filtre ─────────────────

def _jobs(org: int) -> list[dict]:
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT payload FROM runner_jobs WHERE org_id = %s ORDER BY id", (org,)).fetchall()]


def test_l_agent_webhook_est_enfile_avec_une_reference_seulement(banc):
    from oto_mcp import db
    client, org = banc
    ns_id = _tableau(org)
    agent = db.create_trigger(org, ADMIN, procedure="p", tz="UTC", model="claude-sonnet-5",
                              tools=["a"], kind="webhook")
    programme = db.create_trigger(org, ADMIN, procedure="p", tz="UTC",
                                  model="claude-sonnet-5", tools=["a"], cron="0 7 * * *")
    r = _op(client, org, op="create", datastore=str(ns_id), title="x", fields=["nom"],
            page=PAGE,
            trigger_id=programme["id"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_trigger", r.text
    avant = len(_jobs(org))
    f = _creer(client, org, ns_id, trigger_id=agent["id"])
    r = client.post(f"/f/{_jeton(f['public_url'])}", json={"nom": "Secret Ada"})
    assert r.status_code == 200, r.text
    jobs = _jobs(org)
    assert len(jobs) == avant + 1
    charge = str(jobs[-1]["payload"])
    assert f"{f['id']}" in charge and str(ns_id) in charge
    assert "Secret Ada" not in charge   # une référence, jamais les réponses
    assert "WITHOUT proof of origin" in charge   # la ligne vient d'un inconnu


def test_un_formulaire_expire_est_ferme(banc):
    client, org = banc
    ns_id = _tableau(org)
    f = _creer(client, org, ns_id)
    jeton = _jeton(f["public_url"])
    r = _op(client, org, op="update", form=f["id"], expires_at="2020-01-01T00:00:00Z")
    assert r.status_code == 200, r.text
    assert (r.json()["form"]["expires_at"] or "").startswith("2020-01-01"), r.text
    g = client.get(f"/f/{jeton}", headers={"Accept": "application/json"})
    assert g.status_code == 410, g.text
    assert client.post(f"/f/{jeton}", json={"nom": "x"}).json()["error"] == "form_closed"


def test_un_lien_de_ligne_expire_est_ferme(banc):
    import psycopg
    from oto_mcp.db import _conn
    client, org = banc
    ns_id = _tableau(org)
    f2 = _creer(client, org, ns_id)
    rid = client.post(f"/api/datastores/{ns_id}/rows", headers=_h(org),
                      json={"nom": "D"}).json()["_id"]
    lien = _op(client, org, op="link", form=f2["id"], row_id=rid).json()["link"]
    with psycopg.connect(_conn._database_url(), autocommit=True) as conn:
        conn.execute("UPDATE datastore_form_links SET expires_at = NOW() - interval '1 minute' "
                     "WHERE id = %s", (lien["id"],))
    assert client.get(f"/f/{_jeton(lien['url'])}").status_code == 410
    assert client.post(f"/f/{_jeton(lien['url'])}", json={"nom": "x"}).status_code == 410


def test_un_lien_de_ligne_reutilisable_accepte_plusieurs_reponses(banc):
    client, org = banc
    ns_id = _tableau(org)
    f = _creer(client, org, ns_id)
    rid = client.post(f"/api/datastores/{ns_id}/rows", headers=_h(org),
                      json={"nom": "D"}).json()["_id"]
    lien = _op(client, org, op="link", form=f["id"], row_id=rid,
               single_use=False).json()["link"]
    jeton = _jeton(lien["url"])
    assert client.post(f"/f/{jeton}", json={"nom": "un", "email": "u@x.fr"}).status_code == 200
    # Un champ facultatif laissé vide ne vide pas la valeur déjà portée.
    assert client.post(f"/f/{jeton}", json={"nom": "deux", "email": ""}).status_code == 200
    lignes = _lignes(ns_id)
    assert [l["data"]["nom"] for l in lignes] == ["deux"]
    assert lignes[0]["data"]["email"] == "u@x.fr"


def test_chaque_reponse_d_un_lien_reutilisable_previent_l_agent(banc):
    from oto_mcp import db
    client, org = banc
    ns_id = _tableau(org)
    agent = db.create_trigger(org, ADMIN, procedure="p", tz="UTC", model="claude-sonnet-5",
                              tools=["a"], kind="webhook")
    f = _creer(client, org, ns_id, trigger_id=agent["id"])
    rid = client.post(f"/api/datastores/{ns_id}/rows", headers=_h(org),
                      json={"nom": "D"}).json()["_id"]
    lien = _op(client, org, op="link", form=f["id"], row_id=rid,
               single_use=False).json()["link"]
    avant = len(_jobs(org))
    for nom in ("un", "deux"):
        assert client.post(f"/f/{_jeton(lien['url'])}", json={"nom": nom}).status_code == 200
    assert len(_jobs(org)) == avant + 2


def test_update_rejuge_les_champs_et_la_page_suit(banc):
    client, org = banc
    ns_id = _tableau(org, {"fields": [
        {"key": "nom", "type": "text"}, {"key": "email", "type": "email"},
        {"key": "source", "type": "text"}, {"key": "score", "type": "number",
                                            "readonly": True}]})
    f = _creer(client, org, ns_id)
    for champs in (["score"], ["inconnue"]):
        r = _op(client, org, op="update", form=f["id"], fields=champs)
        assert r.status_code == 400, r.text
    r = _op(client, org, op="update", form=f["id"], fields=["email"], title="Nouveau")
    assert r.status_code == 200, r.text
    apercu = client.get(f"/f/{_jeton(f['public_url'])}",
                        headers={"Accept": "application/json"}).json()
    assert apercu["title"] == "Nouveau" and [c["key"] for c in apercu["fields"]] == ["email"]
    r = client.post(f"/f/{_jeton(f['public_url'])}", json={"nom": "x"})
    assert r.status_code == 400 and r.json()["error"] == "unknown_field"


def test_list_filtre_par_tableau(banc):
    client, org = banc
    t1, t2 = _tableau(org), _tableau(org)
    f1, f2 = _creer(client, org, t1), _creer(client, org, t2)
    ids = [x["id"] for x in _op(client, org, op="list", datastore=str(t1)).json()["forms"]]
    assert f1["id"] in ids and f2["id"] not in ids



# ── 6. la page libre : exigée, versionnée, relue ; la ligne relue par `prefill` ────

def test_sans_page_pas_de_formulaire(banc):
    client, org = banc
    ns_id = _tableau(org)
    r = _op(client, org, op="create", datastore=str(ns_id), title="x", fields=["nom"])
    assert r.status_code == 400 and "page" in r.json()["detail"], r.text


def test_non_publie_hors_ligne_sans_rien_consommer(banc):
    client, org = banc
    ns_id = _tableau(org)
    rid = client.post(f"/api/datastores/{ns_id}/rows", headers=_h(org),
                      json={"nom": "Dossier"}).json()["_id"]
    f = _creer(client, org, ns_id, publier=False)
    assert f["published"] is False and f["live"] is False and f["draft_rev"] == 1
    assert f["page_rev"] is None and "page" not in f
    lien = _op(client, org, op="link", form=f["id"], row_id=rid).json()["link"]
    for url in (f["public_url"], lien["url"]):
        j = _jeton(url)
        r = client.get(f"/f/{j}")
        assert r.status_code == 404 and PAGE not in r.text
        r = client.get(f"/f/{j}", headers={"Accept": "application/json"})
        assert r.json()["error"] == "form_not_published"
        r = client.post(f"/f/{j}", json={"nom": "x"})
        assert r.status_code == 404 and r.json()["error"] == "form_not_published"
    assert [l["data"]["nom"] for l in _lignes(ns_id)] == ["Dossier"]
    # Publié : le lien de ligne (usage unique) n'a PAS été consommé par les refus.
    r = _op(client, org, op="publish", form=f["id"], expected_rev=1, note="v1")
    assert r.status_code == 200, r.text
    g = r.json()["form"]
    assert g["live"] and g["page_rev"] == 1 and g["version_note"] == "v1"
    assert g["draft_rev"] is None and g["published_at"]
    assert client.post(f"/f/{_jeton(lien['url'])}", json={"nom": "Rempli"}).status_code == 200


def test_brouillon_puis_publication(banc):
    client, org = banc
    ns_id = _tableau(org)
    f = _creer(client, org, ns_id)
    assert f["page_rev"] == 1 and f["draft_rev"] is None
    jeton = _jeton(f["public_url"])
    r = _op(client, org, op="update", form=f["id"], page="<p>Version deux</p>")
    assert r.json()["form"]["draft_rev"] == 2 and r.json()["form"]["page_rev"] == 1
    assert "draft" in r.json()["note"]
    # Le brouillon en attente ne change RIEN en ligne.
    assert "Version deux" not in client.get(f"/f/{jeton}").text
    g = _op(client, org, op="get", form=f["id"]).json()["form"]
    assert g["page"] == PAGE and g["draft_page"] == "<p>Version deux</p>"
    liste = _op(client, org, op="list").json()["forms"][0]
    assert "page" not in liste and "draft_page" not in liste and liste["draft_rev"] == 2
    # Un brouillon changé depuis la lecture : refusé.
    _op(client, org, op="update", form=f["id"], page="<p>Version trois</p>")
    r = _op(client, org, op="publish", form=f["id"], expected_rev=2)
    assert r.status_code == 409 and r.json()["error"] == "draft_conflict"
    assert _op(client, org, op="publish", form=f["id"]).json()["error"] == "missing_rev"
    r = _op(client, org, op="publish", form=f["id"], expected_rev=3)
    assert r.status_code == 200 and r.json()["form"]["page_rev"] == 3
    assert "Version trois" in client.get(f"/f/{jeton}").text
    r = _op(client, org, op="publish", form=f["id"], expected_rev=3)
    assert r.status_code == 409 and r.json()["error"] == "no_draft"
    # Jeter puis réécrire : le numéro ne revient jamais en arrière.
    _op(client, org, op="update", form=f["id"], page="<p>Quatre</p>")
    r = _op(client, org, op="delete_draft", form=f["id"])
    assert r.status_code == 200 and r.json()["form"]["draft_rev"] is None
    assert _op(client, org, op="delete_draft", form=f["id"]).json()["error"] == "no_draft"
    r = _op(client, org, op="update", form=f["id"], page="<p>Cinq</p>")
    assert r.json()["form"]["draft_rev"] == 5
    assert _op(client, org, op="publish", form=f["id"],
               expected_rev=4).json()["error"] == "draft_conflict"
    assert "Version trois" in client.get(f"/f/{jeton}").text


def test_prefill_ne_rend_que_les_champs_de_sa_ligne(banc):
    client, org = banc
    ns_id = _tableau(org)
    rid = client.post(f"/api/datastores/{ns_id}/rows", headers=_h(org),
                      json={"nom": "Dossier", "email": "d@x.fr", "statut": "secret",
                            "source": "interne"}).json()["_id"]
    sans = _creer(client, org, ns_id)
    lien = _op(client, org, op="link", form=sans["id"], row_id=rid).json()["link"]
    j = client.get(f"/f/{_jeton(lien['url'])}", headers={"Accept": "application/json"})
    assert j.json()["values"] is None
    avec = _creer(client, org, ns_id, prefill=True)
    lien = _op(client, org, op="link", form=avec["id"], row_id=rid).json()["link"]
    j = client.get(f"/f/{_jeton(lien['url'])}", headers={"Accept": "application/json"})
    assert j.json()["values"] == {"nom": "Dossier", "email": "d@x.fr"}
    # Le lien PUBLIC ne relit jamais rien, même avec `prefill`.
    j = client.get(f"/f/{_jeton(avec['public_url'])}", headers={"Accept": "application/json"})
    assert j.json()["values"] is None


def test_un_lien_echu_redemande_dit_que_le_meme_lien_est_rouvert(banc):
    from oto_mcp.db._conn import _connect
    client, org = banc
    f = _creer(client, org, _tableau(org))
    assert _op(client, org, op="link", form=f["id"]).json().get("note") is None
    with _connect() as conn:
        conn.execute("UPDATE datastore_form_links SET expires_at = now() - interval '1 day' "
                     "WHERE form_id = %s", (f["id"],))
    corps = _op(client, org, op="link", form=f["id"]).json()
    assert corps["link"]["url"] == f["public_url"]
    assert "SAME address" in corps["note"] and "reopened" in corps["note"]
