"""DDL du store : l'ASSEMBLAGE des fragments par domaine.

Le DDL lui-même vit dans `db/schema/<domaine>.py` (un module par domaine) ; ce
fichier ne fait qu'une chose, et elle est structurante : il les concatène dans un
**ordre explicite et figé**. PostgreSQL crée les tables dans l'ordre du DDL — une
FK vers une table pas encore créée échoue sur une base VIERGE (#151 sur `orgs`,
même panne guettée par `tests/test_tenant_l1_migration.py` pour `tenants`).
L'ordre ci-dessous n'est donc pas une mise en page, c'est une contrainte
d'exécution : y toucher se vérifie contre une base neuve.

`CREATE TABLE IF NOT EXISTS` seulement — les évolutions de colonnes sur tables
existantes vivent dans `_init.init_db`, jamais ici (`docs/live-migrations.md`).

⚠️ Réordonner, ajouter ou réécrire un fragment change la chaîne servie : chaque
fragment est figé dans `tests/schema_gele/<module>.<CONSTANTE>.sql` (sans ses
commentaires) et cet ordre dans `tests/schema_gele/ORDRE`, que
`tests/test_schema_assembly_frozen.py` compare au servi. Un tel changement est un acte
délibéré — `python -m scripts.schema_gele --regen` en local, et le diff des fichiers
figés dans le même commit — jamais l'effet de bord d'un déplacement de fichier.
"""
from __future__ import annotations

from . import schema

# Ordre de CRÉATION des tables — ne pas réordonner sans vérifier les FK.
ASSEMBLAGE: tuple[str, ...] = (
    schema.users.USERS,              # identité (table racine)
    schema.tenants.TENANTS,          # palier tenant (ADR 0052), créé avant `orgs`
    schema.orgs.ORGS,                # table racine `orgs`, créée avant ses référents
    schema.usage.USAGE,              # compteurs, journal d'appels, signaux d'usage
    schema.runs.RUNS,                # runs, fil de messages, jobs et déclencheurs
    schema.visibility.TOOL_TOGGLES,  # bascules de visibilité d'outils
    schema.users.PROFILE,            # fiche profil du compte
    schema.legal.LEGAL,              # acceptations et documents légaux
    schema.datastore.DATASTORE,      # namespaces et lignes du datastore
    schema.datastore.REVISIONS,      # journal des révisions de ligne (oto#273)
    schema.datastore.ECRIVAINS_DE_SERVICE,  # services machine autorisés à écrire un tableau d'org
    schema.projects.PROJECTS,        # projets, pages, révisions, liens
    schema.embeddings.EMBEDDINGS,    # vecteurs (pages, sources aux, chunks, lignes)
    schema.projects.PROJECT_FILES,   # activité et fichiers d'un projet
    schema.grants.GRANTS,            # partages de ressources possédées
    schema.tokens.TOKENS,            # jetons d'API et d'upload
    schema.unipile.UNIPILE,          # comptes messagerie hébergés et leurs prêts
    schema.orgs.MEMBERSHIP,          # appartenance et invitations
    schema.guides.GUIDES,            # instructions plateforme (#50) — les guides sont des nœuds
    schema.nodes.NODES,              # nœuds de contenu et blocs
    schema.procedures.PROCEDURES,    # procédures d'org, révisions, bibliothèque
    schema.orgs.GROUPS,              # équipes et leurs membres
    schema.unipile.UNIPILE_GROUP_GRANTS,  # grant de compte connecteur cible groupe (#55)
    schema.unipile.SENDING_LIMITS,   # limites d'envoi LinkedIn posées par le titulaire du compte
    schema.connectors.CREDENTIALS,   # coffre des credentials (ADR 0002/0033)
    schema.connectors.INSTANCES,     # instances de connecteur (blueprint 0053-D9, L6)
    schema.billing.OPTION_COMPS,     # options offertes
    schema.users.ALIASES,            # alias de sub (bascule de compte)
    schema.connectors.SCHEMAS,       # schémas d'outils mis en cache
    schema.emails.EMAILS,            # envois programmés
    schema.outreach.OUTREACH,        # relances de plateforme et refus de recevoir
    schema.portee.PORTEE,            # élargissements de portée par un agent (ADR 0068)
    schema.alertes.ALERTES,          # clés retirées sous des agents programmés (oto#59)
    schema.billing.SUBSCRIPTIONS,    # abonnements et paiements (ADR 0043)
    schema.billing.IDENTITIES,       # identité de facturation par org (#486)
    schema.billing.INVOICES,         # factures et avoirs émis chez Pennylane (#488)
    schema.functions.FUNCTIONS,      # fonctions : code pur exécuté par Oto (ADR 0073)
    schema.transcription.TRANSCRIPTION_JOBS,  # file des travaux de transcription (ADR 0074)
    schema.entitlements.ORG_ENTITLEMENTS,  # droits déclarés par org (ADR 0070 §7)
    schema.usage.JOURNAL_ARCHIVES,   # jours (mois avant le 30/11/2026) du journal archivés au froid (#665)
    schema.billing.CONTRACTS,        # abonnements réglés hors plateforme (#806)
    schema.runs.MODEL_SUBSCRIPTION_LIMITS,  # plafond de consommation des abonnements, par org
    schema.runs.MODEL_SUBSCRIPTION_POOL,  # pool d'org des abonnements : mode et prêts
    schema.runs.MODEL_SUBSCRIPTION_REPLI,  # repli d'un abonnement épuisé sur la clé de l'org
    schema.runs.MODEL_SUBSCRIPTION_ORGS,  # où l'abonnement personnel d'une personne sert, par org
    schema.orgs.MEMBER_EVENTS,       # journal des entrées et sorties de membres (oto#145)
    schema.connectors.APOLLO_PHONE_REVEALS,  # téléphones révélés par Apollo, reçus par oto
    schema.orgs.INVITATIONS_RESSOURCE,  # partage en attente d'un objet vers une adresse sans compte
    schema.recipes.RECIPES,          # recettes : connecteur → tableau sans modèle
    schema.procedures.PROCESS_SHARES,  # partage d'une procédure par lien, et ses lecteurs
    schema.procedures.COMMENTAIRES,  # commentaires des personnes sur une procédure
    schema.usage.SIGNAL_OCCURRENCES,  # occurrences rattachées à un signal d'usage en attente
    schema.jev.JEV_JOBS,             # `jev_rows` en tâche de fond : la file des travaux
    schema.orgs.ORG_SERVICE_ACCOUNTS,  # le compte de service d'une org, porteur de ses clés
    schema.usage.JOURNAL_JOUR,       # totaux du journal par jour UTC (#1147)
    schema.usage.PLATFORM_KEY_RATE,  # débit d'une org sur une clé plateforme partagée (F-051)
    schema.usage.LIMITE_REFUS_JOUR,  # palmarès quotidien des refus des limiteurs (#1232)
    schema.connectors.LOAN_EVENTS,   # journal des prêts de compte (pose et retrait)
    schema.credits.CREDITS,          # budget d'unités : barème, soldes, réservations, mouvements
    schema.credits.ACTEUR_DES_RESERVATIONS,  # la personne qui a agi pour une réservation
    schema.runs.AGENT_LINKS,         # liens entre agents : qui lance qui, qui exige qui
    schema.apps.APPS,                # apps : écrans bâtis sur la plateforme, rangés dans un projet
    schema.copilot.COPILOT,          # l'agent intégré à l'application : conversations, annulations
    schema.runs.AGENT_EPISODES,      # épisodes de panne d'un agent hébergé, et leurs réparations
    schema.datastore.COMMENTAIRES,   # commentaires des personnes sur une ligne de tableau
    schema.grants.DEMANDES_D_ACCES,  # demandes d'accès d'une personne bloquée, et leur décision
    schema.copilot.PIECES,           # fichiers joints aux messages de l'agent intégré
    schema.apps.CONSENTEMENTS,       # consentements d'un lecteur aux gestes d'une app, et leur journal
    schema.apps.PROPRIETE,           # une app a son propriétaire et ses partages ; un projet la range
    schema.apps.FICHIERS,            # fichiers déposés dans une app par un lecteur, pour ses agents
    schema.apps.FICHIERS_ORIGINE,    # d'où vient un fichier d'app : déposé, ou rendu par un agent
    schema.apps.VERSIONS,            # brouillon d'une app et versions publiées, gardées à part
    schema.apps.PRET,                # une app qui prête l'accès d'une personne nommée, et le réglage d'org
    schema.apps.ROLES,               # le rôle d'app d'un partage (resserre le manifeste)
    schema.apps.ACCES_PAR_L_APP,     # un tableau ouvert à travers une app seulement
    schema.apps.LECTURES,            # le journal des lectures d'app, en compteurs par jour
    schema.apps.EDITEUR,             # qui a écrit une app, à côté de son auteur (ses droits la bornent)
    schema.runs.SLACK_AGENT_POSTS,   # messages postés dans Slack par un agent : à qui va une réponse
    schema.usage.APIFY_RUNS,         # runs Apify de la clé plateforme, notés au lancement
    schema.usage.HIGGSFIELD_JOBS,    # travaux Higgsfield de la clé plateforme, notés à la soumission
    schema.copilot.SLACK,            # l'agent intégré dans Slack : où vit sa conversation, messages déjà pris
    schema.guides.GUIDE_REVISIONS,   # versions gardées des guides et readmes, et leur rétention
    schema.connectors.ACCOUNT_RULES,  # règles d'accès des comptes de connecteur, et leur journal
    schema.runs.AGENT_ALERT_SETTINGS,  # où une org est prévenue qu'un agent ne fonctionne plus
    schema.orgs.ORG_FAVORITES,       # pages, tableaux et apps épinglés dans une org
    schema.usage.USAGE_ORG,          # compteur du jour d'une org sur une clé plateforme à quota par org
    schema.credits.SPEND_BLOCKS,     # blocages du jour poussés par le commerce (limites de dépense)
    schema.runs.AGENT_CAUSES,        # le catalogue des causes de panne d'agent, une par empreinte
    schema.connectors.API_APPS,      # applications de Custom API : définition partagée par leurs clés
    schema.runs.AGENT_HEALTH_SETTINGS,  # la réparation automatique des agents d'une org (coupée sans ligne)
    schema.usage.JOURNAL_ARCHIVE_PASSAGES,  # passages de l'archive du journal : date du dernier réussi
    schema.orgs.SUBSCRIPTION_STATES,  # état d'abonnement d'une org, poussé par le commerce
    schema.effacements.EFFACEMENTS,  # demandes d'effacement d'une org, et leur reçu
    schema.embeddings.EMBED_FILE,    # file d'indexation : réservations, échecs, tokens du jour
    schema.users.EMPREINTES_2FA,     # empreinte des facteurs de double authentification d'un compte
    schema.users.REVOCATIONS_COMPTES,  # instant avant lequel les jetons d'un compte sont refusés
    schema.lectures_sensibles.LECTURES_SENSIBLES,  # journal des lectures sensibles et sa conservation (#2029)
    schema.lectures_sensibles.VOIE_ET_COMPTE,  # la voie et le compte de chaque lecture sensible
    schema.lectures_sensibles.DELAI_DE_BAISSE,  # le délai d'une baisse de la conservation
    schema.credits.CAUSE_DES_BLOCAGES,  # la cause d'un blocage de dépense : limite du jour ou crédits épuisés
    schema.stockage.OBJETS_A_RETIRER,     # objets du stockage retirés, pas encore effacés
    schema.projects.GROS_DEPOTS_OUVERTS,  # dépôts de gros fichiers ouverts, comptés par org
    schema.projects.COMMENTAIRES,    # commentaires des personnes sur une page de mémoire
    schema.apps.IMAGES_CONNUES,      # images apprises avant lecture d'une app, et leur copie média
    schema.users.AGENT_ALERT_EMAIL_OPTOUTS,  # refus de recevoir par courriel les alertes de ses agents
    schema.embeddings.INDEX_ELARGI,  # index sémantique élargi : procédures, fichiers, note et profil
    schema.runs.MODEL_SUBSCRIPTION_REPLI_PLATEFORME,  # repli d'un abonnement épuisé sur la clé de plateforme
    schema.runs.MODEL_SUBSCRIPTION_REPLI_QUAND,  # repli au plafond seulement, ou aussi déconnecté
    schema.apps.ECRIVAINS,           # apps : qui a écrit le manifeste et le HTML en ligne
    schema.apps.ARBRES,              # apps en plusieurs fichiers : contenus dédupliqués et arbres
    schema.apps.FICHIERS_DE_LIGNE,   # fichiers joints à une ligne de tableau, servis par les apps
    schema.usage.TRAVAUX_LANCES,     # qui a lancé un travail différé sous une clé partagée
    schema.runs.CLAIMED_AT,          # instant de la dernière réservation d'un travail
    schema.runs.MODEL_SUBSCRIPTION_REPLI_MODELES,  # vers quel modèle un abonnement se replie
    schema.datastore.FORMULAIRES,    # formulaires publics d'un tableau, et leurs liens
)

_SCHEMA = "".join(ASSEMBLAGE)
