"""Le standard de sécurité d'une app (`capabilities/apps_garde_fous.py`) : ce que le
manifeste ouvre à qui ne modifie pas l'app. Logique pure, sur des manifestes
normalisés (`apps_manifeste.forme`). On juge la règle, le tableau, le geste et le rôle
de chaque violation, pas leur phrase — sauf ce que le message DOIT porter."""
import pytest

from oto_mcp.capabilities import apps_garde_fous as G
from oto_mcp.capabilities.apps_manifeste import forme


def _m(raw: dict) -> dict:
    clean, problems = forme(raw)
    assert problems == []
    return clean


def _regles(raw: dict) -> list[tuple]:
    return [(v["rule"], v["table"], v["role"], v.get("field"))
            for v in G.violations(_m(raw))]


TABLES = {
    "projects": {"table": "13", "fields": ["name", "status", "owner_email"],
                 "set": {"status": "text"}, "add": ["name"]},
    "user_roles": {"table": "12", "add": ["user_id", "role"], "set": {"role": ["admin", "user"]}},
    "notes": {"table": "14", "fields": ["body"]},
}
LECTURE_SEULE = {"set": {}, "add": []}


@pytest.mark.parametrize("alias", ["user_roles", "roles", "permissions", "role_permissions",
                                   "sessions", "auth_nonces", "refresh_tokens", "profiles",
                                   "users", "api_keys", "invitations", "team_access",
                                   "user_acces", "droits", "utilisateurs", "profils",
                                   "login_attempts", "password_resets", "user_accounts",
                                   "app_capabilities", "userRoles", "document_permissions"])
def test_les_noms_sensibles(alias):
    assert G.nature(alias)


@pytest.mark.parametrize("alias", ["contact_roles", "research_grants", "access", "admins",
                                   "capabilities", "contacts"])
def test_des_noms_de_donnees_ne_donnent_pas_de_droits(alias):
    assert G.nature(alias) != "droits"


@pytest.mark.parametrize("alias", ["projects", "leads", "invoices", "notes", "comptes_rendus",
                                   "comptes", "deals", "invit"])
def test_les_noms_ordinaires(alias):
    assert G.nature(alias) is None


# ── Chaque violation ────────────────────────────────────────────────────────

def test_ecrire_sans_roles_une_violation_par_tableau_et_le_depot_de_fichiers():
    assert _regles({"tables": TABLES}) == [
        ("writes_without_roles", "projects", None, None),
        ("writes_without_roles", "user_roles", None, None)]
    vs = G.violations(_m({"tables": {"notes": TABLES["notes"]}, "files": True}))
    assert [(v["rule"], v["table"], v["op"]) for v in vs] == [
        ("writes_without_roles", None, "upload")]
    assert G.violations(_m({"tables": {"notes": TABLES["notes"]}})) == []


def test_le_role_par_defaut_qui_ecrit_sans_perimetre():
    raw = {"tables": {"projects": TABLES["projects"]},
           "roles": {"viewer": {}, "admin": {}}, "default_role": "viewer"}
    (v,) = G.violations(_m(raw))
    assert (v["rule"], v["table"], v["op"], v["role"]) == ("default_role_writes", "projects",
                                                           "set,add", "viewer")
    assert "roles.viewer.rows.projects" in v["fix"] and '"set": {}' in v["fix"]
    # Ses propres lignes seulement : au standard.
    raw["roles"]["viewer"] = {"rows": {"projects": {"owner_email": "$email"}}}
    assert G.violations(_m(raw)) == []


def test_un_tableau_de_droits_n_est_ecrit_que_par_un_admin_meme_avec_un_perimetre():
    raw = {"tables": {"user_roles": TABLES["user_roles"], "notes": TABLES["notes"]},
           "roles": {"viewer": {"tables": {"user_roles": LECTURE_SEULE, "notes": True}},
                     "member": {"rows": {"user_roles": {"user_id": "$email"}},
                                "tables": {"user_roles": {"set": {}}, "notes": True}},
                     "admin": {}},
           "default_role": "viewer"}
    assert _regles(raw) == [("access_table_write", "user_roles", "member", None)]
    # Le rôle par défaut n'est jamais un administrateur, même nommé ainsi.
    raw2 = {"tables": {"user_roles": TABLES["user_roles"]},
            "roles": {"admin": {"rows": {"user_roles": {"user_id": "$email"}},
                                "tables": {"user_roles": {"set": {}}}}},
            "default_role": "admin"}
    assert _regles(raw2) == [("access_table_write", "user_roles", "admin", None)]


def test_un_champ_qui_decide_d_un_acces():
    raw = {"tables": {"crm": {"table": "1", "fields": ["is_admin", "note", "owner"],
                              "set": {"is_admin": ["oui", "non"], "note": "text"}}},
           "roles": {"viewer": {"rows": {"crm": {"owner": "$email"}}}},
           "default_role": "viewer"}
    assert _regles(raw) == [("access_field_write", "crm", "viewer", "is_admin")]
    raw["roles"]["viewer"]["tables"] = {"crm": {"set": {"note": "text"}}}
    assert G.violations(_m(raw)) == []



@pytest.mark.parametrize("champ", ["role", "roles", "admin", "access", "scope", "grants"])
def test_le_role_d_un_contact_dans_un_crm_n_est_pas_un_droit(champ):
    """Faux positif : le `role` d'un contact (son poste), le `scope` d'un projet, les
    `grants` d'un dossier sont des DONNÉES — l'app ne tire aucun droit d'une ligne, ses
    rôles viennent des partages. Ni la clé de manifeste `roles` ni une déclaration de
    rôle : un rôle `member` qui les écrit sur un tableau ordinaire est au standard."""
    raw = {"tables": {"contacts": {"table": "1", "fields": ["name", champ],
                                   "set": {champ: "text", "name": "text"},
                                   "add": ["name", champ]}},
           "roles": {"viewer": {"tables": {"contacts": LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    assert G.violations(_m(raw)) == []
    # Le même nom sur un tableau de comptes ou de profils décide d'un accès.
    raw["tables"] = {"profiles": raw["tables"]["contacts"]}
    raw["roles"]["viewer"]["tables"] = {"profiles": LECTURE_SEULE}
    assert _regles(raw) == [("access_field_write", "profiles", "member", champ)]


@pytest.mark.parametrize("champ", ["is_admin", "permissions", "access_level", "user_role"])
def test_un_champ_d_acces_sans_ambiguite_compte_sur_tout_tableau(champ):
    raw = {"tables": {"contacts": {"table": "1", "fields": ["name", champ],
                                   "set": {champ: "text"}}},
           "roles": {"viewer": {"tables": {"contacts": LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    assert _regles(raw) == [("access_field_write", "contacts", "member", champ)]


@pytest.mark.parametrize("alias, champ", [("contacts", "isAdmin"), ("contacts", "userRole"),
                                          ("users", "role_id"), ("members", "role"),
                                          ("team_members", "role")])
def test_les_formes_camel_case_role_id_et_les_membres(alias, champ):
    raw = {"tables": {alias: {"table": "1", "fields": [champ], "set": {champ: "text"}}},
           "roles": {"viewer": {"tables": {alias: LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    assert _regles(raw) == [("access_field_write", alias, "member", champ)]


def _deux_alias(member_ecrit: dict) -> dict:
    vue = {"table": "21", "fields": ["email", "note"]}
    return {"tables": {"fiches": {**vue, "set": {"note": "text"}},
                       "fiches2": {**vue, "set": {"email": "text", "note": "text"}}},
            "roles": {"viewer": {"rows": {"fiches": {"email": "$email"}},
                                 "tables": {"fiches": {"set": {"note": "text"}}}},
                      "member": {"tables": {"fiches2": member_ecrit}}},
            "default_role": "viewer"}


def test_deux_alias_d_un_meme_tableau_partagent_son_perimetre():
    """Le périmètre se range par NUMÉRO de tableau, comme à l'exécution : la colonne qui
    borne le rôle par défaut sur « fiches » borne aussi « fiches2 » (même tableau). Un
    rôle sans périmètre qui l'écrit par « fiches2 » est une violation."""
    assert _regles(_deux_alias({"set": {"email": "text", "note": "text"}})) == [
        ("scope_field_write", "fiches2", "member", "email")]
    assert G.violations(_m(_deux_alias({"set": {"note": "text"}}))) == []


def test_le_perimetre_d_un_alias_borne_les_autres_alias_du_tableau():
    """Le rôle par défaut borné sur « fiches » est borné sur « fiches2 » aussi : y écrire
    n'est pas `default_role_writes`."""
    raw = _deux_alias({"set": {"note": "text"}})
    raw["roles"]["viewer"]["tables"]["fiches2"] = {"set": {"note": "text"}}
    assert G.violations(_m(raw)) == []


def test_un_role_borne_qui_ecrit_la_colonne_de_perimetre_d_un_autre_role():
    """Borné par `team`, `member` n'écrit pas sa propre colonne (l'exécution le refuse),
    mais `owner_email`, qui borne le rôle par défaut, déplacerait des lignes."""
    raw = {"tables": {"projects": {"table": "13", "fields": ["owner_email", "team", "status"],
                                   "set": {"owner_email": "text", "status": "text"}}},
           "roles": {"viewer": {"rows": {"projects": {"owner_email": "$email"}},
                                "tables": {"projects": {"set": {"status": "text"}}}},
                     "member": {"rows": {"projects": {"team": "$share"}}}},
           "default_role": "viewer"}
    assert _regles(raw) == [("scope_field_write", "projects", "member", "owner_email")]
    raw["roles"]["member"]["tables"] = {"projects": {"set": {"status": "text"}}}
    assert G.violations(_m(raw)) == []


def test_les_colonnes_posees_par_set_scope_bornent_des_lignes():
    """Un périmètre de partage (`set_scope`, rangé par numéro) fait de sa colonne une
    colonne de périmètre : un rôle sans périmètre qui l'écrit est une violation."""
    raw = {"tables": {"projects": {"table": "13", "fields": ["team", "status"],
                                   "set": {"team": "text", "status": "text"}}},
           "roles": {"viewer": {"tables": {"projects": LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    assert G.violations(_m(raw)) == []
    assert [(v["rule"], v.get("field")) for v in G.violations(
        _m(raw), [{"13": {"team": "ventes"}}])] == [("scope_field_write", "team")]

def test_la_colonne_d_un_perimetre_ecrite_par_un_role_sans_perimetre():
    raw = {"tables": {"projects": {**TABLES["projects"], "set": {"owner_email": "text",
                                                                 "status": "text"}}},
           "roles": {"viewer": {"rows": {"projects": {"owner_email": "$email"}},
                                "tables": {"projects": {"set": {"status": "text"}}}},
                     "manager": {}, "admin": {}},
           "default_role": "viewer"}
    assert _regles(raw) == [("scope_field_write", "projects", "manager", "owner_email")]
    raw["roles"]["manager"] = {"tables": {"projects": {"set": {"status": "text"}}}}
    assert G.violations(_m(raw)) == []


def test_remove_et_les_gestes_a_venir_ecrivent():
    """`remove` (et toute clé d'écriture qu'un tableau déclarerait) compte comme une
    écriture — jugé sur le manifeste tel qu'il serait servi."""
    m = {"tables": {"projects": {"table": "13", "fields": ["name"], "set": {}, "add": [],
                                 "remove": True}}}
    assert [(v["rule"], v["op"]) for v in G.violations(m)] == [("writes_without_roles",
                                                               "remove")]
    m["roles"] = {"viewer": {"tables": {"projects": {"remove": False}}}, "admin": {}}
    m["default_role"] = "viewer"
    assert G.violations(m) == []


# ── Le chemin au standard ───────────────────────────────────────────────────

def test_un_manifeste_comme_le_genere_tools_migrate_est_au_standard():
    """Le générateur du front (deny-by-default) : `viewer` n'écrit rien, `member` écrit
    les tableaux ordinaires, l'identité et les droits à `admin` seul."""
    raw = {"tables": TABLES,
           "roles": {"viewer": {"label": "Viewer", "tables": {
                         "projects": {"fields": ["name", "status"], **LECTURE_SEULE},
                         "notes": {"fields": ["body"], **LECTURE_SEULE}}},
                     "member": {"label": "Member", "tables": {
                         "projects": {"set": {"status": "text"}, "add": ["name"]},
                         "notes": {"fields": ["body"], **LECTURE_SEULE}}},
                     "admin": {"label": "Admin"}},
           "default_role": "viewer"}
    assert G.violations(_m(raw)) == []
    assert G.a_surveiller(_m(raw)) == []


def test_ce_qui_reste_un_avertissement():
    raw = {"tables": {"profiles": {"table": "11", "set": {"display_name": "text"}},
                      "crm": {"table": "1", "set": {"api_token": "text"}}},
           "roles": {"viewer": {"tables": {"profiles": LECTURE_SEULE, "crm": LECTURE_SEULE}},
                     "member": {}},
           "default_role": "viewer"}
    assert G.violations(_m(raw)) == []
    w = G.a_surveiller(_m(raw))
    assert len(w) == 2 and "“profiles”" in w[1] and "api_token" in w[0]


def test_le_message_porte_le_code_chaque_violation_et_sa_correction():
    vs = G.violations(_m({"tables": TABLES}))
    texte = G.message(vs, ["is shared beyond its editors (View or Use)"], "op=update")
    assert texte.startswith("APP_SECURITY_STANDARD: op=update refused")
    for v in vs:
        assert f"table “{v['table']}”" in texte and v["fix"] in texte
    beaucoup = vs * 10
    assert "and 8 more" in G.message(beaucoup, ["lends access (act_as)"], "op=patch")


def test_cent_tableaux_un_refus_borne():
    """Les `roles` à déclarer partent UNE fois (pas dans chaque violation) : le refus
    d'un manifeste de cent tableaux croît comme lui, pas comme son carré ; une app
    privée n'en reçoit qu'un avertissement."""
    import json
    raw = {"tables": {f"t{i:03}": {"table": str(i + 1), "set": {"status": "text"}}
                      for i in range(100)}}
    m = _m(raw)
    vs = G.violations(m)
    roles = G.roles_a_declarer(m)
    assert len(vs) == 100 and roles.count('"t0') == 100
    assert all('"t0' not in v["fix"].replace(f'"{v["table"]}"', "") for v in vs)
    texte = G.message(vs, ["lends access (act_as)"], "op=update", roles)
    assert "and 88 more" in texte and roles in texte and len(texte) < 12_000
    assert len(json.dumps(vs)) < 60_000
    (w,) = G.apercu(vs)
    assert "100 violations" in w and len(w) < 600
    assert G.roles_a_declarer(_m({"tables": {"notes": TABLES["notes"]}})) is None


# ── Un tableau de droits qui relie une personne ─────────────────────────────

@pytest.mark.parametrize("alias, colonnes", [
    ("project_roles", ["user_id", "role"]), ("deal_access", ["email", "level"]),
    ("access", ["email"]), ("admins", ["user"]), ("grants", ["member_id", "scope"]),
    ("acl_entries", ["sub", "resource"]), ("user_groups", ["user_id", "group_id"]),
    ("group_members", ["member", "group_id"]), ("projectRoles", ["userEmail", "role"]),
    ("x_admins", ["email"]), ("x_grants", ["account_id"]), ("x_capabilities", ["owner"]),
    ("capabilities", ["uid"]), ("project_roles", ["person_id"]), ("deal_access", ["login"]),
    ("acl_entries", ["staff_id"]), ("grants", ["principal_id"])])
def test_un_tableau_qui_relie_une_personne_a_un_role_donne_des_droits(alias, colonnes):
    assert G.nature(alias, colonnes) == "droits"
    raw = {"tables": {alias: {"table": "31", "fields": colonnes,
                              "add": [colonnes[-1]]}},
           "roles": {"viewer": {"tables": {alias: LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    assert [r[:3] for r in _regles(raw)] == [("access_table_write", alias, "member")]


@pytest.mark.parametrize("alias, colonnes", [
    ("contact_roles", ["contact_id", "role"]), ("contact_roles", []),
    ("deal_access", ["deal_id", "level"]), ("access", ["door", "opened_at"]),
    ("grants", ["amount", "funder"]), ("research_grants", ["amount", "funder"]),
    ("x_capabilities", ["name"]),
    ("acl_entries", ["resource", "level"]), ("group_members", ["group_id", "name"])])
def test_sans_personne_ces_noms_restent_des_donnees(alias, colonnes):
    assert G.nature(alias, colonnes) != "droits"
    raw = {"tables": {alias: {"table": "31", "fields": colonnes or ["x"], "add": ["x"]}},
           "roles": {"viewer": {"tables": {alias: LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    if colonnes:
        raw["tables"][alias]["add"] = [colonnes[-1]]
    assert _regles(raw) == []


def test_la_personne_se_lit_sous_tous_les_alias_du_tableau():
    """La colonne qui désigne une personne, déclarée sous un alias, vaut pour l'autre
    alias du même tableau."""
    raw = {"tables": {"team_roles_vue": {"table": "31", "fields": ["user_id", "role"]},
                      "project_roles": {"table": "31", "add": ["role"]}},
           "roles": {"viewer": {"tables": {"team_roles_vue": True,
                                           "project_roles": LECTURE_SEULE}},
                     "member": {}},
           "default_role": "viewer"}
    assert [r[:3] for r in _regles(raw)] == [("access_table_write", "project_roles",
                                              "member")]


def test_un_nom_de_droits_sans_colonne_de_personne_reste_un_avertissement():
    raw = {"tables": {"deal_access": {"table": "31", "fields": ["deal_id", "level"],
                                      "add": ["level"]}},
           "roles": {"viewer": {"tables": {"deal_access": LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    assert _regles(raw) == []
    (avis,) = G.a_surveiller(_m(raw))
    assert "deal_access" in avis and "names a person" in avis


@pytest.mark.parametrize("alias, champ", [
    ("workspace_members", "is_manager"), ("tenant_members", "permissionLevel"),
    ("participants", "role"), ("collaborateurs", "role")])
def test_les_champs_d_acces_sur_d_autres_tableaux_de_membres(alias, champ):
    raw = {"tables": {alias: {"table": "1", "fields": [champ], "set": {champ: "text"}}},
           "roles": {"viewer": {"tables": {alias: LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    assert _regles(raw) == [("access_field_write", alias, "member", champ)]


@pytest.mark.parametrize("alias", ["membres", "staff", "employees", "equipe",
                                   "team_membres"])
def test_le_role_sur_un_tableau_de_membres(alias):
    raw = {"tables": {alias: {"table": "1", "fields": ["role"], "set": {"role": "text"}}},
           "roles": {"viewer": {"tables": {alias: LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    assert _regles(raw) == [("access_field_write", alias, "member", "role")]


@pytest.mark.parametrize("ordre", [("fiches", "fiches2"), ("fiches2", "fiches")])
def test_le_perimetre_d_un_role_reunit_tous_ses_alias(ordre):
    """Un rôle borné par `email` sous « fiches » et par `team` sous « fiches2 » (même
    tableau) est borné par les deux sous chacun : écrire `team` par « fiches » n'est pas
    écrire la colonne d'un autre (l'exécution le refuse, 403 `row_scope_field`) — et le
    résultat ne dépend pas de l'ordre des alias."""
    vue = {"table": "21", "fields": ["email", "team", "note"]}
    tables = {"fiches": {**vue, "set": {"team": "text", "note": "text"}},
              "fiches2": {**vue, "set": {"note": "text"}}}
    raw = {"tables": {a: tables[a] for a in ordre},
           "roles": {"viewer": {"rows": {"fiches": {"email": "$email"},
                                         "fiches2": {"team": "$share"}}},
                     "member": {"tables": {a: LECTURE_SEULE for a in ordre}}},
           "default_role": "viewer"}
    assert G.violations(_m(raw)) == []


@pytest.mark.parametrize("alias, colonnes", [
    ("x_access", ["username"]), ("x_roles", ["assignee"]), ("x_grants", ["employee_id"]),
    ("x_admins", ["person_email"]), ("x_capabilities", ["account_sub"])])
def test_d_autres_colonnes_designent_une_personne(alias, colonnes):
    assert G.nature(alias, colonnes) == "droits"


def test_une_colonne_bornee_par_l_adresse_du_lecteur_designe_une_personne():
    """Quel que soit son nom : un rôle qui borne une colonne par `$email` dit qu'elle
    porte l'adresse d'une personne."""
    raw = {"tables": {"x_access": {"table": "31", "fields": ["contact", "level"],
                                   "add": ["level"]}},
           "roles": {"viewer": {"tables": {"x_access": LECTURE_SEULE},
                                "rows": {"x_access": {"contact": "$email"}}},
                     "member": {}},
           "default_role": "viewer"}
    assert [r[:3] for r in _regles(raw)] == [("access_table_write", "x_access", "member")]


def test_l_avertissement_de_nom_n_ecarte_pas_celui_des_champs_secrets():
    raw = {"tables": {"x_access": {"table": "31", "fields": ["ref", "api_token"],
                                   "add": ["api_token"]}},
           "roles": {"viewer": {"tables": {"x_access": LECTURE_SEULE}}, "member": {}},
           "default_role": "viewer"}
    avis = G.a_surveiller(_m(raw))
    assert len(avis) == 2 and "names a person" in avis[0] and "api_token" in avis[1]


# ── Fichiers joints aux lignes (`tables.<t>.files`) ─────────────────────────────

def _dossiers(**kw):
    return {"tables": {"dossiers": {"table": "13", "fields": ["name"], "set": {}, "add": [],
                                    "files": True}}, **kw}


def test_des_fichiers_sur_une_ligne_sont_une_ecriture():
    """Un tableau `files: true` s'écrit : des rôles sont exigés. Un rôle par défaut qui
    n'écrit rien dans le tableau lit ses fichiers, et reste au standard ; il ne l'est plus
    s'il dit `files: true` lui-même."""
    assert [(v["rule"], v["op"]) for v in G.violations(_dossiers())] == [
        ("writes_without_roles", "files")]
    herite = _dossiers(roles={"viewer": {"tables": {"dossiers": {"set": {}, "add": []}}},
                              "admin": {}}, default_role="viewer")
    assert G.violations(herite) == []
    herite["roles"]["viewer"]["tables"]["dossiers"]["files"] = True
    (v,) = G.violations(herite)
    assert (v["rule"], v["op"], v["role"]) == ("default_role_writes", "files", "viewer")
    assert 'no "files": true' in v["fix"]
    herite["roles"]["viewer"]["tables"]["dossiers"]["files"] = False
    assert G.violations(herite) == []


def test_un_role_borne_a_ses_lignes_garde_leurs_fichiers():
    m = _dossiers(roles={"viewer": {"rows": {"dossiers": {"owner": "$email"}}}},
                  default_role="viewer")
    assert G.violations(m) == []


def test_l_exemple_de_roles_du_refus_est_au_standard():
    """Recopié tel quel dans le manifeste, l'exemple lève les violations — y compris
    quand le tableau déclare `remove`, qu'un rôle hérite sinon ; il laisse lire les
    fichiers joints."""
    import json
    m = _dossiers()
    m["tables"]["projects"] = {"table": "14", "fields": ["name"], "set": {}, "add": ["name"],
                               "remove": True}
    m.update(json.loads("{" + G.roles_a_declarer(m) + "}"))
    assert G.violations(m) == []
    assert "files" not in m["roles"]["viewer"]["tables"]["dossiers"]
