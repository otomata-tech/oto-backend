"""Façade du store PostgreSQL (package `db`).

Le store est découpé en modules : `_conn` (pool/connexion), `_schema` (DDL),
`_init` (init/migrations) et un module par domaine métier (`users`, `unipile`,
`keys`, `usage`, `platform_instructions`, `visibility`, `emails`, `google`,
`datastore`, `projects`, `tokens`, `opendata`).

Ce `__init__` ré-exporte l'intégralité du namespace de ces sous-modules pour que
la surface `db.<symbole>` (publics + privés consommés à l'extérieur comme
`db._connect` / `db._ds_filter_clauses`) reste plate et stable. Les modules
n'ont pas de dépendance circulaire : tout pointe vers `_conn` puis `users`.

⚠️ **Aucun module de ce package n'est importé par son nom ailleurs** — c'est
précisément l'effet recherché : les appelants écrivent `db.<fn>`. Un inventaire
qui cherche des IMPORTS STATIQUES les déclare donc tous orphelins, et c'est un
faux positif systématique : 8 modules (`connector_grants`, `datastore_embed`,
`emails`, `google`, `keys`, `tenants`, `tokens`, `visibility`) n'ont aucun
importeur hors d'ici alors que chacune de leurs fonctions est appelée en prod.
Pour juger qu'un module d'ici est mort, chercher ses SYMBOLES (`db.<fn>`, y
compris posés par `monkeypatch.setattr`), jamais son nom de module — puis croiser
avec `tests/test_db_surface_frozen.py`, qui fige la surface plate : un nom qui y
figure ne se retire qu'en retirant sa ligne, délibérément.
"""
from __future__ import annotations

from . import (
    _conn,
    _schema,
    _init,
    users,
    tenants,
    unipile,
    connector_grants,
    connector_instances,
    grants,
    access_shadow,
    keys,
    usage,
    platform_instructions,
    visibility,
    emails,
    google,
    datastore,
    projects,
    doc_archivage,
    doc_grants,
    tokens,
    upload_tokens,
    billing,
    guides,
    legal,
    search,
    aux_embed,
    datastore_embed,
    run_thread,
    runner_jobs,
    runner_triggers,
    runner_hooks,
    runner_fleets,
    runner_fleets_preneur,
    runner_workers,
    user_subscriptions,
    # NON aplati : ses verbes (`get_limite`, `poser_limite`) homonymes de ceux de
    # `user_subscriptions` — appelé `db.org_subscription_limits.<fn>`.
    org_subscription_limits,
    # NON aplati non plus : le pool d'org (mode, prêts) — `db.org_subscription_pool.<fn>`.
    org_subscription_pool,
    journal_calls,
    # NON aplati ci-dessous (comme `access_shadow`) : ses noms de domaine
    # (`audience`, `journal`…) sont trop communs pour la surface plate `db.*`.
    # Les appelants écrivent `from ..db import outreach as db_outreach`.
    outreach,
    portee,
    alertes_credential,
    transcription,
    # NON aplati : `ouvrir`/`lire`/`purger` sont trop communs pour la surface plate.
    # Les appelants écrivent `from ..db import apollo_reveals as db_apollo`.
    apollo_reveals,
    # NON aplati : `publier`/`retirer`/`lecteurs` sont trop communs pour la surface plate.
    # Les appelants écrivent `from ..db import partages_procedure as db_partages`.
    partages_procedure,
    # NON aplati : la borne des lectures d'agrégat (#1145) — `db.lecture_bornee.<nom>`.
    lecture_bornee,
    # NON aplati : `ACTIVE`/`MAX_ERRORS` sont trop communs pour la surface plate.
    # Les appelants écrivent `from ..db import jev_jobs as db_jev`.
    jev_jobs,
    # NON aplati : `poser`/`retirer`/`lire` sont trop communs pour la surface plate.
    # Les liens entre agents — `db.runner_links.<fn>`.
    runner_links,
    # NON aplati : `noter`/`prendre`/`compter` sont trop communs — `db.objets_a_retirer.<fn>`.
    objets_a_retirer,
    # NON aplati : `create`/`get`/`update` sont trop communs — `db.apps.<fn>`.
    apps,
    # NON aplati : `draft`/`publish` sont trop communs — `db.app_versions.<fn>`.
    app_versions,
    # NON aplati : les arbres d'une app en plusieurs fichiers — `db.app_arbres.<fn>`.
    app_arbres,
    # NON aplati : qui a écrit le manifeste et le HTML d'une app — `db.app_ecrivains.<fn>`.
    app_ecrivains,
    # NON aplati : `lister`/`ajouter`/`retirer` sont trop communs —
    # `db.datastore_commentaires.<fn>`.
    datastore_commentaires,
    # NON aplati, même raison : `db.procedure_commentaires.<fn>`.
    procedure_commentaires,
    # NON aplati, même raison : `db.doc_commentaires.<fn>`.
    doc_commentaires,
    # NON aplati : `creer`/`lire`/`decider` sont trop communs — `db.demandes_acces.<fn>`.
    demandes_acces,
    # NON aplati : `noter`/`lire`/`purger` sont trop communs — `db.slack_agent_posts.<fn>`.
    slack_agent_posts,
    # NON aplati : le réglage Slack d'une org (`mention_seule`) — `db.slack_reglage.<fn>`.
    slack_reglage,
    # NON aplati : où une org laisse tourner ses modèles — `db.regions_de_modeles.<fn>`.
    regions_de_modeles,
    # NON aplati : les modèles qu'une org a éteints — `db.modeles_eteints.<fn>`.
    modeles_eteints,
    # NON aplati : `poser`/`reserver` sont trop communs — `db.unipile_limites.<fn>`.
    unipile_limites,
    # NON aplati : `noter`/`lire`/`marquer` sont trop communs — `db.apify_runs.<fn>`.
    apify_runs,
    # NON aplati, même raison — `db.travaux_lances.<fn>`.
    travaux_lances,
    # NON aplati, même raison — `db.higgsfield_jobs.<fn>`.
    higgsfield_jobs,
    # NON aplati : `lister`/`lire`/`garder` sont trop communs — `db.guide_revisions.<fn>`.
    guide_revisions,
    # NON aplati : les règles d'accès des comptes et leur reprise (#1499) —
    # `db.regles_de_comptes.<fn>`.
    regles_de_comptes,
    # NON aplati : `poser`/`suivre` sont trop communs — `db.sous_instances.<fn>`.
    sous_instances,
    # NON aplati : `poser`/`retirer`/`lister` sont trop communs — les services machine
    # qu'une org laisse écrire un de ses tableaux, `db.ecrivains_de_service.<fn>`.
    ecrivains_de_service,
)

# Ré-export plat (publics + privés à un underscore). Les noms dunder restent au
# package. L'ordre place les bases (_conn, users) d'abord — sans incidence, les
# noms sont disjoints entre modules.
_MODULES = (
    _conn, _schema, _init, users, tenants, unipile, connector_grants,
    connector_instances, grants, keys, usage,
    platform_instructions, visibility, emails, google, datastore, projects, doc_archivage,
    doc_grants,
    tokens, upload_tokens, billing, guides, legal, search, aux_embed,
    datastore_embed, run_thread, runner_jobs, runner_triggers, runner_hooks,
    runner_fleets, runner_fleets_preneur, runner_workers, user_subscriptions,
    journal_calls, transcription,
)
_g = globals()
for _mod in _MODULES:
    for _name in dir(_mod):
        if not _name.startswith("__"):
            _g[_name] = getattr(_mod, _name)
del _g, _mod, _name, _MODULES
