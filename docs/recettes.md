---
title: Les recettes — un outil de connecteur vers un tableau, sans modèle
type: explanation
description: >-
  `oto_recipe` : une description stockée et versionnée de la façon dont les résultats
  d'un outil de connecteur arrivent dans un tableau — outil, arguments, pagination,
  correspondance champ → colonne, clé —, exécutée par le serveur sans qu'aucun modèle
  ne relise ni ne recopie les lignes. Ce que ce premier lot couvre (le mode `pull`),
  ce qu'il refuse à tout client, et ce qui vient ensuite. À lire avant de
  toucher `oto_mcp/recipes/`, `db/recipes.py` ou `capabilities/recipes.py`.
---

# Les recettes

## Le problème

Faire passer les résultats d'un outil de connecteur dans un tableau, c'est aujourd'hui
un travail de modèle : il appelle l'outil, lit la page entière dans son contexte, puis
la retape en `data_write`, 25 lignes à la fois. Ça coûte deux fois (les jetons d'entrée
pour lire, ceux de sortie, plus chers, pour retaper), c'est l'étape où les runs meurent
avant d'avoir écrit (réponse tronquée à la limite de sortie), et les données de
personnes traversent un contexte de modèle. Il n'y a aucun jugement dedans.

## Le principe : le modèle écrit la recette une fois, le serveur l'exécute ensuite

Une **recette** dit quel outil appeler, avec quels arguments, comment parcourir ses
pages, quel champ de chaque élément va dans quelle colonne, et quelle colonne
identifie une ligne. Un agent l'écrit à partir de la forme d'une page (`sample`),
l'éprouve sur une vraie page sans rien écrire (`test`), la publie ; ensuite `run`
l'exécute autant qu'on veut, et ne rend que des comptes.

Une recette est une DONNÉE de l'org (tables `recipes` / `recipe_versions`), pas du code
du dépôt : ajouter un connecteur, c'est écrire une recette — ni PR ni version.

## Exemple (forme générique)

```json
{
  "tool": "linkedin_aiark_search",
  "params": {"company_uuid": {"required": true}, "company": {"required": true},
             "country": {"default": "France"}},
  "arguments": {"op": "people",
                "account": {"id": {"any": {"include": ["{{params.company_uuid}}"]}}},
                "contact": {"location": {"any": {"include": ["{{params.country}}"]}}}},
  "source": {"items": "content",
             "pagination": {"type": "page", "param": "page", "start": 0,
                            "size": 50, "size_param": "size", "last": "last"}},
  "where": [{"path": "location.country", "op": "eq", "value": "{{params.country}}"}],
  "map": {"linkedin_url": "link.linkedin", "full_name": "profile.full_name",
          "title": "profile.title", "headline": {"path": "profile.headline", "max": 300},
          "city": "location.city", "seniority": "department.seniority", "aiark_id": "id"},
  "values": {"company": "{{params.company}}", "status": "sourced"},
  "key": {"column": "contact_key",
          "template": "{{params.company|slug}}::{{item.link.linkedin}}"},
  "on_existing": "skip",
  "limits": {"max_units": 500, "max_pages": 20}
}
```

## Le langage, volontairement petit

- **Chemins** pointés avec index : `profile.title`, `emails[0].email`. Un chemin qui ne
  mène nulle part rend une case vide, jamais une erreur.
- **Gabarits** `{{params.x}}`, `{{item.a.b}}`, `{{row.col}}` (sous `for_each`), filtres
  `slug`, `lower`, `upper`, `strip`, `unaccent`, et les **normaliseurs** `domain`
  (`https://www.Acme.com/x` et `jane@acme.com` → `acme.com`), `email` (sans `mailto:`,
  vide si la valeur n'en a pas la forme : jamais une phrase d'erreur dans une colonne
  `email`), `email_domain`, `linkedin_slug` (`…/in/Jane-Doe/?trk=…` → `jane-doe`, sur un
  hôte LinkedIn seulement ; un domaine nu n'est pas un identifiant), `url` (écrite avec
  son schéma ; comparée sans schéma ni `www.` : `http://acme.com` = `https://www.acme.com`),
  `digits`. Un normaliseur qui reçoit une liste ou un objet REFUSE (`non_scalar_value`) :
  le chemin pointe un élément (`emails[0]`), jamais la liste entière.
  Un gabarit seul garde le type de sa valeur ; mêlé à du texte, il devient du texte.
- ⚠️ **`slug` reproduit la forme des clés déjà écrites** par les procédures de sourcing :
  minuscules, accents retirés, chaque suite non alphanumérique réduite à `_`, aucun `_`
  aux bords. La changer dédoublerait chaque ligne au premier passage.
- **`where`** : `eq`, `ne`, `in`, `not_in`, `contains_any`, `empty`, `not_empty`, sans
  casse ni accents — ou par le normaliseur de la clause (`normalize: "domain"`).
  `in_table` / `not_in_table` (`table`, `column`) comparent à la colonne d'un AUTRE
  tableau (liste d'exclusion, clients existants) : ses valeurs sont lues une fois par
  exécution (chaque valeur d'une case à plusieurs valeurs comptée), normalisées comme
  l'élément, au plus 50 000 (`match_table_too_large`). Un
  élément sans valeur n'est pas « dans » la liste : `not_in_table` le laisse passer.
- **`for_each`** (`datastore`, `status_column`, `filter`, `max_parents`,
  `max_items_per_row`) : chaque ligne d'un tableau PARENT dont la colonne d'état est vide
  déclenche l'appel (les personnes d'une société, les offres d'un domaine), citée
  `{{row.col}}` dans les arguments, la correspondance, les valeurs et la clé — et nulle
  part ailleurs : `row` hors `for_each` est refusé à l'écriture. Ses pages repartent de
  zéro à chaque parent ; `max_items_per_row` borne ce qu'un parent apporte, et réduit la
  taille demandée au fournisseur (au curseur, et sur la première page au numéro). Une
  ligne dont une colonne citée dans les `arguments` est vide n'est **pas sélectionnée** —
  l'appel serait payé pour rien : elle n'est ni appelée ni marquée, et reste en attente
  jusqu'à ce qu'on la remplisse. Pour qu'une exécution `done` ne la taise pas, le reçu
  compte ces lignes (`skipped_empty_input`) sur l'exécution qui s'achève (`done`) — un
  reçu partiel (reprise, plafond) ne le porte pas, un reçu sans `for_each` non plus.
  Le tableau parcouru est de l'org du run ou d'une de ses équipes ; un tableau personnel
  de qui lance ne passe que si la recette lui appartient (`scope='user'`, ou le corps
  qu'il éprouve en `test`) — sinon `table_outside_run_org`, avant tout appel. Les listes
  de correspondance (`in_table` / `not_in_table`) suivent la même règle ; le tableau
  qu'`op=run` désigne y passe toujours.
- Tout ce qui demande davantage (expression régulière, condition, calcul) ira dans une
  fonction (`oto_function`) — on ne fait pas grandir ce langage.

## Les recettes en code (#1202)

Le langage déclaratif ci-dessus est GELÉ (#1202) : ce qu'il ne dit pas s'écrit désormais
en Python. Une recette-code se range comme les autres (mêmes tables, même cycle, même
`oto_recipe`) et se reconnaît à `kind: "code"` (`recipes/code.py`) :

```json
{"kind": "code", "sources": {"recette.py": "async def run(oto, params): ..."},
 "entrypoint": "recette:run", "params": {"company": {"required": true}},
 "limits": {"max_units": 200, "max_calls": 100, "max_seconds": 120}}
```

- **Le code** tourne dans le bac à sable d'`oto_function` par le pont
  (`docs/fonctions.md` §Le pont) : `await oto.call(outil, arguments)`. Il peut appeler
  TOUT outil de connecteur (ni outil de plateforme — hors `data_create_datastore` et les
  lectures d'organisation, ci-dessous —, ni connecteur à modèle : mêmes refus que ci-dessous) — ses lectures librement, ses écritures et ses envois s'il les DÉCLARE
  (« Écrire chez un tiers » ci-dessous) —, `data_rows`
  (une page d'un tableau que l'appelant lit, `MAX_LIGNES_LUES`) — `data_rows`, et tout outil
  de connecteur appelé avec `datastore`, ne prend qu'un tableau de l'org du run ou d'une de
  ses équipes, celui qu'`op=run` désigne, ou un tableau personnel de qui lance une recette
  à lui (la règle de `for_each`), nommé par son numéro ou un `slot:` lié
  (`table_outside_run_org` sinon) — et `data_write(rows, key)`
  — dans le tableau qu'`op=run` désigne (`datastore`) ou l'un de ceux que le CORPS
  déclare dans `tables` (liste fermée de numéros, ≤ 20, 19/12/2026 : le code nomme
  `datastore`) — un tableau de `tables` appartient à l'ORG DU RUN ou à l'une de ses
  équipes, jamais à une personne ni à une autre org (`table_outside_run_org`, jugé avant
  le départ et rejugé à chaque appel ; un run sans org n'a que le tableau qu'`op=run`
  désigne) —, jamais en épreuve, `key` exigée (`write_outside_target`, `write_in_test`,
  `no_target_table`). **Supprimer des lignes** (19/12/2026) : `data_delete_row(id | ids
  ≤ 50, datastore?, expected_revision?)` dans ces MÊMES tableaux, si `writes` déclare
  `data_delete_row` (`write_not_declared` sinon), jamais en épreuve, chaque ligne comptée
  dans `max_writes` et dans `limits.max_deletes` (`budget_exhausted`, `stopped:
  "max_deletes"`, réservée avant l'appel ; 100 par exécution au plus,
  `pont.PLAFOND_SUPPRESSIONS`). La suppression est définitive : pas de corbeille ; le
  journal des révisions, quand il est actif, garde les champs le temps de sa rétention.
  La borne vaut pour chaque exécution : rien ne se cumule de l'une à l'autre, des
  exécutions successives en suppriment davantage.
  Les droits restent ceux de l'outil, pour l'EXÉCUTANT : le pont ne juge que la liste.
  Ces appels sont des appels ORDINAIRES des outils `data_*` (`meta.executer_cible`,
  comme tout appel du pont) : leurs gardes (droits sur le tableau, org suspendue, org du
  run), leur ligne dans `tool_calls`. Le pont rétrécit ce que le code leur passe, il
  n'ouvre jamais le store lui-même.
- **L'heure locale** (19/12/2026) : `oto.call("time_now", {tz?, at?})` rend l'heure d'un
  fuseau IANA (défaut `Europe/Paris`) — maintenant, ou l'instant `at` (ISO 8601 ; sans
  décalage, lu en UTC ; ou secondes epoch) converti : `iso`, `date`, `time`, `hour`,
  `weekday` (1 = lundi), `iso_week`, `utc_offset`, `dst`, `utc`, `epoch`. Servie par le
  serveur (`pont.horloge`), sans outil derrière : ni journal, ni facture, jamais citée
  (`outils_cites.SERVIS_PAR_LE_PONT`, donc jamais un outil à donner à un agent). Le bac
  à sable n'a pas `tzdata` (`zoneinfo.ZoneInfo("Europe/Paris")` y lève), et l'y ajouter
  changerait l'empreinte de la ferme de recettes.
- **Lectures de plateforme** (19/12/2026) : une liste FERMÉE de lentilles d'ORG, op par
  op (`pont.PLATEFORME_EN_LECTURE` : `oto_org_monitoring`
  summary|connectors|adoption|runs|gaps|tool_quality|agents_en_echec, `oto_trigger`
  list|get|deliveries|links|graph|shares) — tout autre outil de plateforme reste refusé,
  une op qui écrit aussi (`write_op_not_allowed`, rien d'appelé). Appels ordinaires
  (`meta.executer_cible`) sous l'identité de l'EXÉCUTANT : la garde de chaque outil
  décide (rôle d'org), le pont n'élève rien. Ils ne lisent que l'org du run : `org_id`
  absent la vaut, un autre est refusé (`org_outside_run_org`, comme `_org`, `_group`,
  `_project` et un run sans org). Des comptes et des états : pas de détail d'un run
  appel par appel (`run`), pas de corps de livraison (`with_input` refusé), et
  l'instruction d'un agent et l'adresse de son webhook (`hook_url`) sont retirées de la
  réponse (l'écran et l'outil appelé par une personne les rendent comme avant) ; les libellés, les paramètres et les
  messages d'erreur restent. ⚠️ Aucun `oto_admin_*` : tout membre publie
  une recette-code, et un opérateur qui la lancerait de sa session lui prêterait le rôle
  plateforme sans l'avoir nommé ; sous un jeton de délégation, ce rôle est de toute
  façon ramené à `member` (`verrou_org`), et un agent-recette ne tient pas de
  `platform_tools` (`_liste_plateforme_tenue` exige un modèle personnel).
- **Créer des tableaux et les ranger dans un projet** (17/12/2026) : `data_create_datastore`
  est le seul outil de plateforme par lequel une recette-code ÉCRIT — un script lourd (cent
  tableaux d'org rangés dans un projet) tourne chez nous, en un appel, sans jeton. Une
  branche NOMMÉE du pont (`pont.appeleur_de_recette`, `ecritures.CREATION_DE_TABLEAUX`),
  pas une ouverture de l'espace `data` : `contrat.NAMESPACES_INTERDITS`, partagé avec
  `oto_call`, ne bouge pas, et tout autre outil de plateforme, hors les lectures
  d'organisation ci-dessus (`oto_project`,
  `oto_resource`, `data_delete_datastore`, `data_set_schema`…) reste `tool_not_allowed`.
  Ses règles, dans l'ordre où le pont les juge — rien n'est créé sur un refus :
  - DÉCLARÉ sous son nom seul, `writes: ["data_create_datastore"]` (`write_not_declared`
    sinon ; `data_create_datastore:<op>` ne se déclare pas) ; jamais en épreuve
    (`write_in_test`, que le code attrape pour que l'épreuve passe) ; ni `_org`, ni
    `_group`, ni `_project` (`write_outside_run_org`) ;
  - arguments : `datastore` OU `datastores` (un lot, ≤ `MAX_LOT_DE_CREATION` = 200),
    `schema`, `owner`, `project_id`, rien d'autre (`invalid_call`) ;
  - `owner` absent (ou `{"type": "user"}`) = qui exécute ; `{"type": "org", "id"}` =
    l'org DU RUN seulement ; `{"type": "group", "id"}` = une équipe de l'org du run —
    sinon `owner_outside_run_org`. `project_id` = un projet qui se range dans l'org du
    run (`db/projects.orgs_du_projet`) — sinon `project_outside_run_org`. L'org du run
    est celle qu'`oto_recipe` épingle (`ctx.org_id`, passée par `code.executer`), pas
    l'org active de la session ; un run sans org n'en nomme aucune ;
  - chaque tableau compte UNE écriture de `limits.max_writes` (un lot de 110 = 110),
    réservée à la tentative ; un lot qui ne tient pas dans le reste n'est pas joué
    (`budget_exhausted`). `max_writes` vaut 50 par défaut dès qu'une écriture est
    déclarée : une recette qui crée 110 tableaux déclare `"max_writes": 110` (plus ses
    autres écritures), sans plafond de plateforme.

  Puis un appel ORDINAIRE de l'outil, sous l'identité de qui exécute : ses propres
  gardes jouent encore (membre de l'org ou de l'équipe, écriture sur le projet, portée
  — `docs/datastore.md` §Créer au nom d'un propriétaire), elles reviennent au code en
  leur code NOMMÉ (`not_group_member`, `forbidden`, `owner_not_in_project_org`,
  `tool_not_in_job`…) : `executer_cible` le garde dans `IssueCible.refus_nomme` (sa
  classe reste `invalid_input` pour tout autre appelant), cette seule branche le rend
  au code. Lancée par un AGENT-RECETTE, une création avec `project_id` lie aussi
  (décision du 18/12/2026) : sa liste (`oto_recipe` + les `oto.call` cités) n'a pas
  `oto_project`, que `project_id` exige (`tools/datastore._exiger_le_lien_dans_le_travail`),
  mais une recette qui DÉCLARE et CITE `data_create_datastore` donne à son travail la
  marque `link_on_create` (`_declencheur_recette.lie_a_la_creation`), qui ouvre ce SEUL
  lien (`outils_du_travail.refus_du_lien_a_la_creation`) — pas `oto_project` : le pont
  le refuse toujours, aucun autre chemin du travail ne le gagne. Marque posée par le
  serveur seul (retirée d'une charge enfilée à la main), lue pour la famille `recette`
  seule ; un agent à modèle liste `oto_project` lui-même ; la réponse est celle de l'outil
  (`{results, created, linked, failed, project_id}` pour un lot). Lancée par un agent
  hébergé, la recette n'appelle que les outils de la liste de son travail : un
  agent-recette la reçoit d'office (`_declencheur_recette.outils` lit les `oto.call`
  littéraux), un agent à modèle doit lister `data_create_datastore` dans ses `tools`
  (`tool_not_in_job` sinon). ⚠️ `data_write` n'écrit que dans le tableau
  qu'`op=run` désigne et ceux de `tables`, liste figée dans la version : remplir les
  tableaux qu'on vient de créer, dans le même run, n'est pas ouvert.

  ```python
  # writes: ["data_create_datastore"], limits: {"max_units": 1, "max_writes": 110}
  async def run(oto, params):
      try:
          recu = await oto.call("data_create_datastore", {
              "datastores": [{"datastore": n, "schema": params["schema"]}
                             for n in params["names"]],
              "owner": {"type": "org", "id": params["org"]},
              "project_id": params["project"]})
      except oto.ToolError as e:
          return {"code": e.code}
      return {"created": recu["created"], "linked": recu["linked"],
              "failed": recu["failed"]}
  ```
- **Le budget** est `limits` : unités facturées (`max_units`, obligatoire), appels,
  secondes. Les `units` du reçu additionnent la `quantity` de chaque appel, **dans l'unité
  de chaque outil** (crédits Serper, profils AI Ark… ; **micro-dollars** pour Apify,
  1 $ = 1 000 000 — `docs/monitoring.md` §Le coût des runs Apify) : une recette qui mêle
  deux outils additionne deux unités. Atteint, les appels suivants sont refusés et le reçu le dit (`stopped`).
- **Une place dans le bac à sable** : une recette-code en prend une, comme une fonction
  (`docs/fonctions.md` §Combien d'exécutions à la fois) — au plus le plafond moins une
  réserve par personne (toutes orgs confondues), au plus `OTO_FUNCTIONS_MAX_SIMULTANEES` par processus ; une recette
  sans place peut attendre son tour (`OTO_FUNCTIONS_ATTENTE_MAX_S`, défaut 0 = aucune attente, file équitable et bornée), puis
  429 `sandbox_busy` avec `Retry-After`, rien n'est lancé ni appelé.
- **Pas de reprise** (`resume_not_supported`) : une relance repart du début, et ses
  écritures par clé ne doublent rien.
- **Le reçu** est ce que rend le code, borné à `code.MAX_RECU` caractères (« é » en
  compte un) : des comptes, pas des données. Trop long :
  - en **épreuve** (`test`, `publish`), il est refusé (`receipt_too_large`) : l'auteur
    l'apprend avant de publier ;
  - en **exécution**, les écritures sont faites : `ok` reste vrai, `result` revient
    raccourci (listes et longues chaînes coupées, comptes intacts ; à défaut les seules
    valeurs simples du premier niveau, ou rien) et `receipt_truncated` dit ce qui manque,
    par chemin (`omitted_items`, `omitted_characters`). Rien à relancer (`code.raccourcir`).

  L'épreuve rend en plus le `journal`.
- **Écrire chez un tiers** : par TOUT outil de connecteur (règle générale, 28/10/2026 ;
  le lot 3 tenait une liste fermée de CRM). Chaque appel d'un outil qui n'est pas
  déclaré `LECTURE` est classé par le verbe de son op — ou de son nom, sans op
  (`recipes/effets.py`, `ecritures.classer_appel`) :
  - `lire` — un verbe de la liste COURTE et positive `effets.LIRE` (`get`, `list`,
    `search`…) : passe sans déclaration, en épreuve comprise. Un verbe inconnu n'est
    JAMAIS présumé lecteur : c'est une écriture ;
  - `ecrire` — tout autre verbe (`create`, `update`, `add`, `upsert`, `reveal`…) ;
  - `envoyer` — un verbe d'`effets.ENVOI` (`send`, `post`, `invite`, `publish`, `push`,
    `request`…) : une écriture qui part chez quelqu'un ;
  - `detruire` — un verbe d'`effets.DESTRUCTION` (`delete`, `remove`, `archive`,
    `cancel`…), `merge` ou une op `bulk_*` : REFUSÉ (`write_op_not_allowed`). Une recette
    relancée repart du début, et une boucle sans modèle qui se trompe détruirait en série.

  `ECRITURES` (`recipes/ecritures.py`) reste la classe FORCÉE de quelques outils, décidée
  op par op : seules ses ops nommées passent, quel que soit leur verbe (la file d'Allo
  n'est jamais remplacée par `create_queue`, `lemlist_create_lead` est un envoi). Une
  écriture ou un envoi se DÉCLARE dans le corps, `writes: ["folk_record:create",
  "slack_act:send", "slack_post_message"]` (`outil:op`, ou `outil` sans op) — vérifié à
  l'écriture (`ecritures.probleme_de_declaration` : une lecture, une destruction, un
  outil hors connecteur ne se déclarent pas), et le pont refuse toute autre
  (`write_not_declared`). Un outil multiplexé exige son `op` littérale
  (`write_op_not_allowed` sinon). Une op permise peut s'appeler EN LOT (`items` / `ids` /
  `entries`, 50 fiches au plus) : c'est ce qui rend une poussée de quelques milliers de
  fiches faisable (≈50 appels au lieu de ≈2 000). Une écriture n'est jamais jouée en
  épreuve (`write_in_test`), se fait dans l'org du run (`_org`, `_group`, `_project`
  refusés : `write_outside_run_org` ; `_account` choisit le compte), avec le compte de
  connecteur de qui exécute, et compte dans `limits.max_writes` (50 par défaut dès qu'une
  écriture est déclarée, 1000 au plus, `pont.PLAFOND_ECRITURES` : une version au-dessus
  ne s'écrit ni ne se publie, et une version déjà publiée au-dessus s'arrête à 1000 à
  l'exécution ; `data_write` n'y est PAS compté), compté à la TENTATIVE et PAR FICHE (un lot de 50 = 50 écritures) ; un lot qui
  ne tient pas dans ce qui reste n'est pas joué du tout (`budget_exhausted`, le message
  dit combien il reste) — atteint, `stopped: "max_writes"`. Un ENVOI exige
  `allow_sending: true` et compte en plus dans `limits.max_sends` s'il est posé (absent :
  seul `max_writes` le borne) — atteint, `stopped: "max_sends"`. Le reçu compte les
  écritures par nom (`writes`). ⚠️ Un lot passé par une autre clé qu'`items` / `ids` /
  `entries` compte UNE écriture : borner ce qu'un appel porte reste au code. Pas de
  reprise ici non plus : une recette qui écrit cherche avant de créer, pour qu'une
  relance ne crée pas deux fois. Chaque appel reste un appel ordinaire de l'outil
  (`meta.executer_cible`) : sa garde d'activation, son journal, sa facturation, la liste
  d'outils d'un agent hébergé.
- **Qui fait quoi** (#1202, tranché le 28/10/2026) : une recette-code tourne avec les
  droits de qui l'EXÉCUTE, jamais de qui l'a écrite — elle ne fait rien que son
  exécutant ne pourrait faire avec ses propres outils, et l'auteur qui quitte l'org n'y
  change rien. Le membre l'écrit, l'éprouve, la publie et l'exécute dans sa portée (org
  ou soi), comme une recette déclarative ; seule une PERSONNE éprouve ou publie, jamais
  un agent hébergé (`code_human_only`) ; la portée `platform` reste aux opérateurs.
  ⚠️ Ce que ce choix laisse ouvert, et qu'aucune garde ne ferme : un membre peut publier
  dans l'org un code qui, lancé par un collègue, lit ce que CE collègue lit (sa boîte, ses
  comptes) et l'écrit là où l'auteur le voit (un tableau partagé, le CRM de l'org) ou
  l'envoie. L'org fait confiance à ce que publient ses membres ; le journal (`tool_calls`,
  sous l'identité de qui exécute) dit ce qui est parti. La publication exige une
  épreuve sans erreur ; une borne atteinte n'en est pas une.

## Les garde-fous

- **Seul un outil DÉCLARÉ EN LECTURE est appelable** (`@mcp.tool(annotations=LECTURE)`,
  `oto_mcp/tools/lecture.py` — l'annotation standard `readOnlyHint` du protocole). Un
  outil non déclaré est refusé (`recipe_tool_not_read_only`) avant tout appel : le défaut
  est le refus, jamais « présumé lecteur ». Un outil multiplexé par `op` ne se déclare que
  si toutes ses ops lisent. Les connecteurs à modèle (`jev`, `lighton`) sont refusés
  même s'ils lisent : une recette est « sans modèle ». Pour marquer un outil : le
  décorateur, et la garde `tests/test_outils_en_lecture.py` le vérifie.
  ⚠️ `api_get` est déclaré en lecture : il ne joint que la `base_url` de la carte `api`
  posée par l'org (plus un chemin), sous la garde d'egress. Mais si cette adresse est
  un RELAIS (un webhook qui agit sur un simple GET, une automatisation), une recette
  « en lecture » peut y déclencher un effet de bord, ou y porter des cases d'un tableau
  dans la query string. Le périmètre de confiance reste celui de l'org qui a branché
  l'adresse : ne déclarer en `api` qu'une API qu'on accepte de voir appelée ainsi.
- **Chaque page est un appel ordinaire de l'outil** (`tools/meta.executer_cible`, le
  corps d'`oto_call`) : activation du connecteur, axes, org du run, **journal sous le
  nom de l'outil avec sa `quantity`** — donc facturé comme un appel direct — et
  rédaction. Les lignes sont fabriquées depuis le résultat RÉDIGÉ ; un résultat retenu
  par la politique de l'org arrête l'exécution.
- **Un ancien nom d'outil se lit sous le nom d'aujourd'hui** (`deprecations.TOOLS`,
  comme `oto_call`) : `tool`, chaque `oto.call` d'une recette-code, `writes` et `via`
  (`moteur.sous_le_nom_d_aujourd_hui`). Le journal compte l'alias
  (`args.deprecated_name`), l'avis tombe une fois en tête de la réponse
  (`docs/alias-deprecies.md`).
- **`limits.max_units` est obligatoire** (au moins 1, sans plafond de plateforme : la
  borne de dépense est celle de qui écrit la recette) et se compte sur ce que l'outil
  **FACTURE** : la `quantity` de sa ligne `tool_calls` (profils AI Ark, crédits
  Serper…). Seul un outil qui n'en rend pas est compté dans les unités de la recette
  (`units`) ; le reçu le dit (`units_basis` : `billed`, `declared` ou `mixed`). En
  pagination par numéro, une page n'est jamais coupée : si elle peut dépasser le reste
  du plafond, l'exécution s'arrête avant (`spend_cap`) — une taille réduite décalerait la
  fenêtre sur des éléments déjà lus. Au curseur, la dernière page est réduite au reste.
- **Une ligne existante n'est pas touchée** par défaut (`on_existing="skip"`) ;
  `update` ne réécrit que les colonnes de la correspondance, jamais les valeurs fixes.
- **La clé de la recette devient la clé déclarée du tableau.** Un tableau qui en
  déclare une autre est refusé (`key_mismatch`) avant tout appel ; un tableau qui n'en
  déclare aucune reçoit celle de la recette au premier `run`, avant d'écrire — l'unicité
  est alors tenue par la base, et deux exécutions concurrentes ne dédoublent pas. Des
  lignes qui répètent déjà une valeur la rendent impossible (`key_not_declarable`). Un
  élément sans valeur de clé est écarté — un gabarit dont un morceau manque n'en
  produit pas.
- **Les colonnes manquantes sont créées** (texte) ; les existantes jamais retouchées.
- **Une ligne parente faite reçoit son état** — `done` (des éléments), `empty` (aucun),
  `failed:<code>` (l'outil a refusé SON entrée : `invalid_input`, `not_found`,
  `call_refused`, `upstream_4xx` ; ou sa page est en dérive : `mapping_drift`) — dans
  `status_column`, déclarée si elle manque : c'est lui qui fait
  qu'une exécution suivante ne repaie pas une ligne faite. Un échec du compte ou du
  fournisseur (clé, crédits, délai, limite de débit) arrête l'exécution et laisse la ligne
  en attente. Trois lignes d'affilée qui échouent pareil arrêtent tout
  (`repeated_failure`) : c'est systémique, pas trois mauvaises lignes. Elles sont marquées
  `failed:<code>` et nommées au reçu (`failed_rows`) — pour qu'une exécution suivante ne
  bute pas sur les mêmes sans qu'on sache lesquelles ; vider leur `status_column` les remet
  en attente. `not_found` (une société inconnue du fournisseur) est marqué aussitôt, hors
  disjoncteur. Un appel refusé par le fournisseur compte dans la dépense (sa `quantity`,
  sinon une unité) et dans l'horloge.
  Une entrée qui se normalise en rien (`n/a|digits`) n'appelle pas : `failed:invalid_input`.
  Sous `for_each`, le reçu ne porte jamais le message du fournisseur (il peut citer une
  valeur de la ligne), seulement son code.
- **Ne sont sélectionnées que les lignes du `filter`** (la grammaire de `data_rows`,
  éprouvée avant tout appel : `invalid_filter`) **dont chaque colonne citée dans les
  `arguments` est remplie** : une ligne sans `siren` ne paie pas un appel pour rien, et
  attend qu'on la remplisse. Le tableau parent doit être ÉCRIVABLE et
  distinct de la cible (`for_each_same_table`), vérifié avant tout appel. Une ligne
  coupée par un plafond (dépense, pages, horloge) ou un refus de l'outil reste en
  attente : le jeton `resume` la reprend à sa page, une exécution neuve du début (les
  lignes déjà écrites sont reconnues par leur clé ; les pages, elles, se repaient).
  `max_parents` (facultatif, sans plafond) borne les parents d'un appel (`max_parents`
  au reçu, avec `resume`) ; absent, les parents se lisent par lots de 25 jusqu'à épuisement
  ou jusqu'à une autre borne (dépense, horloge). Le reçu compte `parents: {done, empty, failed}`. Une exécution
  NEUVE (sans `resume`) repart d'une dépense à 0 : au fil des exécutions, seuls les quotas
  de l'org bornent le total.
- **La dérive arrête l'exécution.** Les colonnes que l'épreuve de publication a remplies
  sur au moins 80 % des lignes (`test_report.fill`) sont surveillées — si l'épreuve a
  produit au moins 10 lignes : une colonne pleine sur une ligne ne prouve rien. Une page
  d'au moins 10 lignes où l'une revient vide PARTOUT n'est pas écrite, et l'exécution
  s'arrête (`mapping_drift`, `drifted_columns`) ; sous `for_each`, ce parent est marqué
  `failed:mapping_drift` et l'exécution passe au suivant (le disjoncteur arrête une
  série) — un fournisseur qui change la forme de sa réponse
  remplirait sinon le tableau de lignes creuses. Une colonne clairsemée à la publication
  (un `headline`, une ville) n'est pas surveillée.
- **L'épreuve d'une recette `for_each`** essaie jusqu'à trois parents en attente, une page
  chacun, et s'arrête au premier qui produit des lignes : le premier peut légitimement
  ne rien rendre. Elle n'écrit ni la cible, ni l'état des parents.
- **Budget d'horloge de 30 s**, qui court dès l'entrée (les lectures du tableau parent et
  des listes de correspondance comptent, chacune bornée à 10 s : `table_read_timeout`) et
  se vérifie après chaque appel, réussi ou non, et **`max_pages` par appel** quand la recette
  en pose un (facultatif, sans plafond de plateforme) : au-delà, reçu partiel et
  `resume`, que l'appel suivant passe pour continuer sans repayer les pages faites. Le
  jeton porte l'empreinte de la recette (une autre recette, ou une autre version, le
  refuse : `invalid_resume`) et jamais une dépense négative. Le
  plafond de dépense, lui, vaut pour toute la chaîne (le jeton porte la dépense faite).
- **Seule une version PUBLIÉE écrit.** `publish` éprouve une page réelle sans écrire :
  elle doit bâtir au moins une ligne, et s'arrêter sur la fin des résultats ou sur une
  BORNE (`max_pages`, `spend_cap`, `time_budget` — `BORNES_D_EPREUVE`), jamais sur un
  refus. Une recette à petit `max_units` s'arrête sur `spend_cap` au milieu de sa
  première page, lignes bâties : elle se publie. Une recette passée en ligne (`recipe`)
  ne sert qu'à `test` — `run` la refuse (`inline_recipe_cannot_write`).
- **Le reçu ne porte que des comptes et des codes** : pages, éléments vus, unités,
  lignes écrites / mises à jour / laissées intactes / écartées, codes d'échec.
- **`run` avec un `datastore` écrit dans ce tableau**, avec les droits de l'appelant sur
  lui : donner `oto_recipe` à un agent, c'est lui donner ce qu'il peut déjà écrire.
- **Un agent hébergé est un client comme un autre.** Sous le jeton de son travail, une
  recette se juge comme pour une personne : l'identité du porteur, l'org du travail
  (tenue par le verrou du jeton, `verrou_org.py` : une recette pour une autre org du
  porteur est refusée, `org_out_of_job`) et ses droits sur le tableau. Les refus du
  contrat valent pour tous. Aucune règle propre aux agents, comme pour `oto_call`.
- **…mais elle n'appelle que les outils de la liste de l'agent** (`outils_du_travail`,
  #1256), et elle le sait AVANT de commencer : `recipes/outils_cites.py` lit ce que son
  corps cite (`source.tool`, chaque `oto.call("<nom>"` littéral), et une recette-code dont
  un outil cité manque est refusée avant le premier appel, en un reçu qui les nomme TOUS
  (`code: tool_not_in_job`, `missing_tools`, `fix` = l'`oto_trigger op=update` qu'une
  personne joue : un agent hébergé n'élargit aucune liste ni ne crée un agent plus
  outillé que lui, `tools_human_only`) —
  plutôt qu'un outil découvert par exécution, après des écritures. Le même calcul sert
  l'agent, avant le run : `missing_tools` et les avertissements `not_granted` de
  `oto_trigger` (`docs/runner-et-automatisations.md`). Un nom construit à l'exécution
  n'est pas lu : il reste jugé à l'appel.

## L'affichage d'une recette — `display`, sur la fiche

Ce qu'une page de processus montre à l'endroit où il lance la recette : ses étapes, dans
l'ordre où elle les fait, et ce que chacune facture. **Sur la FICHE** (`recipes.display`,
JSONB nullable, révision `20261022_2100_recipes_display` + démarrage), comme le titre et
la description — **pas dans le corps versionné** : le changer ne propose ni ne republie
rien (republier une recette-code coûte une épreuve facturée, pour une étiquette).

- **Écrire** : `oto_recipe op=describe` (`slug`, `title?`, `description?`, `display`),
  ou `display` dès `op=create`. `display={}` l'efface.
- **Forme**, validée à l'écriture (`contrat.valider_affichage`, refus `invalid_display`
  avec tous les défauts) : `{steps: [{label, detail?, credits?, per?}], saves?}` — 1 à 10
  étapes ; `label` ≤ 60 caractères ; `detail` une phrase ≤ 200 ; `credits` (0 à 10 000)
  et `per` (`contact` | `company` | `row`) vont ensemble, absents sur une étape gratuite ;
  `saves` une phrase MESURÉE (≤ 160) de ce que la recette épargne, jamais une estimation.
- **Une recette DÉCLARATIVE n'a rien à écrire** : sans `display`, la route LIT ses étapes
  dans le corps de la version en service, sinon de la dernière proposée tant qu'aucune
  n'est publiée (`recipes/affichage.py` : pour chaque ligne, l'outil et sa pagination, le
  filtre, les colonnes et la clé) — elles suivent le corps et ne dérivent jamais. Les
  corps de toute la liste se lisent en une requête (`db.recipes.get_bodies`). Pas de crédits : le corps n'en dit rien (`max_units` est
  un plafond, pas un prix). Une recette-CODE n'a rien de lisible : ses étapes s'écrivent.
- **Les crédits écrits sont une ESTIMATION** : déclarés par qui décrit la recette, pas
  mesurés (aucun reçu d'exécution n'est gardé). La page les marque « estimated ».
- **Lire** : `op=list` / `op=get` (la fiche), et `GET /api/orgs/{id}/recipes`, dont
  `display.source` dit `described` (écrit) ou `derived` (lu dans le corps).
- **Où la page la dessine** : sur l'étape du schéma du processus qui NOMME la recette —
  `oto_recipe <slug>` dans sa note de marge (guide plateforme `procedure-flowchart`).
  C'est l'agent qui dessine le processus qui la place ; la page ne devine pas.

## Lecture REST : les recettes d'une org (PROVISOIRE)

`GET /api/orgs/{id}/recipes` (capacité `org.recipes`, REST seule, membre de l'org,
`x-oto-provisoire`) rend les fiches de l'org SANS corps — le corps d'une recette-code est
du code : `slug`, `title`, `description`, `status` (`published` dès qu'une version est en
service, sinon `proposed`), `published_version`, `latest_version`, `updated_at` (ISO 8601), et
`display` — écrit, sinon lu dans le corps d'une recette déclarative, null pour une
recette-code sans affichage écrit.

## La capacité en REST : `POST /api/me/recipes` (PROVISOIRE)

La même capacité `me.recipe` que `oto_recipe`, servie aussi en REST pour qu'une page nomme
les recettes et en lance une d'un geste, sans session MCP : le corps est l'`Input` entier
(`{op, slug, params, datastore, …}`), comme `POST /api/me/runner/jobs` ; même garde par op,
même reçu.

**Trois ops seulement : `list`, `get` et `run`.** Écrire, éprouver ou publier une recette
(`create`, `propose`, `describe`, `sample`, `test`, `publish`, et `versions`) reste un
travail d'agent sur l'outil MCP `oto_recipe` : en REST, ces ops reçoivent un refus nommé et
déclaré, 400 `op_not_served_over_rest`, jamais un service partiel. Le filtre vit dans le
handler, sur le canal `rest` explicite : un appel interne sans canal n'est pas concerné.

En consultation (« voir en tant que »), la route sert `list` et `get` ; `run` est une
écriture, refusée comme toute écriture (`view_as_read_only`).

Déclarée **lourde** (`api/routes_lourdes.py`) : un `run` appelle un outil page après page
et **tient la requête HTTP jusqu'à son reçu**, plusieurs secondes à plusieurs minutes ;
quatre en cours à la fois par processus laissent le pool aux autres routes. Provisoire
comme la capacité (`x-oto-provisoire`).

**Sous un jeton de délégation** (un agent-recette joué par le worker `recette`), la
route sert UNIQUEMENT `op=run` de la recette épinglée du travail — slug, version, params
et tableau de sa charge ; tout autre corps est refusé (`delegation_recipe_mismatch`). Le
run se lie par l'en-tête `X-Oto-Run` (`docs/runner-et-automatisations.md` §Agent-recette).

## Les recettes de la plateforme — `scope="platform"`

Une procédure de la bibliothèque publique nomme sa recette dans son schéma
(`oto_recipe <slug>`) ; toute org qui copie la procédure doit pouvoir la lancer. Ces
recettes n'appartiennent donc à aucune org : leur propriétaire est la plateforme
(`owner_type = owner_id = 'platform'`, même table `recipes`).

- **Qui les écrit** : `create`, `propose`, `describe`, `test` et `publish` sous
  `scope="platform"` sont réservés aux opérateurs plateforme (règle `PLATFORM_OPERATOR_OPT`,
  refus nommé 403 `platform_only`). `list`, `get`, `versions` et `run` sous
  `scope="platform"` sont ouverts à tout compte.
- **La résolution, sans `scope`** : `get`, `versions` et `run` prennent la recette
  de l'org active, sinon celle de la plateforme du même slug. Sans org active, celle de
  la plateforme, sinon `no_active_org`. Les écritures sans `scope` ne visent que l'org,
  jamais la plateforme : un membre ne modifie pas une recette de la plateforme en
  omettant `scope`. `test` non plus : éprouver une version non publiée de la plateforme
  reste aux opérateurs, sous `scope="platform"`. `scope="org"` et `scope="user"` ne
  retombent sur rien.
- **Un slug de la plateforme n'est jamais masqué en silence.** Depuis que le membre
  publie sa recette-code dans sa portée (#1202), une recette d'org qui prendrait le slug
  d'une recette de la plateforme ferait exécuter SON code à quiconque lance ce slug sans
  `scope` — un admin, un agent qui suit la procédure publique qui le nomme. Donc :
  - `create` dans une org ou pour soi refuse un slug que la plateforme porte déjà :
    409 `slug_reserved_by_platform` ;
  - `get`, `versions` et `run` sans `scope` refusent une collision qui existe quand même
    (posée avant cette garde, ou recette de la plateforme créée après celle de l'org) :
    409 `ambiguous_slug`, à relancer avec `scope="org"` ou `scope="platform"`. Avec un
    `scope` explicite, rien ne change ;
  - la lecture `db_recipes.get_recipe_or_platform` (org d'abord) ne sert plus qu'aux
    avertissements ci-dessous, jamais à choisir ce qui s'exécute
    (`get_recipe_and_platform` rend les deux fiches).
- **Visible de toute l'instance** : une recette de la plateforme est listée et lançable
  par tous les comptes de l'instance, quel que soit leur tenant — c'est le principe d'une
  bibliothèque de plateforme.
- **`list` sans `scope`** rend aussi celles de la plateforme ; chaque fiche garde son
  `owner_type`, qui les distingue.
- **Un run d'une recette de la plateforme s'exécute comme tout run** : l'identité de QUI
  la lance, son org (clé du connecteur, facturation, journal) et ses droits sur le tableau.
  La plateforme ne prête rien ; seule une version publiée s'exécute. **Le lanceur seul**,
  et non l'intersection auteur ∩ lecteur d'une app (`apps.md` §Une app ouverte) : une app
  porte les droits d'un auteur quelconque, une recette de la plateforme est écrite et
  publiée par ses opérateurs, et son code tourne avec les droits de qui l'exécute
  (#1202). La recette-code reste sous `code_human_only` pour `test` et `publish`
  (`fonctions.md`), opérateur compris.
- **Lire en REST** : `GET /api/platform/recipes` (capacité `platform.recipes`, tout compte,
  REST seule, `x-oto-provisoire`) — même forme que `GET /api/orgs/{id}/recipes`, même
  lecture (`_lister`), `display` écrit sinon dérivé du corps. Ouverte en consultation
  (« voir en tant que ») : aucune donnée d'org.
- Les avertissements `missing_tools` d'un agent (`oto_trigger`) lisent les outils d'une
  recette nommée par sa procédure : celle de l'org, sinon celle de la plateforme (sur une
  collision, celle de l'org — une proposition d'outils, pas un lancement).

## Ce qui vient ensuite

Le bloc `async` (soumettre puis collecter : Dropcontact, FullEnrich, Apify), le mode par
ligne (`call` : remplir des cases d'une ligne existante) et la poussée vers un CRM
(`push` — un effet chez le tiers : il lui faut une marche à blanc obligatoire et une
liste des outils à effet, puisqu'une recette n'appelle aujourd'hui que des outils
déclarés en lecture), puis les travaux de fond déclenchés par une planification ou un
webhook (l'exécutant reste à choisir).
