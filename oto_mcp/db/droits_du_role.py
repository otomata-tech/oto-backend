"""La table des droits du rôle applicatif : ce que le service a le droit de faire.

Règle « Migrations » du socle (docs/role-applicatif.md) : la table est rejouée à chaque
livraison, dans la transaction de l'étape des migrations (`role_applicatif.appliquer`) :
tout est d'abord retiré au rôle, puis CETTE table est accordée. Un objet du schéma absent
d'ici, ou déclaré ici et absent du schéma, fait échouer la livraison : une table neuve
déclare ses droits dans le commit qui la crée (`tests/test_role_applicatif_droits.py`).

**Première version, au grain de la table** (relevé du 19/12/2026, schéma né par
`init_db`) : le DML complet sur chaque table, `SELECT` sur la vue, `USAGE` sur chaque
séquence. Ce qu'elle retire au service : le DDL, la propriété, `TRUNCATE`, `REFERENCES`,
`TRIGGER`, et le registre des migrations. Pourquoi pas plus fin d'emblée : le service
écrit aussi par SQL composé (purges et imports de périmètre, ré-adressage des comptes sur
toutes les colonnes `*_sub`, `ON CONFLICT DO UPDATE` qui exige `UPDATE`), qu'un relevé
textuel ne voit pas ; resserrer une table (ajout seul, `UPDATE` par colonne) se fait
table par table, prouvé par la suite jouée sous le rôle. Resserrée : `lectures_sensibles`
(ajout seul, purgée par sa fonction, `FONCTIONS`).

**Une séquence possédée par une colonne** (SERIAL, `OWNED BY`, identité) se déclare
« table.colonne », jamais par son nom : ce nom suit la table à sa naissance, pas à son
renommage, et une base historique garde l'ancien. Le GRANT vise le nom réel, lu dans le
catalogue (`role_applicatif.objets_du_schema`). Une séquence autonome se déclare par son
nom.
"""
from __future__ import annotations

#: Le DML complet d'une table.
DML = ("SELECT", "INSERT", "UPDATE", "DELETE")
#: Une vue : lue seulement.
LECTURE = ("SELECT",)
#: Une table en ajout seul : lue et augmentée ; elle se purge par une fonction déclarée
#: dans `FONCTIONS`.
AJOUT_SEUL = ("SELECT", "INSERT")
#: Une séquence : `nextval` (identifiants des `INSERT`).
SEQUENCE = ("USAGE",)

#: Réservés au propriétaire : aucun droit au rôle.
NON_ACCORDES = ("alembic_version",)

#: objet -> privilèges accordés au rôle applicatif, sur tout l'objet. L'objet est désigné
#: par son nom, sauf une séquence possédée par une colonne : « table.colonne ».
DROITS: dict[str, tuple[str, ...]] = {
    # --- tables
    "access_requests": DML,
    "access_shadow_l7": DML,
    "agent_alert_email_optouts": DML,
    "agent_alert_settings": DML,
    "agent_causes": DML,
    "agent_episodes": DML,
    "agent_health_settings": DML,
    "api_apps": DML,
    "apify_runs": DML,
    "apollo_phone_reveals": DML,
    "app_blobs": DML,
    "app_consents": DML,
    "app_files": DML,
    "app_projects": DML,
    "app_reads": DML,
    "app_revisions": DML,
    "app_row_files": DML,
    "app_table_access": DML,
    "app_trees": DML,
    "apps": DML,
    "aux_embeddings": DML,
    "billing_contracts": DML,
    "billing_identities": DML,
    "billing_invoices": DML,
    "billing_payments": DML,
    "blocks": DML,
    "connector_account_grants": DML,
    "connector_account_group_grants": DML,
    "connector_account_rules": DML,
    "connector_account_share_events": DML,
    "connector_availability": DML,
    "connector_credentials": DML,
    "connector_instances": DML,
    "connector_loan_events": DML,
    "connector_schemas": DML,
    "connector_selection_reconciled": DML,
    "connector_selection_removed": DML,
    "connector_selection_seeded": DML,
    "connector_settings": DML,
    "copilot_attachments": DML,
    "copilot_slack_events": DML,
    "copilot_slack_threads": DML,
    "copilot_spend": DML,
    "copilot_threads": DML,
    "copilot_undos": DML,
    "credential_disparitions": DML,
    "credit_balances": DML,
    "credit_holds": DML,
    "credit_movements": DML,
    "credit_payer_modes": DML,
    "credit_scale_lines": DML,
    "credit_scales": DML,
    "datastore_cell_sources": DML,
    "datastore_row_comments": DML,
    "datastore_row_embeddings": DML,
    "datastore_row_revisions": DML,
    "datastore_rows": DML,
    "doc_change_requests": DML,
    "doc_chunk_embeddings": DML,
    "doc_comments": DML,
    "doc_embeddings": DML,
    "doc_links": DML,
    "doc_revisions": DML,
    "docs": DML,
    "doctrine_library": DML,
    "embed_consommation": DML,
    "embed_sources": DML,
    "empreintes_2fa": DML,
    "function_versions": DML,
    "functions": DML,
    "grant_counters": DML,
    "grants": DML,
    "group_disabled_tools": DML,
    "guide_revisions": DML,
    "higgsfield_jobs": DML,
    "images_connues": DML,
    "images_connues_orgs": DML,
    "jev_jobs": DML,
    "journal_archive_passages": DML,
    "journal_archives": DML,
    "journal_jobs_jour": DML,
    "journal_jours_consolides": DML,
    "journal_totaux_jour": DML,
    "large_upload_slots": DML,
    "lectures_sensibles": AJOUT_SEUL,
    "lectures_sensibles_conservation": DML,
    "legal_acceptance_events": DML,
    "legal_acceptances": DML,
    "limite_refus_jour": DML,
    "nodes": DML,
    "option_comps": DML,
    "org_disabled_tools": DML,
    "org_entitlements": DML,
    "org_erasures": DML,
    "org_favorites": DML,
    "org_group_members": DML,
    "org_groups": DML,
    "org_instruction_revisions": DML,
    "org_instructions": DML,
    "org_invitations": DML,
    "org_member_events": DML,
    "org_members": DML,
    "org_model_subscription_limits": DML,
    "org_model_subscription_modes": DML,
    "org_service_accounts": DML,
    "org_subscriptions": DML,
    "orgs": DML,
    "outreach_optouts": DML,
    "outreach_sends": DML,
    "platform_instructions": DML,
    "platform_key_rate": DML,
    "portee_elargissements": DML,
    "procedure_comments": DML,
    "process_readers_digest_optouts": DML,
    "process_share_readers": DML,
    "process_shares": DML,
    "profile_embeddings": DML,
    "project_activity": DML,
    "project_file_texts": DML,
    "project_files": DML,
    "project_links": DML,
    "projects": DML,
    "recipe_versions": DML,
    "recipes": DML,
    "resource_grants": DML,
    "revocations_comptes": DML,
    "run_messages": DML,
    "runner_fleets": DML,
    "runner_hook_deliveries": DML,
    "runner_jobs": DML,
    "runner_platform_depots": DML,
    "runner_platform_workers": DML,
    "runner_trigger_links": DML,
    "runner_triggers": DML,
    "runner_workers": DML,
    "runs": DML,
    "scheduled_emails": DML,
    "signal_digest_optouts": DML,
    "slack_agent_posts": DML,
    "spend_blocks": DML,
    "sub_aliases": DML,
    "subscription_states": DML,
    "tenant_admins": DML,
    "tenant_legal_docs": DML,
    "tenants": DML,
    "tool_calls": DML,
    "transcription_jobs": DML,
    "unipile_accounts": DML,
    "unipile_operated_accounts": DML,
    "unipile_pending": DML,
    "unipile_sending_limits": DML,
    "unipile_sending_log": DML,
    "upload_tokens_used": DML,
    "usage": DML,
    "usage_org": DML,
    "usage_signal_occurrences": DML,
    "usage_signals": DML,
    "user_account_profile": DML,
    "user_api_tokens": DML,
    "user_datastores": DML,
    "user_disabled_tools": DML,
    "user_enabled_tools": DML,
    "user_model_subscription_loans": DML,
    "user_model_subscription_orgs": DML,
    "user_model_subscriptions": DML,
    "user_selected_connectors": DML,
    "users": DML,
    # --- vues
    "guide_library": LECTURE,
    # --- séquences possédées par une colonne : « table.colonne », pas leur nom (une base
    # historique garde `tool_call_log_id_seq` pour `tool_calls.id`, née `tool_call_log`).
    "access_requests.id": SEQUENCE,
    "agent_episodes.id": SEQUENCE,
    "api_apps.id": SEQUENCE,
    "app_consents.id": SEQUENCE,
    "app_files.id": SEQUENCE,
    "app_revisions.id": SEQUENCE,
    "app_row_files.id": SEQUENCE,
    "app_trees.id": SEQUENCE,
    "apps.id": SEQUENCE,
    "billing_invoices.id": SEQUENCE,
    "billing_payments.id": SEQUENCE,
    "blocks.id": SEQUENCE,
    "connector_account_rules.id": SEQUENCE,
    "connector_account_share_events.id": SEQUENCE,
    "connector_instances.id": SEQUENCE,
    "connector_loan_events.id": SEQUENCE,
    "credential_disparitions.id": SEQUENCE,
    "credit_movements.id": SEQUENCE,
    "datastore_row_comments.id": SEQUENCE,
    "datastore_row_revisions.id": SEQUENCE,
    "doc_change_requests.id": SEQUENCE,
    "doc_comments.id": SEQUENCE,
    "doc_revisions.id": SEQUENCE,
    "docs.id": SEQUENCE,
    "doctrine_library.id": SEQUENCE,
    "function_versions.id": SEQUENCE,
    "functions.id": SEQUENCE,
    "grants.id": SEQUENCE,
    "guide_revisions.id": SEQUENCE,
    "jev_jobs.id": SEQUENCE,
    "journal_archive_passages.id": SEQUENCE,
    "large_upload_slots.id": SEQUENCE,
    "lectures_sensibles.id": SEQUENCE,
    "legal_acceptance_events.id": SEQUENCE,
    "nodes.id": SEQUENCE,
    "org_erasures.id": SEQUENCE,
    "org_groups.id": SEQUENCE,
    "org_instructions.id": SEQUENCE,
    "org_invitations.id": SEQUENCE,
    "org_member_events.id": SEQUENCE,
    "orgs.id": SEQUENCE,
    "outreach_sends.id": SEQUENCE,
    "portee_elargissements.id": SEQUENCE,
    "procedure_comments.id": SEQUENCE,
    "process_shares.id": SEQUENCE,
    "project_activity.id": SEQUENCE,
    "project_files.id": SEQUENCE,
    "project_links.id": SEQUENCE,
    "projects.id": SEQUENCE,
    "recipe_versions.id": SEQUENCE,
    "recipes.id": SEQUENCE,
    "run_messages.id": SEQUENCE,
    "runner_fleets.id": SEQUENCE,
    "runner_hook_deliveries.id": SEQUENCE,
    "runner_jobs.id": SEQUENCE,
    "runner_trigger_links.id": SEQUENCE,
    "runner_triggers.id": SEQUENCE,
    "scheduled_emails.id": SEQUENCE,
    "tenants.id": SEQUENCE,
    "tool_calls.id": SEQUENCE,
    "transcription_jobs.id": SEQUENCE,
    "unipile_sending_log.id": SEQUENCE,
    "usage_signal_occurrences.id": SEQUENCE,
    "usage_signals.id": SEQUENCE,
    "user_api_tokens.id": SEQUENCE,
    "user_datastores.id": SEQUENCE,
    # --- séquences autonomes, sans colonne propriétaire : leur nom.
    "resource_grants_share_id_seq": SEQUENCE,
}

#: Droits encore accordés en plus de `DROITS`, que le contrôle ne compte ni en manque ni en
#: trop : la livraison les accorde, un état où ils manquent reste admis au démarrage et
#: par la sonde.
TOLERES: dict[str, tuple[str, ...]] = {}

#: fonction (nom et arguments, tels que `pg_get_function_identity_arguments` les écrit)
#: -> privilèges accordés au rôle applicatif. La livraison retire tout EXECUTE accordé au
#: rôle dans le schéma, puis accorde ceux-ci ; la sonde les compare.
FONCTIONS: dict[str, tuple[str, ...]] = {
    # La purge du journal des lectures sensibles (`db/lectures_sensibles.FONCTION_PURGE`).
    "lectures_sensibles_purger()": ("EXECUTE",),
}
