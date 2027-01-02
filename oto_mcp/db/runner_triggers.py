"""Les déclencheurs du runner — la config qui fabrique des jobs (chantier R3).

Le module ne connaît pas le cron : il stocke, liste, et surtout **consomme une
échéance par compare-and-swap** — prod et preprod partagent la même base, deux
ticks tournent, un seul doit gagner chaque échéance. Le calcul de la prochaine
échéance (croniter, dans le fuseau du déclencheur) vit dans `runner_tick`, à un
seul endroit.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from .. import runner_models
from ._conn import _connect, transaction_d_ecriture

# Dossier d'affichage d'un agent (docs/runner-et-automatisations.md §Dossier
# d'affichage) : posé par la révision `0065_runner_triggers_folder` ET par le
# démarrage, sous garde de catalogue — même DDL.
COLONNE_FOLDER = "folder"
DDL_COLONNE_FOLDER = f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS {COLONNE_FOLDER} TEXT"
# Les `oto_admin_*` qu'un agent exerce avec le rôle plateforme de son porteur sous le
# verrou des rôles (`verrou_org.outils_permis`, revue de #1274) : posée par la révision
# `0070_triggers_outils_plateforme` ET par le démarrage, sous garde de catalogue
# — même DDL. `[]` (défaut) = aucun : l'état de tous les agents d'avant.
COLONNE_OUTILS_PLATEFORME = "outils_plateforme"
DDL_COLONNE_OUTILS_PLATEFORME = (
    f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS {COLONNE_OUTILS_PLATEFORME} "
    "JSONB NOT NULL DEFAULT '[]'::jsonb")
# La RECETTE que joue un agent sans modèle (`capabilities/_declencheur_recette`) :
# `{slug, version, params, datastore}`, la version épinglée. NULL = un agent à modèle.
# Posée par la révision `20261216_1105_triggers_recette` ET par le démarrage, sous garde
# de catalogue — même DDL. L'ancien code l'ignore : il lit la ligne sans modèle et saute
# l'occurrence (`refused_no_model`).
COLONNE_RECETTE = "recipe"
DDL_COLONNE_RECETTE = (f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS "
                       f"{COLONNE_RECETTE} JSONB")
# Les webhooks qu'oto a INSCRITS chez la source pour cet agent (`connect_source`,
# docs/runner-et-automatisations.md §Brancher une source) : posée par la révision
# `0072_triggers_hook_sources` ET par le démarrage, sous garde de catalogue — même DDL.
# `[{source, remote_id, event, campaign_id, account?}]` ; NULL = rien d'inscrit. Des
# identifiants chez le tiers, jamais un secret : la colonne se sert.
COLONNE_HOOK_SOURCES = "hook_sources"
DDL_COLONNE_HOOK_SOURCES = (f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS "
                            f"{COLONNE_HOOK_SOURCES} JSONB")
# La configuration NON SECRÈTE de la porte d'un webhook (docs/runner-et-automatisations.md
# §Toute source) : `{"params": {...}, "setup_until": "<iso>"}` — les paramètres de
# signature d'un agent `hmac`, l'en-tête d'un agent `static_header`, la fin de la
# fenêtre d'installation. Posée par la révision `20261215_1500_hook_auth_config` ET par
# le démarrage, sous garde de catalogue — même DDL. NULL = rien (l'état de tout agent
# d'avant). ⚠️ Jamais un secret : la colonne se sert.
COLONNE_HOOK_AUTH_CONFIG = "hook_auth_config"
DDL_COLONNE_HOOK_AUTH_CONFIG = (f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS "
                                f"{COLONNE_HOOK_AUTH_CONFIG} JSONB")
# Le FILTRE d'un webhook (`hook_filtre`) : les clauses qu'une livraison doit tenir pour
# enfiler un run, jugées à la réception. Posée par la révision
# `20270102_0100_hook_filter` ET par le démarrage, sous garde de catalogue — même DDL.
# NULL = aucun filtre (l'état de tout agent d'avant : tout ce qui est reçu part).
COLONNE_HOOK_FILTER = "hook_filter"
DDL_COLONNE_HOOK_FILTER = (f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS "
                           f"{COLONNE_HOOK_FILTER} JSONB")
# L'effort de raisonnement que l'agent DÉCLARE (`runner_models.efforts_admis`), qui
# l'emporte sur celui du catalogue : posée par la révision `20261209_0735_effort_agents`
# ET par le démarrage, sous garde de catalogue — même DDL. NULL = celui du catalogue.
COLONNE_EFFORT = "effort"
DDL_COLONNE_EFFORT = f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS {COLONNE_EFFORT} TEXT"
# L'agent DONNÉ (`op=give`) que son nouveau propriétaire n'a pas encore allumé : la date du
# don (docs/runner-et-automatisations.md §DONNE). Tant qu'elle est posée et que l'agent
# est éteint, lui seul l'allume (`update_trigger`) ; son premier allumage l'efface, les
# droits ordinaires reprennent. NULL = rien à attendre, l'état de tous les agents d'avant.
# Posée par la révision `20261230_0900_don_a_allumer` ET par le démarrage, sous garde de
# catalogue — même DDL.
COLONNE_DON_A_ALLUMER = "don_a_allumer_at"
DDL_COLONNE_DON_A_ALLUMER = (f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS "
                             f"{COLONNE_DON_A_ALLUMER} TIMESTAMPTZ")
# Ce que l'agent nommait AVANT qu'une révision réécrive son modèle, `{"model": …,
# "forfait_prete_model": …}` : écrite par la révision qui réécrit les agents en place (PR à
# part), relue par son seul retour arrière. Un modèle CHOISI l'efface (`update_trigger`) : le retour ne défait
# jamais un choix. NULL = modèle jamais réécrit, ou choisi depuis. Posée par la révision
# `20270102_0300_eteints_claude_56` ET par le démarrage, sous garde de catalogue — même DDL.
COLONNE_MODELE_AVANT = "modele_avant"
DDL_COLONNE_MODELE_AVANT = (f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS "
                            f"{COLONNE_MODELE_AVANT} JSONB")
# La date du dernier CHANGEMENT d'un agent — allumé, éteint, horaire, réglage, adresse,
# propriétaire (docs/runner-et-automatisations.md §Dater un changement) : posée par la
# révision `20261023_1033_trigger_updated_at` ET par le démarrage, sous garde de
# catalogue — même DDL. NULL = aucun changement depuis la création (ou depuis que la
# colonne existe, pour un agent plus ancien). Le tick ne l'écrit JAMAIS : enfiler une
# occurrence n'est pas changer l'agent.
COLONNE_UPDATED_AT = "updated_at"
DDL_COLONNE_UPDATED_AT = (f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS "
                          f"{COLONNE_UPDATED_AT} TIMESTAMPTZ")
# L'AUTEUR du dernier changement d'un agent quand ce changement est une RETOUCHE
# (`update_trigger`, le seul geste de configuration ouvert à un éditeur) — docs/
# runner-et-automatisations.md §Dater un changement. Posée par la révision
# `20261029_1200_pret_du_forfait` ET par le démarrage, sous garde de catalogue, en
# LITTÉRAL dans `_init.py` (l'inventaire des colonnes-compte de la fusion,
# `test_migrate_sub_inventory.py`, lit ce fichier-là). NULL = auteur non enregistré :
# un agent d'avant, ou un dernier changement qui n'était pas une retouche (porte du
# webhook, transfert — gestes de propriétaire ou d'admin, journalisés à part). Une
# colonne-compte : repointée par la fusion (`db/users._SUB_COLUMNS`).
COLONNE_UPDATED_BY = "updated_by"
#: Le fragment que TOUTE écriture de configuration ajoute à son `SET`, et elles seules.
#: ⚠️ Il REMET l'auteur à NULL : une date de changement servie avec l'auteur d'un
#: changement PRÉCÉDENT dirait faux. `update_trigger` seul pose l'auteur
#: (`_CHANGEMENT_PAR`).
_DATE_DU_CHANGEMENT = f"{COLONNE_UPDATED_AT} = NOW(), {COLONNE_UPDATED_BY} = NULL"
_CHANGEMENT_PAR = f"{COLONNE_UPDATED_AT} = NOW(), {COLONNE_UPDATED_BY} = %s"

# Le PRÊT COLLECTIF du forfait d'un agent (docs/runner-et-automatisations.md §Un agent
# est à son propriétaire) : le MODÈLE sous lequel son propriétaire a prêté son
# abonnement personnel aux équipes et à l'org entière qu'il a partagées en écriture
# (`op=lend`). NULL = aucun prêt collectif — l'état de tous les agents d'avant : aucun
# partage d'équipe ou d'org existant ne prête sans ce geste. Le prêt NOMMÉ (partage à
# une personne posé par le propriétaire) n'en dépend pas (`_forfait_prete_nomme`). Le prêt ne vaut que tant que l'agent tourne sur CE modèle (`_pret_vivant`) :
# un changement de modèle le rend caduc sans rien écrire. Un modèle, pas un compte :
# le prêteur est toujours le propriétaire courant (`sub`), et le transfert efface la
# colonne (`reprendre_trigger`). Posée par la révision `20261029_1200_pret_du_forfait`
# ET par le démarrage, sous garde de catalogue — même DDL, littéral dans `_init.py`.
COLONNE_PRET_DU_FORFAIT = "forfait_prete_model"

# --- Le partage par défaut d'une org (`capabilities/orgs/partage_par_defaut.py`) ----
# Ce qu'un objet NEUF de l'org reçoit d'office, par type : `{"app": "lecture"}`.
# NULL = rien, pour chaque type — l'état de toutes les orgs d'avant. Posée par la
# révision `20261024_1101_default_sharing` ET par le démarrage, sous garde de
# catalogue — même DDL. Née pour les agents, qui n'en ont plus (01/12/2026) ; elle se
# lit et s'écrit BRUTE, la validation est au module de capacité.
COLONNE_PARTAGE_PAR_DEFAUT = "default_sharing"
DDL_COLONNE_PARTAGE_PAR_DEFAUT = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS "
                                  f"{COLONNE_PARTAGE_PAR_DEFAUT} JSONB")
#: Le `granted_by` d'un partage NÉ du réglage, jamais d'un geste : on le retire
#: (`granted_by = MARQUE_PARTAGE_PAR_DEFAUT`) sans toucher aux partages faits à la main.
MARQUE_PARTAGE_PAR_DEFAUT = "reglage:partage_par_defaut"
#: Le `granted_by` du partage `editor` que le DON laisse à celui qui donne
#: (`keep_previous_owner`, défaut vrai) : ni son nom (il ne prêterait rien, et un admin
#: qui se partage un agent porterait la même forme), ni celui du nouveau (il prêterait
#: son forfait). Marqué, il n'ouvre l'écriture QUE là où le forfait du propriétaire
#: n'est pas en jeu — l'org sert l'agent par son pool exclusif (`_forfait_prete_par_le_pool`) ;
#: reposé par quiconque, il perd sa marque ; le nouveau propriétaire le retire
#: (`op=unshare`).
MARQUE_GARDE_AU_DON = "don:ancien_proprietaire"
#: Le `granted_by` du partage `editor` à l'org que la révision 0035 a posé sur les agents
#: d'avant le partage nominatif : l'org les modifiait déjà, personne n'a repris la main.
MARQUE_MIGRATION_0035 = "migration:0035_agents_partages_a_l_org"
#: Les partages d'org que le pool tient pour consentis (03/11/2026), outre ceux du
#: propriétaire (`= t.sub`) : celui que la révision 0035 a posé d'office sur les agents
#: d'avant le 02/10. Gardé tel quel le 03/12/2026 : les partages posés d'office ne
#: bougent pour personne, pool compris. Ne comptent toujours pas : un partage posé par
#: un ADMIN (la séquence qui permet de se partager l'agent d'un membre, qui tourne avec
#: ses connexions personnelles) et celui du réglage `partage_par_defaut` (posé à la
#: naissance par un réglage d'admin, pas par le propriétaire).
MARQUES_D_ORG_EN_POOL = (MARQUE_MIGRATION_0035,)


def _poseur_compte_en_pool(alias_trigger: str) -> str:
    """Le `granted_by` d'un partage collectif qui ouvre l'écriture sur un agent servi par
    le pool exclusif : le propriétaire, ou le partage d'org de la révision 0035
    (`MARQUES_D_ORG_EN_POOL`)."""
    marques = ", ".join(f"'{m}'" for m in MARQUES_D_ORG_EN_POOL)
    return f"(g.granted_by = {alias_trigger}.sub OR g.granted_by IN ({marques}))"


def partage_par_defaut_stocke(org_id: int) -> Any:
    """La valeur STOCKÉE, telle quelle — None si l'org n'en pose aucune ou est inconnue."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {COLONNE_PARTAGE_PAR_DEFAUT} AS v FROM orgs WHERE id = %s", (org_id,)
        ).fetchone()
    return row["v"] if row else None


def poser_partage_par_defaut(org_id: int, valeur: Optional[dict]) -> bool:
    """Pose (ou retire, `None`) le partage par défaut de l'org. False si l'org est absente."""
    with _connect() as conn:
        row = conn.execute(
            f"UPDATE orgs SET {COLONNE_PARTAGE_PAR_DEFAUT} = %s::jsonb WHERE id = %s "
            "RETURNING id",
            (json.dumps(valeur) if valeur is not None else None, org_id),
        ).fetchone()
    return row is not None


_COLS = ("id, org_id, sub, label, folder, "
         # `''` = un agent-recette (la colonne est NOT NULL) : servi `null`.
         "NULLIF(procedure, '') AS procedure, project_id, tools, recipe, "
         "outils_plateforme AS platform_tools, "
         "input, max_steps, "
         "max_tokens, max_run_seconds, model, effort, kind, payload_mode, payload_fields, max_per_hour, fraicheur_s, "
         "cron, tz, enabled, next_due, last_enqueued_at, created_at, updated_at, hook_auth, "
         "(hook_signing_secret_enc IS NOT NULL) AS signing_secret_set, "
         "max_per_day, hook_slug, hook_sources, hook_auth_config, hook_filter, updated_by, "
         # Le prêt VIVANT, pas la colonne : un prêt caduc (modèle changé) se sert
         # `false`, comme aucun prêt.
         "(forfait_prete_model IS NOT NULL AND forfait_prete_model = model) "
         "AS subscription_lent, "
         # Donné, pas encore allumé par son propriétaire (`COLONNE_DON_A_ALLUMER`).
         "(don_a_allumer_at IS NOT NULL AND NOT enabled) AS awaiting_owner, "
         # La dernière réparation faite par le médecin des agents, dite au client
         # (`noter_reparation_pour_le_client`) — servie sept jours, puis tue.
         "CASE WHEN repair_note IS NOT NULL AND (repair_note->>'at')::timestamptz "
         "  > NOW() - INTERVAL '7 days' THEN repair_note END AS repair")

#: ⚠️ `hook_secret_hash` n'est PAS dans `_COLS`, et c'est la garde : un haché servi
#: à une lecture partirait dans la réponse de `op=list`, donc dans un transcript
#: d'agent. La route le lit par une requête dédiée (`trigger_par_secret`), et le
#: secret en clair n'existe qu'une fois, au retour de `poser_secret_de_hook`.
#: ⚠️ Même garde pour `hook_signing_secret_enc` (le secret de signature fourni par
#: la SOURCE, chiffré) : `_COLS` n'en sert que l'EXISTENCE (`signing_secret_set`),
#: jamais le chiffré. Seule `trigger_signe` le lit, pour la route.


def create_trigger(org_id: int, sub: str, *, procedure: str, tz: str,
                   tools: list, cron: Optional[str] = None, next_due=None,
                   project_id: Optional[int] = None,
                   input: Optional[str] = None, label: Optional[str] = None,
                   max_steps: Optional[int] = None,
                   max_tokens: Optional[int] = None,
                   max_run_seconds: Optional[int] = None,
                   model: Optional[str] = None,
                   effort: Optional[str] = None,
                   kind: str = "schedule",
                   payload_mode: str = "ignore",
                   payload_fields: Optional[dict] = None,
                   max_per_hour: Optional[int] = None,
                   fraicheur_s: Optional[int] = None,
                   max_per_day: Optional[int] = None,
                   hook_filter: Optional[Any] = None,
                   enabled: bool = True,
                   recipe: Optional[dict] = None) -> dict:
    """Pose un déclencheur — programmé (`cron` + `next_due`) ou par webhook.

    ⚠️ `cron` et `next_due` sont devenus FACULTATIFS en signature, et c'est la
    seule forme qui dise la vérité : un déclencheur par webhook n'a pas
    d'échéance. Ce que la capacité exige de l'un ou de l'autre est sa règle à
    elle — ici on stocke ce qu'on reçoit."""
    with _connect() as conn:
        row = conn.execute(
            f"""
            INSERT INTO runner_triggers
                   (org_id, sub, label, procedure, project_id, tools, input,
                    max_steps, max_tokens, max_run_seconds, model, effort, kind, payload_mode,
                    payload_fields, max_per_hour, fraicheur_s, cron, tz, next_due,
                    max_per_day, enabled, recipe, hook_filter)
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
            RETURNING {_COLS}
            """,
            (org_id, sub, label, procedure, project_id,
             json.dumps(list(tools), ensure_ascii=False), input, max_steps,
             max_tokens, max_run_seconds, model, effort, kind, payload_mode,
             json.dumps(payload_fields, ensure_ascii=False) if payload_fields else None,
             max_per_hour, fraicheur_s, cron, tz, next_due, max_per_day, enabled,
             json.dumps(recipe, ensure_ascii=False) if recipe else None,
             json.dumps(hook_filter, ensure_ascii=False) if hook_filter else None),
        ).fetchone()
    return dict(row)


def list_triggers(org_id: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_COLS} FROM runner_triggers WHERE org_id = %s ORDER BY id",
            (org_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_trigger(trigger_id: int, org_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_COLS} FROM runner_triggers WHERE id = %s AND org_id = %s",
            (trigger_id, org_id),
        ).fetchone()
    return dict(row) if row else None


def porteurs_des_agents(trigger_ids: list[int], org_id: int) -> list[dict]:
    """`{id, org_id, sub}` de chacun des agents `trigger_ids` de `org_id` qui existe
    encore, par id — UNE lecture pour toute une page de travaux, là où `get_trigger`
    en ferait une par agent. De quoi juger un niveau (`_acces_agent.niveaux`), rien de
    ce que l'agent exécute."""
    if not trigger_ids:
        return []
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, org_id, sub FROM runner_triggers "
            "WHERE org_id = %s AND id = ANY(%s) ORDER BY id",
            (org_id, sorted({int(i) for i in trigger_ids})),
        ).fetchall()
    return [dict(r) for r in rows]


def trigger_sans_org(trigger_id: int) -> Optional[dict]:
    """Le déclencheur d'un id, SANS borne d'org — pour `ownership` seul, qui résout
    le propriétaire d'une ressource par son id. Tout geste d'une capacité passe par
    `get_trigger`, borné à l'org de l'appel."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, org_id, sub FROM runner_triggers WHERE id = %s", (trigger_id,),
        ).fetchone()
    return dict(row) if row else None


def partages_d_agents(ids: list[int],
                      principaux: list[tuple[str, str]]) -> dict[int, str]:
    """Le meilleur partage VIVANT (`write` > `read`) que l'un des `principaux` tient
    sur chacun des agents `ids` — UNE requête pour toute une liste, là où
    `ownership.can_access` en ferait plusieurs par agent. Un agent absent du
    résultat n'est partagé avec aucun d'eux."""
    if not ids or not principaux:
        return {}
    from ._partage_vivant import PARTAGE_VIVANT
    with _connect() as conn:
        rows = conn.execute(
            "SELECT resource_id, max(permission) AS permission FROM resource_grants "
            "WHERE resource_type = 'runner_trigger' AND resource_id = ANY(%s) "
            "  AND (principal_type, principal_id) IN (SELECT * FROM unnest(%s::text[], %s::text[])) "
            f"  AND {PARTAGE_VIVANT} GROUP BY resource_id",
            ([str(i) for i in ids], [p[0] for p in principaux],
             [str(p[1]) for p in principaux]),
        ).fetchall()
    # `max` sur du texte : 'write' > 'read', l'ordre voulu.
    return {int(r["resource_id"]): r["permission"] for r in rows}


def _pret_vivant(alias_trigger: str) -> str:
    """Le prédicat « le propriétaire a prêté son forfait pour cet agent, sous le modèle
    où il tourne ENCORE » (`COLONNE_PRET_DU_FORFAIT`). Une seule écriture, lue par
    `_forfait_prete` et par `outils_plateforme_du_travail`."""
    a = alias_trigger
    return (f"({a}.{COLONNE_PRET_DU_FORFAIT} IS NOT NULL "
            f"AND {a}.{COLONNE_PRET_DU_FORFAIT} = {a}.model)")


def _forfait_prete_nomme(alias_trigger: str) -> str:
    """Le prêt NOMMÉ (le contrat d'avant, inchangé, 04/10/2026) : un partage `write`
    vivant À `%s`, posé par celui sous qui l'agent tourne (`granted_by = sub`). Nommer
    une personne éditrice est en soi le geste du titulaire, agent par agent : il prête
    sans `op=lend` et sans lien au modèle. UN paramètre (le sub jugé)."""
    from ._partage_vivant import PARTAGE_VIVANT_G
    a = alias_trigger
    return ("EXISTS (SELECT 1 FROM resource_grants g "
            "WHERE g.resource_type = 'runner_trigger' "
            f"  AND g.resource_id = {a}.id::text "
            "  AND g.principal_type = 'user' AND g.principal_id = %s "
            f"  AND g.permission = 'write' AND g.granted_by = {a}.sub "
            f"  AND {PARTAGE_VIVANT_G})")


def _atteint_par_equipe_ou_org(alias_trigger: str) -> str:
    """Le partage `g` atteint `q.qui` par une ÉQUIPE de l'org de l'agent dont il est
    membre, ou par l'ORG entière dont il est membre. L'appartenance se relit ici, au
    moment d'écrire. Aucun paramètre : `q.qui` vient de la requête qui l'embarque."""
    a = alias_trigger
    return ("((g.principal_type = 'group' AND EXISTS (SELECT 1 "
            "    FROM org_group_members m JOIN org_groups og ON og.id = m.group_id "
            f"   WHERE m.group_id::text = g.principal_id AND og.org_id = {a}.org_id "
            "      AND m.sub = q.qui)) "
            f" OR (g.principal_type = 'org' AND g.principal_id = {a}.org_id::text "
            "     AND EXISTS (SELECT 1 FROM org_members om "
            f"                WHERE om.org_id = {a}.org_id AND om.sub = q.qui)))")


def _partage_collectif_du_proprietaire(alias_trigger: str) -> str:
    """Un partage `write` vivant posé par le PROPRIÉTAIRE (`granted_by = sub`) à une
    ÉQUIPE de l'org de l'agent dont `%s` est membre, ou à l'ORG entière dont il est
    membre (`_atteint_par_equipe_ou_org`). Ne comptent donc pas : un partage d'admin
    (reposé par un admin, un partage perd sa marque — l'upsert réécrit `granted_by`),
    ceux qu'un réglage ou une révision a posés (marqués), ceux d'un ancien propriétaire.
    UN paramètre. Lue par le prêt collectif ; le pool a sa propre lecture
    (`_partage_ouvrant_le_pool`), où le partage de la révision 0035 compte aussi."""
    from ._partage_vivant import PARTAGE_VIVANT_G
    a = alias_trigger
    return ("EXISTS (SELECT 1 "
            "FROM (SELECT %s::text AS qui) q, resource_grants g "
            "WHERE g.resource_type = 'runner_trigger' "
            f"  AND g.resource_id = {a}.id::text "
            f"  AND g.permission = 'write' AND g.granted_by = {a}.sub "
            f"  AND {PARTAGE_VIVANT_G} "
            f"  AND {_atteint_par_equipe_ou_org(a)})")


def _forfait_prete_collectif(alias_trigger: str) -> str:
    """Le prêt COLLECTIF (29/10/2026) : un prêt VIVANT (`_pret_vivant`, le geste
    `op=lend`, sous le modèle courant) ET un partage collectif du propriétaire
    (`_partage_collectif_du_proprietaire`). UN paramètre."""
    a = alias_trigger
    return f"({_pret_vivant(a)} AND {_partage_collectif_du_proprietaire(a)})"


def _famille_du_modele(alias_trigger: str) -> str:
    """La famille de `runner_triggers.model`, en SQL : la table ne stocke que le modèle,
    la famille vit au catalogue (`runner_models.MODELES`). Écrite depuis lui, elle ne
    dérive pas ; un modèle hors catalogue vaut NULL (aucune famille, aucun pool)."""
    a = alias_trigger
    branches = " ".join(f"WHEN '{m.id}' THEN '{m.family}'" for m in runner_models.MODELES
                        if m.family in runner_models.FAMILLES_PERSONNELLES)
    return f"(CASE {a}.model {branches} END)"


def _servi_par_le_pool(alias_trigger: str) -> str:
    """L'org de l'agent a CHOISI le pool exclusif (`mode = 'pool'`) pour la famille où il
    tourne : ses travaux ne tournent alors QUE sur des abonnements prêtés à l'org, jamais
    sur celui de son propriétaire (`org_subscription_pool.sql_par_le_pool`, branche
    `'pool' THEN TRUE` — la même table, lue par la réservation). Le mode non réglé, où le
    pool COMPLÈTE, n'y est PAS : le propriétaire y paie dès que son abonnement sert, et
    un droit de modifier ne dépend pas de l'état de sa connexion au moment du claim."""
    from .org_subscription_pool import POOL
    a = alias_trigger
    return ("EXISTS (SELECT 1 FROM org_model_subscription_modes pm "
            f"WHERE pm.org_id = {a}.org_id AND pm.famille = {_famille_du_modele(a)} "
            f"  AND pm.mode = '{POOL}')")


def _partage_ouvrant_le_pool(alias_trigger: str) -> str:
    """Le partage qui ouvre l'écriture à `%s` sur un agent servi par le pool : un partage
    collectif du PROPRIÉTAIRE (`_partage_collectif_du_proprietaire`, même filtre), OU le
    partage que le don a laissé À `%s` lui-même (`MARQUE_GARDE_AU_DON`) — celui qui a
    construit et donné l'agent continue de le maintenir, tant que le nouveau
    propriétaire ne le retire pas. UN paramètre, une seule lecture de `resource_grants`."""
    from ._partage_vivant import PARTAGE_VIVANT_G
    a = alias_trigger
    return ("EXISTS (SELECT 1 "
            "FROM (SELECT %s::text AS qui) q, resource_grants g "
            "WHERE g.resource_type = 'runner_trigger' "
            f"  AND g.resource_id = {a}.id::text "
            f"  AND g.permission = 'write' AND {PARTAGE_VIVANT_G} "
            f"  AND (({_poseur_compte_en_pool(a)} AND {_atteint_par_equipe_ou_org(a)}) "
            f"    OR (g.granted_by = '{MARQUE_GARDE_AU_DON}' "
            "        AND g.principal_type = 'user' AND g.principal_id = q.qui)))")


def _forfait_prete_par_le_pool(alias_trigger: str) -> str:
    """Le POOL (31/10/2026) : l'org sert l'agent par son pool exclusif
    (`_servi_par_le_pool`), donc le forfait du propriétaire n'est pas en jeu, ET le
    PROPRIÉTAIRE l'a partagé en écriture à une équipe ou à l'org dont `%s` est membre,
    ou `%s` l'a donné en gardant la main (`_partage_ouvrant_le_pool`) — sans `op=lend`,
    puisqu'il n'y a pas de forfait à prêter. Compte aussi le partage d'org que la
    révision 0035 a posé d'office (`MARQUES_D_ORG_EN_POOL`), pour que collaborer ne
    demande pas un geste de plus par agent d'avant le 02/10. Ni un partage d'ADMIN, ni
    celui du réglage `partage_par_defaut` n'ouvrent l'écriture — le pool retire le
    forfait du jeu, pas l'identité sous laquelle l'agent agit. Le partage NOMMÉ du
    propriétaire compte déjà (`_forfait_prete_nomme`). UN paramètre."""
    a = alias_trigger
    return f"({_servi_par_le_pool(a)} AND {_partage_ouvrant_le_pool(a)})"


def _forfait_prete(alias_trigger: str) -> str:
    """Le prédicat « le forfait du PROPRIÉTAIRE de cet agent n'empêche pas `%s` de le
    modifier » : prêt NOMMÉ OR prêt COLLECTIF OR agent servi par le POOL exclusif de son
    org. TROIS paramètres, le même sub trois fois. Une seule écriture, lue par
    `forfaits_pretes` et par la garde de `update_trigger`."""
    return (f"({_forfait_prete_nomme(alias_trigger)} "
            f"OR {_forfait_prete_collectif(alias_trigger)} "
            f"OR {_forfait_prete_par_le_pool(alias_trigger)})")


def visibilites_d_agents(ids: list[int], org_id: int) -> dict[int, dict]:
    """Qui VOIT chacun des agents `ids`, au-delà de son propriétaire et des admins :
    `{"org": "editor"|"viewer"|None, "people": n}` — le rôle du partage VIVANT à
    l'org entière, et le nombre de personnes ou d'équipes nommées. UNE requête pour
    toute une liste ; un agent sans partage vaut `{"org": None, "people": 0}`."""
    out = {int(i): {"org": None, "people": 0} for i in ids}
    if not ids:
        return out
    from ._partage_vivant import PARTAGE_VIVANT
    with _connect() as conn:
        rows = conn.execute(
            "SELECT resource_id, "
            "  max(permission) FILTER (WHERE principal_type = 'org' "
            "                            AND principal_id = %s) AS org, "
            "  count(*) FILTER (WHERE principal_type <> 'org') AS people "
            "FROM resource_grants WHERE resource_type = 'runner_trigger' "
            f"  AND resource_id = ANY(%s) AND {PARTAGE_VIVANT} GROUP BY resource_id",
            (str(org_id), [str(i) for i in ids]),
        ).fetchall()
    for r in rows:
        out[int(r["resource_id"])] = {
            "org": {"write": "editor", "read": "viewer"}.get(r["org"] or ""),
            "people": int(r["people"] or 0)}
    return out


def forfaits_pretes(ids: list[int], sub: str, *, nomme: bool = False) -> set[int]:
    """Parmi les agents `ids`, ceux dont le propriétaire PRÊTE son abonnement personnel
    à `sub` (`_forfait_prete` : nommé, collectif sous `op=lend`, ou l'org les sert par
    son pool exclusif). `nomme=True` : le seul prêt NOMMÉ — ce qui distingue l'éditeur
    nommé (droits d'avant) de qui emprunte par le prêt collectif ou par le pool (liés au
    modèle). UNE requête pour toute une liste."""
    if not ids or not sub:
        return set()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT t.id FROM runner_triggers t WHERE t.id = ANY(%s) AND "
            + (_forfait_prete_nomme("t") if nomme else _forfait_prete("t")),
            ([int(i) for i in ids], sub, *(() if nomme else (sub, sub))),
        ).fetchall()
    return {int(r["id"]) for r in rows}


def servis_par_le_pool(ids: list[int]) -> set[int]:
    """Parmi les agents `ids`, ceux que leur org sert par son pool exclusif
    (`_servi_par_le_pool`) — la MÊME écriture que la garde, pour qu'un texte servi
    (`handover_note` du don) ne dise jamais autre chose que ce que l'écriture juge."""
    if not ids:
        return set()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT t.id FROM runner_triggers t WHERE t.id = ANY(%s) AND "
            + _servi_par_le_pool("t"),
            ([int(i) for i in ids],),
        ).fetchall()
    return {int(r["id"]) for r in rows}


def _liste_plateforme_tenue(t: str) -> str:
    """La condition SQL (un paramètre : `MODELES_PERSONNELS`) sous laquelle la liste
    `outils_plateforme` de l'agent `t` vaut pour un travail qui tourne sous SON porteur
    dans SON org — l'appelant joint ces deux-là. Seule écriture de la règle, partagée
    par le travail en cours (`outils_plateforme_du_travail`) et par le travail qu'on
    s'apprête à enfiler (`outils_plateforme_d_un_lancement`)."""
    from ._partage_vivant import PARTAGE_VIVANT_G
    return (f"{t}.model = ANY(%s) "
            "  AND NOT EXISTS (SELECT 1 FROM resource_grants g "
            "    WHERE g.resource_type = 'runner_trigger' "
            f"      AND g.resource_id = {t}.id::text "
            "      AND g.principal_type = 'user' AND g.permission = 'write' "
            f"      AND g.granted_by IN ({t}.sub, '{MARQUE_GARDE_AU_DON}') "
            # Un éditeur nommé qui est LUI-MÊME opérateur plateforme, d'un rôle au moins
            # égal à celui du porteur, n'a rien à emprunter : il exerce déjà ces outils
            # depuis son compte. Un `admin` éditeur de l'agent d'un `super_admin` ferme
            # la liste (il emprunterait le palier `super`). Lu à chaque travail : qu'il
            # perde ce rôle, et la liste se referme d'elle-même.
            "      AND NOT EXISTS (SELECT 1 FROM users u WHERE u.sub = g.principal_id "
            "        AND (u.role = 'super_admin' OR (u.role = 'admin' AND NOT EXISTS ("
            "          SELECT 1 FROM users o WHERE o.sub = "
            f"{t}.sub AND o.role = 'super_admin')))) "
            f"      AND {PARTAGE_VIVANT_G}) "
            f"  AND NOT {_pret_vivant(t)} "
            f"  AND NOT ({_servi_par_le_pool(t)} AND EXISTS (SELECT 1 FROM resource_grants g "
            "    WHERE g.resource_type = 'runner_trigger' "
            f"      AND g.resource_id = {t}.id::text "
            "      AND g.permission = 'write' "
            f"      AND {_poseur_compte_en_pool(t)} "
            f"      AND {PARTAGE_VIVANT_G}))")


def _outils_plateforme_lus(row) -> list[str]:
    outils = (row or {}).get("outils_plateforme") if row else None
    return [n for n in outils if isinstance(n, str)] if isinstance(outils, list) else []


def outils_plateforme_du_travail(job_id: int) -> list[str]:
    """Les `oto_admin_*` que le travail `job_id` exerce avec le rôle plateforme de son
    porteur (`verrou_org.outils_permis`) : la liste de l'agent de sa charge
    (`payload->>'trigger_id'`) — SEULEMENT si cet agent ne peut être changé que par celui
    sous qui le travail tourne. Même org, même porteur, posé sur l'abonnement PERSONNEL
    de ce porteur, prêté à aucun éditeur NOMMÉ (`_forfait_prete_nomme`, ici pour
    n'importe quel éditeur — sauf un éditeur qui est lui-même opérateur plateforme d'un
    rôle au moins égal à celui du porteur, qui n'a rien à emprunter : deux opérateurs
    peuvent ainsi changer un agent de la plateforme), sans l'éditeur que le don a gardé (`MARQUE_GARDE_AU_DON`)
    et SANS prêt collectif vivant (`_pret_vivant`) : un admin de
    l'org et un partage à l'org entière ne peuvent alors que l'éteindre
    (`_acces_agent`). ⚠️ Le prêt collectif ferme la liste dès qu'il est posé, qu'un
    partage atteigne déjà quelqu'un ou non : la liste se ferme du côté sûr. De même sur
    un agent que son org sert par son pool exclusif (`_servi_par_le_pool`) dès qu'il
    porte un partage en écriture vivant posé par son propriétaire, à qui que ce soit
    (`_forfait_prete_par_le_pool`) : ce partage suffit alors à le modifier. `[]` pour un travail enfilé à la main ou d'une flotte
    (aucun agent), introuvable, dont l'agent a changé de main, ou qui ne remplit pas la
    condition — ce qui en dépend se ferme."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT t.outils_plateforme FROM runner_jobs j JOIN runner_triggers t "
            "  ON t.id::text = j.payload->>'trigger_id' "
            "WHERE j.id = %s AND t.org_id = j.org_id AND t.sub = j.sub AND "
            + _liste_plateforme_tenue("t"),
            (job_id, list(runner_models.MODELES_PERSONNELS)),
        ).fetchone()
    return _outils_plateforme_lus(row)


def outils_plateforme_d_un_lancement(trigger_id: int, org_id: int, sub: str) -> list[str]:
    """Les `oto_admin_*` qu'un travail de l'agent `trigger_id`, enfilé dans `org_id` sous
    `sub`, exercerait avec le rôle plateforme de `sub` — ce que
    `outils_plateforme_du_travail` lui rendra une fois enfilé, jugé AVANT (`run_now`
    depuis un agent hébergé, #1499). Même condition, mêmes valeurs."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT t.outils_plateforme FROM runner_triggers t "
            "WHERE t.id = %s AND t.org_id = %s AND t.sub = %s AND "
            + _liste_plateforme_tenue("t"),
            (int(trigger_id), int(org_id), str(sub),
             list(runner_models.MODELES_PERSONNELS)),
        ).fetchone()
    return _outils_plateforme_lus(row)


def retirer_partages_d_agent(trigger_id: int) -> int:
    """Retire tous les partages d'un agent SUPPRIMÉ : une ligne de `resource_grants`
    ne survit pas à sa ressource (pas de clé étrangère pour le faire à sa place)."""
    with _connect() as conn:
        return conn.execute(
            "DELETE FROM resource_grants WHERE resource_type = 'runner_trigger' "
            "AND resource_id = %s", (str(trigger_id),),
        ).rowcount or 0


def _regler_la_file_a_l_extinction(trigger_id: int, org_id: int, kind: Optional[str],
                                   *, raison: str) -> None:
    """Ce que devient la file d'un agent qu'on ÉTEINT : la seule règle, qu'il soit mis en
    pause (`update_trigger`) ou donné (`reprendre_trigger`).

    ⚠️ ÉTEINDRE, c'est aussi cesser de tiquer — donc cesser de périmer. Un
    déclencheur désactivé laissait ses occurrences en attente pour toujours,
    et le geste qui les rendait éternelles était précisément celui par lequel
    quelqu'un cherchait à arrêter les dégâts. **Le seul geste de réparation
    disponible aggravait la panne, en silence.**

    ⚠️ **Et un agent DÉCLENCHÉ, lui, ne perd rien** (13/09/2026). L'asymétrie est
    voulue : l'occurrence d'un agent programmé a un SUCCESSEUR, et la jouer trop
    tard rend un résultat faux ; **un événement n'en a pas** — personne ne
    renverra le lead d'hier. Sa file est donc GELÉE (`held`), invisible aux
    workers tant que l'agent dort, et rendue telle quelle au rallumage. Vider,
    c'est un geste explicite et séparé (`runner.triggers op=clear_queue`)."""
    if (kind or "schedule") == "webhook":
        from .runner_hooks import suspendre_la_file
        suspendre_la_file(trigger_id, org_id)
    else:
        from .runner_jobs import perimer_travaux_du_declencheur
        perimer_travaux_du_declencheur(trigger_id, org_id, raison=raison)


def reprendre_trigger(trigger_id: int, org_id: int, nouveau_sub: str, *,
                      eteindre: bool) -> Optional[tuple[dict, Optional[str], int]]:
    """Le déclencheur change de propriétaire : `(déclencheur, ancien propriétaire,
    travaux passés au nouveau)`, ou None s'il est inconnu dans l'org.

    `eteindre=True` = l'agent est DONNÉ (22/12/2026) : il agit avec les comptes de celui
    qui le reçoit, c'est donc à lui de l'allumer. Il arrive éteint, dans la même
    transaction, et sa file suit la règle d'une extinction
    (`_regler_la_file_a_l_extinction`) : les occurrences d'un agent programmé périment,
    les événements d'un webhook sont retenus et passent au nouveau propriétaire, qui les
    rend en l'allumant. Lui seul l'allume la première fois (`COLONNE_DON_A_ALLUMER`,
    jugé par `update_trigger`), que l'agent ait été allumé ou non avant le don.

    `eteindre=False` = un admin le REPREND : celui qui agit est celui qui reçoit, l'agent
    garde son état et sa file, et n'attend plus personne : qui reprend a fait le geste.

    ⚠️ Le propriétaire n'est pas une colonne de configuration (`update_trigger` le
    refuse) : c'est l'IDENTITÉ au nom de laquelle l'agent agit, et l'abonnement qui
    le paie. Il ne change que par ce geste.

    ⚠️ Les travaux EN ATTENTE (`pending`, et `held` pour un webhook en pause) de
    l'ancien propriétaire, et eux seuls — celui qui porte une AUTRE identité (un membre
    reconnu dans Slack) la garde, quel que soit le geste —, passent au nouveau
    propriétaire DANS LA MÊME TRANSACTION : ils portent le `sub`
    qui a servi à les enfiler, et c'est lui qui fixe le jeton du run (`_delegue`) et
    l'abonnement qui paie (`porteur_du_forfait`). Laissés à l'ancien, ils agiraient
    encore en son nom APRÈS la reprise — et une réservation glissée entre deux
    écritures séparées en prendrait un. Repris, pas périmés : une livraison retenue
    n'est jamais perdue (13/09/2026). Un travail déjà PRIS finit sous l'identité qui
    l'a pris, comme partout ailleurs."""
    with transaction_d_ecriture(), _connect() as conn:
        avant = conn.execute(
            "SELECT sub FROM runner_triggers WHERE id = %s AND org_id = %s FOR UPDATE",
            (trigger_id, org_id),
        ).fetchone()
        if not avant:
            return None
        # ⚠️ La liste d'outils d'admin ne SUIT PAS l'agent : posée par l'ancien
        # propriétaire pour SON rôle, elle s'éteint au transfert (`outils_plateforme`).
        # ⚠️ Le PRÊT du forfait non plus : c'était l'abonnement de l'ancien, et le
        # nouveau n'a rien prêté. Les partages restent ; le repreneur prête le sien
        # par son propre geste (`op=lend`), ou pas.
        row = conn.execute(
            f"UPDATE runner_triggers SET sub = %s, enabled = enabled AND NOT %s, "
            f"outils_plateforme = '[]'::jsonb, "
            f"{COLONNE_PRET_DU_FORFAIT} = NULL, "
            f"{COLONNE_DON_A_ALLUMER} = CASE WHEN %s THEN NOW() END, "
            f"{_DATE_DU_CHANGEMENT} "
            f"WHERE id = %s AND org_id = %s "
            f"RETURNING {_COLS}",
            (nouveau_sub, eteindre, eteindre, trigger_id, org_id),
        ).fetchone()
        if eteindre:
            # Avant le passage des travaux : ce qui périme garde l'identité sous
            # laquelle il attendait, seul ce qui reste en file change de porteur.
            _regler_la_file_a_l_extinction(
                trigger_id, org_id, row.get("kind"),
                raison="agent donné à un autre membre : il arrive éteint, ses "
                       "occurrences en attente ne seront jamais exécutées.")
        repris = conn.execute(
            """
            UPDATE runner_jobs SET sub = %s
             WHERE org_id = %s AND status IN ('pending', 'held')
               AND payload->>'trigger_id' = %s
               AND sub IS NOT DISTINCT FROM %s
            """,
            (nouveau_sub, org_id, str(trigger_id), avant["sub"]),
        ).rowcount or 0
    return dict(row), avant["sub"], repris


def poser_pret_du_forfait(trigger_id: int, org_id: int, proprietaire: str,
                          modele: Optional[str]) -> Optional[dict]:
    """Pose (`modele` = le modèle de l'agent, lu par la capacité) ou retire (`None`) le
    PRÊT du forfait de `proprietaire` pour cet agent. N'écrit QUE si `proprietaire`
    l'est encore et, pour un prêt, si l'agent tourne encore sur `modele` : un transfert
    ou un changement de modèle glissé entre la lecture et l'écriture ne prête rien
    (None, à l'appelant de le dire). Ni la date ni l'auteur du changement : prêter
    n'est pas changer ce que l'agent exécute."""
    with _connect() as conn:
        row = conn.execute(
            f"UPDATE runner_triggers SET {COLONNE_PRET_DU_FORFAIT} = %s "
            "WHERE id = %s AND org_id = %s AND sub = %s"
            + ("" if modele is None else " AND model = %s")
            + f" RETURNING {_COLS}",
            (modele, trigger_id, org_id, proprietaire,
             *(() if modele is None else (modele,))),
        ).fetchone()
    return dict(row) if row else None


def update_trigger(trigger_id: int, org_id: int, champs: dict[str, Any], *,
                   hors_abonnement_d_autrui: Optional[str] = None,
                   par: Optional[str] = None,
                   attendre_le_proprietaire: bool = False) -> Optional[dict]:
    """Mise à jour partielle, org-scopée. `champs` ne contient QUE des colonnes
    déjà validées par la capacité (jamais de SQL construit sur l'entrée brute).

    `hors_abonnement_d_autrui=<sub>` : n'écrit PAS un déclencheur posé sur l'abonnement
    d'une autre personne que `<sub>` (rend None, comme un déclencheur inconnu) — sauf
    si cette personne lui prête son forfait pour cet agent (`_forfait_prete`). La
    garde vit dans l'écriture pour qu'une retouche ordinaire ne relise rien : c'est
    l'appelant qui relit, et seulement quand rien n'a été écrit. Le prêt s'y juge
    aussi : retiré entre la lecture et l'écriture, il n'ouvre plus rien.

    `par` = l'AUTEUR de la retouche, écrit dans `updated_by` avec la date : ce que le
    propriétaire lit pour savoir quel éditeur a changé son agent. La capacité le
    passe toujours ; None écrit « auteur non enregistré », jamais un auteur deviné.

    ⚠️ ALLUMER un agent donné que son propriétaire n'a pas encore allumé
    (`COLONNE_DON_A_ALLUMER`) n'est écrit que si `par` EST son propriétaire (sinon None,
    comme ci-dessus). Jugé dans l'écriture : un don glissé entre la lecture et elle
    compte. Son allumage efface l'attente."""
    autorises = {"label", "folder", "procedure", "project_id", "tools", "input", "max_steps",
                 # Les `oto_admin_*` exercés avec le rôle plateforme : jugés par la
                 # capacité (`capabilities/_outils_plateforme`), jamais par cette
                 # écriture.
                 "outils_plateforme",
                 "max_tokens", "max_run_seconds", "model", "effort", "cron", "tz", "enabled",
                 "next_due",
                 # Le webhook. ⚠️ `kind` n'y est PAS : un déclencheur ne change pas
                 # de coup d'envoi en cours de route — ce serait un autre agent, et
                 # la bascule laisserait derrière elle soit un cron orphelin, soit
                 # un secret qui ouvre une porte que plus personne ne regarde.
                 "payload_mode", "payload_fields", "max_per_hour", "fraicheur_s",
                 # Le PLAFOND journalier (NULL = aucun). L'adresse privée
                 # (`hook_slug`) n'y est PAS : elle se pose par son verbe,
                 # `poser_adresse_de_hook`, jamais par une retouche générique.
                 "max_per_day",
                 # Le FILTRE des livraisons (`hook_filtre`), validé par la capacité.
                 "hook_filter",
                 # La recette d'un agent-recette (slug, version épinglée, params,
                 # tableau), jugée par la capacité (`_declencheur_recette.valider`).
                 "recipe"}
    inconnu = set(champs) - autorises
    if inconnu:
        raise ValueError(f"colonnes hors contrat : {sorted(inconnu)}")
    if not champs:
        return get_trigger(trigger_id, org_id)
    sets, vals = [], []
    for k, v in champs.items():
        if k in ("tools", "outils_plateforme"):
            sets.append(f"{k} = %s::jsonb")
            vals.append(json.dumps(list(v), ensure_ascii=False))
        elif k == "recipe":
            sets.append("recipe = %s::jsonb")
            vals.append(json.dumps(v, ensure_ascii=False) if v else None)
        elif k == "hook_filter":
            sets.append("hook_filter = %s::jsonb")
            vals.append(json.dumps(v, ensure_ascii=False) if v else None)
        elif k == "payload_fields":
            # Un dict nu ne s'adapte pas en jsonb (psycopg refuse `dict`) : le
            # passer tel quel faisait échouer TOUTE mise à jour qui le portait.
            sets.append("payload_fields = %s::jsonb")
            vals.append(json.dumps(v, ensure_ascii=False) if v else None)
        else:
            sets.append(f"{k} = %s")
            vals.append(v)
    allumer = champs.get("enabled") is True
    if attendre_le_proprietaire:
        # Éteint avec la même marque qu'un agent donné : son propriétaire seul l'allume.
        if champs.get("enabled") is not False:
            raise ValueError("attendre_le_proprietaire exige enabled=False")
        sets.append(f"{COLONNE_DON_A_ALLUMER} = NOW()")
    elif "enabled" in champs:
        # Un agent qui a tourné n'attend plus son propriétaire, même éteint ensuite.
        sets.append(f"{COLONNE_DON_A_ALLUMER} = "
                    + ("NULL" if allumer else
                       f"CASE WHEN enabled THEN NULL ELSE {COLONNE_DON_A_ALLUMER} END"))
    if "model" in champs:
        sets.append(f"{COLONNE_MODELE_AVANT} = NULL")
    sets.append(_CHANGEMENT_PAR)
    vals.append(par)
    with _connect() as conn:
        row = conn.execute(
            f"UPDATE runner_triggers SET {', '.join(sets)} "
            f"WHERE id = %s AND org_id = %s"
            + (f" AND ({COLONNE_DON_A_ALLUMER} IS NULL OR enabled OR sub = %s)"
               if allumer else "")
            + ("" if hors_abonnement_d_autrui is None else
               " AND (model IS NULL OR NOT (model = ANY(%s)) OR sub = %s OR "
               + _forfait_prete("runner_triggers") + ")")
            + f" RETURNING {_COLS}",
            (*vals, trigger_id, org_id, *((par,) if allumer else ()),
             *(() if hors_abonnement_d_autrui is None else
               (list(runner_models.MODELES_PERSONNELS), hors_abonnement_d_autrui,
                hors_abonnement_d_autrui, hors_abonnement_d_autrui,
                hors_abonnement_d_autrui))),
        ).fetchone()
    if row and champs.get("enabled") is False:
        _regler_la_file_a_l_extinction(
            trigger_id, org_id, row.get("kind"),
            raison="déclencheur désactivé : ses occurrences en attente ne seront "
                   "jamais exécutées.")
    if row and champs.get("enabled") is True and (row.get("kind") or "") == "webhook":
        from .runner_hooks import reprendre_la_file
        reprendre_la_file(trigger_id, org_id)
    return dict(row) if row else None


def _retouche_par_un_autre(alias_trigger: str) -> str:
    """Le dernier changement de l'agent n'est pas attribué à son PROPRIÉTAIRE : une
    retouche d'un autre (`updated_by` ≠ `sub`), ou un changement sans auteur enregistré
    (`updated_by` NULL avec une date — une écriture de la porte du webhook, un
    transfert : `_DATE_DU_CHANGEMENT` efface l'auteur, et une consigne écrite avant par
    un autre resterait sinon invisible). Jamais changé depuis sa création
    (`updated_at` NULL) = écrit par son propriétaire. Aucun paramètre."""
    a = alias_trigger
    return (f"({a}.{COLONNE_UPDATED_AT} IS NOT NULL "
            f"AND {a}.{COLONNE_UPDATED_BY} IS DISTINCT FROM {a}.sub)")


def eteindre_les_retouches_d_autrui(org_id: int, famille: str, par: str) -> list[dict]:
    """L'org QUITTE le pool exclusif de `famille` (`org.model_subscriptions.set_mode`) :
    ses agents de cette famille tourneront de nouveau sur le forfait de leur
    propriétaire. Ceux qui sont ALLUMÉS et dont le dernier changement n'est pas le sien
    (`_retouche_par_un_autre`) — une consigne qu'un éditeur a pu poser pendant le pool,
    sans prêt — sont ÉTEINTS, par `update_trigger` (la même écriture qu'une pause : file
    périmée ou gelée, auteur `par`), et rendus. Le propriétaire les rallume : sa
    retouche le remet auteur. Rien n'est refusé à l'admin : un propriétaire parti ne
    laisse aucune impasse (`take_over`)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT t.id, t.sub, t.label, t.procedure, t.updated_by "
            "FROM runner_triggers t WHERE t.org_id = %s AND t.enabled "
            "  AND t.model = ANY(%s) "
            f"  AND {_famille_du_modele('t')} = %s "
            f"  AND {_retouche_par_un_autre('t')} ORDER BY t.id",
            (org_id, list(runner_models.MODELES_PERSONNELS), famille),
        ).fetchall()
    eteints = []
    for r in rows:
        if update_trigger(int(r["id"]), org_id, {"enabled": False}, par=par) is None:
            # Supprimé entre la lecture et l'écriture : il ne tournera plus, sur aucun
            # forfait — rien à éteindre, rien à lister.
            continue
        eteints.append({"id": int(r["id"]), "owner": r["sub"],
                        "label": r["label"] or r["procedure"],
                        "last_changed_by": r["updated_by"]})
    return eteints


def trigger_par_secret(trigger_id: int, secret_hash: str,
                       hook_auth: str = "bearer") -> Optional[dict]:
    """Le déclencheur webhook d'un id ET d'un secret — les deux, ou rien.

    ⚠️ La comparaison du haché est faite EN SQL, dans le même `WHERE` que l'id :
    un `SELECT` par id suivi d'une comparaison en Python distinguerait « id
    inconnu » de « mauvais secret » par le temps de réponse, et rendrait la route
    bavarde sur les ids qui existent. Ici les deux cas rendent `None`.

    ⚠️ `enabled` n'est PAS filtré : un déclencheur en pause doit être TROUVÉ pour
    que la route réponde 409 (« il existe, il est en pause ») plutôt que 404. La
    pause est une information que son propriétaire a le droit de recevoir — c'est
    lui qui a donné le secret à la source.

    `hook_auth` : le préréglage dont ce porteur est la preuve — `bearer` (en-tête)
    ou un préréglage `body_secret` (le même `otoh_`, renvoyé dans le corps).
    """
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_COLS} FROM runner_triggers "
            f"WHERE id = %s AND kind = 'webhook' AND hook_secret_hash = %s "
            # ⚠️ Un agent passé en mode SIGNATURE n'ouvre plus au porteur, même
            # avec le bon : c'est ce que « désactiver le porteur » veut dire. La
            # garde est dans le WHERE, comme le haché — même refus, même durée.
            # Et un porteur montré par l'en-tête n'ouvre pas un agent qui l'attend
            # dans le corps (ni l'inverse) : chacun sa porte.
            f"AND hook_auth = %s",
            (trigger_id, secret_hash, hook_auth),
        ).fetchone()
    return dict(row) if row else None


def trigger_signe(trigger_id: int,
                  hook_auth: str = "standard_webhooks") -> Optional[dict]:
    """Le déclencheur webhook en mode SIGNATURE d'un id, avec son secret CHIFFRÉ —
    pour la route, et pour elle seule. `hook_auth` : le préréglage SIGNÉ dont la
    route tient une signature (`standard_webhooks`, ou un `hmac_body` comme
    `linear`) — une signature d'un autre préréglage ne trouve pas l'agent.

    ⚠️ Trouvé par son SEUL id, et c'est la différence de nature avec le porteur :
    une signature se vérifie AVEC le secret, donc il faut lire la ligne avant de
    pouvoir juger. Rien ne sort d'ici vers l'appelant : la route rend le même 404
    pour « inconnu », « pas en mode signature » et « signature fausse », et le
    chiffré ne quitte jamais le process.

    `enabled` n'est pas filtré, pour la même raison que `trigger_par_secret` : une
    source qui a prouvé qui elle est a droit au 409 « en pause ».
    """
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_COLS}, hook_signing_secret_enc FROM runner_triggers "
            f"WHERE id = %s AND kind = 'webhook' AND hook_auth = %s",
            (trigger_id, hook_auth),
        ).fetchone()
    return dict(row) if row else None


def trigger_hmac(trigger_id: int, modes: tuple[str, ...]) -> Optional[dict]:
    """Le webhook d'un id dont le préréglage est du schéma `hmac` (`modes`, tenu par
    `runner_hook.PREREGLAGES_HMAC`), avec son secret CHIFFRÉ — pour la route seule.

    Même nature que `trigger_signe` : trouvé par son SEUL id, parce que l'en-tête à
    lire et la façon de vérifier dépendent des paramètres de L'AGENT. Rien n'en sort
    vers l'appelant : la route rend le même 404 pour « inconnu », « autre mode » et
    « signature fausse ».
    """
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_COLS}, hook_signing_secret_enc FROM runner_triggers "
            f"WHERE id = %s AND kind = 'webhook' AND hook_auth = ANY(%s)",
            (trigger_id, list(modes)),
        ).fetchone()
    return dict(row) if row else None


def trigger_en_installation(trigger_id: int, modes: tuple[str, ...]) -> Optional[dict]:
    """Le webhook d'un id EN FENÊTRE D'INSTALLATION : son préréglage attend un secret
    que la SOURCE fabrique (`modes`), ce secret n'est PAS encore collé, la fenêtre
    posée par son propriétaire court encore, et il a une adresse PRIVÉE.

    ⚠️ Les quatre gardes sont dans le `WHERE` : un secret posé ferme la fenêtre (même
    si `setup_until` court encore), un id numérique ne l'ouvre jamais (il se
    parcourt), et l'horloge est celle de la base. La route ne répond alors qu'un
    accusé de réception : RIEN n'est enfilé (`runner_hook._ping_d_installation`).
    """
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_COLS} FROM runner_triggers "
            f"WHERE id = %s AND kind = 'webhook' AND hook_auth = ANY(%s) "
            f"AND hook_signing_secret_enc IS NULL AND hook_slug IS NOT NULL "
            f"AND (hook_auth_config->>'setup_until')::timestamptz > NOW()",
            (trigger_id, list(modes)),
        ).fetchone()
    return dict(row) if row else None


def poser_config_de_hook(trigger_id: int, org_id: int, config: Optional[dict]) -> bool:
    """Remplace la configuration NON SECRÈTE de la porte (`hook_auth_config`) ; `None`
    ou `{}` la retire. Aucun secret ne passe par ici."""
    with _connect() as conn:
        cur = conn.execute(
            f"UPDATE runner_triggers SET hook_auth_config = %s::jsonb, "
            f"{_DATE_DU_CHANGEMENT} "
            "WHERE id = %s AND org_id = %s AND kind = 'webhook'",
            (json.dumps(config) if config else None, trigger_id, org_id))
        return bool(cur.rowcount)


def trigger_sans_preuve(trigger_id: int) -> Optional[dict]:
    """Le webhook d'un id qui a CHOISI de n'exiger aucune preuve (`hook_auth =
    'none'`), et seulement s'il a une adresse PRIVÉE.

    ⚠️ `hook_slug IS NOT NULL` est dans le `WHERE` : sans preuve, l'adresse
    (128 bits) est le seul secret, et un id numérique se parcourt. La route ne
    nous appelle que par l'adresse privée ; la garde SQL tient même si un
    appelant futur l'oubliait.
    """
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_COLS} FROM runner_triggers "
            f"WHERE id = %s AND kind = 'webhook' AND hook_auth = 'none' "
            f"AND hook_slug IS NOT NULL",
            (trigger_id,),
        ).fetchone()
    return dict(row) if row else None


def trigger_slack_de_l_org(org_id: int) -> Optional[dict]:
    """L'agent qui répond aux DM de l'app publiée dans le Slack de cette org (`hook_auth =
    'slack'`), ou None — pour la route des événements Slack, et pour elle seule.

    Au plus UN par org : la pose le garantit (`runner.trigger.hook_auth`). Le plus
    ancien gagne si deux lignes le portaient quand même, pour qu'une mention parte
    toujours vers le même agent.

    `enabled` n'est pas filtré : un agent en pause doit RECEVOIR la livraison pour la
    refuser en la journalisant (`trigger_paused`), comme tout webhook.
    """
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_COLS} FROM runner_triggers "
            f"WHERE org_id = %s AND kind = 'webhook' AND hook_auth = 'slack' "
            f"ORDER BY id LIMIT 1",
            (org_id,),
        ).fetchone()
    return dict(row) if row else None


def trigger_id_par_adresse(slug: str) -> Optional[int]:
    """L'id du webhook dont l'adresse PRIVÉE est `slug`, ou None.

    Une adresse privée est 128 bits aléatoires : elle ne se devine pas, donc la
    trouver ne dit rien qu'un appelant ne savait déjà. Elle n'est PAS un
    credential — la preuve (porteur ou signature) reste exigée derrière."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT id FROM runner_triggers WHERE hook_slug = %s AND kind = 'webhook'",
            (slug,),
        ).fetchone()
    return int(row["id"]) if row else None


def poser_adresse_de_hook(trigger_id: int, org_id: int, slug: Optional[str]) -> bool:
    """Pose (ou remplace) l'adresse privée d'un webhook ; `None` la retire, et
    l'adresse numérique redevient la seule. Le choix de la valeur n'est pas ici
    (`runner_hook.nouvelle_adresse`)."""
    with _connect() as conn:
        cur = conn.execute(
            f"UPDATE runner_triggers SET hook_slug = %s, {_DATE_DU_CHANGEMENT} "
            "WHERE id = %s AND org_id = %s AND kind = 'webhook'",
            (slug, trigger_id, org_id))
        return bool(cur.rowcount)


def poser_auth_de_hook(trigger_id: int, org_id: int, hook_auth: str,
                       secret_enc: Optional[str] = None,
                       effacer_le_secret: bool = False) -> bool:
    """Pose le MODE d'authentification d'un webhook, et/ou son secret de signature.

    `secret_enc` = le secret de signature DÉJÀ chiffré (`runner_hook.
    chiffrer_secret_de_signature`) — le clair ne passe jamais par ici.
    `effacer_le_secret` : le retour au porteur EFFACE le secret de signature. Le
    garder dormant ferait un credential stocké que plus rien n'utilise, et qu'un
    retour au mode signature réactiverait sans que personne ne l'ait recollé.
    """
    with _connect() as conn:
        if effacer_le_secret:
            cur = conn.execute(
                "UPDATE runner_triggers SET hook_auth = %s, "
                f"hook_signing_secret_enc = NULL, {_DATE_DU_CHANGEMENT} "
                "WHERE id = %s AND org_id = %s AND kind = 'webhook'",
                (hook_auth, trigger_id, org_id))
        elif secret_enc is not None:
            cur = conn.execute(
                "UPDATE runner_triggers SET hook_auth = %s, "
                f"hook_signing_secret_enc = %s, {_DATE_DU_CHANGEMENT} "
                "WHERE id = %s AND org_id = %s AND kind = 'webhook'",
                (hook_auth, secret_enc, trigger_id, org_id))
        else:
            cur = conn.execute(
                f"UPDATE runner_triggers SET hook_auth = %s, {_DATE_DU_CHANGEMENT} "
                "WHERE id = %s AND org_id = %s AND kind = 'webhook'",
                (hook_auth, trigger_id, org_id))
        return bool(cur.rowcount)


def poser_secret_de_hook(trigger_id: int, org_id: int, secret_hash: str) -> bool:
    """Pose (ou remplace) le haché du secret. Le clair ne passe jamais par ici."""
    with _connect() as conn:
        cur = conn.execute(
            f"UPDATE runner_triggers SET hook_secret_hash = %s, {_DATE_DU_CHANGEMENT} "
            "WHERE id = %s AND org_id = %s AND kind = 'webhook'",
            (secret_hash, trigger_id, org_id),
        )
        return bool(cur.rowcount)


#: La garde des deux écritures de `hook_sources` : la ligne porte-t-elle encore ce que
#: le geste a lu ? NULL et `[]` se valent (rien d'inscrit).
_SOURCES_INCHANGEES = "COALESCE(hook_sources, '[]'::jsonb) = %s::jsonb"


def poser_sources_de_hook(trigger_id: int, org_id: int, sources: Optional[list], *,
                          sources_avant: Optional[list]) -> bool:
    """Remplace la liste des webhooks inscrits chez la source — SEULEMENT si la ligne
    porte encore `sources_avant` (ce que le geste a lu). `None` ou `[]` = plus rien
    d'inscrit (NULL). `False` = la ligne a changé (un branchement concurrent) ou
    n'existe plus : rien n'est écrit, à l'appelant de le dire."""
    with _connect() as conn:
        cur = conn.execute(
            f"UPDATE runner_triggers SET hook_sources = %s::jsonb, {_DATE_DU_CHANGEMENT} "
            f"WHERE id = %s AND org_id = %s AND kind = 'webhook' AND {_SOURCES_INCHANGEES}",
            (json.dumps(sources) if sources else None, trigger_id, org_id,
             json.dumps(sources_avant or [])),
        )
        return bool(cur.rowcount)


def brancher_la_source(trigger_id: int, org_id: int, *, hook_auth: str,
                       secret_hash: str, hook_slug: str, sources: list,
                       sources_avant: Optional[list],
                       signing_secret_enc: Optional[str] = None) -> bool:
    """Le BRANCHEMENT d'une source, en UNE transaction : l'adresse privée, le mode, le
    porteur neuf et les webhooks inscrits. ⚠️ Séparées, une panne entre deux écritures
    laisserait un porteur que la source ne détient pas, ou des inscriptions qu'aucun
    porteur n'ouvre. Le secret de signature est effacé, comme à tout passage au porteur
    — sauf pour une source qui SIGNE (Allo) : `signing_secret_enc` = le sien, DÉJÀ
    chiffré pour cette ligne, posé dans la même transaction.

    ⚠️ Écrit SEULEMENT si la ligne porte encore `sources_avant` (ce que le branchement
    a lu, et retirera chez la source) : un branchement concurrent écrasé en silence
    laisserait SES inscriptions chez le tiers sans plus aucune ligne pour les retirer.
    `False` = la ligne a changé ou n'existe plus — à l'appelant de compenser."""
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE runner_triggers SET hook_slug = %s, hook_auth = %s, "
            "hook_secret_hash = %s, hook_signing_secret_enc = %s, "
            # Une source branchée par le serveur ne lit ni paramètres ni fenêtre
            # d'installation : ceux d'un mode précédent ne doivent pas survivre.
            "hook_auth_config = NULL, "
            f"hook_sources = %s::jsonb, {_DATE_DU_CHANGEMENT} "
            f"WHERE id = %s AND org_id = %s AND kind = 'webhook' AND {_SOURCES_INCHANGEES}",
            (hook_slug, hook_auth, secret_hash, signing_secret_enc, json.dumps(sources),
             trigger_id, org_id, json.dumps(sources_avant or [])),
        )
        return bool(cur.rowcount)


def delete_trigger(trigger_id: int, org_id: int) -> bool:
    """Supprime le déclencheur — et PÉRIME d'abord ce qu'il a laissé en attente.

    ⚠️ **La péremption ordinaire passe par le TICK du déclencheur : un déclencheur
    qui ne tique plus ne périme plus rien.** Supprimé, il laissait donc ses
    occupations en `pending` pour toujours — et pire qu'avant, puisque le
    compteur de pertes se lit SUR le déclencheur : elles devenaient invisibles en
    même temps qu'éternelles. Le jour où des agents arrivent sur cette org, elles
    partiraient, pour un déclencheur que plus personne n'a.

    C'est la forme générale du piège : *« ne pas toucher » n'est une conservation
    que si quelque chose garantit la cible.* Ici rien ne la garantit — il n'y a
    pas de clé étrangère entre un travail et son déclencheur, seulement un
    identifiant recopié dans la charge.
    """
    from .runner_jobs import perimer_travaux_du_declencheur
    with _connect() as conn:
        cur = conn.execute(
            "DELETE FROM runner_triggers WHERE id = %s AND org_id = %s",
            (trigger_id, org_id),
        )
        supprime = bool(cur.rowcount)
    if supprime:
        retirer_partages_d_agent(trigger_id)
        perimer_travaux_du_declencheur(
            trigger_id, org_id,
            raison="déclencheur supprimé : ses occurrences en attente ne seront "
                   "jamais exécutées.")
    return supprime


def triggers_for_procedure(org_id: int, procedure: str) -> list[dict]:
    """Les déclencheurs d'UN objet — ce que l'écran d'une procédure doit savoir.

    ⚠️ Les déclencheurs ne se listaient que par ORGANISATION. La page d'une
    procédure ne pouvait donc pas dire si elle tourne toute seule : il aurait
    fallu charger tous les déclencheurs de l'org et filtrer côté client, ce qui
    devient faux dès qu'il y en a plus d'une page.

    L'agent programmé est une PROPRIÉTÉ de l'objet (direction du 02/09), pas un
    objet séparé — donc il doit se lire depuis l'objet.
    """
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_COLS} FROM runner_triggers "
            f"WHERE org_id = %s AND procedure = %s ORDER BY id DESC",
            (org_id, procedure),
        ).fetchall()
    return [dict(r) for r in rows]


def triggers_actifs_utilisant(org_id: int, connector: str) -> list[dict]:
    """Les déclencheurs ACTIFS de l'org dont les outils dépendent de `connector`.

    Ce que ça sert : quand quelqu'un retire une clé, personne ne lui dit que des
    agents programmés en dépendent. Le 03/09/2026, une clé a disparu et **une douzaine
    de passages programmés ont tourné à l'aveugle pendant 36 h** — et le canal qui
    aurait annoncé la panne tournait sur le credential tombé, donc la panne était
    **silencieuse par construction** (oto#59, signaux 672 et 710).

    ⚠️ **Ne rend que les dépendances DÉCLARÉES**, celles qui passent par la liste
    d'outils du déclencheur. Un agent programmé créé depuis un objet dérive ses outils
    de la procédure : la dépendance y est réelle mais implicite, et cette lecture ne
    la voit pas. Elle sous-estime donc, jamais l'inverse — un résultat vide se lit
    « je n'en connais pas », pas « il n'y en a pas ».

    Le rattachement outil → connecteur passe par `namespace_of`, le seam qui gouverne
    déjà les gates d'appel : refaire ici une correspondance par préfixe ferait diverger
    les deux au premier connecteur multi-token.
    """
    from ..tool_visibility import namespace_of

    out = []
    for t in list_triggers(org_id):
        if not t.get("enabled"):
            continue
        outils = t.get("tools") or []
        if any(namespace_of(str(o)) == connector for o in outils if o):
            out.append(t)
    return out


def due_triggers(limit: int = 50) -> list[dict]:
    """Les déclencheurs à échéance — lecture nue, TOUTES orgs (le tick est un
    service de plateforme). La consommation se fait par CAS, pas ici."""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_COLS} FROM runner_triggers "
            # ⚠️ `kind = 'schedule'` en plus de l'échéance : un déclencheur webhook
            # n'a pas d'échéance, mais s'il en recevait une par erreur (une
            # colonne posée à la main, un chemin d'écriture oublié), le tick le
            # ferait partir à l'horloge EN PLUS de l'événement. Le genre est la
            # garde ; l'échéance NULL n'est que la conséquence.
            f"WHERE enabled AND kind = 'schedule' AND next_due <= NOW() "
            # Org ARCHIVÉE : `archive_org` éteint ses agents, mais une org archivée
            # avant ce geste (09/11/2026) en garde d'allumés — leurs occurrences
            # mourraient au `run_start`, l'org n'étant plus joignable. Le tick les
            # ignore ; l'échéance reste due et repart si l'org est désarchivée.
            f"AND NOT EXISTS (SELECT 1 FROM orgs o WHERE o.id = runner_triggers.org_id "
            f"AND o.archived_at IS NOT NULL) "
            f"ORDER BY next_due LIMIT %s",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def consume_due(trigger_id: int, seen_next_due, new_next_due) -> bool:
    """Compare-and-swap sur l'échéance : True = CE tick a gagné et doit enfiler ;
    False = un tick concurrent (l'autre environnement, même base) l'a déjà fait.

    ⚠️ **Le verrou porte sur l'ÉLIGIBILITÉ (`next_due <= NOW()`), jamais sur
    l'échéance relue.** La version d'avant comparait `next_due = <valeur lue par
    le tick>` — et cette valeur passe par `_normalize_value`, qui **retire les
    microsecondes ET le fuseau** de tout horodatage lu.

    Deux façons pour ce `WHERE` de ne jamais matcher, aucune ne produisant
    d'erreur :

    ```
    microsecondes   une échéance à 19:37:27.482 est relue « 19:37:27 »
    fuseau retiré   la chaîne naïve est réinterprétée dans le fuseau de la
                    SESSION, pas forcément UTC
    ```

    Dans les deux cas `consume_due` rend `False`, que le tick lit comme « un pair
    a déjà consommé cette échéance » — le cas NORMAL quand deux environnements
    partagent la base. Il passe sans enfiler, **sans erreur, sans avertissement**,
    et le déclencheur reste **éternellement dû** : sélectionné à chaque tour,
    jamais consommé. ⚠️ Avec l'air parfaitement sain — `enabled`, une échéance
    dans le passé, un runner armé.

    Ça ne se produisait pas parce que toutes les échéances viennent de croniter,
    qui rend des secondes rondes. **Une garantie qui tient par la propriété d'une
    bibliothèque tierce n'est pas une garantie.**

    L'exclusion mutuelle est intacte : deux ticks concurrents se sérialisent sur
    la ligne, et le second ré-évalue son `WHERE` après le verrou — l'échéance est
    alors dans le futur, il ne matche plus. `seen_next_due` n'est plus lu ; il
    reste dans la signature pour ne pas casser les appelants, et parce que le
    perdre effacerait la trace de ce qu'on a corrigé.
    """
    with _connect() as conn:
        cur = conn.execute(
            """
            UPDATE runner_triggers
               SET next_due = %s, last_enqueued_at = NOW()
             WHERE id = %s AND enabled AND next_due <= NOW()
            """,
            (new_next_due, trigger_id),
        )
        return bool(cur.rowcount)


# --- La réparation faite par le médecin des agents, dite au client (09/11/2026) -----
# Posée par la révision `20261109_2110_note_de_reparation` ET par le démarrage, sous
# garde de catalogue — même DDL. `{at, what}` : quand, et ce qui a été changé, en une
# phrase pour le client (« Nous avons ajouté la recherche web à l'agent »). Servie `repair` sept
# jours (`_COLS`). Ce n'est PAS une écriture de configuration : elle ne date pas l'agent.
COLONNE_REPARATION = "repair_note"
DDL_COLONNE_REPARATION = (f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS "
                          f"{COLONNE_REPARATION} JSONB")


def noter_reparation_pour_le_client(trigger_id: int, org_id: int, what: str) -> bool:
    """Pose `{at, what}` sur l'agent. Rend True si l'agent existe dans cette org."""
    with _connect() as conn:
        cur = conn.execute(
            f"UPDATE runner_triggers SET {COLONNE_REPARATION} = jsonb_build_object("
            "  'at', to_char(NOW() AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'), "
            "  'what', %s::text) WHERE id = %s AND org_id = %s",
            ((what or "")[:300], int(trigger_id), int(org_id)))
        return (cur.rowcount or 0) > 0


# --- Les outils qu'une personne a RETIRÉS après le médecin -------------------------
# Posée par la révision `20261119_1600_repar_consentie` ET par le démarrage, sous
# garde de catalogue — même DDL. `{outil: jusqu_a}` (noms canoniques, date ISO UTC) :
# quelqu'un qui peut modifier l'agent a défait l'ajout du médecin
# (`POST /api/orgs/{id}/agent-health/undo`), et le médecin ne lui redonne pas cet outil
# (`add_tool` → 409 `repair_undone`) jusqu'à `jusqu_a` — `OUTILS_ANNULES_DUREE` après
# l'annulation. Passé ce terme, la marque est ignorée à la lecture et réécrite à la
# prochaine annulation. Aucune personne n'y est nommée : l'auteur du geste vit sur
# l'épisode. Hors de `_COLS` : ce n'est pas la configuration de l'agent.
COLONNE_OUTILS_ANNULES = "repair_undone_tools"
DDL_COLONNE_OUTILS_ANNULES = (f"ALTER TABLE runner_triggers ADD COLUMN IF NOT EXISTS "
                              f"{COLONNE_OUTILS_ANNULES} JSONB")

#: Combien de temps le médecin ne redonne pas un outil qu'une personne a retiré.
OUTILS_ANNULES_DUREE_JOURS = 90


def outils_annules(trigger_id: int, org_id: int) -> set[str]:
    """Les outils que le médecin ne donne pas à cet agent : ceux dont la marque n'a pas
    encore expiré."""
    with _connect() as conn:
        r = conn.execute(
            f"SELECT COALESCE(array_agg(k), '{{}}') AS o FROM runner_triggers, "
            f"jsonb_each_text(COALESCE({COLONNE_OUTILS_ANNULES}, '{{}}'::jsonb)) AS m(k, v) "
            "WHERE id = %s AND org_id = %s AND v::timestamptz > NOW()",
            (int(trigger_id), int(org_id))).fetchone()
    return {str(o) for o in ((r or {}).get("o") or [])}


def effacer_reparation_pour_le_client(conn, trigger_id: int, org_id: int, *, depuis: Any,
                                      jusqu_a: Any = None) -> bool:
    """Retire la note `{at, what}` de l'agent quand elle date de cet épisode (posée entre
    `depuis`, son ouverture, et `jusqu_a`, sa clôture) : une réparation défaite ne se dit
    plus réparée. Une note plus récente — la réparation d'un épisode suivant — reste.
    Joué dans la transaction de l'appelant (`conn`). Rend True si elle a été retirée."""
    cur = conn.execute(
        f"UPDATE runner_triggers SET {COLONNE_REPARATION} = NULL "
        f"WHERE id = %s AND org_id = %s AND {COLONNE_REPARATION} IS NOT NULL "
        f"  AND ({COLONNE_REPARATION}->>'at')::timestamptz "
        "      >= date_trunc('second', %s::timestamptz) "
        f"  AND (%s::timestamptz IS NULL OR ({COLONNE_REPARATION}->>'at')::timestamptz "
        "      <= %s::timestamptz)",
        (int(trigger_id), int(org_id), depuis, jusqu_a, jusqu_a))
    return (cur.rowcount or 0) > 0
