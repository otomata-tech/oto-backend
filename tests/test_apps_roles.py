"""Les rôles d'une app (`capabilities/apps_roles.py`), sans base : leur forme jugée contre
le manifeste, et le manifeste qu'un rôle laisse — il ne fait que retirer."""
from __future__ import annotations

from oto_mcp.capabilities import apps_roles as R
from oto_mcp.capabilities.apps_manifeste import forme

BASE = {
    "tables": {
        "fiches": {"table": "12", "fields": ["name", "status", "notes", "partner"],
                   "set": {"status": ["open", "won", "lost"]}, "add": ["name", "notes"]},
        "stats": {"table": "13"},
    },
    "agents": {"enrich": {"id": 7, "run": True, "input": True}},
    "files": True,
}


def _m(roles, default="user", **extra):
    return {**BASE, "roles": roles, "default_role": default, **extra}


def test_sans_roles_rien_ne_change():
    clean, problems = forme(BASE)
    assert problems == []
    assert "roles" not in clean
    assert R.resserrer(clean, None) == clean


def test_un_role_ne_peut_rien_ouvrir_que_le_manifeste_n_ouvre():
    _, problems = forme({**_m({"user": {"files": True}}), "files": False})
    assert any("takes no files" in p for p in problems)
    _, problems = forme(_m({"user": {
        "tables": {"fiches": {"fields": ["name", "secret"], "set": {"status": ["archived"],
                                                                  "name": ["x"]},
                              "add": ["partner"]},
                   "ailleurs": True},
        "agents": {"autre": True},
    }}))
    texte = "\n".join(problems)
    for attendu in ("not declared by the app: secret", "values the app can't set: archived",
                    "set.name: the app can't set", "can't fill: partner",
                    "tables.ailleurs: the app declares no such table",
                    "agents.autre: the app declares no such agent"):
        assert attendu in texte, attendu


def test_default_role_est_obligatoire_et_doit_exister():
    _, problems = forme({**BASE, "roles": {"user": {}}})
    assert any("default_role" in p for p in problems)
    _, problems = forme(_m({"user": {}}, default="admin"))
    assert any("default_role" in p for p in problems)
    _, problems = forme({**BASE, "default_role": "user"})
    assert any("needs `roles`" in p for p in problems)


def test_le_manifeste_resserre():
    clean, problems = forme(_m({
        "admin": {"label": "Admin", "sections": ["pipeline", "settings"]},
        "user": {"label": "Utilisateur",
                 "tables": {"fiches": {"fields": ["name", "status"], "set": {"status": ["won"]},
                                       "add": []}},
                 "agents": {"enrich": {"run": False}}, "files": False,
                 "sections": ["pipeline"]},
    }))
    assert problems == []
    admin = R.resserrer(clean, "admin")
    assert admin["tables"] == clean["tables"] and admin["files"] is True
    assert "roles" not in admin and "default_role" not in admin
    user = R.resserrer(clean, "user")
    assert set(user["tables"]) == {"fiches"}           # `stats` n'est pas ouvert
    f = user["tables"]["fiches"]
    assert f["table"] == "12" and f["fields"] == ["name", "status"]
    assert f["set"] == {"status": ["won"]} and f["add"] == []
    assert user["agents"]["enrich"] == {"id": 7, "run": False, "input": False}
    assert user["files"] is False
    assert R.acces(clean, "user") == {"role": "user", "role_label": "Utilisateur",
                                      "sections": ["pipeline"]}
    assert R.acces(clean, None)["sections"] is None


def test_une_cle_absente_herite_du_manifeste():
    clean, _ = forme(_m({"user": {"tables": {"fiches": True}}}))
    user = R.resserrer(clean, "user")
    assert user["tables"]["fiches"] == clean["tables"]["fiches"]
    assert user["agents"] == clean["agents"] and user["files"] is True


def test_un_role_inconnu_ne_resserre_rien_mais_n_est_jamais_choisi():
    """`resserrer` d'un rôle absent rend le manifeste entier : c'est pourquoi
    `role_du_lecteur` ne rend QUE des rôles déclarés, et `default_role` sinon."""
    clean, _ = forme(_m({"user": {"tables": {}}}))
    assert R.resserrer(clean, "user")["tables"] == {}


def test_un_role_garde_ou_retire_un_champ_en_texte_libre():
    texte = {"tables": {"fiches": {**BASE["tables"]["fiches"],
                                   "set": {"status": ["open", "won"], "notes": "text"}}}}
    clean, problems = forme({**BASE, **texte, "default_role": "user", "roles": {
        "user": {"tables": {"fiches": {"set": {"notes": "text"}}}},
        "lecteur": {"tables": {"fiches": {"set": {"status": ["open"]}}}},
    }})
    assert problems == []
    assert R.resserrer(clean, "user")["tables"]["fiches"]["set"] == {"notes": "text"}
    assert R.resserrer(clean, "lecteur")["tables"]["fiches"]["set"] == {"status": ["open"]}
    # Ni une liste sur un texte libre, ni « text » sur une liste.
    _, problems = forme({**BASE, **texte, "default_role": "user", "roles": {
        "user": {"tables": {"fiches": {"set": {"notes": ["x"], "status": "text"}}}}}})
    texte_pb = "\n".join(problems)
    assert "set.notes: the app declares this field as free text" in texte_pb
    assert "set.status: the app declares this field as a list" in texte_pb


def test_un_role_garde_ou_retire_un_champ_type_sans_en_changer_le_type():
    types = {"tables": {"fiches": {**BASE["tables"]["fiches"],
                                   "set": {"status": ["open", "won"], "notes": "number"}}}}
    clean, problems = forme({**BASE, **types, "default_role": "user", "roles": {
        "user": {"tables": {"fiches": {"set": {"notes": "number"}}}},
        "lecteur": {"tables": {"fiches": {"set": {}}}},
    }})
    assert problems == []
    assert R.resserrer(clean, "user")["tables"]["fiches"]["set"] == {"notes": "number"}
    assert R.resserrer(clean, "lecteur")["tables"]["fiches"]["set"] == {}
    # Ni un autre type, ni « text », ni une liste à sa place ; ni un type sur une liste.
    for vals in ("date", "text", ["1"]):
        _, problems = forme({**BASE, **types, "default_role": "user", "roles": {
            "user": {"tables": {"fiches": {"set": {"notes": vals}}}}}})
        assert any("set.notes: the app declares this field as “number”" in p for p in problems)
    _, problems = forme({**BASE, **types, "default_role": "user", "roles": {
        "user": {"tables": {"fiches": {"set": {"status": "boolean"}}}}}})
    assert any("set.status: the app declares this field as a list" in p for p in problems)


def test_remove_se_declare_et_se_resserre_sans_jamais_s_elargir():
    """`remove: true` par tableau, rangé seulement quand vrai ; un rôle le garde ou le
    retire (`remove: false`), jamais ne l'ouvre sur un tableau qui ne le déclare pas."""
    m = {**BASE, "tables": {**BASE["tables"], "fiches": {**BASE["tables"]["fiches"],
                                                         "remove": True}}}
    clean, problems = forme(m)
    assert problems == [] and clean["tables"]["fiches"]["remove"] is True
    assert "remove" not in clean["tables"]["stats"]
    # `remove: false` range la même forme qu'un tableau sans suppression.
    assert forme({**BASE, "tables": {"stats": {"table": "13", "remove": False}}})[0][
        "tables"]["stats"] == forme({**BASE, "tables": {"stats": {"table": "13"}}})[0][
        "tables"]["stats"]
    assert any("remove must be true or false" in p for p in forme(
        {**BASE, "tables": {"stats": {"table": "13", "remove": "yes"}}})[1])
    _, problems = forme({**m, "roles": {"user": {"tables": {"stats": {"remove": True}}}},
                         "default_role": "user"})
    assert any("stats.remove: the app can't remove rows" in p for p in problems)
    clean, problems = forme({**m, "roles": {"user": {"tables": {"fiches": {"remove": False}}},
                                            "admin": {}},
                             "default_role": "user"})
    assert problems == []
    assert R.resserrer(clean, "user")["tables"]["fiches"]["remove"] is False
    assert R.resserrer(clean, "admin")["tables"]["fiches"]["remove"] is True


# ── Un seul périmètre par tableau, quel que soit l'alias ─────────────────────

def _deux_alias(rows: dict, ordre=("fiches", "fiches2")) -> dict:
    vue = {"table": "21", "fields": ["email", "team", "note"]}
    return {"tables": {a: dict(vue) for a in ordre},
            "roles": {"viewer": {"rows": rows}}, "default_role": "viewer"}


def test_le_perimetre_d_un_alias_borne_le_tableau_sous_tous_ses_alias():
    """Le rôle par défaut borné par `$email` sur « fiches », un second alias « fiches2 »
    du même tableau et une portée posée sur le partage : le lecteur reste borné à ses
    lignes, ET à la portée."""
    m = _deux_alias({"fiches": {"email": "$email"}})
    out = R.lignes_du_lecteur(m, "viewer", [{"21": {"team": "t1"}}], lambda: "a@x.io")
    assert out == {"21": {"email": {"in": ["a@x.io"], "pose": "a@x.io"},
                          "team": {"in": ["t1"], "pose": "t1"}}}


def test_deux_alias_bornes_differemment_se_combinent_quel_que_soit_l_ordre():
    rows = {"fiches": {"email": "$email"}, "fiches2": {"team": "$share"}}
    portees = [{"21": {"team": "t1"}}]
    attendu = {"21": {"email": {"in": ["a@x.io"], "pose": "a@x.io"},
                      "team": {"in": ["t1"], "pose": "t1"}}}
    for ordre in (("fiches", "fiches2"), ("fiches2", "fiches")):
        for rows_ordre in (rows, dict(reversed(list(rows.items())))):
            m = _deux_alias(rows_ordre, ordre)
            assert R.lignes_du_lecteur(m, "viewer", portees, lambda: "a@x.io") == attendu


def test_un_alias_sans_portee_resolue_ferme_tout_le_tableau():
    rows = {"fiches": {"email": "$email"}, "fiches2": {"team": "$share"}}
    for ordre in (("fiches", "fiches2"), ("fiches2", "fiches")):
        m = _deux_alias(rows, ordre)
        assert R.lignes_du_lecteur(m, "viewer", [], lambda: "a@x.io") == {"21": R.RIEN}


def test_la_valeur_posee_reste_dans_le_perimetre_lu():
    """`$email` admet l'adresse de l'annuaire et sa forme en minuscules ; une portée
    en minuscules n'en garde qu'une : la ligne ajoutée prend celle-là, sinon elle
    naîtrait hors du périmètre de lecture de son auteur."""
    m = _deux_alias({"fiches": {"email": "$email"}})
    out = R.lignes_du_lecteur(m, "viewer", [{"21": {"email": "a@x.io"}}], lambda: "A@X.io")
    assert out == {"21": {"email": {"in": ["a@x.io"], "pose": "a@x.io"}}}


def test_l_ecriture_refuse_la_colonne_du_perimetre_sous_l_autre_alias():
    """`row_scope_field` suit le même périmètre : la colonne qui borne « fiches » ne
    s'écrit pas non plus par « fiches2 » (même tableau)."""
    import pytest
    from oto_mcp.capabilities import apps_appel
    from oto_mcp.capabilities._types import AuthzDenied
    m = _deux_alias({"fiches": {"email": "$email"}})
    app = {"row_scope": R.lignes_du_lecteur(m, "viewer", [{"21": {"team": "t1"}}],
                                            lambda: "a@x.io")}
    with pytest.raises(AuthzDenied) as e:
        apps_appel._dans_le_perimetre(None, app, "21", "r1", ["email"], None)
    assert e.value.code == "row_scope_field"
