"""Les fichiers JOINTS à une ligne de tableau (`files: true` sur un tableau du manifeste).

Ils appartiennent à la ligne, pas au lecteur qui les a déposés : quiconque VOIT la ligne
par l'app les liste et les télécharge (View compris), qui peut l'ÉCRIRE les joint et les
retire (Use + consentement). Le périmètre de lignes du lecteur borne tout : une ligne
hors de son périmètre et une ligne absente rendent le même 404. Aucune rétention : la
purge ne retire que les fichiers d'une ligne supprimée, après un délai de grâce.
Stockage, base et store remplacés par des dictionnaires : on vérifie le jugement.
"""
import json
from types import SimpleNamespace

import pytest
from _seau_versionne import FauxS3Versionne

from oto_mcp import client_trace, db, geste, maintenance, media_store, ownership
from oto_mcp.capabilities import apps_appel as C
from oto_mcp.capabilities import apps_manifeste, apps_roles
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.capabilities.datastore import rows as R

LECTEUR, AUTRE, AUTEUR = "lecteur", "collegue", "auteur"
ORG = 42
_VRAI_RETRAIT = media_store.supprimer_toutes_versions
CTX = ResolvedCtx(sub=LECTEUR, org_id=ORG, channel="rest")
AUTRE_CTX = ResolvedCtx(sub=AUTRE, org_id=ORG, channel="rest")
PDF = b"%PDF-1.7\n" + b"x" * 200
ANNONCE = {"name": "mandat.pdf", "size": len(PDF), "media_type": "application/pdf"}
MANIFEST = {"tables": {"dossiers": {"table": "12", "fields": ["name", "owner"], "set": {},
                                    "add": [], "files": True},
                       "leads": {"table": "13", "fields": ["name"], "set": {}, "add": []}},
            "agents": {}, "files": False}
APP = {"id": 5, "owner_type": "user", "owner_id": AUTEUR, "context_org_id": ORG,
       "title": "Dossiers", "updated_by": AUTEUR, "archived_at": None}
LIGNES = {"12": [{"_id": "d1", "owner": "lecteur@x.fr"}, {"_id": "d2", "owner": "autre@x.fr"}],
          "13": [{"_id": "l1"}]}


@pytest.fixture(autouse=True)
def hote():
    jeton = client_trace.set_current(ip=None, user_agent=None, origin="https://manage.oto.cx",
                                     fetch_dest="empty")
    with geste.portee(geste.CONSOLE, LECTEUR):
        yield
    client_trace.reset(jeton)


def _filtre(rows, clauses):
    for c in clauses:
        if c["op"] == "eq":
            rows = [r for r in rows if str(r.get(c["field"])) == str(c["value"])]
        elif c["op"] == "in":
            rows = [r for r in rows if r.get(c["field"]) in c["value"]]
    return rows


@pytest.fixture
def s(monkeypatch):
    rec = {"consents": {}, "files": {}, "objects": {}, "deleted": [], "manifest": MANIFEST,
           "scope": {}, "use": {LECTEUR, AUTRE}, "ecrit": {LECTEUR, AUTRE, AUTEUR}}

    def can_access(sub, rtype, rid, want="read"):
        if rtype == "app":
            return want == "read" and sub in (LECTEUR, AUTRE)
        return want == "read" or sub in rec["ecrit"]

    monkeypatch.setattr(ownership, "can_access", can_access)
    monkeypatch.setattr(ownership, "can_govern", lambda *a, **k: False)
    monkeypatch.setattr(ownership, "has_role_grant",
                        lambda sub, rtype, rid, roles: sub in rec["use"] and "contributor" in roles)
    monkeypatch.setattr(db.apps, "get_for_call",
                        lambda i: dict(APP, manifest=rec["manifest"]) if i == 5 else None)
    monkeypatch.setattr(db.apps, "app_shares_of", lambda rid, principaux: [])
    monkeypatch.setattr(ownership, "accessor_scope", lambda sub: SimpleNamespace(
        principal_pairs=lambda: [("user", sub)]))
    monkeypatch.setattr(C, "org_de_l_app", lambda app: ORG)
    monkeypatch.setattr(C, "tableau_de_l_org", lambda ns, org: True)
    # Le périmètre de lignes du lecteur : posé par le test (`rec["scope"][sub]`).
    monkeypatch.setattr(apps_roles, "lignes_du_lecteur",
                        lambda manifest, role, portees, email: dict(rec["scope"].get(rec["qui"], {})))
    orig_au_role = C._au_role

    def au_role(sub, app, as_role):
        rec["qui"] = sub
        return orig_au_role(sub, app, as_role)
    monkeypatch.setattr(C, "_au_role", au_role)

    def list_rows(ctx, inp):
        rows = _filtre(LIGNES.get(str(inp.datastore), []), json.loads(inp.filters or "[]"))
        return {"rows": rows[: inp.limit], "total": len(rows)}
    monkeypatch.setattr(R, "_list_rows", list_rows)

    def issue(app_id, sub, action, fp, h, ttl):
        rec["consents"][h] = (app_id, sub, action, fp, False)

    def burn(app_id, sub, action, fp, h, geste_id):
        c = rec["consents"].get(h)
        if not c or c[4] or c[:4] != (app_id, sub, action, fp):
            return None
        rec["consents"][h] = (*c[:4], True)
        return 1
    monkeypatch.setattr(db.apps, "consent_issue", issue)
    monkeypatch.setattr(db.apps, "consent_burn", burn)

    def upload_object(prefix, owner, data, ct, name, *, max_bytes=None, propre_au_depot=False,
                      avant=None):
        key = f"{prefix}/{owner}/{len(rec['objects'])}/{name}"
        if avant is not None:
            avant(key)
        if rec.get("depot_refuse"):
            raise media_store.MediaError(500, "upload_failed", "panne")
        rec["objects"][key] = data
        return key

    def retirer(key):
        if rec.get("retrait_refuse"):
            raise media_store.MediaError(500, "delete_failed", "AccessDenied")
        rec["deleted"].append(key)
        return int(rec["objects"].pop(key, None) is not None)
    monkeypatch.setattr(media_store, "upload_object", upload_object)
    monkeypatch.setattr(media_store, "supprimer_toutes_versions", retirer)
    monkeypatch.setattr(media_store, "presign_get",
                        lambda key, expiry, download_as: f"https://signe/{key}?dl={download_as}")

    def row_file_reserve(ns, row_id, org_id, app_id, by, key, name, mt, size, origin="upload", *,
                         max_row_files, max_table_bytes):
        du_tableau = [f for f in rec["files"].values() if f["ns_id"] == ns]
        if len([f for f in du_tableau if f["row_id"] == row_id]) + 1 > max_row_files:
            raise db.apps.StorageFull("row")
        if sum(f["size"] for f in du_tableau) + size > max_table_bytes:
            raise db.apps.StorageFull("table")
        i = max(rec["files"], default=0) + 1
        rec["files"][i] = {"id": i, "ns_id": ns, "row_id": row_id, "org_id": org_id, "app_id": app_id,
                           "uploaded_by": by, "s3_key": key, "name": name, "media_type": mt,
                           "size": size, "origin": origin, "created_at": "t", "pret": False}
        return rec["files"][i]
    monkeypatch.setattr(db.apps, "row_file_reserve", row_file_reserve)
    monkeypatch.setattr(db.apps, "row_file_ready",
                        lambda i: rec["files"][i].update(pret=True) or rec["files"][i])
    # Le dépôt dans l'app (sans ligne) : ses plafonds par lecteur, vides ici.
    monkeypatch.setattr(db.apps, "bytes_of", lambda a, sub: 0)
    monkeypatch.setattr(db.apps, "bytes_of_viewer", lambda sub: 0)
    monkeypatch.setattr(db.apps, "row_files_count", lambda ns, row_id: len(
        [f for f in rec["files"].values() if f["ns_id"] == ns and f["row_id"] == row_id]))
    monkeypatch.setattr(db.apps, "row_files_bytes", lambda ns: sum(
        f["size"] for f in rec["files"].values() if f["ns_id"] == ns))
    monkeypatch.setattr(db.apps, "row_files_of", lambda ns, row_id, limit: [
        f for f in reversed(list(rec["files"].values()))
        if f["ns_id"] == ns and f["row_id"] == row_id and f["pret"]][:limit])
    monkeypatch.setattr(db.apps, "row_file_of", lambda ns, row_id, i: (
        f if (f := rec["files"].get(i)) and f["ns_id"] == ns and f["row_id"] == row_id
        and f["pret"] else None))
    monkeypatch.setattr(db.apps, "delete_row_files", lambda ids: len(
        [rec["files"].pop(i) for i in list(ids) if i in rec["files"]]))
    monkeypatch.setattr(db.apps, "row_file_forget", lambda i, by: rec["files"].pop(i))
    monkeypatch.setattr(db.apps, "row_file_traced", lambda ns: rec.get("trace", True))
    return rec


def refus(fn, *a, **kw) -> AuthzDenied:
    with pytest.raises(AuthzDenied) as e:
        fn(*a, **kw)
    return e.value


def consentir(ctx=CTX, **kw) -> str:
    return C._consent(ctx, C.AppCallInput(app_id=5, **kw))["consent"]


def joindre(row="d1", table="dossiers", ctx=CTX, data=PDF):
    jeton = consentir(ctx, action="upload_file", table=table, row_id=row, file=ANNONCE)
    return C.deposer(ctx, 5, jeton, ANNONCE["name"], "application/pdf", data,
                     table=table, row_id=row)


def lister(row="d1", ctx=CTX, table="dossiers"):
    return C._call(ctx, C.AppCallInput(app_id=5, action="list_files", table=table, row_id=row))


# ── Le manifeste ────────────────────────────────────────────────────────────────

def test_le_manifeste_declare_files_par_tableau():
    clean, problems = apps_manifeste.forme({"tables": {"a": {"table": 12, "files": True},
                                                       "b": {"table": 13}}})
    assert not problems
    assert clean["tables"]["a"]["files"] is True
    # Non déclaré : le manifeste normalisé ne change pas.
    assert "files" not in clean["tables"]["b"]
    _, problems = apps_manifeste.forme({"tables": {"a": {"table": 12, "files": "yes"}}})
    assert any("files must be true or false" in p for p in problems)


def test_un_role_retire_les_fichiers_d_un_tableau_jamais_ne_les_ajoute():
    t = {"table": "12", "fields": None, "set": {}, "add": [], "files": True}
    problems: list = []
    assert apps_roles._table_du_role("roles.r.tables.a", {"files": False}, t, problems) == {"files": False}
    assert not problems
    apps_roles._table_du_role("roles.r.tables.a", {"files": True}, {**t, "files": False}, problems)
    assert any("keeps no files" in p for p in problems)
    m = apps_roles.resserrer({"tables": {"a": t}, "roles": {"r": {"tables": {"a": {"files": False}}}}}, "r")
    assert m["tables"]["a"]["files"] is False


@pytest.mark.parametrize("spec, joint", [
    (True, True), ({"set": {}}, False), ({"set": {}, "files": True}, True),
    ({"files": False}, False)])
def test_un_role_joint_s_il_ecrit_deja_ou_s_il_le_dit(spec, joint):
    t = {"table": "12", "fields": None, "set": {"s": ["a"]}, "add": [], "files": True}
    clean, problems = apps_manifeste.forme({
        "tables": {"a": t}, "default_role": "r", "roles": {"r": {"tables": {"a": spec}}}})
    assert not problems
    assert apps_roles.joint(apps_roles.resserrer(clean, "r")["tables"]["a"]) is joint
    # Sans rôle — un éditeur de l'app — le manifeste entier.
    assert apps_roles.joint(apps_roles.resserrer(clean, None)["tables"]["a"]) is True


# ── Joindre, lister, télécharger ───────────────────────────────────────────────

def test_joindre_un_fichier_a_une_ligne(s):
    f = joindre()["file"]
    assert (f["name"], f["table"], f["row_id"], f["mine"]) == ("mandat.pdf", "dossiers", "d1", True)
    assert s["files"][f["id"]]["ns_id"] == 12 and s["files"][f["id"]]["uploaded_by"] == LECTEUR
    assert list(s["objects"])[0].startswith("app-files/5/")


def test_le_fichier_est_a_la_ligne_pas_au_lecteur(s):
    """Un collègue qui voit la même ligne voit le fichier, sans l'identité du déposant."""
    joindre()
    vu = lister(ctx=AUTRE_CTX)["files"]
    assert [f["name"] for f in vu] == ["mandat.pdf"]
    assert vu[0]["mine"] is False and "uploaded_by" not in vu[0] and "sub" not in vu[0]
    assert lister(row="d2")["files"] == []


def test_un_lien_de_telechargement_court(s):
    fid = joindre()["file"]["id"]
    out = C._call(AUTRE_CTX, C.AppCallInput(app_id=5, action="file_url", table="dossiers",
                                            row_id="d1", file_id=fid))
    assert out["expires_in"] == C.FILE_URL_TTL and "dl=mandat.pdf" in out["url"]
    e = refus(C._call, CTX, C.AppCallInput(app_id=5, action="file_url", table="dossiers",
                                           row_id="d2", file_id=fid))
    assert (e.status, e.code) == (404, "unknown_file")


def test_view_seul_lit_mais_ne_joint_pas(s):
    joindre()
    s["use"] = {LECTEUR}
    assert [f["name"] for f in lister(ctx=AUTRE_CTX)["files"]] == ["mandat.pdf"]
    e = refus(consentir, AUTRE_CTX, action="upload_file", table="dossiers", row_id="d1", file=ANNONCE)
    assert e.code == "app_view_only"


def test_joindre_exige_d_ecrire_le_tableau(s):
    s["ecrit"] = {AUTEUR}
    e = refus(consentir, action="upload_file", table="dossiers", row_id="d1", file=ANNONCE)
    assert e.code == "app_author_not_lending"


def test_un_tableau_sans_files_ne_garde_rien(s):
    assert refus(lister, table="leads", row="l1").code == "files_not_allowed"
    e = refus(consentir, action="upload_file", table="leads", row_id="l1", file=ANNONCE)
    assert e.code == "files_not_allowed"


def test_une_ligne_absente_404(s):
    e = refus(lister, row="nope")
    assert (e.status, e.code) == (404, "row_not_found")
    e = refus(consentir, action="upload_file", table="dossiers", row_id="nope", file=ANNONCE)
    assert (e.status, e.code) == (404, "row_not_found")


def test_une_ligne_se_nomme_avec_son_tableau(s):
    for kw in ({"row_id": "d1"}, {"table": "dossiers"}):
        e = refus(C._call, CTX, C.AppCallInput(app_id=5, action="list_files", **kw))
        assert (e.status, e.code) == (400, "missing_row_id")
        e = refus(C.deposer, CTX, 5, None, "mandat.pdf", "application/pdf", PDF, **kw)
        assert (e.status, e.code) == (400, "missing_row_id")


def test_le_perimetre_de_lignes_borne_les_fichiers(s):
    """Une ligne hors du périmètre du lecteur : le même 404 qu'une ligne absente — pour
    la liste, le lien (même avec un `file_id` valide) et le dépôt."""
    fid = joindre(row="d2", ctx=AUTRE_CTX)["file"]["id"]
    s["scope"][LECTEUR] = {"12": {"owner": {"in": ["lecteur@x.fr"], "pose": "lecteur@x.fr"}}}
    assert refus(lister, row="d2").code == "row_not_found"
    e = refus(C._call, CTX, C.AppCallInput(app_id=5, action="file_url", table="dossiers",
                                           row_id="d2", file_id=fid))
    assert (e.status, e.code) == (404, "row_not_found")
    assert refus(consentir, action="upload_file", table="dossiers", row_id="d2",
                 file=ANNONCE).code == "row_not_found"
    assert joindre(row="d1")["file"]["row_id"] == "d1"


def test_le_jeton_vaut_pour_cette_ligne_seulement(s):
    jeton = consentir(action="upload_file", table="dossiers", row_id="d1", file=ANNONCE)
    e = refus(C.deposer, CTX, 5, jeton, "mandat.pdf", "application/pdf", PDF,
              table="dossiers", row_id="d2")
    assert e.code == "consent_invalid"
    # Ni pour un dépôt dans l'app (sans ligne).
    s["manifest"] = {**MANIFEST, "files": True}
    assert refus(C.deposer, CTX, 5, jeton, "mandat.pdf", "application/pdf", PDF).code == "consent_invalid"
    assert s["files"] == {}


def test_le_type_et_la_taille_comme_un_depot(s):
    e = refus(consentir, action="upload_file", table="dossiers", row_id="d1",
              file={**ANNONCE, "size": C.MAX_FILE_BYTES + 1})
    assert e.code == "file_too_large"
    jeton = consentir(action="upload_file", table="dossiers", row_id="d1",
                      file={"name": "x.pdf", "size": 54, "media_type": "application/pdf"})
    e = refus(C.deposer, CTX, 5, jeton, "x.pdf", "application/pdf", b"MZ\x90\x00" + b"x" * 50,
              table="dossiers", row_id="d1")
    assert e.code == "file_type"


def test_plafonds_par_ligne_et_par_tableau(s, monkeypatch):
    monkeypatch.setattr(C, "MAX_ROW_FILES", 1)
    joindre()
    e = refus(consentir, action="upload_file", table="dossiers", row_id="d1", file=ANNONCE)
    assert (e.status, e.code) == (413, "row_files_full")
    monkeypatch.setattr(C, "MAX_ROW_FILES", 10)
    monkeypatch.setattr(C, "MAX_ROW_FILES_BYTES_PER_TABLE", len(PDF) + 10)
    e = refus(consentir, action="upload_file", table="dossiers", row_id="d2", file=ANNONCE)
    assert (e.status, e.code) == (413, "table_storage_full")


def test_le_plafond_tenu_a_l_insertion_n_ecrit_aucun_objet(s, monkeypatch):
    jeton = consentir(action="upload_file", table="dossiers", row_id="d1", file=ANNONCE)
    monkeypatch.setattr(C, "MAX_ROW_FILES", 0)
    monkeypatch.setattr(C, "_place_sur_la_ligne", lambda ns, row_id, size: None)
    e = refus(C.deposer, CTX, 5, jeton, "mandat.pdf", "application/pdf", PDF,
              table="dossiers", row_id="d1")
    assert e.code == "row_files_full"
    assert s["objects"] == {} and s["files"] == {}


def test_un_depot_que_le_stockage_refuse_rend_sa_place(s):
    jeton = consentir(action="upload_file", table="dossiers", row_id="d1", file=ANNONCE)
    s["depot_refuse"] = True
    e = refus(C.deposer, CTX, 5, jeton, "mandat.pdf", "application/pdf", PDF,
              table="dossiers", row_id="d1")
    assert e.code == "upload_failed"
    assert s["files"] == {} and lister()["files"] == []


def test_un_depot_abandonne_garde_sa_cle_si_l_objet_ne_part_pas(s):
    """Écriture en erreur ET retrait refusé : la clé reste en base, sans être servie."""
    jeton = consentir(action="upload_file", table="dossiers", row_id="d1", file=ANNONCE)
    s["depot_refuse"] = s["retrait_refuse"] = True
    assert refus(C.deposer, CTX, 5, jeton, "mandat.pdf", "application/pdf", PDF,
                 table="dossiers", row_id="d1").code == "upload_failed"
    (f,) = s["files"].values()
    assert f["s3_key"].startswith("app-files/5/") and lister()["files"] == []


# ── Retirer ─────────────────────────────────────────────────────────────────────

def supprimer(fid, row="d1", ctx=CTX, jeton=None):
    kw = {"action": "delete_file", "table": "dossiers", "row_id": row, "file_id": fid}
    jeton = jeton or consentir(ctx, **kw)
    return C._call(ctx, C.AppCallInput(app_id=5, consent=jeton, **kw))


def test_retirer_un_fichier_est_un_geste(s):
    fid = joindre()["file"]["id"]
    e = refus(C._call, CTX, C.AppCallInput(app_id=5, action="delete_file", table="dossiers",
                                           row_id="d1", file_id=fid))
    assert e.code == "consent_required"
    resume = C._consent(CTX, C.AppCallInput(app_id=5, action="delete_file", table="dossiers",
                                            row_id="d1", file_id=fid))["summary"]
    assert "mandat.pdf" in resume["text"] and resume["action"] == "delete_file"
    # Obligatoire avant l'accord : la durée dite est celle de la purge.
    assert resume["text"].endswith(
        " This deletion is recorded under your name for 12 months. "
        "The organization's administrators can view it.")
    assert db.apps.SUPPRESSIONS_MOIS == 12
    # Un tableau sans aucune org ne garde pas de trace : rien à annoncer.
    s["trace"] = False
    muet = C._consent(CTX, C.AppCallInput(app_id=5, action="delete_file", table="dossiers",
                                          row_id="d1", file_id=fid))["summary"]["text"]
    assert "recorded" not in muet and "administrators" not in muet and muet.endswith(".")
    # Un collègue qui écrit la ligne peut retirer ce que le lecteur a déposé.
    out = supprimer(fid, ctx=AUTRE_CTX)
    assert out["files"][0]["id"] == fid
    assert s["files"] == {} and s["objects"] == {}


def test_un_retrait_refuse_par_le_stockage_ne_s_annonce_pas(s):
    """Le stockage refuse : l'appel échoue et le dit, le fichier reste joint, sa clé en
    base ; le même geste aboutit une fois le refus levé."""
    fid = joindre()["file"]["id"]
    s["retrait_refuse"] = True
    e = refus(supprimer, fid)
    assert (e.status, e.code) == (503, "file_not_deleted")
    assert "was not deleted" in str(e.message) and "still attached" in str(e.message)
    assert [f["id"] for f in lister()["files"]] == [fid] and s["files"][fid]["s3_key"] in s["objects"]
    s["retrait_refuse"] = False
    assert supprimer(fid)["files"][0]["id"] == fid
    assert s["files"] == {} and s["objects"] == {}


def test_un_retrait_ne_laisse_aucune_version(s, monkeypatch):
    """Contre un seau versionné : refus par version, rien n'est annoncé ; accordé, il ne
    reste ni version ni marqueur."""
    faux = FauxS3Versionne("Enabled")
    monkeypatch.setattr(media_store, "supprimer_toutes_versions", _VRAI_RETRAIT)
    monkeypatch.setattr(media_store, "_get_client", lambda: faux)
    monkeypatch.setattr(media_store, "_bucket", lambda: "seau")
    fid = joindre()["file"]["id"]
    cle = s["files"][fid]["s3_key"]
    faux.poser(cle, b"v1")
    faux.poser(cle, b"v2")
    faux.refus["DeleteObjectVersion"] = 1
    assert refus(supprimer, fid).code == "file_not_deleted"
    assert fid in s["files"] and faux.versions[cle]
    supprimer(fid)
    assert s["files"] == {} and cle not in faux.versions


def test_une_instance_qui_ne_retire_pas_le_dit_avant_le_consentement(s, monkeypatch):
    fid = joindre()["file"]["id"]
    assert (lister()["can_attach"], lister()["can_delete"]) == (True, True)
    monkeypatch.setenv("OTO_APPS_ROW_FILES_DELETE", "0")
    assert (lister()["can_attach"], lister()["can_delete"]) == (True, False)
    e = refus(consentir, action="delete_file", table="dossiers", row_id="d1", file_id=fid)
    assert (e.status, e.code) == (403, "file_delete_unavailable")
    assert fid in s["files"] and joindre()["file"]["id"] != fid


def test_un_objet_deja_absent_laisse_partir_la_ligne(s):
    fid = joindre()["file"]["id"]
    s["objects"].clear()
    assert supprimer(fid)["files"][0]["id"] == fid and s["files"] == {}


def test_le_jeton_d_un_retrait_vaut_pour_ce_fichier_seulement(s):
    a = joindre()["file"]["id"]
    b = joindre()["file"]["id"]
    jeton = consentir(action="delete_file", table="dossiers", row_id="d1", file_id=a)
    assert refus(supprimer, b, jeton=jeton).code == "consent_invalid"
    assert set(s["files"]) == {a, b}


def test_retirer_exige_d_ecrire(s):
    fid = joindre()["file"]["id"]
    s["ecrit"] = {AUTEUR}
    assert refus(supprimer, fid).code == "app_author_not_lending"
    s["ecrit"] = {LECTEUR, AUTEUR}
    s["use"] = set()
    assert refus(supprimer, fid).code == "app_view_only"
    assert fid in s["files"]


def test_retirer_hors_perimetre_404(s):
    fid = joindre(row="d2", ctx=AUTRE_CTX)["file"]["id"]
    s["scope"][LECTEUR] = {"12": {"owner": {"in": ["lecteur@x.fr"], "pose": "lecteur@x.fr"}}}
    assert refus(supprimer, fid, row="d2").code == "row_not_found"
    assert refus(supprimer, fid, row="d1").code == "unknown_file"


# ── La purge ────────────────────────────────────────────────────────────────────

def test_la_purge_ne_retire_que_les_orphelins_apres_la_grace(monkeypatch):
    """Un fichier dont la ligne existe ne part jamais ; un orphelin part après
    `APP_ROW_FILES_GRACE_JOURS`, l'objet d'abord. La purge des 30 jours ne les lit pas."""
    vus = {}

    def orphelins(days, limit):
        vus["days"] = days
        return [{"id": 6, "s3_key": "app-files/5/refuse"}, {"id": 7, "s3_key": "app-files/5/k"}]
    monkeypatch.setattr(db.apps, "mark_orphan_row_files", lambda: (2, 1))
    monkeypatch.setattr(db.apps, "purgeable_row_files", orphelins)
    retires, oublies = [], []

    def retirer(cle):
        if cle.endswith("refuse"):
            raise media_store.MediaError(500, "delete_failed", "AccessDenied")
        retires.append(cle)
    monkeypatch.setattr(media_store, "supprimer_toutes_versions", retirer)
    monkeypatch.setattr(db.apps, "delete_row_files",
                        lambda ids: oublies.extend(ids) or len(oublies))
    monkeypatch.setattr(db.apps, "purge_row_file_deletions", lambda: 4)
    out = maintenance.app_row_files()
    assert vus["days"] == maintenance.APP_ROW_FILES_GRACE_JOURS == 30
    assert out == {"grace_days": 30, "marked": 2, "unmarked": 1, "purged": 1, "refused": 1,
                   "deletions_purged": 4}
    # Un refus n'arrête pas les autres, et garde sa ligne : elle porte la clé.
    assert retires == ["app-files/5/k"] and oublies == [7]
    assert "app-row-files" in maintenance._ALL
    # La purge des fichiers d'app (30 jours) ne lit que `app_files`.
    assert "app_row_files" not in db.apps._PURGEABLE


def test_le_sql_de_purge_exige_une_ligne_disparue():
    assert "NOT EXISTS (SELECT 1 FROM datastore_rows" in db.apps._SANS_LIGNE
    assert "ns_id IS NULL" in db.apps._SANS_LIGNE
