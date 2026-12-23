# Le repli sur la clé de plateforme : quand l'org a dit « je paie » sans déposer de clé

> Statut : livré en brouillon (19/11/2026). Section B de la spécification « Alertes de
> capacité » (`alertes-de-capacite.md`, branche de l'alerte), ajustée à ce qui est
> construit. Le repli sur la clé de l'org (OTO-130) est décrit dans
> `runner-et-automatisations.md`, § « Le REPLI vers la clé de l'org ». Élargi le
> 22/11/2026, sur choix de l'org et sous le même interrupteur d'instance, à un abonnement
> déconnecté : § « Quand se replier » ; le 22/12/2026, au choix du modèle de repli : § « Vers
> quel modèle ».

## Le constat

Aujourd'hui le repli d'un forfait au plafond n'a qu'une cible : la clé que l'org a
déposée (`runner_jobs._cle_ok_pour_repli`). C'est la règle la plus stricte du dépôt, et
elle a raison : déplacer une dépense d'un abonnement gratuit vers des jetons facturés
exige que l'org l'ait dit. Une org qui fait tourner tous ses agents sur abonnement, sans
clé `anthropic` déposée, attend donc la réinitialisation de son forfait — des heures,
parfois des jours —, repli API allumé ou non.

## Ce qui est construit

**Une seconde manière de dire « je paie »** : le réglage d'org `repli_cle_plateforme`
(qui l'a posé, quand), posé par un org_admin, distinct de `repli_api` (qui reste un
booléen : le tableau de bord le lit). Allumé, un travail en pause de plafond d'une org
**sans clé déposée** rejoue sur la clé **partagée** de la plateforme, payé
`cle_plateforme` : chaque appel au modèle se réserve puis se règle au budget de crédits
de l'org du travail, comme n'importe quel travail servi sur cette clé
(`runner-et-automatisations.md`, § « La clé de modèle PARTAGÉE »).

### Les trois portes, toutes nécessaires

| porte | qui la tient | fermée |
| --- | --- | --- |
| `OTO_REPLI_CLE_PLATEFORME_PERMIS` | l'instance | rien de neuf n'est servi (routes non montées), un réglage ouvert est ignoré |
| `repli_api` (ou `OTO_REPLI_API_PAR_DEFAUT`) | l'org | rien ne replie, quel que soit le payeur |
| `repli_cle_plateforme` | l'org (org_admin) | sans clé d'org, le travail attend, comme avant |

**Pourquoi `repli_api` reste exigé.** Le nouveau réglage choisit le PAYEUR, il ne
remplace pas le choix « se replier ou attendre ». Une org qui a coupé `repli_api` a dit
« mes travaux attendent » : lui faire payer un repli parce qu'elle avait, ailleurs,
accepté la clé de plateforme confondrait deux décisions. Le tableau de bord lit
`repli_api` comme l'interrupteur du repli ; il le reste.

### Qui paie, travail par travail

- **L'org a déposé sa clé `anthropic`** : elle paie sur SA clé (`cle_org`), inchangé, quoi
  que dise le réglage. Même si le coffre ne la rend pas : l'org paie déjà son
  fournisseur, elle ne bascule jamais sur la nôtre (le candidat est sauté, il attend).
- **Elle n'en a pas, et l'a choisi** : la clé PARTAGÉE de la plateforme, à condition que
  la remise puisse la servir — c'est la MÊME lecture à la prise et à la remise
  (`capabilities.runner_jobs._cle_de_plateforme_du_repli`) :
  - la clé partagée est **accordée** à l'org (la clé `anthropic` de plateforme est
    fermée : l'accord est le droit, `oto_admin_key_grant`), résolue au nom du demandeur ;
  - à un palier que l'opérateur **refacture** (`credits.rang_refacture` : la plateforme ou
    le tenant primaire) — la clé d'un tenant non primaire, ce tenant la paie, et il n'a
    rien demandé ;
  - servie à un worker qui **mesure** chaque appel (`meters_usage`), jamais à la ferme ;
  - sous la limite de dépense du jour, au-dessus du plancher de crédits d'un travail, sur
    une instance où les appels au modèle ne sont pas en mode `off` ;
  - le modèle replié **tarifé** au barème (ses quatre lignes, `credits_tours.modele_tarife`) :
    sans prix, il serait servi sans rien régler (`report`) ou arrêté au premier tour
    (`enforce`) — ni l'un ni l'autre n'est le run payé que l'org a choisi ;
  - réglé au compte de l'**org** (`org:<id>`) : une org dont le payeur est la personne
    (`credit_payer_modes = person`) ferait payer le DEMANDEUR, que le réglage d'un
    org_admin n'engage pas — elle attend.
- **Jamais la clé d'environnement du worker** : le `return job` sans clé de la remise
  ordinaire la ferait payer à la plateforme sans que rien ne la mesure.

Une org qui a ouvert le réglage mais à qui la clé partagée n'est pas accordée **attend**
(elle ne s'arrête pas) : le réglage ne donne pas l'accès. Voir les questions ouvertes.

### Bornes, les mêmes que le repli sur la clé de l'org

- même cas que le repli sur la clé de l'org : `paused_limit` à échéance future, en
  personnel comme en pool (tous les prêteurs) ; `needs_login` / `disconnected` seulement
  si l'org a choisi `plafond_ou_deconnexion` (§ « Quand se replier »), jamais un pool
  vide ;
- même plafond de jetons par run (`REPLI_MAX_TOKENS`, sauf plafond déclaré par l'agent),
  un seul repli en vol par forfait, même modèle au même palier (ou celui que
  l'org a choisi, § « Vers quel modèle ») ;
- même pré-filtrage SQL avant la limite des candidats (`candidats_repli_abonnement`) :
  l'interrupteur `repli_api`, ce qui paie, le forfait déjà en vol. L'accès à la clé
  partagée (accord, palier, prix du modèle, crédits), lui, passe par la cascade des clés,
  qui n'a pas d'écriture SQL : il se juge après la limite, candidat par candidat. D'où
  **deux lectures, chacune sous sa limite** : les orgs qui paient sur leur clé, puis —
  instance qui permet — les orgs opt-in, réduites au plus ancien travail par forfait,
  demandeur et modèle (un seul repli vole par forfait), et servies à tour de rôle entre
  orgs : le plus ancien de chacune, puis le deuxième. Un opt-in que la plateforme ne
  peut pas payer ne cache donc jamais une org qui paie sur sa clé. Limite connue : au-delà
  de 25 ORGS opt-in rejetées plus anciennes, une autre opt-in payable attend son tour ;
- la prise (`claim_fallback_job`) revérifie dans son `WHERE` la pause, et pour ce payeur
  `repli_api`, le réglage et l'absence de clé d'org : un admin qui referme, ou une org qui
  dépose sa clé, entre la lecture et la prise, gagne.

### Le stamp

Chaque repli écrit son payeur dans la charge du travail, à côté du reste du repli :
`payload._plateforme.repli.payeur` = `cle_org` | `cle_plateforme`. Un repli pris avant le
champ se lit `cle_org` (`runner_jobs.payeur_du_repli`).

### La remise : servi comme décidé, ou défait

Un travail replié sur la clé de plateforme a exactement deux issues à la remise
(`_servir_le_repli_sur_la_plateforme`) :

- **servi** sur la clé partagée, estampillé (`_plateforme.cle_partagee`), `meter_usage` ;
- **défait** (`db.defaire_le_repli`) dans tout autre cas — accès retiré, permission
  retirée, worker qui ne mesure pas, ferme, plancher, limite du jour, coffre illisible, ou
  une clé que l'org a déposée depuis la prise (le stamp mentirait : le sondage suivant le
  rejoue sur elle). Le travail retrouve son abonnement et la file, tentative rendue ; le
  repli défait reste lisible (`_plateforme.repli_defait`, avec sa raison).

Aucune des autres issues de la remise ordinaire ne lui va : l'arrêter tuerait un travail
qui avait de quoi attendre ; le rendre à la file le laisserait estampillé `anthropic` ; le
servir sans clé le ferait tourner sur la clé du worker.

## La preuve de facturation

Le test `tests/test_repli_cle_plateforme.py::test_PREUVE_le_run_replie_est_compte_cle_plateforme_pour_l_org_du_travail`
joue, contre une vraie base, les verbes du worker — `claim` (en promettant la mesure),
`reserve`, `meter`, `complete` — sur un travail d'abonnement au plafond d'une org sans
clé, avec une clé de plateforme posée et accordée et un barème réel. Il lit :

- au **grand livre de crédits** : un règlement au payeur `org:<org du travail>`, rang
  `platform`, fonction `messages:<modèle replié>`, rapproché du travail
  (`meta.runner_job_id`), et le solde de l'org débité d'autant — c'est ce que le
  commerce facture ;
- au **relevé de la clé de plateforme** (`tours_en_jetons.jetons_du_jour`, ce que
  `platform_model_spend` rapproche de l'Admin API d'Anthropic, `anthropic_usage`) : les
  jetons sous le rang `platform` ;
- à la **lentille `org.usage.tokens`** : le travail conclu, `paid_by = cle_plateforme`.

⚠️ Ce dernier point a demandé un changement : `result.paye_par` est DÉCLARÉ par le
worker (oto-runner) et rien dans ce dépôt ne l'écrit. `jetons_des_travaux` lit désormais,
pour un travail replié, le payeur que la PRISE a stampé (`_plateforme.repli.payeur`)
avant la déclaration du worker : c'est le serveur qui a choisi la clé et l'a remise.

## Surfaces

- REST seulement, et seulement sur une instance qui le PERMET (`Capability.gate`, lu
  au démarrage) : `GET /api/orgs/{id}/model-subscriptions/{family}/platform-key-fallback`
  (membre) rend `platform_key_fallback`, `platform_key_fallback_set_by`,
  `platform_key_fallback_set_at` ; `PUT …/{family}/platform-key-fallback`
  `{"platform_key_fallback": true|false}` (org_admin) le règle et rend la même chose.
- Ailleurs, **rien de neuf n'est servi** : ni route (404, comme une route absente), ni
  schéma OpenAPI, ni champ dans `GET …/model-subscriptions/{family}`, ni option ou texte
  dans `oto_org_settings` (la console ne le porte sur aucune instance), et les
  descriptions de `api_fallback` sont celles d'avant, mot pour mot. Une instance qui
  le referme sans redémarrer : les routes encore montées répondent 404, sans rien lire
  ni écrire.
- Le stamp d'un repli sur la clé de l'org est celui d'avant : seul un repli sur la clé
  de plateforme écrit `_plateforme.repli.payeur`.
- Diagnostic d'une péremption (`_abonnement.raison_de_peremption`, pool au plafond) : sur
  une instance qui le permet, et sans clé d'org, le texte dit si le repli sur la clé de
  plateforme était fermé, ou ouvert sans avoir servi à temps (un repli en vol par
  forfait, l'accès, les crédits). Ailleurs, les textes d'avant, mot pour mot.

## Schéma

Fragment `db/schema/runs.py::MODEL_SUBSCRIPTION_REPLI_PLATEFORME` (dans `_SCHEMA`, joué
au démarrage sous garde de catalogue, figé dans `tests/schema_gele/`), révision
`20261212_1500_repli_plateforme` : trois colonnes sur `org_model_subscription_modes`,
`repli_cle_plateforme BOOLEAN NOT NULL DEFAULT FALSE`, `repli_cle_plateforme_by TEXT`
(colonne de compte, repointée par `migrate_sub`), `repli_cle_plateforme_at TIMESTAMPTZ`.
Ordre avec le code indifférent. Une ligne que le réglage fait NAÎTRE a `mode` NULL et
`repli_api` au défaut de l'instance — naître à `FALSE` sur une instance ouverte
fermerait le repli de l'org par effet de bord.

## Quand se replier (22/11/2026)

### Le constat

Le repli ne partait que d'un forfait AU PLAFOND — décision délibérée d'OTO-130 et de sa
revue (#1086) : un abonnement à reconnecter attend la personne, le repli « ne répare rien
de ça ». Le 19/11/2026, le seul abonnement prêté d'une org s'est déconnecté : tous ses
agents se sont arrêtés pendant des heures, repli allumé. Pour l'org, un
abonnement qui ne peut pas servir est un abonnement qui ne peut pas servir, plafond ou
déconnexion.

### Ce qui est construit

Un réglage d'org, posé par un org_admin, **à part** des deux autres :
`org_model_subscription_modes.repli_quand` (qui `_by`, quand `_at`), révision
`20261215_1449_repli_quand`.

| `repli_quand` | servi (`fallback_when`) | le repli part de |
| --- | --- | --- |
| `plafond` (défaut, toute org d'avant) | `limit` | la règle d'avant, à l'identique |
| `plafond_ou_deconnexion` | `limit_or_signed_out` | la règle d'avant, ET un abonnement déconnecté |

Il n'ouvre pas le repli (`repli_api` reste la porte : fermée, rien ne replie) et ne
choisit pas le payeur (la clé de l'org ; sinon, si l'org l'a choisi, la clé de
plateforme — mêmes portes que ci-dessus).

**Sous l'interrupteur d'instance** (décision du 15/12/2026) : il n'existe que là où
`OTO_REPLI_CLE_PLATEFORME_PERMIS` est allumé, comme le repli sur la clé de plateforme.
Éteint (oto.cx), **rien de neuf n'est servi ni écrit** : ses routes ne sont pas montées,
le repli ne lit pas la colonne (`runner_jobs._quand_se_replier` rend deux constantes),
le garde des modèles éteints n'est pas ajouté, et le stamp est celui d'avant — le repli
est celui d'avant, à l'identique. Un réglage resté posé quand l'instance a été éteinte
est ignoré.

### Ce qui devient repliable sous `plafond_ou_deconnexion`

« Déconnecté » = `needs_login` ou `disconnected`, avec un sandbox posé (une ligne sans
sandbox n'a jamais été connectée : rien à reconnecter, la lecture de
`_abonnement.reparable`), **depuis au moins dix minutes** (`DECONNEXION_TENUE_S`, sur
`updated_at`) : le repli paie des jetons, une déconnexion défaite dans la minute ne doit
pas acheter un run.

- **voie personnelle** : l'abonnement du demandeur OUVERT dans l'org du travail
  (`_ABONNEMENT_OUVERT_ICI`) est déconnecté ;
- **voie du pool** : au moins un prêteur vivant (`PRET_VIVANT`), et CHACUN est en pause
  pour l'org (la règle d'avant) OU déconnecté — un pool mélangé plafond + déconnexion se
  replie, un pool tout déconnecté aussi ;
- **sans mode réglé** (le pool complète) : un demandeur SANS abonnement ouvert ici n'a que
  le pool. Quand aucun prêteur ne peut servir, la réservation le renvoie sur une voie
  personnelle où il n'a rien, et la règle d'avant n'y voyait aucun plafond — il attendait
  donc toujours, plafond compris. Le repli, lui, remplace le pool qu'il aurait emprunté
  (`voiep`, forfait `org:`), au plafond comme déconnecté. ⚠️ C'est le seul endroit où la
  voie du REPLI diffère de celle de la RÉSERVATION (`_par_le_pool`, inchangée).

### Ce qui attend toujours

- un pool sans aucun prêteur vivant (une absence, pas une panne) ;
- un demandeur sans abonnement, hors du cas « sans mode réglé, son pool » : en mode
  `personnel`, ou sans prêteur, il n'y a rien à remplacer ;
- un prêteur SERVABLE : le pool n'est pas bloqué, il sert ;
- interrupteur allumé, un modèle ÉTEINT par l'org (`orgs.disabled_models`) — celui du
  travail ou celui d'arrivée (`_modeles_allumes`), sous les deux réglages : un modèle
  éteint s'arrête, il ne se replie jamais. Avant lui, le repli reroutait un `sub:*`
  éteint vers un modèle allumé, ou arrêtait à la remise un travail replié vers un modèle
  éteint au lieu de le laisser attendre. Interrupteur éteint, ce garde n'est pas ajouté :
  le repli reste celui d'avant ;
- `repli_api` fermé, une org sans payeur, et les bornes d'avant (`REPLI_MAX_TOKENS`, un
  repli en vol par forfait).

### La prise, la reconnexion, le stamp

- **Une seule écriture** (`runner_jobs._jointures_de_repli`, `_REPLIABLE`,
  `_ARRIVEE_PERMISE`), lue par les candidats ET revérifiée dans le `WHERE` de la prise,
  pour TOUT payeur : un admin qui repasse à `plafond`, une personne qui se reconnecte, un
  modèle éteint, une instance qui referme l'interrupteur entre la lecture et la prise,
  gagnent.
- **Reconnecté**, l'abonnement n'est plus déconnecté : les travaux suivants ne sont plus
  candidats et repartent sur lui. Un travail déjà replié est un travail ordinaire de sa
  famille d'arrivée. Au même palier, il finit sur le payeur stampé ; vers un modèle choisi,
  chaque nouvelle tentative rejuge le choix de l'org (§ « Une nouvelle tentative »). `defaire_le_repli` rend la charge d'avant à
  l'octet, quelle que soit la cause.
- **Le stamp dit pourquoi** : un repli de déconnexion écrit `_plateforme.repli.cause =
  deconnexion`, `reason = signed_out`, `reset_at` nul (une déconnexion n'a pas
  d'échéance) ; un pool mélangé est une déconnexion. Un repli au plafond garde le stamp
  d'avant, mot pour mot (`reason = paused_limit`, sans `cause`) : il se lit `plafond`
  (`runner_jobs.cause_du_repli`), comme un repli sans `payeur` se lit `cle_org`.
- **Sous `plafond`, chaque clause se réduit à celle d'avant** : `quand` est faux, la voie
  du repli est celle de la réservation, et une pause porte toujours son échéance — les
  bancs d'avant (`test_repli_plafond_api.py`, `test_repli_cle_plateforme.py`) passent sans
  retouche.

### Surfaces

- REST seulement, et seulement sur une instance qui le PERMET (`Capability.gate`, lu au
  démarrage) : `GET /api/orgs/{id}/model-subscriptions/{family}/fallback-when` (membre)
  rend `fallback_when` (`limit` | `limit_or_signed_out`), `fallback_when_set_by`,
  `fallback_when_set_at` ; `PUT …/{family}/fallback-when` `{"when": "limit" |
  "limit_or_signed_out"}` (org_admin) le règle et rend la même chose.
- Ailleurs, rien : ni route (404), ni schéma OpenAPI, ni champ dans
  `GET …/model-subscriptions/{family}`, ni option ou texte dans `oto_org_settings` (la
  console ne le porte sur aucune instance), et les descriptions de `api_fallback` sont
  celles d'avant, mot pour mot. Une instance qui le referme sans redémarrer : les routes
  encore montées répondent 404, sans rien lire ni écrire.
- Diagnostics : la péremption d'une occurrence (`_abonnement.raison_de_peremption`) et
  l'alerte des agents qui attendent un abonnement à reconnecter ne parlent que de travaux
  qui n'ont PAS tourné — un travail replié est réservé, sa famille devient `anthropic`,
  il n'y figure pas. Textes inchangés.

## Vers quel modèle (22/12/2026)

### Le constat

Le repli n'avait qu'une destination : le modèle Anthropic du même palier, facturé au jeton.
Une org peut préférer qu'un forfait épuisé tourne sur un modèle ouvert, et pas le même pour
Opus que pour Haiku.

### Ce qui est construit

Un réglage d'org, posé par un org_admin, **à part** des trois autres :
`org_model_subscription_modes.repli_modeles` (qui `_by`, quand `_at`), révision
`20261222_2000_repli_modeles`. Une correspondance `{modèle d'abonnement: modèle de repli}`,
la même pour tous les agents de l'org. Une cible est un modèle OpenRouter du catalogue
(`runner_models.MODELES_DE_REPLI_AU_CHOIX`) ; un modèle sans cible, et une org qui n'a rien
réglé, gardent le même palier chez Anthropic (`repli_api`).

`runner_models.REPLI_PROPOSE` donne un équivalent à proposer pour chaque modèle
(`sub:opus` → `deepseek/deepseek-v4-pro`, `sub:sonnet` et `sub:haiku` →
`deepseek/deepseek-v4.1-flash-1017`). ⚠️ Une proposition n'est **jamais appliquée d'elle-même**.

Il n'ouvre pas le repli (`repli_api`), ne dit pas quand (`repli_quand`), et ne choisit pas
le payeur, jugé travail par travail sur le dépôt de la CIBLE : la clé `openrouter` de l'org
pour une cible OpenRouter ; sinon, si l'org l'a choisi, la clé de plateforme de ce dépôt. Une
clé `anthropic` déposée ne paie que les modèles restés au même palier.

**Sous l'interrupteur d'instance** `OTO_REPLI_CLE_PLATEFORME_PERMIS`, comme `repli_quand` :
éteint, routes non montées, colonne non lue par le repli, repli d'avant à l'identique. ⚠️ Un
choix resté posé quand l'instance referme est donc ignoré : ces travaux se replient de
nouveau chez Anthropic, si l'org y a une clé.

### Qui prend quoi

Un worker de plateforme ne prend que les travaux dont le modèle d'arrivée est servi par SON
dépôt. L'arrivée se calcule en SQL (`runner_jobs._ARRIVEE`), se filtre **avant la limite** des
deux lectures de candidats, et la prise revérifie le MODÈLE lui-même, pas seulement son
fournisseur : un admin qui change la cible entre les deux gagne. Une même org peut donc
partager ses replis entre deux workers ; il n'en vole toujours qu'un par forfait. Sans
worker `openrouter` qui serve l'org, ces travaux-là attendent.

### Ce qui attend : jamais un autre modèle

- la cible est ÉTEINTE par l'org (`orgs.disabled_models`) : ce modèle-là attend, les autres
  se replient ;
- l'org a ÉCARTÉ sa région (`orgs.allow_cn_models`). ⚠️ Les deux DeepSeek portent
  l'hébergement `cn` au catalogue, MiniMax M3 non (`runner_models.MODELES_EN_CHINE`) : une
  org qui refuse la Chine n'a de repli que vers MiniMax M3, ou au même palier ;
- la cible n'est plus au catalogue. Elle reste écrite et rendue telle quelle par la lecture
  du réglage ; aucun travail n'y part, et l'org en choisit une autre.

L'écriture ne refuse ni une cible éteinte ni une région écartée : c'est jugé travail par
travail. Éteinte, écartée ou retirée entre la prise et la remise, le repli est DÉFAIT (la charge
d'avant, à l'octet, hôtes épinglés `providers` compris), jamais arrêté. Un repli au même
palier dont le modèle s'éteint à cet instant garde l'arrêt d'avant.

### Un run commencé attend Claude

Le repli vers un modèle choisi ne prend que les travaux qui n'ont
**rien commencé** : au moment de la prise, il n'y a aucune action à refaire. ⚠️ Ce n'est pas
une garantie pour la suite : un run commencé sur le modèle de repli peut être défait en plein
run, et l'ordre rejoué au retour de Claude (« Une nouvelle tentative suit le choix courant »).
Un run a commencé dès un appel d'outil, ou un tour où le modèle a rendu quelque chose. Le
travail qui DÉCOUVRE le plafond porte déjà un run, mais n'a rien fait : il se replie.

La règle (`db.runner_jobs._rien_commence`) se lit de ce que le serveur a enregistré, avant
la limite des candidats et de nouveau à la prise. Chaque run du travail, détachés compris,
doit prouver qu'il n'a rien fait :

- aucun appel d'outil au journal, hors `run_start` et `run_finish` ;
- un fil lisible depuis son premier message, qui ne porte que l'ordre et les messages que
  le CLI fabrique (`model: "<synthetic>"`, le refus lui-même) ;
- une clôture : un run ouvert a peut-être encore un worker dessus.

Une preuve manque (fil purgé, brut absent, run ouvert) : le travail est réputé commencé, il
attend. Au même palier chez Anthropic, cette règle ne s'applique pas.

**Ce que devient un run commencé pendant l'attente.** Il n'est pas réservé, donc aucune
tentative ne part ; celle qui a heurté le plafond, elle, a compté (à la troisième, le travail
échoue au lieu d'attendre). Il périme comme tout travail en file : quand le déclencheur
enfile l'occurrence suivante, ou au-delà de la fraîcheur d'un webhook. Le forfait revenu,
le même travail repart sur son abonnement par la règle d'avant (`claim_next_job`) : le
worker a clos le run en s'arrêtant, la tentative en ouvre donc un NEUF et rejoue l'ordre.
⚠️ Une action déjà faite peut l'être deux fois sur ce chemin-là. Le repli n'y est pour rien,
et ne le change pas.

### Le run d'avant : détaché, jamais rejoué ailleurs

Un travail refusé avant d'avoir rien fait revient en file avec un run, dont le fil (l'ordre,
le refus) est au format de Claude (`provider_raw`) : le worker le rejouerait tel quel chez
OpenRouter. Vers un modèle choisi, la prise **détache** donc le run, avec la même trace que
la réservation d'un run clos (`_plateforme.runs_detaches`, `raison: "repli"`), et le worker
en ouvre un neuf.

- Un `continue` ne se replie JAMAIS vers un modèle choisi : il poursuit un fil de Claude, il
  attend son abonnement.
- Le défaire rend le run d'avant (`repli.run_avant`), avec la charge.
- Le travail change de modèle, ses runs non : chaque run tracé garde la charge sous laquelle
  il a tourné (`charge`), et « Continuer » le relit (`modele_du_run`).
- Au même palier, le run reste attaché, comme avant.

### Une nouvelle tentative suit le choix courant

Un travail replié qui échoue revient en file, encore replié. À chaque remise, le choix de
l'org se relit (`_choix_du_repli_change`) : cible changée, `repli_api` refermé, clé de
plateforme retirée, ou interrupteur d'instance éteint, le repli est DÉFAIT et le travail
attend son abonnement, ou repart vers la nouvelle cible s'il n'a rien commencé. Commencé sur
le modèle de repli, il y reste tant que l'org ne change rien ET que ce qui le paie tient.
Un repli au même palier garde la règle d'avant.

⚠️ **Sur la clé de plateforme, l'org n'a pas besoin de changer quoi que ce soit** : le quota
du jour de l'accord, la limite de dépense du jour ou l'accord lui-même peuvent tomber en plein
run. Le travail est alors rendu à la file et son repli DÉFAIT ; commencé, il attend Claude,
et l'ordre repart de zéro à son retour, dans un run neuf. Les actions déjà faites sur le modèle
de repli peuvent donc l'être une seconde fois.

### « Continuer » un run replié

C'est un travail neuf, sans le stamp du repli, sur le modèle du run et
les hôtes que le catalogue du jour donne à ce modèle (`_charge_servie`). Il garde
les deux règles du repli (`db.suite_de_repli`) : le plafond de jetons du run, que la demande
peut baisser et jamais élargir ; et une clé que l'org a choisie, la sienne ou celle de
plateforme si `repli_cle_plateforme` est ouvert. Sans l'une ni l'autre, il s'arrête, raison
écrite : il n'a pas d'abonnement où attendre.

La relance d'un travail replié FINI (`medecin_agents.relancer`, `runner.triggers op=rerun`)
repart, elle, du modèle demandé par l'agent (`db.charge_sans_repli`) : elle se repliera de nouveau si le forfait est
encore épuisé, sous le choix courant. La relance AUTOMATIQUE d'un travail qui avait commencé
porte ce fait (`_plateforme.deja_commence`, écrit par le serveur seul) : elle attend Claude.
Un `op=rerun`, demandé par une personne, se replie comme un travail neuf.

### Au coût, sur la clé de plateforme

Un modèle OpenRouter se journalise au coût de l'appel (`tours_au_cout`), pas au budget
d'unités : à la place du mode, du barème et du plancher, c'est le **quota du jour de
l'accord** qui borne (`_cle_exigee.quota_partage_atteint`). Atteint ou illisible, le travail
attend. Restent exigés : l'accord, un palier refacturé, un worker qui mesure, jamais la
ferme, la limite de dépense du jour, et une org qui règle elle-même — la ligne du journal et
le quota nomment le demandeur, que le réglage d'un admin n'engage pas.

### Surfaces

REST seulement, sur une instance qui le PERMET (`Capability.gate`) :
`GET /api/orgs/{id}/model-subscriptions/{family}/fallback-models` (membre) rend
`fallback_models` (chaque modèle d'abonnement, `null` = le même palier),
`fallback_models_set_by`, `fallback_models_set_at`, et ce qui se choisit :
`same_tier_models`, `suggested_models`, `allowed_models`, et `unavailable_models`
(`{modèle: "disabled" | "region_blocked"}`, les cibles que CETTE org ne peut pas faire
tourner), et `china_hosting` : les cibles qui ont au moins un hôte en Chine, secours compris
(`models`, dérivé de `runner_models.hebergement`), si l'org le permet (`allowed`, vrai par
défaut), et le réglage qui l'interdit (`setting` : `PUT /api/orgs/{id}/model-regions`
`{"allow_cn": false}`). ⚠️ Un écran le dit AVANT le choix. `PUT …/{family}/fallback-models`
`{"models": {…}}` (org_admin) **remplace toute la correspondance** (`null` ou absent = le
même palier) et rend la même chose. Un modèle d'abonnement inconnu ou une cible qui n'est
pas proposée : 400 `invalid_fallback_model`, rien n'est écrit. Ailleurs, rien : 404, ni
OpenAPI, ni champ du plafond, ni option de la console.

La péremption d'une occurrence d'un pool au plafond (`_abonnement._pool_au_plafond`) juge le
dépôt de la cible, et dit quand elle ne peut pas prendre le relais.

### Schéma

Fragment `db/schema/runs.py::MODEL_SUBSCRIPTION_REPLI_MODELES`. **La révision se joue
AVANT LE TAG** : `get_mode` nomme les colonnes, interrupteur allumé ou non ; l'ancien code les
ignore.

## Questions ouvertes

- **Le réglage doit-il valoir accord ?** Aujourd'hui, non : la clé `anthropic` de
  plateforme est fermée, et l'org qui ouvre le réglage sans accord attend. Le bouton
  « Tourner sur les crédits de plateforme » de l'alerte de capacité (A) devra soit
  vérifier l'accord, soit le demander.
- **Le diagnostic en mode personnel** ne parle d'aucun repli (ni clé d'org, ni
  plateforme) : seul le pool au plafond le fait, comme avant.
- **Les orgs à payeur « personne »** attendent : faut-il plutôt un consentement de la
  personne (son propre réglage), ou laisser le réglage de l'admin engager chaque membre ?
- **Dix minutes de déconnexion** avant de replier (`DECONNEXION_TENUE_S`) : le bon
  délai entre « un jeton qui se renouvelle » et « des heures sans un passage » n'est pas
  mesuré ; c'est une constante, pas un réglage.
- **`enforce` sans plancher** (`OTO_CREDITS_JOB_FLOOR` absent ou 0) : une org au solde
  nul passe la prise, puis son premier tour est refusé (`insufficient_credits`) et le
  travail s'arrête au lieu d'attendre — comme tout travail sur la clé partagée. Un
  plancher posé ferme ce cas (la prise ne le prend pas, la remise le défait).
