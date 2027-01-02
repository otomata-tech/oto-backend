"""Un message envoyé, préparé ou planifié est journalisé sans son contenu
(`oto_mcp/journal_messages.py`).

Deux parties :

- **la garde** : tout outil servi qui envoie déclare les arguments qui portent son message
  (`MESSAGES` dans `providers/<connecteur>.py`), ou figure ici avec la raison de ne pas le
  faire ; et chaque champ libre d'un outil déclaré est masqué, ou laissé lisible par écrit.
  Un outil neuf, ou un champ ajouté, rougit ici ;
- **le comportement** : appel direct, relayé (`oto_call`, recette), erreurs, purge.

Toutes les valeurs sont inventées.
"""
from __future__ import annotations

import asyncio
import json
import re

import pytest

from _mcp_app import static_mcp
from oto_mcp import calllog, journal_messages, journal_secrets, session_org
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import effets, meta
from oto_mcp.tools.lecture import en_lecture

pytestmark = pytest.mark.usefixtures("contenus_reduits")

TEXTE = "Bonjour, voici le compte rendu inventé"
ADRESSE = "personne@exemple.invalid"

# ── la garde ────────────────────────────────────────────────────────────────────

#: Un destinataire ou un objet : l'outil qui en porte un compose un message.
_SIGNES = {"to", "cc", "bcc", "subject", "recipients", "recipient_id", "body_html",
           "html_content", "content_md"}
_OP_DE_MESSAGE = re.compile(r"draft|reply|send|messag")

#: Les outils qui envoient, ou en portent un signe, sans composer de message à quelqu'un.
SANS_MESSAGE = {
    raison: set(noms.split()) for raison, noms in {
        "commentaire ou publication dans un outil de travail":
            "airtable_comment attio_comment figma_post_comment github_actions github_issues "
            "github_orgs github_pulls github_repos google_drive_act linear_comment "
            "notion_add_comment productlane_changelogs productlane_docs "
            "promptwatch_content_agent promptwatch_publishing slack_add_reaction "
            "webflow_publish webflow_site_publish wordpress_publish wttj_comment",
        "document, formulaire ou réglage, sans destinataire":
            "google_docs_act google_search_console_act google_slides_act "
            "nextmotion_practitioner nextmotion_setting tally_account tally_form "
            "typeform_forms",
        "webhook": "folk_webhook grain_hook granola_webhook_endpoint lemlist_webhook "
                   "linear_webhook luma_webhooks signwell_webhook tally_webhook "
                   "webflow_webhooks",
        "adhésion ou partage d'un accès":
            "data_share entra_act fireflies_transcript folk_group grain_recording "
            "luma_calendar luma_memberships minari_contact minari_list snitcher_workspace",
        "événement d'agenda ou d'enregistrement": "calendar_event fireflies_live_meeting "
            "leexi_meetings outlook_calendar_event",
        "fiches et listes de contacts": "brevo_contact brevo_import_contacts brevo_list "
            "clay_push_rows hubspot_push_rows klaviyo_consent klaviyo_events klaviyo_lists "
            "lemlist_push_rows lemlist_watchlist luma_contacts origami_rows resend_contact",
        "ne porte que des identifiants": "apollo_sequence_contacts lemlist_campaign_auto_review "
            "lemlist_campaign_start lemlist_launch_lead lemlist_mailbox mailpool_mailboxes "
            "mailpool_spam_checks nextmotion_invoice origami_campaign_launch "
            "origami_campaign_resume pennylane_act yousign_envoyer",
        "enrichissement ou recherche": "lemlist_enrich lemlist_enrich_bulk "
            "lemlist_enrich_lead pharow_act seranking_act",
        "statistiques et réglages : `to` est une date, `subject` un type de contenu": "metricool",
        "création dans un logiciel de gestion": "finkare_invoice payfit_act stripe_invoice",
        "appel libre : le serveur ne sait pas ce qu'il porte":
            "api_post make_run_scenario n8n_activate_workflow phantombuster_launch_agent "
            "routine_fire zapier_execute_action",
        "masqué par sa propre déclaration (arguments `personal`)": "skipcall_act",
        "audience publicitaire : personnes et entreprises masquées par `SECRET_TOOL_ARGS`":
            "linkedin_ads_act",
        "plateforme : comptes, organisations, agents, contenus":
            "oto_account_access oto_admin_agent_repair oto_admin_invite oto_admin_key_grant "
            "oto_admin_org_member oto_admin_signal oto_admin_tenant oto_apps oto_doc "
            "oto_fleet oto_function oto_group oto_instance oto_org oto_procedure oto_project "
            "oto_recipe oto_resource oto_resource_v2 oto_run_thread oto_trigger",
    }.items()}

#: Les champs libres qu'un outil de message laisse lisibles, avec leur raison.
_COMPTE = "le compte qui envoie"
_REGLAGE = "un réglage, une date ou un filtre"
_NOM_INTERNE = "le nom d'une campagne, d'une liste ou d'une étiquette"
_IDENTIFIANT = "un identifiant technique"
_FICHE = "la fiche d'une entreprise ou d'un connecteur, hors du message"
_PERSONNEL = "déjà en empreinte (argument `personal`)"
LISIBLES = {
    "ahrefs_act": {_REGLAGE: "scheduled_at"},
    "allo_act": {_COMPTE: "from_number allo_number email",
                 _NOM_INTERNE: "name color tags tag key label description options icon",
                 _FICHE: "fields prompt call_context sections url definition"},
    "amplemarket_act": {_NOM_INTERNE: "name owner type",
                        _REGLAGE: "options settings", _FICHE: "companies domains"},
    "apollo_act": {_REGLAGE: "surface due_at"},
    "apollo_email": {_REGLAGE: "stats reply_classes keywords date_range_mode date_min "
                               "date_max body_format"},
    "apollo_sequence": {_NOM_INTERNE: "name label_names"},
    "brevo_campaign": {_COMPTE: "sender", _NOM_INTERNE: "name",
                       _REGLAGE: "status statistics"},
    "brevo_send_email": {_COMPTE: "sender", _NOM_INTERNE: "tags", _REGLAGE: "scheduled_at"},
    "brevo_template": {_COMPTE: "sender", _NOM_INTERNE: "template_name tag"},
    "brevoauto_step": {_REGLAGE: "step_type step_name condition_node next_steps source"},
    "chat_act": {_IDENTIFIANT: "space", _COMPTE: "account"},
    "crisp_act": {_NOM_INTERNE: "segments"},
    "email_send": {_COMPTE: "from_email", _REGLAGE: "send_at"},
    "gmail": {_REGLAGE: "query sheet", _IDENTIFIANT: "reply_to reply_to_thread",
              _COMPTE: "account"},
    "gmail_act": {_IDENTIFIANT: "reply_to reply_to_thread", _COMPTE: "account"},
    "heyreach_act": {_PERSONNEL: "lead_url lead_profile_url",
                     _NOM_INTERNE: "name tags webhook_name", _REGLAGE: "webhook_url"},
    "instantly_act": {
        _PERSONNEL: "email first_name last_name phone personalization custom_variables "
                    "lead_email contacts search bl_value email_list eaccount "
                    "cc_address_email_list bcc_address_email_list",
        _FICHE: "company_name job_title website", _NOM_INTERNE: "name campaign",
        _IDENTIFIANT: "reply_to_uuid pl_value_lead", _REGLAGE: "target_hook_url campaign_schedule"},
    "lemlist_act": {_COMPTE: "send_user_email", _NOM_INTERNE: "name",
                    _REGLAGE: "mode filters"},
    "lemlist_campaign": {
        _COMPTE: "senders send_user", _NOM_INTERNE: "name",
        _REGLAGE: "timezone settings start_date end_date channels ab_selected state format"},
    "lemlist_create_lead": {_FICHE: "company_name job_title company_domain",
                            _COMPTE: "contact_owner", _REGLAGE: "timezone"},
    "lemlist_inbox": {_COMPTE: "draft_owner", _NOM_INTERNE: "label_name",
                      _REGLAGE: "channel"},
    "lemlist_lead": {_REGLAGE: "variable_names state crm filter_type"},
    "lemlist_sequence": {_REGLAGE: "variant"},
    "lemlist_task": {_COMPTE: "assigned_to", _REGLAGE: "task_type due_date priority filters"},
    "lightfield_act": {_COMPTE: "sender"},
    "lightfield_emails": {_COMPTE: "sender", _REGLAGE: "filters"},
    "linkedin_unipile_act": {_REGLAGE: "reaction action value api stage inbox budget",
                             _IDENTIFIANT: "shared_secret", _PERSONNEL: "code"},
    "luma_act": {_REGLAGE: "recipient_groups scheduled_for"},
    "luma_blasts": {_REGLAGE: "recipient_groups scheduled_for"},
    "luma_event_admin": {_FICHE: "fields"},
    "metricool_act": {_REGLAGE: "publication_date timezone providers"},
    "outlook": {_REGLAGE: "query folder sheet fields", _COMPTE: "mailbox",
                _IDENTIFIANT: "reply_to"},
    "outlook_act": {_REGLAGE: "destination", _IDENTIFIANT: "reply_to"},
    "productlane_act": {_COMPTE: "sender_name from_email"},
    "productlane_threads": {_REGLAGE: "status tab pain_level origin expand created_after "
                                      "created_before cursor"},
    "signwell_bulk_send": {_COMPTE: "custom_requester_name custom_requester_email user_email"},
    "signwell_document": {_REGLAGE: "fields"},
    "signwell_template": {_REGLAGE: "fields"},
    "slack_post_message": {_IDENTIFIANT: "channel thread_ts"},
    "waalaxy_prospect": {_REGLAGE: "origin"},
    "yousign_creer": {_REGLAGE: "message_livraison"},
}


@pytest.fixture(scope="module")
def servis():
    outils = asyncio.run(static_mcp().list_tools(run_middleware=False))
    return {t.name: t for t in outils}


def _proprietes(outil) -> dict:
    return outil.parameters.get("properties") or {}


def _compose(nom: str, outil) -> bool:
    """L'outil envoie (sa classe d'effet), ou en porte le signe : un destinataire, un
    objet, une op de brouillon ou de réponse."""
    declare = effets.EFFETS.get(nom)
    if declare is None or en_lecture(outil):
        return False
    par_op = effets.classes_par_op(nom)
    return ("envoyer" in par_op.values()
            or bool(_SIGNES & set(_proprietes(outil)))
            or any(_OP_DE_MESSAGE.search(op) for op, c in par_op.items()
                   if op and c != "lire"))


def _libre(nom: str, schema: dict) -> bool:
    """Un champ qui peut porter un texte ou une personne : ni un nombre, ni un booléen, ni
    un choix fermé, ni un identifiant (`id`, `_id`…)."""
    if nom == "op" or nom in ("id", "ids") or nom.endswith(("_id", "_ids")):
        return False
    formes = [f for f in schema.get("anyOf", [schema]) if f.get("type") != "null"]
    return any(not ({"enum", "const"} & set(f))
               and f.get("type", "object") in ("string", "array", "object") for f in formes)


def test_tout_outil_d_envoi_declare_son_message_ou_dit_pourquoi_non(servis):
    exemptes = set().union(*SANS_MESSAGE.values())
    declares = set(journal_messages.outils())
    oublies = sorted(n for n, t in servis.items() if _compose(n, t)
                     and n not in exemptes and n not in declares)
    assert not oublies, (
        "outils d'envoi dont le message irait au journal : déclarer leurs champs "
        f"(`MESSAGES` de providers/<connecteur>.py), ou dire ici pourquoi non : {oublies}")
    assert not exemptes & declares
    assert not (exemptes | declares) - set(servis), "outils qui ne sont plus servis"


def test_chaque_champ_libre_est_masque_ou_laisse_lisible_par_ecrit(servis):
    oublies, morts = {}, {}
    for nom, champs in journal_messages.outils().items():
        props = _proprietes(servis[nom])
        lisibles = set(" ".join(LISIBLES.get(nom, {}).values()).split())
        if vus := {c for c, s in props.items() if _libre(c, s)} - champs - lisibles:
            oublies[nom] = sorted(vus)
        if perdus := (champs | lisibles) - set(props) or champs & lisibles:
            morts[nom] = sorted(perdus)
    assert not oublies, f"champs ni masqués ni laissés lisibles par écrit : {oublies}"
    assert not morts, f"champs qui n'existent plus, ou déclarés deux fois : {morts}"
    assert set(LISIBLES) <= set(journal_messages.outils())


def test_ce_qui_se_dit_deja_personnel_l_est():
    for nom, raisons in LISIBLES.items():
        manquants = (set(raisons.get(_PERSONNEL, "").split())
                     - journal_secrets.secret_arg_names(nom))
        assert not manquants, (nom, manquants)


# ── le comportement ─────────────────────────────────────────────────────────────

ENVOI = {"op": "send", "to": ADRESSE, "subject": TEXTE, "body": TEXTE, "cc": ADRESSE,
         "attachments": [{"kind": "project_file", "filename": "releve-invente.pdf"}],
         "reply_to_thread": "fil-7", "account": "moi@exemple.invalid"}
FUITES = (TEXTE, ADRESSE, "releve-invente")


def _texte(ligne) -> str:
    return json.dumps(ligne, default=str, ensure_ascii=False)


def _sans_fuite(ligne) -> None:
    ecrit = _texte(ligne)
    assert not [f for f in FUITES if f in ecrit], ecrit


def test_un_envoi_direct_garde_l_empreinte_et_la_taille():
    args = calllog.truncated_args(ENVOI, tool="gmail_act")
    _sans_fuite(args)
    assert args["to"] == f"{journal_secrets.mask(ADRESSE)} ({len(ADRESSE)} characters)"
    assert args["attachments"].endswith("(1 items)")
    assert (args["op"], args["reply_to_thread"], args["account"]) == (
        "send", "fil-7", "moi@exemple.invalid")


@pytest.mark.parametrize("arguments", [ENVOI, json.dumps(ENVOI)], ids=["objet", "texte"])
def test_un_envoi_relaye_suit_la_meme_regle(arguments):
    args = calllog.truncated_args({"name": "gmail_act", "arguments": arguments},
                                  tool="oto_call")
    _sans_fuite(args)
    assert args["name"] == "gmail_act" and "fil-7" in args["arguments"]
    assert journal_messages.reduire(ADRESSE) in args["arguments"]


def test_une_recette_qui_envoie_suit_la_meme_regle():
    args = calllog.truncated_args(
        {"op": "publish", "slug": "relance",
         "recipe": {"tool": "gmail_act", "arguments": ENVOI}}, tool="oto_recipe")
    _sans_fuite(args)
    assert args["slug"] == "relance" and "gmail_act" in args["recipe"]


def test_un_texte_illisible_qui_cite_un_outil_de_message_ne_garde_que_sa_taille():
    coupe = json.dumps([{"name": "gmail_act", "arguments": ENVOI}])[:-1]
    _sans_fuite(calllog.truncated_args({"note": coupe}, tool="oto_run_thread"))


def test_la_cible_reste_nommee_quand_elle_declare_un_champ_name():
    assert "name" in journal_messages.champs("signwell_act")
    args = calllog.truncated_args(
        {"name": "signwell_act", "arguments": {"op": "send_document", "name": TEXTE}},
        tool="oto_call")
    _sans_fuite(args)
    assert args["name"] == "signwell_act"


def test_un_autre_outil_garde_ses_arguments():
    recu = {"subject": TEXTE, "to": ADRESSE, "query": "essai"}
    assert calllog.truncated_args(recu, tool="serper_search") == recu


def test_un_secret_garde_son_empreinte_seule():
    args = calllog.truncated_args({"email": ADRESSE, "text": TEXTE}, tool="instantly_act")
    assert args["email"] == journal_secrets.mask(ADRESSE)
    assert args["text"] == journal_messages.reduire(TEXTE)


def test_les_lignes_existantes_ne_sont_pas_reecrites():
    """La purge rétroactive lit `secret_arg_names_by_tool` : aucun de ces champs n'y est."""
    purge = journal_secrets.secret_arg_names_by_tool()
    assert "gmail_act" not in purge and "email_send" not in purge
    assert "text" not in purge["instantly_act"]


class _Refus(Exception):
    status_code = 422


def test_l_erreur_d_un_envoi_ne_garde_que_sa_nature():
    e = _Refus(f"invalid recipient {ADRESSE}: {TEXTE}")
    for tool, args in (("gmail_act", ENVOI), ("email_send", {"to": ADRESSE}),
                       ("gmail_act", {"op": "send", "draft_id": "b1"}),
                       ("oto_call", {"name": "gmail_act", "arguments": ENVOI}),
                       ("oto_call", {"name": "gmail_act", "arguments": json.dumps(ENVOI)})):
        assert calllog.erreur_journalisable(tool, e, args) == (
            "withheld: _Refus HTTP 422 (message withheld)")


def test_un_code_nomme_reste_lisible():
    from mcp.types import ErrorData
    e = McpError(ErrorData(code=-32602, message=ADRESSE, data={"code": "sender_not_allowed"}))
    assert calllog.erreur_journalisable("email_send", e, {"to": ADRESSE}) == (
        "withheld: sender_not_allowed (message withheld)")


def test_l_erreur_d_une_lecture_sans_message_se_garde():
    e = RuntimeError("message introuvable")
    assert calllog.erreur_journalisable("gmail", e, {"op": "get", "message_id": "m1"}) == (
        "message introuvable")
    assert calllog.erreur_journalisable("serper_search", e, {"to": "x"}) == (
        "message introuvable")


def test_une_op_illisible_ne_casse_pas_le_journal():
    assert journal_messages.tait_l_erreur("gmail_act", {"op": ["send"]})
    assert journal_messages.tait_l_erreur("gmail_act", {"op": "inconnue"})
    assert journal_messages.tait_l_erreur("gmail_act", "texte")


def test_ce_qui_a_lance_l_envoi_ne_recopie_pas_son_erreur():
    """Une recette relève l'échec de sa cible avec le texte servi à l'appelant."""
    releve: dict = {}
    calllog.noter_refus_de_la_cible(releve, "gmail_act", _Refus(ADRESSE), ENVOI)
    jeton = session_org.set_call_trace(releve)
    try:
        erreur = calllog.erreur_journalisable(
            "oto_recipe", RuntimeError(f"tool failed: {ADRESSE}"), {"op": "run", "slug": "r"})
    finally:
        session_org.reset_call_trace(jeton)
    assert erreur == "withheld: RuntimeError (message withheld)"
    calme: dict = {}
    calllog.noter_refus_de_la_cible(calme, "serper_search", _Refus("x"), {"q": "x"})
    assert not calme.get(calllog._MESSAGE_DE_LA_CIBLE)


@pytest.mark.parametrize("arguments", [ENVOI, {**ENVOI, "to": {"adresse": ADRESSE}}],
                         ids=["refus du fournisseur", "refus du schéma"])
def test_ni_l_enveloppe_ni_la_cible_ne_gardent_le_message(monkeypatch, arguments):
    """Le vrai `oto_call`, sous le vrai journal : la ligne de l'enveloppe et celle de la
    cible (`meta._trace_target_call`)."""
    from fastmcp import Client, FastMCP
    lignes: list[dict] = []

    async def sink(row):
        lignes.append(row)

    async def cible_au_journal(row):
        lignes.append(row)

    monkeypatch.setattr(calllog, "ecrire_ligne", cible_au_journal)
    m = FastMCP("t-messages")
    meta.register(m)

    async def gmail_act(op: str = "", to: str = "", subject: str = "", body: str = "",
                        cc: str = "", attachments: list = None, reply_to_thread: str = "",
                        account: str = "") -> dict:
        raise _Refus(f"invalid recipient {to}: {subject}")
    m.tool(gmail_act)
    m.add_middleware(calllog.ToolCallLogger(sink, server="oto"))

    releves: list[dict] = []
    poser = session_org.set_call_trace
    monkeypatch.setattr(session_org, "set_call_trace", lambda r: (releves.append(r), poser(r))[1])

    async def _go():
        async with Client(m) as c:
            await c.call_tool("oto_call", {"name": "gmail_act", "arguments": arguments},
                              raise_on_error=False)
        while calllog._PENDING:
            await asyncio.gather(*list(calllog._PENDING), return_exceptions=True)
    asyncio.run(_go())
    lignes = [ligne for ligne in lignes if ligne.get("kind") != "protocol"]
    assert {ligne["tool"] for ligne in lignes} == {"oto_call", "gmail_act"}
    for ligne in lignes:
        _sans_fuite(ligne)
        assert ligne["ok"] is False and ligne["error"], ligne
    # Le relevé de la cible dit à ce qui l'a lancée de taire l'erreur.
    assert any(r.get(calllog._MESSAGE_DE_LA_CIBLE) for r in releves)


@pytest.mark.parametrize("tool,arguments", [
    ("linkedin_unipile_search", {"keywords": "Camille Fictive", "api": "recruiter"}),
    ("linkedin_unipile_search", {"advanced_keywords": {"last_name": "Camille Fictive"}}),
    ("linkedin_unipile_search", {"recruiter_filters": {"first_name": "Camille Fictive",
                                                       "notes": "Camille Fictive"}}),
    ("linkedin_unipile_search", {"url": "https://example.test/?q=Camille Fictive"}),
    ("linkedin_unipile_recruiter", {"op": "pipeline", "project_id": "p1",
                                    "filters": {"tags": ["Camille Fictive"]}}),
    ("linkedin_unipile_recruiter", {"op": "projects", "keywords": "Camille Fictive"}),
])
def test_les_criteres_d_une_recherche_partent_en_empreinte_et_l_erreur_reste(tool, arguments):
    assert "Camille Fictive" not in _texte(calllog.truncated_args(arguments, tool=tool))
    assert calllog.erreur_journalisable(tool, RuntimeError("recherche refusée"), arguments) == (
        "recherche refusée")


def test_reduire_est_idempotent():
    une = journal_messages.reduire(TEXTE)
    assert journal_messages.reduire(une) == une
