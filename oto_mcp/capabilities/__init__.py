"""Couche capacité (ADR 0009) : descripteurs co-déclarés + adaptateurs MCP/REST.

Importer les modules de domaine ICI peuple `registry.CAPABILITIES` à l'import
du package — avant que `server.py` / `api/routes.py` ne bouclent dessus.
"""
from . import _mcp_adapter, _rest_adapter, registry
import oto_mcp.capabilities.orgs.core  # noqa: F401 — peuple registry.CAPABILITIES (org.use_org)
import oto_mcp.capabilities.orgs.members  # noqa: F401 — org.member.{add,set_role,remove}
import oto_mcp.capabilities.orgs.secrets  # noqa: F401 — org.secret.{set,delete}
import oto_mcp.capabilities.orgs.update  # noqa: F401 — org.update (rename / re-describe)
import oto_mcp.capabilities.orgs.admin  # noqa: F401 — org.admin.create + org.entitlement.{grant,revoke}
# Avant `orgs.reads`, qui s'en sert pour la fiche admin : l'ordre de la table de routes
# se lit ici, pas dans un import de module.
import oto_mcp.capabilities.droits_admin  # noqa: F401 — admin.entitlement.list (droits déclarés, oto-app#13)
import oto_mcp.capabilities.orgs.reads  # noqa: F401 — org.list/get/admin.list/get + member/secret/entitlement.list
import oto_mcp.capabilities.orgs.field_filters  # noqa: F401 — org.field_filters.{get,set} (ADR 0015)
import oto_mcp.capabilities.orgs.email_settings  # noqa: F401 — org.email_settings.{get,set} (envoi per-org)
import oto_mcp.capabilities.orgs.mfa  # noqa: F401 — org.mfa.{get,set} (MFA obligatoire par org, miroir Logto)
import oto_mcp.capabilities.orgs.favoris  # noqa: F401 — org.favorites.{list,add,remove} (pages, tableaux et apps épinglés pour l'org)
import oto_mcp.capabilities.orgs.model_subscriptions  # noqa: F401 — org.model_subscriptions.{get,set,set_mode} (plafond, pool d'org)
import oto_mcp.capabilities.orgs.model_regions  # noqa: F401 — org.model_regions.{get,set} (modèles qui tournent en Chine)
import oto_mcp.capabilities.orgs.slack  # noqa: F401 — org.slack.{get,set} (l'app Slack ne répond qu'à qui la tague)
import oto_mcp.capabilities.orgs.apps_act_as  # noqa: F401 — org.apps_act_as.{get,set} (apps qui prêtent l'accès d'une personne)
import oto_mcp.capabilities.orgs.models  # noqa: F401 — org.models.{get,set,claude_plans_only} (modèles éteints par l'org)
from . import scheduled_emails  # noqa: F401 — org.scheduled_email.{list,cancel} (envoi différé)
import oto_mcp.capabilities.orgs.invites  # noqa: F401 — org.invite.{create,list,revoke,accept}
# Invitation PLATEFORME (feature cascade, sommet) — onboarding admin, org cible optionnelle.
from . import platform_invites  # noqa: F401 — platform.invite.{create,list,revoke}
from . import users_admin  # noqa: F401 — platform.user.{list,get,set_role}, platform.{key,org}.{grant,revoke}_key, platform.option.set
from . import account_suspension  # noqa: F401 — admin.account (pause d'un compte : neutraliser sans rien détruire)
from . import org_suspension  # noqa: F401 — admin.org_suspension (suspendre une org : essai fini, impayé)
from . import outreach  # noqa: F401 — admin.outreach (relance des comptes jamais actifs)
from . import instance_health  # noqa: F401 — admin.instance_health (session d'un tiers vivante ?, #863)
from . import vault_health  # noqa: F401 — admin.vault_health (scan credentials indéchiffrables, #72)
from . import agent_repair  # noqa: F401 — admin.agent_repair (épisodes de panne des agents hébergés, et leurs soins)
from . import agent_alerts  # noqa: F401 — org.agent_alerts.* (Réglages ▸ Alertes : où une org est prévenue qu'un agent ne fonctionne plus)
from . import agent_health  # noqa: F401 — org.agent_health.get (l'onglet Santé : ce qui attend le client, ce qui est à nous, ce que le médecin a réparé)
from . import agent_causes_admin  # noqa: F401 — admin.agent_causes.* (approuver les causes que le médecin propose)
from . import platform_balances  # noqa: F401 — admin.platform_balances (solde de chaque clé plateforme)
from . import platform_model_spend  # noqa: F401 — admin.model_spend (relevé Anthropic contre le journal)
from . import guides_semis  # noqa: F401 — admin.guides_semis (le dépôt est-il servi ?, oto#236)
from . import tenants_admin  # noqa: F401 — admin.tenant{s,_console} (suivi de l'étage tenant, ADR 0052)
from . import tenant_keys  # noqa: F401 — admin.tenant_key{s,_set,_clear} (la clé de connecteur d'un tenant, L-clés PR 1)
from . import tenant_apps  # noqa: F401 — admin.tenant_app{s,_set,_clear} (l'app OAuth d'un tenant, scopée à son slug)
from . import tenant_connectors  # noqa: F401 — admin.tenant_connector{s,_set,_clear} (le plafond d'activation d'un tenant)
from . import tenant_admins  # noqa: F401 — admin.tenant_admin{s,_add,_remove} (le rôle « admin de tenant », L-clés PR 2)
from . import tenant_desactivation  # noqa: F401 — admin.tenant_disablement (désactiver un tenant, #1165)
from . import tenant_grants  # noqa: F401 — admin.tenant_org_{grants,grant,revoke} (l'arête tenant→org de 0053, L-clés PR 2)
from . import access_shadow_admin  # noqa: F401 — admin.access_shadow (fenêtre de double lecture L7, ADR 0053)
from . import unipile_seats  # noqa: F401 — admin.unipile_seats + admin.unipile_seat_release
from . import editor_apps  # noqa: F401 — platform.editor_app.{list,set,delete} (app OAuth d'oto)
# Sous-palier groupe (ADR 0012) — départements/équipes + chef d'équipe.
import oto_mcp.capabilities.groups.core  # noqa: F401 — group.create/list/list_mine/use/clear/get/update/delete
import oto_mcp.capabilities.groups.members  # noqa: F401 — group.member.{add,set_role,remove}
import oto_mcp.capabilities.groups.invites  # noqa: F401 — group.invite.{create,list,revoke} (invitation d'équipe)
import oto_mcp.capabilities.groups.secrets  # noqa: F401 — group.secret.{set,delete}
import oto_mcp.capabilities.groups.guide  # noqa: F401 — group.instruction.{list,get,set,delete,versions,revert}
# Signaux d'usage (ADR 0017) — feedback volontaire sur un outil + remontée des manques.
from . import usage  # noqa: F401 — usage.feedback (signal=tool_feedback|gap) + projections
# Lentilles monitoring + console d'investigation (après usage : la console réutilise ses handlers).
from . import monitoring  # noqa: F401 — monitoring.{summary,rest,connectors,funnel,calls,call} + oto_admin_monitoring
from . import me_legal  # noqa: F401 — me.legal.{get,accept} (gate d'acceptation légale)
from . import desktop_handoff  # noqa: F401 — desktop.handoff (connexion d'un client de bureau par le navigateur)
from .datastore import schema_keys as _ds_schema_keys  # noqa: F401 — datastore.schema_keys (déclaration servie, oto#56)
from . import legal_proof  # noqa: F401 — admin.legal_proof (la PREUVE d'acceptation, oto#42 lot 2)
from . import tenant_legal_docs_admin  # noqa: F401 — admin.legal_docs.{list,set,delete} (override par tenant)
# Guide & instructions d'org (ADR 0009) — CRUD guide + usage, membre + admin.
import oto_mcp.capabilities.orgs.instructions  # noqa: F401 — org.{guide.*, instruction.*}
# Bibliothèque publique de guides (marketplace) — list/get/publish/fork/unpublish.
from . import guide_library  # noqa: F401 — library.{list,get,publish,fork,unpublish}
# Sélection de connecteurs (marketplace, ADR 0019) — me/select/pause/unselect.
import oto_mcp.capabilities.connectors.selection  # noqa: F401 — connectors.{me,select,pause,unselect}
import oto_mcp.capabilities.connectors.identities  # noqa: F401 — connectors.{identities,set_default_identity} (ADR 0024)
import oto_mcp.capabilities.connectors.connect  # noqa: F401 — me.connector_connect (POST /api/me/connectors/{name}/connect, chemin FIXE)
import oto_mcp.capabilities.connectors.complete  # noqa: F401 — me.connector_complete (POST /api/me/connectors/{name}/complete)
import oto_mcp.capabilities.connectors.connect_link  # noqa: F401 — connector.connect (oto_connector_connect : la page où la personne connecte)
from . import microsoft_admin_consent  # noqa: F401 — me.microsoft_admin_consent (POST /api/me/connectors/microsoft/admin-consent ; outil microsoft_admin_consent)
from . import salesforce_connect  # noqa: F401 — départ du consentement Salesforce (flux commun, chemin fixe /connect)
from . import zoho_connect  # noqa: F401 — départ du consentement Zoho (flux commun) + me.zoho_analytics_orgs
import oto_mcp.capabilities.connectors.verify  # noqa: F401 — connectors.verify (sonde de credential — MCP via oto_instance op=verify)
# Credential PERSONNEL (pose/état/retrait) — REST-only, un secret ne passe pas
# en argument d'outil. Ex-routes écrites à la main d'`api/routes.py` (#121).
from . import me_credentials  # noqa: F401 — me.credential.{get,set,clear}
# Mes ABONNEMENTS de modèles (OTO-130) — REST-only. Aucun identifiant ne s'y
# pose : la personne se connecte DANS son sandbox, et la session n'en sort pas.
from . import me_abonnements  # noqa: F401 — me.model_subscriptions.{list,remove,set_limit,…}
# Connexion par SESSION NAVIGATEUR (ADR 0026) — l'autre voie de pose d'un credential,
# par un login humain dans un navigateur hébergé. Ex-routes écrites à la main (#121).
from . import browser_sessions  # noqa: F401 — me.browser_session.{start,finalize}
# Plafond DUR d'org (ADR 0022) — override d'activation per-org, éditable org_admin.
import oto_mcp.capabilities.connectors.activation  # noqa: F401 — connectors.activation.{org_list,set_org,clear_org}
import oto_mcp.capabilities.connectors.cle_perso  # noqa: F401 — connectors.personal_key_policy.{org_list,set_org} (#1239)
# Niveau d'accès d'un connecteur OAuth (org puis équipe, restrict-only) et l'app OAuth
# dédiée d'une org ou d'une équipe (REST seule : un secret brut).
import oto_mcp.capabilities.connectors.access_level  # noqa: F401 — connectors.access_level.{org_get,set_org,clear_org,group_get,set_group,clear_group}
import oto_mcp.capabilities.connectors.oauth_app  # noqa: F401 — connectors.oauth_app.{org_get,set_org,clear_org,group_get,set_group,clear_group}
# Plafond par lancement Apify d'une org (03/11/2026), borné par la plateforme.
import oto_mcp.capabilities.connectors.apify_charge_cap  # noqa: F401 — connectors.apify.charge_cap.{org_get,set_org}
# Palier PLATEFORME de la même famille (#121) — cran d'activation global + accès
# plateforme (ADR 0010 B4, ADR 0044 §H). Ex-routes écrites à la main : les paliers org
# et équipe étaient déjà des capacités, c'est l'étage qui manquait.
from . import platform_connectors  # noqa: F401 — platform.connector.{activation_*,access_*}
# Messagerie hébergée Unipile côté MEMBRE (#121) — connecter / réconcilier / lire /
# délier. Ex-routes écrites à la main ; le WEBHOOK reste écrit à la main (non
# authentifié par nature, gardé par un nonce).
from . import unipile_me  # noqa: F401 — me.unipile.{connect,reconcile,status,disconnect}
from . import unipile_limits  # noqa: F401 — me.unipile.{limits,limits_set} (limites d'envoi LinkedIn)
# VERBES du consentement OAuth per-user (#121) — démarrer / lire / déconnecter, pour les
# Google (multi-compte). ⚠️ Ce module a porté deux fédérations MCP (atlassian,
# folkmcp) jusqu'au 2026-09-09 — d'où son nom, gardé avec les clés servies
# `me.federation.google.*` (ADR 0069). Ex-routes écrites
# à la main ; les CALLBACKS restent écrits à la main (302 sans auth, hors du moule).
from . import federated_oauth  # noqa: F401 — me.federation.google.*
# Statut/déconnexion OAuth GÉNÉRIQUES (oto-dashboard#125) — chemin fixe qui ne nomme pas
# le connecteur, symétrique de `me.connector_connect` pour les items 2/3 de #125.
# `me.federation.google.*` ci-dessus RESTE en place : import APRÈS, `oauth_status`
# réutilise `FederationDisconnected`.
import oto_mcp.capabilities.connectors.oauth_status  # noqa: F401 — me.connector_{status,disconnect}
# JETONS API `oto_` + CLÉS PLATEFORME (#121) — ex-routes écrites à la main. Les six
# routes de jetons portent `RestBinding.allow_api_token=False` : un jeton ne fabrique
# pas de jeton. C'est ce cran, absent de l'adaptateur jusqu'ici, qui les y retenait.
from . import api_tokens  # noqa: F401 — me.token.*, platform.token.*, platform.key.{list,create,delete}
from . import org_api_keys  # noqa: F401 — org.api_key.{list,create,delete}
from . import transfer_scope  # noqa: F401 — org.transfer_scope (ce qu'un jeton de lecture d'org laisse)
from . import org_read_tokens  # noqa: F401 — org.read_token.{list,delete} (les jetons qui lisent l'org)
# Ce qui reste de forme JSON dans les images et les fichiers de projet (#121). Leurs
# voisines multipart et l'export ZIP sont hors du moule par CONSTRUCTION et restent
# écrites à la main, reclassées NATURE.
from . import media_and_files  # noqa: F401 — me.avatar.clear, org.logo.clear, me.project_file.*
# Toolbox du MEMBRE (#121) — ex-routes écrites à la main : liste, registre, bascule
# de visibilité, fiche, test. ⚠️ Six d'un bloc : `…/tools/registry` doit précéder
# `…/tools/{name}`, et l'ordre des bindings est l'ordre de déclaration du module.
from . import tools_me  # noqa: F401 — me.tools.{list,registry,disable,enable,detail,call}
# Denylist de TOOLS par org/équipe — remplace l'ancienne baseline allowlist (retirée 3951a57).
from . import tools_visibility  # noqa: F401 — tools.{org,group}_{list,hide,unhide}
# Partage d'instance (ADR 0044) — le propriétaire PRÊTE sa clé à un pair (share_side — MCP via oto_instance op=lend).
import oto_mcp.capabilities.connectors.sharing  # noqa: F401 — connectors.lend_instance
# Autorisation de compte connecteur partagé (#55) — le propriétaire accorde l'opération de SON compte.
import oto_mcp.capabilities.connectors.account_grants  # noqa: F401 — connectors.account_grants.{list,grant,revoke}
# Forcer un connecteur dans la toolbox d'un membre (ADR 0031) — override positif (allow).
import oto_mcp.capabilities.connectors.force  # noqa: F401 — connectors.force.member (MCP via oto_connector op=force)
# Projection lecture du coffre en instances possédées nommées (ADR 0038 B4).
import oto_mcp.capabilities.connectors.instances  # noqa: F401 — connectors.instances.list (ADR 0038 B4)
import oto_mcp.capabilities.connectors.api_operations  # noqa: F401 — custom_api.operations.{get,set,import} (connecteur `api`)
import oto_mcp.capabilities.connectors.api_apps  # noqa: F401 — custom_api.apps.{list,get,create,update,import,connect,remove} (applications du connecteur `api`)
# Console admin consolidée par concept (ADR 0009, fusion *_op) — réutilise les handlers
# de domaine. À importer APRÈS eux (orgs_admin/reads/members, users_admin).
from . import admin_console  # noqa: F401 — admin.{org,org_member,user,key_grant,guide,signal}
# Console connecteurs consolidée (ADR 0047 B1, fusion *_op) — porte les 6 tools MCP de la
# famille (activation/access/connector/instance/identity/account_access) ; les modules
# ci-dessus gardent leurs faces REST. À importer APRÈS eux.
import oto_mcp.capabilities.connectors.console  # noqa: F401 — connectors.console.{activation,access_level,access,connector,instance,identity,account_access}
# Partage d'une procédure par lien (/p/<token>) et ses lecteurs — AVANT la console
# procédures, qui en reprend les handlers en op=share_*.
from . import partages_procedure  # noqa: F401 — org.instruction.share.{get,write,readers} + me.process_share.{read,copy}
# Console procédures (ADR 0047 B2) — oto_procedure (guide membre + bibliothèque publique).
from . import procedure_console  # noqa: F401 — org.procedure.console
from . import commentaires_procedure  # noqa: F401 — me.procedure.{comments,comment,delete_comment}
from . import commentaires_doc  # noqa: F401 — me.doc.{comments,comment,delete_comment}
# Console org/équipe (ADR 0047 B3) — oto_org, oto_org_settings, oto_group, oto_scheduled_emails.
from . import org_console  # noqa: F401 — org.console + org.settings.console + group.console + org.scheduled_emails.console
# Export du journal d'audit org-scopé (oto-backend#67) — REST-only, org_admin.
from . import apps_retraits  # noqa: F401 — org.file_deletions (GET /api/orgs/{id}/file-deletions)
from . import audit_log  # noqa: F401 — org.audit_log.export (GET /api/orgs/{id}/audit-log/export)
# Observabilité au niveau ORG (après monitoring + audit_log : elle rebranche leurs
# handlers) — les lentilles plateforme bornées à SON org, pour l'org_admin.
from . import org_monitoring  # noqa: F401 — org.monitoring.* (oto_org_monitoring, /api/orgs/{id}/monitoring/*)
# L'API d'administration du COMMERCE, sous l'identité de service (#1069) — REST seule.
from . import service_commerce  # noqa: F401 — service.{orgs,org.members,org.usage,org.entitlement*}
# Le port du budget d'unités, sous la même identité de service — REST seule.
from . import service_credits  # noqa: F401 — service.credits.* + service.org.credits.payer_mode
# Gouvernance générique des ressources possédées (ADR 0030) — transfert/partage
# d'un objet possédé (datastore pilote), owner ∪ escalade roles.py.
from . import resources  # noqa: F401 — resources.govern (oto_resource)
from . import resources_v2  # noqa: F401 — resources.govern.v2 (oto_resource_v2, BÊTA)
# Catalogue du registre de capacités (ADR 0030) — alimente l'object-browser admin.
from . import capabilities_catalog  # noqa: F401 — admin.capabilities + admin.openapi (GET /api/admin/{capabilities,openapi.json})
# Vue de transparence « contexte agent » (otomata-private#49) — ce que Claude reçoit.
from . import agent_context  # noqa: F401 — me.agent_context (GET /api/me/agent-context)
# La boîte à outils de l'agent, calculée par la fonction du handshake (ADR 0050 §E10, oto#166).
from . import agent_toolbox  # noqa: F401 — me.agent_toolbox (GET /api/me/agent-toolbox)
# Guides ON-DEMAND (ADR 0042) — surface REST des how-to (miroir de l'outil MCP oto_guide).
from . import guides  # noqa: F401 — me.guide (MCP oto_guide) + me.guides.{list,get,set,delete} (REST)
# Le COMPTE (#121) — ex-routes écrites à la main d'`api/routes.py` : `GET /api/me`
# est la première requête de tout front qui se branche, et l'OpenAPI n'en décrivait rien.
from . import me_account  # noqa: F401 — me.{get,calls,activity_summary}
from . import recent_changes  # noqa: F401 — me.recent_changes (dernières pages/procédures modifiées, oto#191)
# Préférence de langue de l'UI dashboard (niveau USER, REST-only).
from . import user_locale  # noqa: F401 — me.locale.set (PUT /api/me/locale)
# Alertes de ses agents par courriel : les recevoir ou non (niveau USER, REST-only).
from . import agent_alert_emails  # noqa: F401 — me.agent_alert_emails.{get,set}
# Fiche profil « situation avec oto » (surface REST de oto_profile, édition dashboard).
from . import profile  # noqa: F401 — me.profile.{get,set} (GET/PUT /api/me/profile)
# Blocs d'instructions plateforme A/B (#50) — édition admin plateforme.
from . import platform_instructions  # noqa: F401 — platform.instructions (oto_admin_platform_instructions)
# Projet — couche d'organisation (modèle produit 2026-06-27, owned resource ADR 0030).
from . import projects  # noqa: F401 — me.project (oto_project, POST /api/me/projects)
from . import project_files  # noqa: F401 — me.project_files (oto_project_files, MCP-only, ADR 0032 §3)
from . import transcription  # noqa: F401 — me.transcription.{create,read} (POST /api/me/projects/{id}/transcriptions, GET /api/me/transcriptions/{id}, ADR 0074)
from . import kb  # noqa: F401 — me.kb (REST seule : projet de documents historique = zone Documents)
from . import search  # noqa: F401 — me.search (oto_search, lot 3 Ship 1)
from . import shell  # noqa: F401 — me.shell (/shell v0, surface nœuds précoce)
from . import node_edit  # noqa: F401 — me.node.edit (oto_node_edit)
from . import node_view  # noqa: F401 — me.node (lecture d'un nœud, surface précoce)
from . import node_rows  # noqa: F401 — me.node.rows (lignes d'un tableau, curseur)
import oto_mcp.capabilities.docs.core  # noqa: F401 — me.doc (oto_doc, POST /api/me/docs) — pages d'un projet
import oto_mcp.capabilities.apps  # noqa: F401 — me.app (oto_apps, POST /api/me/apps) — apps d'un projet
import oto_mcp.capabilities.apps_appel  # noqa: F401 — me.app.call (POST /api/me/apps/{app_id}/call) — une app ouverte, auteur ∩ lecteur
from . import uploads  # noqa: F401 — me.upload_url (oto_upload_url) — push out-of-bande de gros contenu (#105)
# Journal de travail du datastore (ADR 0046 b4) — parcours d'une ligne + activité du tableau.
import oto_mcp.capabilities.datastore.activity  # noqa: F401 — me.datastore.{row_activity,activity} (REST-only)
import oto_mcp.capabilities.datastore.column_sources  # noqa: F401 — me.datastore.column_sources (REST-only)
# File de travail côté application (signal #362) — réserver depuis un front web.
import oto_mcp.capabilities.datastore.claim  # noqa: F401 — me.datastore.{claim_next,claim_row} (REST-only)
import oto_mcp.capabilities.datastore.schema  # noqa: F401 — me.datastore.{get,set}_schema (MCP data_get_schema + REST)
# Partage nominatif d'un tableau (#302) — contrat du client HTTP d'oto-core.
import oto_mcp.capabilities.datastore.sharing  # noqa: F401 — me.datastore.{list_shares,share,unshare}
import oto_mcp.capabilities.datastore.partages_recus  # noqa: F401 — me.datastore.shared_with_me (REST-only, oto#160)
# Le tableau lui-même (#302) — lister/créer/renommer/supprimer/ouvrir, ex-routes écrites
# à la main : mêmes chemins, entrée ET sortie déclarées.
import oto_mcp.capabilities.datastore.datastores  # noqa: F401 — me.datastore.{list,create,delete,rename}_namespace + url
# Les lignes (#302) — page/fiche/écriture/suppression/file/agrégat, ex-routes écrites
# à la main. Deux corps LIBRES (les colonnes du tableau), déclarés comme tels.
import oto_mcp.capabilities.datastore.rows  # noqa: F401 — me.datastore.{list_rows,append_row,get_row,update_row,delete_row,release_claim,queue,aggregate}
# Purge d'une colonne morte (#296) — après un renommage, l'ancienne clé piège les agents.
import oto_mcp.capabilities.datastore.columns  # noqa: F401 — me.datastore.drop_column (MCP data_drop_column)
# Historique d'une ligne (oto#273 M3) — le journal des révisions, valeurs comprises. APRÈS `rows`.
# Mise à jour PAR FILTRE — une règle posée côté serveur, sans `_id` dans le contexte.
import oto_mcp.capabilities.datastore.update_where  # noqa: F401 — me.datastore.update_where (MCP data_update_where + REST)
import oto_mcp.capabilities.datastore.history  # noqa: F401 — me.datastore.row_history (MCP data_row_history + REST)
import oto_mcp.capabilities.datastore.comments  # noqa: F401 — me.datastore.{row_comments,comment_counts,row_comment,delete_row_comment}
import oto_mcp.capabilities.datastore.forms  # noqa: F401 — me.datastore.form (MCP data_form + REST POST /api/me/forms : formulaires publics)
# Les écrivains de service d'un tableau — APRÈS `rows`, dont il reprend le moteur du lot.
import oto_mcp.capabilities.datastore.ecrivains_de_service  # noqa: F401 — me.datastore.service_writer{s.list,.put,.delete} + service.datastore.write_rows (REST)
from . import demandes_acces  # noqa: F401 — me.access_requests.{create,list,approve,decline,cancel,remind} (REST)
import oto_mcp.capabilities.connectors.waterfall_plan  # noqa: F401 — me.waterfall_plan (REST only: the cascade a screen shows)
from . import automation  # noqa: F401 — me.automation.fire (MCP routine_fire + REST)
from . import run_thread  # noqa: F401 — runs.thread append/read (MCP oto_run_thread + REST) — chantier runner R1
from . import runner_jobs  # noqa: F401 — runner.jobs (REST-only, worker) — chantier runner R2
from . import runner_triggers  # noqa: F401 — runner.triggers (MCP oto_trigger + REST) — chantier runner R3
from . import runner_fleets  # noqa: F401 — runner.fleets (MCP oto_fleet + REST) — chantier runner R4
from . import runner_workers  # noqa: F401 — platform.runner.worker (REST seule, super admin) — workers = secrets de machine
from . import functions  # noqa: F401 — me.function (MCP oto_function + REST) — ADR 0073, code pur exécuté par Oto
from . import recipes  # noqa: F401 — me.recipe (MCP oto_recipe) — recettes connecteur → tableau, sans modèle
import oto_mcp.capabilities.copilot.routes  # noqa: F401 — copilot.{turn,client_result,approval,revert} (REST seule) — l'agent intégré
from . import org_erasure  # noqa: F401 — org.erasure{,_confirm} + service.org.erasure{s,_ack} (REST seule) — effacer une org, RGPD art. 17
from . import lectures_sensibles  # noqa: F401 — service.org.connector_reads (REST seule, read_audit) + org.connector_reads.retention.get + platform.org.connector_reads.retention.set — #2029

__all__ = ["registry", "_mcp_adapter", "_rest_adapter"]
