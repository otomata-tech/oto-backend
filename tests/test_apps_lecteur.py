"""`oto.me()` : QUI ouvre une app (action `viewer`, manifeste `viewer: true`).

Pour l'affichage seul : l'adresse est celle que `$email` compare (vérifiée, sinon None),
le rôle celui que le serveur applique, et jamais rien de l'org ni de qui prête son accès.
Base remplacée par des dictionnaires : on vérifie le jugement.
"""
from types import SimpleNamespace

import pytest

from oto_mcp import db, ownership
from oto_mcp.api import base
from oto_mcp.capabilities import apps_appel as C
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.capabilities.apps_manifeste import forme

LECTEUR, EDITEUR, AUTEUR = "lecteur", "editeur", "auteur"
ORG = 42
MANIFEST = {"tables": {}, "agents": {}, "files": False, "viewer": True,
            "roles": {"admin": {"label": "Direction"}, "rep": {"label": "Commercial"}},
            "default_role": "rep"}
APP = {"id": 5, "owner_type": "user", "owner_id": AUTEUR, "context_org_id": ORG,
       "title": "CRM", "updated_by": AUTEUR, "archived_at": None}
USERS = {LECTEUR: {"sub": LECTEUR, "email": "ana@example.com", "name": " Ana Lima "},
         EDITEUR: {"sub": EDITEUR, "email": "eve@example.org", "name": None}}


@pytest.fixture
def s(monkeypatch):
    rec = {"manifest": MANIFEST, "verifie": True, "partages": []}

    def acces(sub, t, rid, want="read"):
        return sub == EDITEUR or (sub == LECTEUR and want == "read")

    monkeypatch.setattr(ownership, "can_access", acces)
    monkeypatch.setattr(ownership, "accessor_scope", lambda sub: SimpleNamespace(
        principal_pairs=lambda: [("user", sub)]))
    monkeypatch.setattr(db.apps, "get_for_call",
                        lambda i: dict(APP, manifest=rec["manifest"]) if i == 5 else None)
    monkeypatch.setattr(db.apps, "app_shares_of", lambda rid, principaux: rec["partages"])
    monkeypatch.setattr(C, "org_de_l_app", lambda app: ORG)
    monkeypatch.setattr(db, "get_user", lambda sub: USERS.get(sub))
    monkeypatch.setattr(db, "emails_by_subs",
                        lambda subs: {x: USERS[x]["email"] for x in subs if x in USERS})
    monkeypatch.setattr(base, "email_verifie_de", lambda sub: rec["verifie"])
    return rec


def moi(sub=LECTEUR, **kw):
    return C._call(ResolvedCtx(sub=sub, org_id=ORG, channel="rest"),
                   C.AppCallInput(app_id=5, action="viewer", **kw))["viewer"]


def test_le_lecteur_lit_son_adresse_son_nom_et_son_role(s):
    assert moi() == {"email": "ana@example.com", "name": "Ana Lima", "role": "rep",
                     "role_label": "Commercial", "editor": False}


def test_le_role_du_partage(s):
    s["partages"] = [{"principal_type": "user", "principal_id": LECTEUR, "app_role": "admin",
                      "app_scope": None}]
    v = moi()
    assert (v["role"], v["role_label"], v["editor"]) == ("admin", "Direction", False)


def test_adresse_non_verifiee_rien(s):
    """Comme `$email` : sans adresse vérifiée, aucune — la page ne l'affiche pas."""
    s["verifie"] = None
    assert moi()["email"] is None


def test_l_editeur_n_a_pas_de_role_et_le_dit(s):
    v = moi(EDITEUR)
    assert (v["role"], v["editor"], v["name"]) == (None, True, None)
    assert v["email"] == "eve@example.org"


def test_voir_en_tant_que_rend_le_role_essaye(s):
    v = moi(EDITEUR, as_role="admin")
    assert (v["role"], v["role_label"], v["editor"]) == ("admin", "Direction", False)
    assert v["email"] == "eve@example.org"


def test_rien_de_l_org(s):
    """Ni org, ni membres, ni partages, ni qui prête : la personne seule."""
    assert set(moi()) == {"email", "name", "role", "role_label", "editor"}


def test_sans_viewer_au_manifeste_refuse(s):
    s["manifest"] = {**MANIFEST, "viewer": False}
    with pytest.raises(AuthzDenied) as e:
        moi()
    assert e.value.code == "viewer_not_allowed"


def test_pas_dans_un_lot(s):
    """Une lecture de tableau seulement : `viewer` y est refusé dans SA réponse."""
    out = C._call(ResolvedCtx(sub=LECTEUR, org_id=ORG, channel="rest"), C.AppCallInput(
        app_id=5, action="batch", reads=[{"id": "a", "action": "viewer"}]))
    r = next(x for x in out["results"] if x.get("id") == "a")
    assert r["ok"] is False and r["code"] == "batch_reads_only" and "viewer" not in r


def test_forme_du_manifeste():
    clean, problems = forme({"tables": {}, "viewer": True})
    assert problems == [] and clean["viewer"] is True
    clean, problems = forme({"tables": {}})
    assert problems == [] and "viewer" not in clean
    _, problems = forme({"tables": {}, "viewer": "yes"})
    assert any("`viewer`" in p for p in problems)
