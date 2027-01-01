"""Le classement DÉCLARÉ de chaque table du schéma, face au périmètre d'un propriétaire.

Chaque table du schéma réel (celui que monte `init_db`, pas une reconstitution) a
exactement une entrée ici, dans l'une des quatre classes :

- **possédée** : une règle directe dit quelles lignes appartiennent au périmètre ;
- **indirecte** : la ligne hérite de son parent (`Via` seulement) ;
- **instance** : l'état propre de l'instance — la cible naît avec le sien, rien ne part ;
- **exclue** : la ligne appartient au propriétaire mais NE PART PAS, pour une raison
  écrite (notre commerce, ADR 0070 §3.1). La règle reste déclarée : le manifeste
  COMPTE ce qui n'est pas parti, il ne le tait pas.

Une entrée peut nommer une VUE SIMPLE (une seule table sous-jacente) plutôt que sa
table : `decouverte.verifier_classement` la résout en la table physique. C'est le cas
de la bibliothèque publique, que le code ne désigne que par sa vue.

⚠️ Une table absente d'ici est un REFUS (`decouverte.verifier_classement`), jamais un
oubli : c'est ce qui empêche l'export de rater la table ajoutée demain. Ajouter une
table au schéma, c'est la classer ici dans le même commit — le test
`tests/export_perimetre/test_classement_couvre_schema.py` rougit sinon.

`secrets` nomme les colonnes chiffrées avec NOTRE clé maîtresse (inutilisables par la
cible, et dont l'AAD contient l'identité du propriétaire) ; `hors_base` celles qui
désignent un objet de l'Object Storage, à copier à part.

`JOURNAL` nomme le JOURNAL d'appels et sa colonne d'horodatage : l'essentiel des
lignes d'un périmètre. Il peut voyager HORS de la fenêtre de coupure, par tranches de
dates (`sans_journal`, `journal`) ; l'export par défaut l'emporte avec le reste.

`comptes` nomme les colonnes-COMPTE d'une table possédée par org : la ligne est celle
d'UN compte dans l'org (sa préférence, son journal, son abonnement), et la colonne dit
lequel. Ce compte peut être un ANCIEN membre, hors périmètre : la ligne est alors
rattachée à son jumeau ou omise (`comptes`). Une colonne qui trace seulement l'AUTEUR
d'un geste sur un objet de l'org (`created_by`, `actor_sub`, `edited_by`…) n'en est pas :
l'objet est à l'org, pas à son auteur. Les règles ajoutent les leurs (`comptes_de`).

`purge_seule` désigne, d'une table exportée, des lignes que l'export NE PREND PAS et que
les deux purges (tenant, effacement d'org) retirent : une ligne sans org, à son auteur.
L'export garde sa règle, donc son contenu et sa relecture à l'import (`regle_de_purge`).

`naissance` nomme, d'une table exportée, les lignes que la NAISSANCE de l'instance y sème
(`init_db`, et lui seul) : `(colonne, valeur)`. Ce sont les siennes, jamais celles d'un
propriétaire, et l'import les trouve sur toute cible : il les tolère, et rien d'autre
(`importation.controler_vierge`). Un démarrage de l'app en sème d'autres (les guides
plateforme dans `nodes` et `blocks`), que l'import heurterait : elles ne sont PAS de la
naissance. `test_classement_couvre_schema.py` tient la liste égale à ce qu'`init_db` sème.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..ownership import TYPE_RESSOURCE_DATASTORE, TYPE_RESSOURCE_PROCEDURE
from .regles import (Compte, Ou, ParEntite, ParGroupe, ParOrg, ParOrgSansParent, ParSub,
                     ParSubSansOrg, ParTenant, Regle, Via)

POSSEDEE = "possedee"
INDIRECTE = "indirecte"
INSTANCE = "instance"
EXCLUE = "exclue"
EXPORTEES = (POSSEDEE, INDIRECTE)


@dataclass(frozen=True)
class Table:
    classe: str
    regle: Regle | None = None
    raison: str = ""
    secrets: tuple[str, ...] = ()
    hors_base: tuple[str, ...] = ()
    # Un PARTAGE : la ligne ne part que si son destinataire est aussi du périmètre ;
    # sinon elle est omise, et comptée au manifeste (décision du 28/09/2026).
    destinataire: Regle | None = None
    comptes: tuple[str, ...] = ()
    # Les lignes que la naissance de l'instance (`init_db`) sème : `(colonne, valeur)`.
    naissance: tuple[str, str] | None = None
    # Des lignes hors de l'export, que les purges retirent en plus de celles de `regle`.
    purge_seule: Regle | None = None


def possedee(regle: Regle, raison: str = "", *, secrets: tuple[str, ...] = (),
             hors_base: tuple[str, ...] = (), destinataire: Regle | None = None,
             comptes: tuple[str, ...] = (), naissance: tuple[str, str] | None = None,
             purge_seule: Regle | None = None) -> Table:
    return Table(POSSEDEE, regle, raison, secrets, hors_base, destinataire, comptes,
                 naissance, purge_seule)


def indirecte(regle: Regle, raison: str = "", *, secrets: tuple[str, ...] = (),
              hors_base: tuple[str, ...] = (), destinataire: Regle | None = None,
              comptes: tuple[str, ...] = ()) -> Table:
    return Table(INDIRECTE, regle, raison, secrets, hors_base, destinataire, comptes)


def comptes_de(entree: Table) -> tuple[Compte, ...]:
    """Les colonnes-compte d'une table exportée : les déclarées, puis celles que ses
    règles connaissent (`Regle.comptes`), une fois chacune."""
    if entree.classe not in EXPORTEES:
        return ()
    tous = (*(Compte.colonne_simple(c) for c in entree.comptes), *entree.regle.comptes(),
            *(entree.destinataire.comptes() if entree.destinataire else ()))
    uniques: dict[str, Compte] = {}
    for k in tous:
        uniques.setdefault(k.colonne, k)
    return tuple(uniques.values())


def regle_de_purge(entree: Table) -> Regle | None:
    """La règle des deux purges : celle de l'export, plus `purge_seule`."""
    if entree.purge_seule is None:
        return entree.regle
    return Ou((entree.regle, entree.purge_seule))


def instance(raison: str) -> Table:
    return Table(INSTANCE, None, raison)


def exclue(regle: Regle, raison: str) -> Table:
    return Table(EXCLUE, regle, raison)


# `org_id` NULLABLE : la ligne sans org est celle de son compte.
_ORG_OU_COMPTE = Ou((ParOrg(), ParSubSansOrg()))
_COMMERCE = "notre commerce (ADR 0070 §3.1) : repris par oto-commerce, jamais embarqué"
_DOCS = Via("docs", ("doc_id",))
_APPS = Via("apps", ("app_id",))
_PROJETS = Via("projects", ("project_id",))
_TABLEAUX = Via("user_datastores", ("ns_id",))

CLASSEMENT: dict[str, Table] = {
    # ── identité, orgs, équipes ────────────────────────────────────────────────
    "users": possedee(ParSub(), hors_base=("avatar_url",)),
    "user_account_profile": possedee(ParSub()),
    "user_api_tokens": possedee(ParSub(), "jetons HACHÉS : ils restent valides si la "
                                "cible accepte le même format de jeton"),
    "sub_aliases": possedee(ParSub("new_sub")),
    "orgs": possedee(ParOrg("id"), hors_base=("logo_url",)),
    "org_members": possedee(ParOrg()),
    "org_member_events": possedee(ParOrg(), comptes=("sub",)),
    "org_service_accounts": exclue(ParOrg(), "le compte de service de l'org et ses clés "
                                   "(#1188) : un secret émis ne voyage pas, la cible en "
                                   "émet de nouvelles"),
    # Un partage en attente (`partage_en_attente.py`) n'a pas d'org : il part avec qui l'a
    # émis, et avec qui y a répondu (son compte et son adresse y sont).
    "org_invitations": possedee(ParOrg(), purge_seule=Ou((
        ParSubSansOrg("invited_by"), ParSubSansOrg("accepted_sub"),
        ParSubSansOrg("declined_sub")))),
    "org_groups": possedee(ParOrg()),
    "org_group_members": indirecte(Via("org_groups", ("group_id",))),
    "org_disabled_tools": possedee(ParOrg()),
    "group_disabled_tools": possedee(ParGroupe()),
    "user_disabled_tools": possedee(ParOrg(), comptes=("sub",)),
    "user_enabled_tools": possedee(ParOrg(), comptes=("sub",)),
    # Le tenant du périmètre PART (décision du 28/09/2026) : il devient la ligne 1 de
    # la cible, les clés qui le désignent y sont remappées (`importation`). Ses admins
    # partent s'ils sont des comptes du périmètre ; les nôtres restent.
    "tenants": possedee(ParTenant(), naissance=("id", "1")),
    "tenant_admins": possedee(ParSub()),
    "tenant_legal_docs": indirecte(Via("tenants", ("tenant_slug",), ("slug",), fk=False)),
    # ── contenu : projets, pages, tableaux, nœuds, procédures, fonctions ───────
    "projects": possedee(ParEntite()),
    "project_activity": indirecte(_PROJETS),
    "project_links": indirecte(_PROJETS),
    "project_files": indirecte(_PROJETS, hors_base=("s3_key", "public_url")),
    "large_upload_slots": exclue(_PROJETS, "dépôt de gros fichier en cours : un état "
                                 "éphémère, compté pour le plafond de l'org, qui ne "
                                 "survit pas à une bascule (son lien signé non plus)"),
    "objets_a_retirer": exclue(Ou((Via("projects", ("project_id",), fk=False),
                                   _ORG_OU_COMPTE)),
                               "objet déjà retiré de l'application, qui attend son "
                               "effacement du stockage d'ici : rien à emporter"),
    "project_file_texts": indirecte(Via("project_files", ("file_id",))),
    "docs": indirecte(_PROJETS, secrets=("public_token_enc",)),
    "doc_revisions": indirecte(_DOCS),
    "apps": possedee(ParEntite()),
    "app_projects": indirecte(_APPS),
    "app_files": indirecte(_APPS, hors_base=("s3_key",), comptes=("sub",)),
    # Le tableau supprimé laisse la ligne de fichier (et son objet) jusqu'à la purge : elle
    # reste à l'org où le tableau vivait à sa suppression.
    "app_row_files": possedee(Ou((_TABLEAUX, ParOrgSansParent("ns_id"))),
                              hors_base=("s3_key",), comptes=("uploaded_by",)),
    "app_row_file_deletions": exclue(ParOrg(), "la trace des retraits de fichiers joints "
                                     "reste à l'instance où ils ont eu lieu, qui la purge"),
    "app_revisions": indirecte(_APPS),
    # Les arbres d'une app en plusieurs fichiers et leurs contenus : un lien LOGIQUE à
    # l'app (`app_id` sans clé étrangère, `db/schema/apps.py::ARBRES`).
    "app_trees": indirecte(Via("apps", ("app_id",), fk=False)),
    "app_blobs": indirecte(Via("apps", ("app_id",), fk=False)),
    "app_consents": indirecte(_APPS, "le journal des gestes d'app part avec son app",
                              comptes=("sub",)),
    "app_table_access": indirecte(_APPS, "l'accès par l'app part avec son app, si son "
                                  "principal est du périmètre", comptes=("granted_by",),
                                  destinataire=ParEntite("principal_type", "principal_id")),
    "app_reads": indirecte(_APPS, "le journal des lectures d'app part avec son app",
                           comptes=("sub",)),
    "doc_links": indirecte(Via("docs", ("from_doc",))),
    "doc_change_requests": indirecte(_DOCS),
    "doc_comments": indirecte(_DOCS),
    "doc_embeddings": indirecte(_DOCS),
    "doc_chunk_embeddings": indirecte(_DOCS),
    "aux_embeddings": indirecte(
        Ou((Via("projects", ("ref",), fk=False, quand=("kind", "brief")),
            Via("nodes", ("ref",), fk=False, quand=("kind", "node")),
            Via("org_instructions", ("ref",), fk=False, quand=("kind", "procedure")),
            Via("project_files", ("ref",), fk=False, quand=("kind", "file")))),
        "les lignes `kind='guide'` portent un id de l'ancienne table `guides`, retirée : "
        "inattribuables, elles ne partent pas"),
    "user_datastores": possedee(ParEntite()),
    "datastore_rows": indirecte(_TABLEAUX),
    "datastore_row_revisions": indirecte(_TABLEAUX),
    "datastore_row_comments": indirecte(_TABLEAUX),
    "datastore_cell_sources": indirecte(_TABLEAUX),
    "profile_embeddings": indirecte(Via("user_account_profile", ("sub",), ("sub",))),
    "datastore_row_embeddings": indirecte(
        Via("datastore_rows", ("ns_id", "row_id"), ("ns_id", "row_id"))),
    "nodes": possedee(ParEntite(), "les nœuds `platform`/`tenant` (guides semés au "
                      "démarrage) sont ceux de l'instance"),
    "blocks": indirecte(Via("nodes", ("node_id",))),
    # Les versions gardées d'un guide n'ont pas de FK vers son nœud (un guide supprimé
    # garde les siennes) : elles se rattachent par la même clé de propriétaire.
    "guide_revisions": possedee(ParEntite(), "les versions des guides `platform`/`tenant` "
                                "sont celles de l'instance"),
    "org_instructions": possedee(Ou((ParOrg(), ParEntite()))),
    "org_instruction_revisions": possedee(Ou((ParOrg(), ParEntite()))),
    # La bibliothèque publique se nomme par sa VUE, comme partout dans le code (#526 :
    # son renommage physique ne doit être qu'un DDL) ; la découverte la résout en sa table.
    "guide_library": possedee(
        Ou((ParOrg("author_org_id"), ParOrg("source_org_id"))),
        "une entrée publiée part avec l'org qui l'a écrite ; celles de la plateforme restent"),
    "functions": possedee(ParEntite()),
    "function_versions": indirecte(Via("functions", ("function_id",))),
    "recipes": possedee(ParEntite()),
    "recipe_versions": indirecte(Via("recipes", ("recipe_id",))),
    "resource_grants": indirecte(
        Ou((Via("user_datastores", ("resource_id",), fk=False, texte=True,
                quand=("resource_type", TYPE_RESSOURCE_DATASTORE)),
            Via("projects", ("resource_id",), fk=False, texte=True,
                quand=("resource_type", "project")),
            Via("org_instructions", ("resource_id",), fk=False, texte=True,
                quand=("resource_type", TYPE_RESSOURCE_PROCEDURE)),
            Via("docs", ("resource_id",), fk=False, texte=True,
                quand=("resource_type", "doc")),
            Via("apps", ("resource_id",), fk=False, texte=True,
                quand=("resource_type", "app")),
            Via("runner_triggers", ("resource_id",), fk=False, texte=True,
                quand=("resource_type", "runner_trigger")))),
        "un partage part avec sa RESSOURCE, si son principal est du périmètre",
        destinataire=ParEntite("principal_type", "principal_id")),
    # ── connecteurs et coffre ──────────────────────────────────────────────────
    "connector_credentials": possedee(ParEntite("entity_type", "entity_id"),
                                      secrets=("secret_enc",)),
    "connector_instances": possedee(ParEntite()),
    "connector_loan_events": possedee(ParEntite("entity_type", "entity_id"),
                                      "le journal des prêts suit la ligne du coffre prêtée"),
    # Les règles d'accès d'un compte (#1499) sont à l'org du compte ; leur sujet nommé
    # peut être un ANCIEN membre : la règle est rattachée à son jumeau ou omise.
    "connector_account_rules": possedee(ParOrg(), comptes=("subject_user",)),
    "connector_account_share_events": possedee(ParOrg(), "le journal des partages suit "
                                               "l'org du compte"),
    "connector_availability": possedee(ParEntite("scope_type", "scope_id"),
                                       "les lignes `platform` (semées par `init_db`) et "
                                       "`tenant` sont celles de l'instance",
                                       naissance=("scope_type", "platform")),
    "connector_settings": possedee(ParEntite("scope_type", "scope_id")),
    "connector_selection_removed": possedee(ParOrg(), comptes=("sub",)),
    # Les sentinelles des backfills de démarrage vivent sous `org_id = 0` (`selection`).
    "connector_selection_seeded": possedee(ParOrg(), comptes=("sub",),
                                           naissance=("org_id", "0")),
    "user_selected_connectors": possedee(ParOrg(), comptes=("sub",)),
    "connector_selection_reconciled": exclue(ParOrg(), "une marque de cache (une clé "
                                             "utilisable installe son connecteur) : son absence "
                                             "fait recalculer à la session suivante"),
    "connector_account_grants": possedee(ParSub("owner_sub")),
    "connector_account_group_grants": possedee(ParSub("owner_sub")),
    "credential_disparitions": possedee(ParOrg()),
    "grants": possedee(ParEntite("grantor_kind", "grantor_id"),
                       "une arête part avec qui l'accorde, si son bénéficiaire est du "
                       "périmètre ; celles que la plateforme accorde sont notre offre "
                       "(ADR 0070 §6)",
                       destinataire=ParEntite("grantee_kind", "grantee_id")),
    "grant_counters": indirecte(Via("grants", ("grant_id",))),
    "images_connues": instance("registre des images connues des apps et de leurs copies "
                               "média, partagé par les orgs qui les ont apprises : il se "
                               "réapprend sur la cible (`oto-mcp maintenance "
                               "images-connues-reprise` pour les HTML d'app enregistrés)"),
    "images_connues_orgs": exclue(ParOrg(), "rattachement d'une image connue à une org "
                                  "qui l'a apprise : état de l'instance, réappris sur la "
                                  "cible avec le registre"),
    "connector_schemas": instance("cache des schémas d'outils, reconstruit par l'instance"),
    "apollo_phone_reveals": exclue(_ORG_OU_COMPTE,
                                   "commandes de reveal Apollo de trente jours, adressées "
                                   "à l'URL de réception de CETTE instance : la cible ne "
                                   "recevrait jamais leurs livraisons, et le sondage "
                                   "d'Apollo les relit pendant la même fenêtre"),
    # ── messagerie hébergée ────────────────────────────────────────────────────
    "unipile_accounts": possedee(ParOrg(), comptes=("sub",)),
    "unipile_operated_accounts": possedee(ParSub()),
    # limites d'envoi posées par le titulaire du compte : un réglage à lui, il part avec lui.
    "unipile_sending_limits": possedee(ParSub()),
    "unipile_sending_log": exclue(ParSub(), "compte glissant des envois des 7 derniers "
                                  "jours : il ne sert que la fenêtre en cours, purgé "
                                  "au-delà de 8 jours"),
    "unipile_pending": exclue(ParSub(), "connexion en cours : un état éphémère, qui ne "
                              "survit pas à une bascule"),
    # ── runner, abonnements de modèle, transcription ───────────────────────────
    "runs": possedee(_ORG_OU_COMPTE),
    "run_messages": indirecte(Via("runs", ("run_id",), ("run_id",))),
    "runner_jobs": possedee(ParOrg(), comptes=("sub",)),
    "runner_fleets": possedee(ParOrg(), comptes=("sub",)),
    "runner_triggers": possedee(ParOrg(), secrets=("hook_signing_secret_enc",),
                                comptes=("sub", "updated_by")),
    "runner_hook_deliveries": possedee(ParOrg()),
    "runner_trigger_links": possedee(ParOrg(), comptes=("created_by",)),
    "slack_agent_posts": possedee(ParOrg()),
    # où l'org est prévenue qu'un agent ne fonctionne plus (canal ou personne Slack) :
    # un réglage de l'org, il part avec elle.
    "agent_alert_settings": possedee(ParOrg()),
    # le choix de l'org sur la réparation automatique de ses agents : un réglage de
    # l'org, il part avec elle.
    "agent_health_settings": possedee(ParOrg()),
    # les pages et tableaux épinglés dans l'org : partagés (`owner_sub` NULL) ou
    # PERSONNELS d'un membre (`owner_sub` = son compte, la ligne est celle d'UN compte
    # dans l'org) ; `added_by` = l'auteur du geste, pas un compte. Ils partent avec elle.
    "org_favorites": possedee(ParOrg(), comptes=("owner_sub",)),
    # les applications de Custom API de l'org (adresse, mode, actions — jamais un secret) :
    # un réglage de l'org, elles partent avec elle ; `created_by`/`updated_by` = auteurs.
    "api_apps": possedee(ParOrg()),
    "apify_runs": exclue(_ORG_OU_COMPTE, "suivi de la clé PLATEFORME de l'instance d'origine : "
                         "ses runs ne se relèvent qu'avec cette clé, et le coût relevé "
                         "part avec le journal"),
    "higgsfield_jobs": exclue(_ORG_OU_COMPTE, "suivi de la clé PLATEFORME de l'instance d'origine : "
                              "ses travaux ne se relèvent qu'avec cette clé, et le prix "
                              "facturé part avec le journal"),
    "agent_episodes": exclue(ParOrg(), "état d'exploitation de la PLATEFORME sur les agents "
                             "de l'org (pannes, relances, diagnostics d'opérateur) : la "
                             "boucle le reconstruit sur la cible à partir de `runner_jobs`"),
    "agent_causes": instance("catalogue de la PLATEFORME des causes de panne d'agent, une "
                             "par empreinte de motif, sans org ni propriétaire : la boucle "
                             "le remplit sur la cible, un opérateur y redécide"),
    "access_requests": possedee(ParOrg()),
    "copilot_threads": exclue(_ORG_OU_COMPTE, "conversation de l'agent intégré : un état de travail éphémère (le journal des appels, lui, part)"),
    "copilot_undos": exclue(ParSub(), "annulation offerte, valable une heure"),
    "copilot_spend": exclue(ParSub(), "dépense du jour de l'agent intégré : le plafond ne lit que le jour courant"),
    "copilot_attachments": exclue(_ORG_OU_COMPTE, "fichier joint à un message de l'agent intégré : montré au modèle le temps d'un tour, purgé avec les conversations"),
    "copilot_slack_threads": exclue(ParSub(), "où vit, dans Slack, une conversation de l'agent intégré : un rangement éphémère, il suit la conversation (qui n'est pas exportée)"),
    "copilot_slack_events": instance("messages de Slack déjà pris en charge par l'agent intégré : un registre de déduplication de quelques jours, sans propriétaire"),
    "runner_workers": possedee(ParOrg()),
    "runner_platform_workers": instance("les exécutants de plateforme : l'infrastructure "
                                        "de l'instance"),
    "runner_platform_depots": instance("les dépôts vus par les exécutants de plateforme"),
    "user_model_subscriptions": possedee(ParSub(), "`sandbox_id` désigne un bac à sable "
                                         "hors base"),
    "user_model_subscription_loans": possedee(ParOrg(), comptes=("sub",)),
    "user_model_subscription_orgs": possedee(ParOrg(), comptes=("sub",)),
    "org_model_subscription_limits": possedee(ParOrg()),
    "org_model_subscription_modes": possedee(ParOrg()),
    "transcription_jobs": indirecte(_PROJETS, secrets=("api_key_enc",),
                                    hors_base=("audio_key",)),
    "jev_jobs": possedee(_ORG_OU_COMPTE, comptes=("sub",)),
    # ── journal, usage, signaux ────────────────────────────────────────────────
    "tool_calls": possedee(_ORG_OU_COMPTE, "tout l'historique (décision du 28/09/2026) ; "
                           "ses mois archivés au froid ne partent pas ; au jour J, il "
                           "voyage à part, par tranches (`JOURNAL`)"),
    # Le journal des lectures sensibles (#2029) est la preuve du responsable de
    # traitement : il part avec l'org. `utilisateur_id` trace l'AUTEUR d'une lecture, pas
    # un compte dans l'org : pas une colonne-compte. `xact_id` est dérivé (vidé à
    # l'import, `transformation.DERIVEES`) : un xid n'a de sens que dans son cluster.
    "lectures_sensibles": possedee(ParOrg(), "journal des lectures sensibles : la preuve "
                                   "de l'org, en ajout seul"),
    "lectures_sensibles_conservation": possedee(ParOrg(), "durée de conservation de ce "
                                                "journal, posée par la plateforme"),
    "journal_archives": instance("registre des mois archivés au froid : les archives "
                                 "mêlent tous les propriétaires, hors base"),
    "embed_sources": instance("file d'indexation sémantique de l'instance : réservations "
                              "et échecs, recalculés par la cible à sa propre indexation"),
    "embed_consommation": instance("tokens d'embedding facturés à l'instance, par jour"),
    "journal_archive_passages": instance("passages de l'archive du journal de "
                                         "l'instance : son exploitation, sans propriétaire"),
    # Les totaux par jour (#1147) sont DÉRIVÉS du journal : la cible les recalcule du
    # sien (`scripts/rattraper_journal_jour.py`) une fois le journal versé — ses lecteurs
    # refusent d'ici là une fenêtre qui couvre un journal non consolidé.
    "journal_jours_consolides": instance("registre des jours du journal consolidés, "
                                         "dérivé du journal de l'instance"),
    "journal_totaux_jour": instance("totaux par jour du journal, dérivés du journal de "
                                    "l'instance, qui les recalcule"),
    "journal_jobs_jour": instance("jobs distincts par jour du journal, dérivés du "
                                  "journal de l'instance, qui les recalcule"),
    "platform_key_rate": instance("fenêtre de débit des clés plateforme de "
                                  "l'instance (F-051) : éphémère, une minute"),
    "credit_scales": instance("barème du budget d'unités, versé par le commerce de "
                              "l'instance"),
    "credit_scale_lines": instance("lignes du barème du budget d'unités, versé par le "
                                   "commerce de l'instance"),
    "credit_balances": instance("soldes du budget d'unités : la cible reçoit un solde "
                                "d'ouverture de son commerce"),
    "credit_holds": instance("réservations en vol du budget d'unités de l'instance"),
    "credit_movements": instance("mouvements du budget d'unités de l'instance, relus par "
                                 "son commerce"),
    "subscription_states": exclue(ParOrg(), "état d'abonnement poussé par le commerce, qui "
                                  "le tient : il le repousse à l'instance cible"),
    "spend_blocks": exclue(ParOrg(), "blocages du jour poussés par le commerce : il les "
                           "repousse à sa prochaine évaluation, et chacun finit à minuit UTC"),
    "limite_refus_jour": instance("palmarès des refus des limiteurs de l'instance "
                                  "(#1232) : empreintes, trente jours"),
    "usage": possedee(ParSub(), "compteurs par compte, sans org"),
    "usage_org": possedee(ParOrg(), "compteur du jour de l'org sur une clé plateforme "
                          "à quota par org"),
    "usage_signals": possedee(_ORG_OU_COMPTE),
    "usage_signal_occurrences": indirecte(Via("usage_signals", ("signal_id",)),
                                          comptes=("sub",)),
    "access_shadow_l7": possedee(ParOrg()),
    "portee_elargissements": possedee(Ou((ParOrg(), ParSubSansOrg("acteur_sub")))),
    "signal_digest_optouts": possedee(ParSub()),
    # Partage d'une procédure par lien : le lien est à l'org de la procédure, ses
    # lecteurs suivent leur lien, le refus du résumé est à la personne.
    # Le lien d'une procédure personnelle n'a pas d'org : il part avec son auteur.
    "process_shares": possedee(ParOrg(), secrets=("token_enc",),
                               purge_seule=ParSubSansOrg("created_by")),
    "procedure_comments": indirecte(Via("org_instructions", ("instruction_id",), fk=False)),
    "process_share_readers": indirecte(Via("process_shares", ("share_id",)),
                                       "un lecteur part avec le lien qu'il a lu"),
    "process_readers_digest_optouts": possedee(ParSub()),
    "agent_alert_email_optouts": possedee(ParSub()),
    "scheduled_emails": possedee(Ou((ParOrg(), ParSubSansOrg("created_by")))),
    # ── commerce, légal, relances : les nôtres ─────────────────────────────────
    "org_subscriptions": exclue(ParOrg(), _COMMERCE),
    "billing_payments": exclue(ParOrg(), _COMMERCE),
    "billing_invoices": exclue(ParOrg(), _COMMERCE),
    "billing_identities": exclue(ParOrg(), _COMMERCE),
    "billing_contracts": exclue(ParOrg(), _COMMERCE),
    "option_comps": exclue(ParEntite("entity_type", "entity_id"), _COMMERCE),
    # Trois portées (#1089) : l'org, une personne dans l'org, une personne PARTOUT
    # (`org_id` NULL) — la dernière ne se lit que par le compte.
    "org_entitlements": exclue(_ORG_OU_COMPTE,
                               "droits déclarés posés par notre commerce ; "
                               "l'instance cible déclare les siens (décision du 28/09/2026)"),
    "legal_acceptances": exclue(ParSub(), "preuve d'acceptation de NOS documents légaux "
                                "(décision du 28/09/2026)"),
    "legal_acceptance_events": exclue(ParSub(), "preuve d'acceptation de NOS documents "
                                      "légaux"),
    "outreach_sends": exclue(ParSub(), "nos relances de plateforme"),
    "outreach_optouts": exclue(ParSub(), "nos relances de plateforme"),
    "empreintes_2fa": exclue(ParSub(), "empreinte des facteurs de double authentification "
                             "d'un compte de NOTRE annuaire : la cible a le sien, et la "
                             "pose à la première livraison de son webhook"),
    "revocations_comptes": exclue(ParSub(), "instant avant lequel les jetons d'un compte "
                                  "de NOTRE annuaire sont refusés : ces jetons ne sont "
                                  "pas servis par la cible"),
    "org_erasures": exclue(ParOrg(), "la preuve de NOS effacements d'org (RGPD art. 5 "
                           "§2) : elle reste chez l'instance qui a effacé"),
    # Le budget d'unités (`docs/credits-au-moment-de-l-appel.md`) est VERSÉ par le
    # commerce de l'instance, qui le relit par son curseur : la cible reçoit le sien de
    # son propre commerce (un solde d'ouverture), jamais une copie de celui-ci.
    "credit_payer_modes": exclue(ParOrg(), "qui paie dans une org : versé par le commerce "
                                 "de l'instance"),
    # ── l'instance ─────────────────────────────────────────────────────────────
    "alembic_version": instance("la version du schéma : la cible pose la sienne à sa "
                                "naissance (#969)"),
    "objets_a_retirer_debut": instance("depuis quand cette base a la file des objets à "
                                       "retirer du stockage"),
    "platform_instructions": instance("le socle d'instructions de la plateforme"),
    "upload_tokens_used": instance("anti-rejeu des jetons signés par NOTRE clé (upload, state de flux)"),
}


# ── ce qu'un déclencheur écrit pendant une suppression ──────────────────────────────
# Table → celle dont un DELETE y écrit une ligne (un déclencheur de la base journalise la
# suppression). Une purge les vide donc APRÈS leur source, sinon la ligne écrite en
# chemin survivrait ; et elle en supprime plus qu'elle n'en a compté au départ.
# Confronté aux déclencheurs réels par `test_classement_couvre_schema.py`.
NOURRIES_PAR_DECLENCHEUR = {
    "connector_account_share_events": "connector_account_rules",
    "datastore_row_revisions": "datastore_rows",
}


# ── le journal hors fenêtre (#1088) ────────────────────────────────────────────────
# Mesuré sur une vraie copie : 4,33 M des 4,47 M lignes d'un périmètre sont des appels
# du journal, et l'essentiel des ~99 min d'export et d'import. Il se transfère à part.
JOURNAL = {"tool_calls": "created_at"}          # table du journal → colonne d'horodatage
# Les faits qui RECONSTRUISENT un run (`deploy/archive_tool_calls.py`, `RUN_FACTS`) : la
# source de vérité des runs. Une tranche peut les emporter TOUS, quelle que soit leur date
# (`--faits-de-run-complets`) ; le reste du journal ne part que sur sa fenêtre.
FAITS_DE_RUN = {"tool_calls": ("tool", ("run_start", "run_finish"))}   # colonne, valeurs
RAISON_JOURNAL = ("journal hors fenêtre : il se verse à part, par tranches de dates, "
                  "dans l'instance déjà importée (`oto-mcp perimetre journal`)")


def sans_journal(classement: dict[str, Table]) -> dict[str, Table]:
    """Le classement de l'export SANS journal : le journal y devient `exclue` — il ne part
    pas avec le reste, le manifeste le compte, et une table qui y renverrait (clé ou
    `Via`) est refusée comme toute référence vers ce qui ne part pas."""
    return {t: exclue(e.regle, RAISON_JOURNAL) if t in JOURNAL else e
            for t, e in classement.items()}
