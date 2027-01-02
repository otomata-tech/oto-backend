"""La liste fermée des écritures chez un tiers (`recipes/ecritures.py`, #1202 lot 3) ne
ment pas : chaque outil est servi par le catalogue monté, chaque op qu'elle nomme est
une op que l'outil connaît, aucune ne détruit, et un outil sans `op` n'en a vraiment
pas."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from _mcp_app import static_mcp
from oto_mcp.recipes import ecritures as ec


def _ops(tool) -> set:
    props = (getattr(tool, "parameters", None) or {}).get("properties") or {}
    op = props.get("op") or {}
    enum = list(op.get("enum") or [])
    for alt in op.get("anyOf") or []:
        enum += alt.get("enum") or []
    return {str(o) for o in enum}


@pytest.mark.asyncio
async def test_chaque_outil_est_servi_et_ses_ops_existent():
    servis = {t.name: t for t in await static_mcp().list_tools(run_middleware=False)}
    assert not set(ec.ECRITURES) - set(servis), sorted(set(ec.ECRITURES) - set(servis))
    for nom, e in ec.ECRITURES.items():
        connues = _ops(servis[nom])
        if e.ecrire is None:
            assert not connues, f"{nom} a une `op` : nommer ses ops"
        else:
            assert (e.lire or set()) | e.ecrire <= connues, (nom, connues)


def test_aucune_op_ne_detruit_et_lire_n_ecrit_pas():
    for nom, e in ec.ECRITURES.items():
        assert not (e.lire or set()) & ec.OPS_DESTRUCTRICES, nom
        assert not (e.ecrire or set()) & ec.OPS_DESTRUCTRICES, nom
        assert not (e.lire or set()) & (e.ecrire or set()), nom


def test_juger_exige_une_op_litterale():
    assert ec.juger("folk_record", {})[0] == "refus"
    assert ec.juger("folk_record", {"op": "delete"})[0] == "refus"
    assert ec.juger("folk_record", {"op": "search"}) == ("lire", None)
    assert ec.juger("folk_record", {"op": "create"}) == ("ecrire", "folk_record:create")
    assert ec.juger("lemlist_create_lead", {"campaign_id": "c"}) == (
        "ecrire", "lemlist_create_lead")


def test_les_declarables_et_les_envois():
    assert "folk_record:create" in ec.declarables()
    assert "folk_record:search" not in ec.declarables()
    assert "folk_record:delete" not in ec.declarables()
    assert ec.envoient(["folk_record:create", "lemlist_create_lead"]) == [
        "lemlist_create_lead"]


def test_allo_act_ecrit_la_fiche_et_la_file_jamais_un_envoi():
    assert ec.juger("allo_act", {"op": "create_person"}) == ("ecrire", "allo_act:create_person")
    assert ec.juger("allo_act", {"op": "add_queue_numbers"}) == (
        "ecrire", "allo_act:add_queue_numbers")
    for op in ("send_sms", "create_queue", "remove_queue_numbers"):
        assert ec.juger("allo_act", {"op": op})[0] == "refus", op
    assert ec.envoient(["allo_act:create_person"]) == []


def test_les_numeros_d_une_file_se_comptent_un_par_un():
    from oto_mcp.recipes.pont import _fiches
    assert _fiches({"op": "add_queue_numbers", "entries": [{"number": "+33"}] * 3}) == 3
    assert _fiches({"op": "add_queue_numbers", "entries": "x"}) is None
    assert _fiches({"op": "create_person"}) == 1


def test_une_recette_lit_les_comptes_et_les_exports_d_une_campagne_lemlist_sans_rien_ecrire():
    """Comparer les leads d'un tableau à ceux des campagnes avant de pousser : des
    lectures, sans déclaration. Créer, mettre en pause, envoyer un export par mail :
    refusé — rien de `lemlist_campaign` ne se déclare. `export_status` aussi : sans
    `export_start`, une recette n'a jamais l'id d'un export."""
    for op in ("reports", "batch_stats", "export_leads", "statutes"):
        assert ec.juger("lemlist_campaign", {"op": op}) == ("lire", None), op
    for op in ("create", "update", "pause", "duplicate", "export_email", "export_start",
               "export_status"):
        assert ec.juger("lemlist_campaign", {"op": op})[0] == "refus", op
    assert not any(d.startswith("lemlist_campaign") for d in ec.declarables())


def test_une_recette_lit_les_membres_d_une_liste_hubspot_et_n_y_fait_qu_ajouter():
    """Dédoublonner des listes HubSpot commence par en lire les membres. `members` et
    `record_lists` ne sont pas des verbes de `effets.LIRE` : sans entrée forcée, la
    lecture était une écriture, refusée en épreuve, et la recette impubliable (21/11/2026).
    `add_members` et `create` restent déclarables (décisions des 22/11 et 07/12/2026) ;
    `update`, `copy_from` et `restore` sont fermés, et retirer ou vider une liste détruit."""
    for op in ("search", "get", "members", "record_lists"):
        assert ec.juger("hubspot_list", {"op": op}) == ("lire", None), op
    for op in ("add_members", "create"):
        assert ec.juger("hubspot_list", {"op": op}) == ("ecrire", f"hubspot_list:{op}"), op
    for op in ("update", "remove_members", "clear_members",
               "copy_from", "delete", "restore"):
        assert ec.juger("hubspot_list", {"op": op})[0] == "refus", op
    assert {d for d in ec.declarables() if d.startswith("hubspot_list")} == {
        "hubspot_list:add_members", "hubspot_list:create"}


def test_add_members_d_une_liste_hubspot_n_y_retire_rien():
    """`add_members` prend aussi `remove_record_ids` : en recette, l'op déclarée « ajout »
    qui retirerait des membres est refusée ; vide ou absent, elle passe."""
    sens, message = ec.juger("hubspot_list", {"op": "add_members", "record_ids": ["1"],
                                               "remove_record_ids": ["2"]})
    assert sens == "refus" and "remove_record_ids" in message
    for vide in (None, []):
        assert ec.juger("hubspot_list", {"op": "add_members", "record_ids": ["1"],
                                         "remove_record_ids": vide})[0] == "ecrire"


def test_le_lot_d_une_liste_hubspot_se_compte_fiche_par_fiche():
    """`record_ids` est le lot de `create` et d'`add_members` : `max_writes` le compte
    fiche par fiche, et un lot hors bornes est refusé — jamais un lot entier pour une
    écriture."""
    from oto_mcp.recipes.pont import MAX_FICHES_PAR_APPEL, _fiches
    lot = ec.lot_de("hubspot_list")
    assert lot == "record_ids"
    assert _fiches({"op": "add_members", "record_ids": ["1", "2", "3"]}, lot) == 3
    assert _fiches({"op": "add_members", "record_ids": "1"}, lot) is None
    assert _fiches({"op": "add_members", "record_ids": []}, lot) == 0
    assert _fiches({"op": "add_members",
                    "record_ids": ["x"] * (MAX_FICHES_PAR_APPEL + 1)}, lot) \
        == MAX_FICHES_PAR_APPEL + 1
    assert ec.lot_de("allo_act") is None


def test_une_recette_lit_les_watch_lists_les_desinscriptions_et_les_fiches_lemlist():
    """Lire les prises d'une watch list, la liste de désinscription et les fiches du CRM
    lemlist avant de pousser : des lectures, sans déclaration. Tout ce qui crée, modifie,
    désinscrit ou réinscrit est refusé — rien de ces trois outils ne se déclare."""
    lectures = {
        "lemlist_watchlist": ("list", "filters", "filter_values", "library", "history",
                              "signals"),
        "lemlist_unsubscribe": ("list", "get", "export", "var_list", "var_get",
                                "var_export", "contact_status", "contact_export"),
        "lemlist_contact": ("list", "get", "lists", "list_export"),
    }
    ecritures = {
        "lemlist_watchlist": ("create", "update", "delete", "push_signals"),
        "lemlist_unsubscribe": ("add", "delete", "var_add", "var_bulk", "var_remove",
                                "contact_add", "contact_remove"),
        "lemlist_contact": ("upsert", "delete", "list_create", "list_manage"),
    }
    for outil, ops in lectures.items():
        for op in ops:
            assert ec.juger(outil, {"op": op}) == ("lire", None), (outil, op)
    for outil, ops in ecritures.items():
        for op in ops:
            assert ec.juger(outil, {"op": op})[0] == "refus", (outil, op)
        assert not any(d.startswith(outil) for d in ec.declarables()), outil


# --- La règle générale (28/10/2026) : tout outil de connecteur, classé par son verbe ---

from oto_mcp.recipes import effets  # noqa: E402


@pytest.mark.parametrize("outil,op,classe", [
    ("slack_act", "send", "envoyer"),
    ("slack_post_message", None, "envoyer"),
    ("slack_delete_message", None, "detruire"),
    ("hubspot_object", "create", "ecrire"),
    ("acme_act", "upsert_contact", "ecrire"),
    ("acme_act", "list", "lire"),
    ("acme_act", "bulk_create", "detruire"),
    ("acme_act", "merge", "detruire"),
    # Un verbe inconnu n'est JAMAIS présumé lecteur.
    ("acme_act", "reveal_phone", "ecrire"),
    ("acme_act", "export_start", "ecrire"),
])
def test_effets_classe_par_le_verbe(outil, op, classe):
    assert effets.classer(outil, op) == classe


@pytest.mark.parametrize("outil,op,classe", [
    # #2449 : `users` n'est pas un verbe de lecture, mais EFFETS le déclare `lire`.
    ("minari_analytics", "users", "lire"),
    ("minari_analytics", "overview", "lire"),
    # #2361 : un outil Pennylane sans op, déclaré lecteur entier.
    ("pennylane_transactions", None, "lire"),
    ("pennylane_bank_accounts", None, "lire"),
    ("pennylane_invoice", "matched_transactions", "lire"),
    # #2048 / #1837 : `post` / `soql` ne sont pas des verbes de lecture. `reddit_post`
    # est payant : assoupli jusqu'à l'écriture déclarée, jamais jusqu'à la lecture.
    ("reddit_post", None, "ecrire"),
    ("salesforce_query", "soql", "lire"),
])
def test_effets_assouplit_par_la_declaration(outil, op, classe):
    assert effets.classer(outil, op) == classe


@pytest.mark.parametrize("outil,op,classe", [
    # EFFETS plus contraignant que le verbe : le verbe reste (jamais plus strict).
    ("pennylane_invoice", "update", "ecrire"),
    ("lemlist_lead", "resume", "ecrire"),
    # Classe jugée sur les arguments (`ingest=true` écrit) : EFFETS n'assouplit pas.
    ("urba_reglement", "texte", "ecrire"),
])
def test_effets_ne_durcit_jamais(outil, op, classe):
    assert effets.classer(outil, op) == classe


@pytest.mark.parametrize("outil,op,classe", [
    # Déclaré lecteur ENTIER (sans op) : une op reçue n'en hérite pas, son verbe reste.
    ("pennylane_transactions", "delete", "detruire"),
    ("reddit_post", "update", "ecrire"),
])
def test_un_outil_declare_entier_n_assouplit_pas_une_op(outil, op, classe):
    assert effets.classer(outil, op) == classe


@pytest.mark.parametrize("outil", ["browser_connect_status", "brevoauto_connect_status",
                                   "crunchbase_connect_status",
                                   "pennylaneged_connect_status"])
def test_une_connexion_enregistree_ne_se_lit_pas(outil):
    # Elle enregistre la session de connexion : une écriture, jamais jouée en épreuve.
    assert effets.classer(outil, None) == "ecrire"


def test_firecrawl_scrape_juge_sur_ses_actions_garde_son_verbe():
    # `actions` peut agir sur le site (`JUGES`) : sans arguments, le verbe.
    assert effets.classer("firecrawl_scrape", None) == "ecrire"


@pytest.mark.parametrize("outil,op", [
    ("hunter_email_finder", None), ("cognism_redeem", "contact"),
    ("cognism_enrich_contact", None), ("apollo_match_person", None),
    ("forager_person", "work_emails"), ("apify_google_maps_places", None),
    ("zerobounce_verify_email", None), ("firecrawl_map", None), ("tavily_extract", None),
    ("bigquery_query", None), ("serpapi_google_trends", None), ("fullenrich_result", None),
    ("ahrefs_site_explorer", None), ("reddit_subreddit", None),
])
def test_un_appel_payant_s_assouplit_en_ecriture(outil, op):
    # EFFETS le dit lecteur ; il dépense : il reste une écriture déclarée.
    assert effets.payant(outil, op)
    assert effets.classer(outil, op) == "ecrire"


@pytest.mark.parametrize("outil,op", [
    # Une lecture gratuite d'un fournisseur payant reste assouplie.
    ("cognism_search", "contact"), ("forager_person", "role_search_totals"),
    ("forager_account", "balance_totals"),
])
def test_une_lecture_gratuite_d_un_fournisseur_payant_s_assouplit(outil, op):
    assert not effets.payant(outil, op)
    assert effets.classer(outil, op) == "lire"


def test_un_appel_payant_au_verbe_d_envoi_s_ecrit_sans_envoyer():
    # Passerelle payée à la requête (#2048) : déclaré en écriture, sans `allow_sending`.
    assert effets.payant("reddit_post", None)
    assert ec.classer_appel("reddit_post", {}, multiplexe=False) == ("ecrire", "reddit_post")
    assert ec.probleme_de_declaration("reddit_post") is None
    assert ec.envoient(["reddit_post"]) == []


def test_un_appel_payant_se_declare_au_pont():
    assert ec.classer_appel("cognism_redeem", {"op": "contact"}, multiplexe=True) == \
        ("ecrire", "cognism_redeem:contact")
    assert ec.probleme_de_declaration("cognism_redeem:contact") is None
    assert ec.classer_appel("hunter_email_finder", {}, multiplexe=False) == \
        ("ecrire", "hunter_email_finder")


def test_effets_jamais_plus_strict_que_le_verbe():
    from oto_mcp.tools import effets as declares
    rang = {c: i for i, c in enumerate(effets.CLASSES)}
    plus_strictes = []
    for outil in declares.EFFETS:
        try:
            par_op = declares.classes_par_op(outil)
        except declares.EffetNonDeclare:
            continue
        for op in par_op:
            if rang[effets.classer(outil, op)] > rang[effets.classer_par_verbe(outil, op)]:
                plus_strictes.append(f"{outil}:{op}")
    assert not plus_strictes, plus_strictes


def test_minari_users_se_lit_au_pont_sans_declaration():
    assert ec.classer_appel("minari_analytics", {"op": "users"}, multiplexe=True) == \
        ("lire", "minari_analytics:users")


def test_pennylane_transactions_se_lit_au_pont():
    assert ec.classer_appel("pennylane_transactions", {}, multiplexe=False) == \
        ("lire", "pennylane_transactions")


@pytest.mark.parametrize("nom", ["pennylane_transactions", "minari_analytics:users",
                                 "reddit_post"])
def test_une_ancienne_declaration_d_une_lecture_reste_valide(nom):
    # Listée dans `writes` avant qu'EFFETS ne la dise lectrice : la recette se valide.
    assert ec.probleme_de_declaration(nom) is None


@pytest.mark.parametrize("nom", ["slack_act:send", "hubspot_object:create",
                                 "slack_post_message", "notion_act:create_page"])
def test_une_ecriture_de_connecteur_se_declare(nom):
    assert ec.probleme_de_declaration(nom) is None, ec.probleme_de_declaration(nom)


@pytest.mark.parametrize("nom,motif", [
    ("slack_delete_message", "deletes"),
    ("hubspot_object:delete", "not open"),        # outil forcé : ses seules ops
    ("slack_act:list", "reads"),
    ("jev_rows", "model"),
    ("data_write", "platform"),
    ("acme_thing:create", "not a connector"),
    ("Slack Act:send", "is named"),
])
def test_ce_qui_ne_se_declare_pas(nom, motif):
    assert motif in (ec.probleme_de_declaration(nom) or "")


def test_les_envois_de_la_regle_generale():
    assert ec.envoient(["slack_act:send", "hubspot_object:create",
                        "lemlist_create_lead", "notion_act:create_page"]) == \
        ["lemlist_create_lead", "slack_act:send"]


def test_une_recette_code_declare_un_envoi_hors_liste_avec_allow_sending():
    from oto_mcp.recipes import code
    corps = {"kind": "code", "sources": {"r.py": "async def run(oto, params):\n    return {}\n"},
             "entrypoint": "r:run", "writes": ["slack_act:send"],
             "limits": {"max_units": 1, "max_sends": 5}}
    with pytest.raises(Exception) as e:
        code.valider(corps)
    assert "allow_sending" in str(e.value.problemes)
    valide = code.valider({**corps, "allow_sending": True})
    assert valide["limits"]["max_sends"] == 5 and valide["limits"]["max_writes"] == 50


def test_max_sends_est_un_entier_positif_ou_absent():
    from oto_mcp.recipes import code
    corps = {"kind": "code", "sources": {"r.py": "async def run(oto, params):\n    return {}\n"},
             "entrypoint": "r:run", "limits": {"max_units": 1, "max_sends": -1}}
    with pytest.raises(Exception) as e:
        code.valider(corps)
    assert "max_sends" in str(e.value.problemes)


def test_au_pont_le_lot_d_une_liste_hubspot_mord_sur_max_writes(monkeypatch):
    """Au pont, `max_writes=2` : un `add_members` de trois fiches n'est pas joué, un de
    deux l'est et compte deux écritures ; `remove_record_ids` n'atteint jamais l'outil."""
    import asyncio
    from types import SimpleNamespace

    from oto_mcp.recipes import pont
    from oto_mcp.tools import meta

    joues: list = []

    async def resoudre(fastmcp, outil):
        return SimpleNamespace(name=outil, parameters={"properties": {"op": {}}})

    async def executer(tool, sub, outil, arguments):
        joues.append(arguments)
        return {"ok": True, "result": {}}

    monkeypatch.setattr(meta, "resoudre_outil", resoudre)
    monkeypatch.setattr(pont, "_executer", executer)
    compteur = pont.compteur_neuf()
    appeler = pont.appeleur_de_recette(
        None, "sub-recette", datastore=None, ecrire=True,
        ecritures=frozenset({"hubspot_list:add_members"}), max_ecritures=2,
        compteur=compteur)
    trois = asyncio.run(appeler("hubspot_list", {"op": "add_members", "list_id": "9",
                                                 "record_ids": ["1", "2", "3"]}))
    assert trois["code"] == "budget_exhausted" and joues == []
    retire = asyncio.run(appeler("hubspot_list", {"op": "add_members", "list_id": "9",
                                                  "record_ids": ["1"],
                                                  "remove_record_ids": ["2"]}))
    assert retire["code"] == "write_op_not_allowed" and joues == []
    deux = asyncio.run(appeler("hubspot_list", {"op": "add_members", "list_id": "9",
                                                "record_ids": ["1", "2"]}))
    assert deux == {"ok": True, "result": {}}
    assert compteur["writes"] == {"hubspot_list:add_members": 2}


@pytest.mark.parametrize("tables, ok", [
    ([], True), ([12, 13], True), ([12, 12], False), (["12"], False), ([0], False),
    (list(range(1, 22)), False), ("12", False),
])
def test_tables_est_une_liste_fermee_de_numeros(tables, ok):
    from oto_mcp.recipes import code, contrat
    corps = {"kind": "code", "sources": {"r.py": "async def run(oto, params):\n    return {}\n"},
             "entrypoint": "r:run", "tables": tables, "limits": {"max_units": 1}}
    if ok:
        assert code.valider(corps)["tables"] == tables
    else:
        with pytest.raises(contrat.RecetteInvalide) as e:
            code.valider(corps)
        assert "tables" in str(e.value.problemes)


def test_data_delete_row_se_declare_dans_writes():
    from oto_mcp.recipes import code
    corps = {"kind": "code", "sources": {"r.py": "async def run(oto, params):\n    return {}\n"},
             "entrypoint": "r:run", "writes": ["data_delete_row"],
             "limits": {"max_units": 1}}
    assert code.valider(corps)["limits"]["max_writes"] == 50


# ── `data_create_datastore` : le seul outil de plateforme qu'une recette déclare ──────

def test_creer_des_tableaux_se_declare_sous_son_nom_seul():
    assert ec.probleme_de_declaration("data_create_datastore") is None
    assert "declare it as `data_create_datastore`" in (
        ec.probleme_de_declaration("data_create_datastore:create") or "")
    assert ec.envoient(["data_create_datastore"]) == []


@pytest.mark.parametrize("nom", ["oto_project:link", "oto_resource:transfer",
                                 "data_delete_datastore", "data_set_schema",
                                 "data_rename_datastore", "data_share"])
def test_aucun_autre_outil_de_plateforme_ne_se_declare(nom):
    assert "platform" in (ec.probleme_de_declaration(nom) or ""), nom


def test_une_recette_code_qui_cree_des_tableaux_se_valide_avec_son_plafond():
    """Déclarer la création pose `max_writes` à 50 par défaut, comme toute écriture ; un
    lot de 110 tableaux se déclare à sa hauteur (pas de plafond de plateforme)."""
    from oto_mcp.recipes import code
    corps = {"kind": "code", "sources": {"r.py": "async def run(oto, params):\n    return {}\n"},
             "entrypoint": "r:run", "writes": ["data_create_datastore"],
             "limits": {"max_units": 1}}
    assert code.valider(corps)["limits"]["max_writes"] == 50
    corps["limits"]["max_writes"] = 110
    assert code.valider(corps)["limits"]["max_writes"] == 110


def test_la_creation_hors_org_du_run_est_refusee_sans_base(monkeypatch):
    """Sans base : l'org du run passée par `code.executer` borne le propriétaire et le
    projet AVANT tout appel ; le plafond se juge après, et rien n'est appelé."""
    from oto_mcp import group_store
    from oto_mcp.db import projects as db_projects
    from oto_mcp.recipes import pont
    from oto_mcp.tools import meta
    monkeypatch.setattr(group_store, "org_ids_of_groups", lambda ids: {i: 8 for i in ids})
    monkeypatch.setattr(db_projects, "orgs_du_projet", lambda pid: [8])
    joues: list = []

    async def resoudre(fastmcp, outil):
        return SimpleNamespace(name=outil)

    async def executer(tool, sub, outil, arguments, **kw):
        joues.append(arguments)
        return {"ok": True, "result": {}}

    monkeypatch.setattr(meta, "resoudre_outil", resoudre)
    monkeypatch.setattr(pont, "_executer", executer)

    def appeler(arguments, org_id=7):
        return asyncio.run(pont.appeleur_de_recette(
            None, "sub-recette", datastore=None, ecrire=True,
            ecritures=frozenset({"data_create_datastore"}), max_ecritures=5,
            org_id=org_id)("data_create_datastore", arguments))

    assert appeler({"datastore": "t", "owner": {"type": "org", "id": 8}})["code"] == \
        "owner_outside_run_org"
    assert appeler({"datastore": "t", "owner": {"type": "group", "id": 3}})["code"] == \
        "owner_outside_run_org"
    assert appeler({"datastore": "t", "project_id": 4})["code"] == \
        "project_outside_run_org"
    assert joues == []
    assert appeler({"datastore": "t", "owner": {"type": "group", "id": 3},
                    "project_id": 4}, org_id=8)["ok"]
    assert appeler({"datastores": [{"datastore": "t"}] * 6}, org_id=8)["code"] == \
        "budget_exhausted"
    assert len(joues) == 1


def test_code_executer_passe_l_org_du_run_au_pont(monkeypatch):
    """Le câblage : l'org épinglée par `oto_recipe` (`ctx.org_id`) arrive au pont — sans
    elle, la branche de création refuserait tout propriétaire d'org et tout projet."""
    from oto_mcp.functions import pont as pont_bac
    from oto_mcp.recipes import code, pont
    recus: dict = {}
    d_origine = pont.appeleur_de_recette

    def espion(*a, **kw):
        recus.update(kw)
        return d_origine(*a, **kw)

    async def bac(**kw):
        return {"ok": True, "calls": 0, "units": 0, "refused": 0, "stopped": None,
                "result": {}}

    monkeypatch.setattr(pont, "appeleur_de_recette", espion)
    monkeypatch.setattr(pont_bac, "executer_avec_pont", bac)
    corps = code.valider({"kind": "code",
                          "sources": {"r.py": "async def run(oto, params):\n    return {}\n"},
                          "entrypoint": "r:run", "writes": ["data_create_datastore"],
                          "limits": {"max_units": 1}})
    asyncio.run(code.executer(corps, {}, fastmcp=None, sub="sub-recette", ecrire=True,
                              org_id=42))
    assert recus["org_id"] == 42
    assert recus["ecritures"] == frozenset({"data_create_datastore"})


def test_un_agent_recette_recoit_l_outil_qu_il_cite(monkeypatch):
    """La liste d'outils d'un agent-recette = `oto_recipe` + ce que cite la version
    épinglée : un `oto.call("data_create_datastore", …)` littéral l'y met, rien à
    ajouter à la main. Un agent À MODÈLE qui lance la recette doit, lui, l'avoir dans
    ses `tools` (`outils_du_travail`)."""
    from oto_mcp.capabilities import _declencheur_recette as dr
    source = ("async def run(oto, params):\n"
              "    return await oto.call(\"data_create_datastore\", "
              "{\"datastores\": [{\"datastore\": \"a\"}]})\n")
    monkeypatch.setattr(dr.db_recipes, "get_recipe", lambda *a: {"id": 1})
    monkeypatch.setattr(dr.db_recipes, "get_version",
                        lambda rid, v: {"body": {"kind": "code", "sources": {"r.py": source}}})
    assert dr.outils(5, {"slug": "x", "version": 1}) == ["oto_recipe",
                                                         "data_create_datastore"]
