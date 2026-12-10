---
title: Limites de dépense du jour — le commerce décide, le cœur applique
type: explanation
---

# Limites de dépense du jour — le commerce décide, le cœur applique

> Posé le **2026-11-13**. Surfaces : `service.org.spend_blocks.put|get`
> (`PUT|GET /api/service/orgs/{id}/spend-blocks`, identité de service `commerce`),
> `service.org.usage.calls` (`GET /api/service/orgs/{id}/usage/calls`),
> `service.org.groups` (`GET /api/service/orgs/{id}/groups`), `service.org.members`
> (`GET /api/service/orgs/{id}/members` : par défaut la population seule, sans lire
> l'activité), et la colonne `sub` du flux `service.credits.movements`.

## 1. Le besoin

Un admin d'org veut borner ce que son org dépense **par jour**, en crédits : pour l'org
entière, pour une équipe, pour une personne. Les crédits, leurs prix et leur solde sont
tenus par le **commerce**, pas par le cœur : c'est donc lui qui garde les limites, compte la
dépense du jour et décide qui est bloqué. Le cœur n'y ajoute **aucun** second budget —
il n'a ni limite, ni compteur de dépense : il applique une liste.

Deux choses manquaient au commerce pour le faire :

- **qui a dépensé.** Le payeur d'un mouvement est l'org par défaut (`credit_payer_modes`),
  et le relevé des appels lu par les membres (`org.usage.calls`) est volontairement sans
  identité ;
- **un levier par personne.** Tous ses leviers (retrait de grant, arête de tenant,
  suspension) arrêtent une org entière.

## 2. Qui a dépensé

| ce que le commerce lit | la personne | d'où elle vient |
|---|---|---|
| appels d'outils (`GET /api/service/orgs/{id}/usage/calls`) | `sub` de chaque ligne | `tool_calls.sub` — pour un agent hébergé, la personne sous le compte de laquelle l'agent tourne |
| tours de modèle (`GET /api/service/credits/movements`) | `sub` de chaque mouvement | `credit_holds.acting_sub`, posée à la réservation |

⚠️ La lentille **membre** (`org.usage.calls`) reste sans identité : la même lecture que
`list_billable_calls_for_org`, sans `avec_personne`. Un membre voit ce que son org
consomme, pas qui a fait quoi.

`acting_sub` est la personne qui a agi, **pas le payeur** : un tour d'agent hébergé porte
la personne sous le compte de laquelle l'agent tourne (`runner_jobs.sub` : le
propriétaire pour un déclenchement à l'heure, la personne qui clique pour « Run now »,
le membre qui parle pour Slack), un tour de l'agent intégré la personne de la
conversation. NULL = versement, réservation d'avant la colonne, ou travail sans personne
— le commerce le compte à l'org seulement.

## 3. Les blocages

Le commerce pousse, par org, la liste **entière** de ce qui est bloqué
(`PUT …/spend-blocks`, `[]` lève tout) :

- `scope=org`, sans `sub` : tous les membres ;
- `scope=group` + `group_id` + `sub` : une personne, parce que la limite d'une de ses
  équipes est atteinte. Une équipe est un POT COMMUN : la dépense de tous ses membres
  actuels, quelle que soit leur équipe active (`service.org.groups` les rend tous) ; le
  commerce somme, puis déplie l'équipe en ses membres ;
- `scope=member` + `sub` : une personne, pour sa propre limite.

Un blocage finit à `until` (la remise à zéro, au plus 48 h devant) : **passé cet instant,
il ne bloque plus**, même si le commerce ne l'a pas retiré. Une journée finie se rouvre
seule.

Chaque blocage porte sa **cause** (`cause`, colonne `spend_blocks.cause`), posée par le
commerce, et le refus la dit — code, statut et message distincts, déclarés au contrat :

| `cause` | quand | refus |
|---|---|---|
| `daily_limit` (défaut : un blocage poussé sans `cause`) | une limite de dépense du jour fixée par un admin de l'org est atteinte | `daily_spend_limit`, 429 — « limite posée par un admin, reprise à `until` » |
| `credits_exhausted` | les crédits qui paient ces appels sont épuisés | `spend_credits_exhausted`, 402 — « crédits épuisés, reprise une fois rechargés » |
| — (pas un blocage posé) | le processus n'a encore JAMAIS lu la liste des blocages depuis son démarrage | `spend_blocks_unavailable`, 503 — « à réessayer dans quelques secondes » (§ 5) |

Le code `spend_credits_exhausted` est à lui : `credits_exhausted` est déjà le refus d'un
connecteur décrit dont le compte chez le FOURNISSEUR est à sec — un client qui branche sur
`data.code` doit distinguer les deux (garde : `tests/test_limites_du_jour.py`).

Sans `cause`, rien ne change pour le commerce d'aujourd'hui : le blocage est une limite du
jour, comme avant. Un blocage pour crédits épuisés garde la borne de 48 h : le commerce le
repousse tant que le solde reste vide.

## 4. Les portes — clés refacturées seulement

| porte | garde | refus (selon la cause) |
|---|---|---|
| outil (direct, `oto_call`, agent hébergé) | `access/resolve.py`, quand la clé de plateforme ou celle du tenant primaire gagne, avant la réservation | `daily_spend_limit` \| `spend_credits_exhausted` (`ErrorData.data.code`, `cause`, `scope`, `until`) \| `spend_blocks_unavailable` |
| outil par l'endpoint anonyme d'un projet publié | `access/resolve_anon.py`, quand la clé de plateforme ou celle du tenant primaire gagne : sans personne, seul le blocage de l'org propriétaire le touche | idem |
| travail d'agent hébergé, à sa réservation | `runner_jobs` (clé partagée refacturée), avant le plancher | travail arrêté, raison `daily_spend_limit : …` \| `spend_credits_exhausted : …` ; liste jamais lue : rendu à la file |
| tour de modèle d'un agent hébergé | `runner_jobs._reserver_un_tour` | `daily_spend_limit` 429 \| `spend_credits_exhausted` 402 \| `spend_blocks_unavailable` 503 |
| agent intégré, avant le flux | `copilot/routes._limite_du_jour` (après `_plafond`), qui résout la clé seulement si un blocage vise la personne | `daily_spend_limit` 429 \| `spend_credits_exhausted` 402 \| `spend_blocks_unavailable` 503 |
| tour de l'agent intégré, en plein flux | `copilot/cle.reserver`, à chaque appel au modèle | événement `error` avec `code: daily_spend_limit` \| `spend_credits_exhausted` \| `spend_blocks_unavailable`, dans la réponse 200 |

Une route REST qui résout une clé pour son propre compte relaie le refus **tel quel**,
code et statut : la transcription (`me.transcription.create` et le dépôt direct,
`capabilities/_refus_de_depense.relaye`). **Limite connue** : deux relais par lien
gardent leur refus générique `424 credential_unavailable` — le dépôt d'un cabinet
comptable (`api/pennylane_firm.py`, `tools/pennylane_firm_relais.preparer`) recopie le
message du refus dans le sien, la cause n'y est que dans le texte ; l'offre d'emploi
relayée (`api/wttj.py`, `tools/wttj_resume`) le remplace par un message fixe, la cause
s'y perd.

La clé de l'org ou de la personne n'est **jamais** refusée : elle ne consomme pas de
crédits. Le refus le dit, et dit quand ça reprend.

**La messagerie hébergée reste servie** (`limite_du_jour.facture_a_l_appel`) : son option
payante paie des SIÈGES, que le commerce facture à la connexion et au mois, jamais à
l'appel — un appel de plus ne coûte rien, et la dépense du jour ne la compte pas. La porte
de l'outil la laisse donc passer, ses canaux compris (`quotas.paid_option_for` suit la
délégation de clé). Tout autre connecteur sur une clé refacturée est refusé.

## 5. Choix assumés

- **Une liste illisible** : déjà lue au moins une fois par le processus, la dernière
  liste lue reste servie (classe `relecture_illisible`). **Jamais lue** depuis le
  démarrage (classe `jamais_lue`), le processus ne sait pas qui est bloqué : il
  **refuse les appels payants** — tout appel qu'une porte du tableau ci-dessus examine,
  dans une org — de `spend_blocks_unavailable` (503, `retryable: true`, en REST
  l'en-tête `Retry-After: 5`), distinct du
  refus d'un blocage, jusqu'à la première lecture réussie (décision du 02/12/2026). Le
  démarrage n'en dépend pas : la liste se lit au premier appel payant. Un travail
  d'agent hébergé n'est pas arrêté : il retourne à la file. **Et elle se voit** : chaque lecture manquée compte dans le palmarès `spend_blocks`
  (`limite_refus_top`, lu par `oto_admin_monitoring op=transport`, `rate_limit_top`), et
  part à Sentry en `error` (étiquette `oto.limite_du_jour=liste_illisible`, au plus une
  fois par 5 min et par processus tant que l'épisode dure ; ni texte d'erreur ni
  identifiant). La liste se lit au premier appel qui la consulte, puis se relit toutes
  les 5 s jusqu'à ce qu'elle réponde.
- **Aucune lecture de base par appel** : la liste des blocages en cours est en mémoire,
  relue toutes les 30 s par processus (`limite_du_jour.TTL_S`), comme celle des orgs
  suspendues. Un blocage atteint les autres processus en 30 s au plus.
- **Le dépassement est borné par le commerce, pas ici** : il lit l'usage par relevés
  successifs, une limite peut donc être dépassée de quelques minutes de dépense. Le cœur
  n'essaie pas de le rattraper : il n'a pas les prix.
- **Pas de limite sans admin** : le cœur n'a ni défaut ni plafond de plateforme. Sans
  blocage poussé, rien ne change.
