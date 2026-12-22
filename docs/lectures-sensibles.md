---
title: Lectures sensibles d'un connecteur
type: reference
description: >-
  Un outil qui rend le contenu d'un dossier sensible (un dossier patient) est MARQUÉ :
  réservé à un MEMBRE de l'org de l'appel (aucun passe-droit plateforme),
  appelé directement par une personne, et journalisé une ligne par patient servi, écrite
  et validée AVANT de rendre. Le journal, en ajout seul tenu par la base, se lit par une
  route de service (`read_audit`) au curseur sans perte, et se purge à la durée posée par
  la plateforme (180 jours au moins). oto-backend#2029, premier temps.
---

# Lectures sensibles d'un connecteur (#2029)

**Le besoin.** Certains connecteurs ouvrent des dossiers sensibles (des dossiers
patients). L'org qui les ouvre exige une trace de CHAQUE lecture, consultable ensuite
dans son propre outil pour un contrôle après coup ; et rien de ce qui a été lu ne doit
être conservé chez nous.

**Premier temps (ce lot) : le mécanisme, sans aucun outil marqué.** Le registre des
marques est vide sur l'instance : aucun outil servi ne change de comportement. Le second
temps marque des outils réels, en remplissant la déclaration ci-dessous.

## La marque (`oto_mcp/lectures_sensibles/marque.py`)

Un outil marqué se déclare une fois, par son nom canonique :

```python
from oto_mcp.lectures_sensibles.marque import LectureSensible, Servi, declarer

declarer(LectureSensible(
    outil="<connecteur>_<outil>",          # nom CANONIQUE de l'outil servi
    connecteur="<connecteur>",
    nature=lambda args: args.get("op", "<défaut>"),   # ce qui est lu (texte court)
    servis=lambda args, charge: [                    # UNE entrée par patient servi
        Servi(patient=str(v["patient"]["id"]), dossier=f"visit:{v['id']}")
        for v in (charge or {}).get("data", [])],
    patient_exige=None,          # ou "patient_id" : l'argument qui désigne le patient
    args_empreintes=frozenset({"search"}),  # jamais en clair dans `tool_calls`
))
```

- `servis(args, charge)` lit la RÉPONSE (`charge` = le résultat déballé : le canal
  structuré, sans l'enveloppe `{"result": …}` d'une sortie non-objet ; l'objet rendu sur
  la face REST). Une liste de N patients rend N entrées ; une liste vide n'écrit rien.
- `patient_exige` : quand la réponse ne nomme pas le patient, l'argument qui le désigne
  est EXIGÉ avant l'appel au connecteur (`sensitive_read_patient_required`), et un
  `Servi(patient=None, …)` prend sa valeur. Sans lui, une entrée sans patient refuse la
  lecture (`sensitive_read_patient_unknown`) : une lecture qu'on ne sait pas
  journaliser ne se rend pas.
- Les références (`patient`, `dossier`, `nature`) sont **opaques** : un identifiant de
  l'outil de l'org, jamais un nom, une adresse ni un texte. Le code refuse ce qui ne
  ressemble pas à un identifiant (vide, plus de 128 caractères, un blanc) ; il ne peut
  pas refuser un nom écrit sans espace — c'est la règle d'écriture de la déclaration.
- `args_empreintes` : ces arguments partent en empreinte dans le journal d'appels
  (`journal_secrets.secret_arg_names`), sur l'appel direct comme sous `oto_call`.

### Qui lit : un membre de l'org, en appel direct

Toute lecture marquée est RÉSERVÉE : servie à un MEMBRE de l'org de
l'appel, appelant directement (MCP direct, `oto_call`, REST), et rien de ce qu'elle sert
n'est gardé (voir « Ce qui n'est jamais conservé »). Une recette, une fonction, un agent
hébergé ou l'agent intégré sont refusés avant le connecteur. Les deux outils marqués de
l'instance, `nextmotion_dossier` (le contenu d'un dossier) et `nextmotion_patient`
(l'identité d'un patient, ses écritures comprises ; décision du 01/12/2026), suivent
cette règle. Réservée aux administrateurs de l'org du 01/12 au 03/12/2026, elle est
ouverte depuis à tout membre. Un mode « journalisé », ouvert à tout appelant, a existé du 29/11 au
01/12/2026 pour `nextmotion_patient` ; il est retiré.

Le journal nomme qui a lu par `utilisateur_id` et `token_kind` : la personne qui a
appelé, et le genre de son jeton ; `voie` dit par quel chemin (`mcp`, `oto_call`,
`rest`), et `compte` quelle clé du connecteur a servi la lecture (voir « Le journal »).

## L'ordre d'un appel (`oto_mcp/lectures_sensibles/garde.py`)

Un seul code pour les trois chemins qui exécutent un outil :

| Chemin | Où |
| --- | --- |
| MCP direct | `middleware/lecture_sensible.py`, sous `ToolCallLogger`, au-dessus du délai d'outil et de Sentry |
| `oto_call` (et tout ce qui passe par `executer_cible`) | `tools/meta.executer_cible`, après les gardes d'activation et de niveau d'accès |
| REST (`POST /api/me/tools/{name}/call`) | `capabilities/tools_me._call`, avant tout le reste |

1. **Garde, avant le connecteur**, sur le contexte résolu (org de l'appel, axes posés) :
   - l'appel doit être DIRECT d'une personne : `executer_cible` ne l'admet que sous
     `direct=True`, que seul `oto_call` passe — recettes, fonctions, cascades, agent
     intégré le laissent à `False` (et tout appelant ajouté demain aussi). Sur tous les
     chemins (`garde.appel_indirect`), seul le porteur d'une personne passe — une session
     interactive ou son jeton nommé : un jeton de délégation, le travail d'un agent
     hébergé, une clé d'org, un worker ou un service de la plateforme, un opérateur qui
     « voit en tant que » sont refusés ; l'outil du dossier le rejuge lui-même. Refus
     `sensitive_read_direct_only`. `data_write(via=<outil marqué>)` refuse aussi
     l'écriture entière : ce qu'une lecture sensible a servi ne s'écrit pas dans un
     tableau ;
      - l'appelant doit être MEMBRE de l'org de l'appel PAR APPARTENANCE : sa ligne
     `org_members` dit `org_member` ou `org_admin` (`garde.membre`, par sa propre lecture
     `db.lectures_sensibles.role_de_membre`, jamais `get_org_role` qui y joint le compte
     de service de l'org). Jamais
     `roles.is_org_admin` ni un rôle plateforme, qui élève un admin plateforme ou un
     super admin en admin de toute org : un admin plateforme hors de l'org est refusé.
     Refus `sensitive_read_member_only`. C'est une garde à l'APPEL : la visibilité n'est
     pas une barrière (ADR 0031) ;
   - l'argument `patient_exige`, s'il est déclaré, doit être présent :
     `sensitive_read_patient_required`.
   **Choix assumé en V1** : un jeton d'API NOMMÉ de la personne (`token_kind` `user`)
   compte comme un appel direct, au même titre qu'une session interactive ; tout autre
   type de jeton est refusé. Le journal nomme le genre du jeton de chaque lecture, sur
   la face REST comme en MCP.
   Un refus n'écrit rien au journal des lectures (on ne trace pas les tentatives) ; le
   journal d'appels garde sa ligne de refus, avec son code.
2. **L'appel au connecteur**, sous `garde.en_cours(outil, appel)`. La clé du coffre que
   l'appel résout y est relevée : le résolveur unique note sa ref
   (`session_org.note_call_trace(instance=…)`), qui la verse dans `appel.comptes`
   (`session_org.noter_compte_resolu`), sur les trois chemins. En échec : rien n'est
   écrit.
3. **Le journal, avant de rendre** : une ligne par patient servi, qui porte la voie de
   l'appel et le compte relevé, toutes dans UNE
   transaction, sur une connexion à elle (jamais une transaction englobante, qui
   validerait plus tard), VALIDÉE avant que le résultat ne reparte. En échec : refus
   `sensitive_read_journal_failed`, et rien n'est rendu. Sous `oto_call`, le journal
   s'écrit avant la ligne `tool_calls` de la cible : un journal en échec la trace en
   échec, avec ce code (l'appel direct et la face REST rendent le refus à leur propre
   journal d'appels, qui l'écrit ensuite).

**Le registre se lit à chaque appel.** Une marque se pose au montage de son outil
(`tools/__init__.register_all`, au démarrage du serveur) ; aucun lecteur n'en garde
d'image : la garde des trois chemins, l'agent intégré, le fil des runs, Sentry, le
journal d'appels (`journal_secrets.secret_arg_names` et sa table complète) interrogent
le registre au moment où ils servent (`test_le_registre_se_lit_a_chaque_appel`). Un
processus qui ne monte pas les outils (maintenance, worker) voit un registre vide — il
n'exécute pas non plus d'outil.

## Ce qui n'est jamais conservé

- **Journal d'appels (`tool_calls`)** : il ne garde jamais un résultat. Pour un outil
  marqué, les `args_empreintes` partent en empreinte, et le texte d'une erreur est
  remplacé par sa nature (code nommé ou type d'exception) — direct, cible d'`oto_call`
  et ligne d'enveloppe d'`oto_call` (`calllog.erreur_journalisable`). Une écriture qui
  cite un outil marqué (`via=`) est refusée ; ses arguments, hors `via`, `datastore`,
  `op` et `name`, partent en empreinte, et son erreur, validation d'arguments comprise,
  n'est gardée que par sa nature. Ce silence ne vaut que pour ces appels : un appel
  ordinaire garde ses arguments en clair (4 000 caractères par valeur) et le message de
  son erreur (500 caractères).
- **Sentry** : un événement né sous `en_cours` (ou tagué d'un outil marqué) part sans
  message, miette, extra ni corps de requête (`sentry_setup._taire_lecture_sensible`) ;
  les variables locales ne partent déjà jamais. Hors de `en_cours`, un événement garde
  son message.
- **Agent intégré (`copilot_threads`)** : un outil marqué est dans ses interdits
  (`copilot/classement.interdit`), dérivé du registre des marques. Le fil est purgé
  30 jours après sa DERNIÈRE ACTIVITÉ (`last_seen`) : un fil actif est gardé tant qu'il
  vit.
- **Fil des runs (`run_messages`, 30 jours après leur écriture)** : un agent hébergé ne
  peut pas appeler un outil marqué (jeton de délégation) ; et l'apposition d'un tour
  d'outils portant un appel réussi d'un outil marqué est refusée
  (`sensitive_read_not_kept`).
- **Tableaux (sans durée de conservation)** : `data_write(via=<outil marqué>)` est refusé,
  et une recette n'appelle jamais un outil marqué (refus à la publication, à l'exécution et
  depuis une recette-code, `garde.refus_recette`).
- **Cache, stockage objet** : aucun outil marqué n'y dépose rien ; la déclaration ne
  prévoit aucun chemin pour le faire.

Ce qui reste hors de portée du serveur : ce que la personne ou son agent recopie
lui-même (un résumé de run, un document, une écriture dans un tableau sans `via`, gardés
comme tout contenu, les tableaux sans durée), et l'historique du client MCP de la
personne.

### Servi sans conservation (`Connector.sans_conservation`)

Un connecteur peut être déclaré SERVI SANS CONSERVATION dans son entrée du registre
(`providers/<nom>.py`), sans marquer ses outils un par un : `sans_conservation=True`,
`conserves=(…)` (les outils qui restent hors du mode, nommés un par un) et
`args_empreintes=(…)`. Chacun de ses autres outils reste appelable par qui il sert ; son
résultat atteint l'appelant et n'est pas gardé ensuite. Le prédicat
`garde.sans_conservation(outil)` répond pour un tel outil ET pour une lecture sensible ;
l'outil se rattache à son connecteur par son espace de noms
(`providers.connector_for_namespace`), sans liste recopiée.

- **Fil des runs** : l'appel reste au fil (nom, succès), le résultat devient un marqueur
  (`lectures_sensibles.resultats.MARQUEUR`), échec compris. La cible d'un `oto_call` se lit
  dans le tour assistant qui précède ; introuvable, le résultat ne se garde pas.
- **Agent intégré** (`copilot_threads`, dont les conversations nées dans Slack) : ce qui
  s'écrit en base porte le marqueur dès le pas qui a reçu le résultat
  (`boucle.sans_resultats_non_conserves`, appliqué par `boucle.sauver`) ; le résultat ne
  vit qu'en mémoire, le temps de la requête. Un échange qui s'étale sur plusieurs requêtes
  (une carte d'approbation, un outil de la page) reprend avec le marqueur : le modèle
  rappelle l'outil s'il en a besoin. La compaction ne relit que ce qui est en base.
- **Refus de Nextmotion** : le message servi dit le statut et les codes d'erreur, jamais
  le corps de la réponse (`nextmotion_garde._upstream_message`).
- **Tableaux** : `data_write(via=<outil>)` est refusé (`result_not_kept`) ; une recette qui
  appelle l'outil est refusée à la publication, à l'exécution et depuis une recette-code.
- **Journal d'appels** : les `args_empreintes` du connecteur partent en empreinte pour
  chacun de ses outils hors `sauf`, en direct, via `oto_call` et en REST. Une écriture
  attribuée à un tel outil (`via=`) ne garde en clair que `via`, `datastore`, `op` et
  `name` (`journal_secrets.args_attribues`), refusée ou non, et son erreur n'est gardée
  que par sa nature (`calllog.erreur_journalisable`).

## Le journal (`lectures_sensibles`)

| colonne | |
| --- | --- |
| `id` | séquence d'insertion |
| `lu_le` | horodatage de l'écriture (UTC) |
| `org_id` | l'org de l'appel |
| `utilisateur_id`, `courriel` | le sub CANONIQUE et l'adresse du compte, figés à la lecture |
| `token_kind` | `oauth` (session interactive MCP), `rest` (session interactive sur la face REST), `user` (jeton nommé d'une personne, MCP ou REST) ; tout autre type de jeton (délégation, clé d'org, worker, service) est refusé avant la lecture |
| `voie` | le chemin de l'appel direct : `mcp` (appel MCP de l'outil), `oto_call` (cible d'`oto_call`), `rest` (face REST) ; NULL pour une ligne d'avant la colonne |
| `compte` | la ref de la clé du coffre qui a servi l'appel (`instance_refs` : niveau, titulaire, connecteur, compte), plusieurs séparées d'une virgule ; une org qui tient deux comptes du même connecteur dit ainsi de quel compte vient une référence. NULL pour une ligne d'avant la colonne, ou un appel qu'aucune clé du coffre n'a servi |
| `outil`, `connecteur`, `nature` | l'outil, son connecteur, ce qui est lu |
| `dossier`, `patient` | les références opaques |
| `call_uid` | l'appel : toutes les lignes d'un appel le partagent, et c'est le `call_uid` de sa ligne `tool_calls` |
| `xact_id` | la transaction d'écriture (`xid8`), pour le curseur |

**Ajout seul, tenu par la base.** La purge passe par une fonction du propriétaire,
`lectures_sensibles_purger()` (SECURITY DEFINER, `db/lectures_sensibles.FONCTION_PURGE`) :
sans aucun paramètre, elle lit la durée en vigueur pour chaque org, applique un plancher
de 180 jours, garde un an sans durée posée, et n'efface que les lignes au-delà. Son
`search_path` est fixé, EXECUTE est retiré à PUBLIC et donné au seul rôle du service
(`db/droits_du_role.FONCTIONS`) ; le contrôle du rôle l'admet par une liste nommée
(`role_applicatif.SECURITY_DEFINER_ADMISES`). Un déclencheur `BEFORE INSERT`
(`lectures_sensibles_valeurs_imposees`) impose `id`, `lu_le` et `xact_id` à toute
insertion qui n'est pas jouée par le propriétaire. Un déclencheur `BEFORE UPDATE OR DELETE`
(`lectures_sensibles_ajout_seul`) refuse tout UPDATE et tout DELETE
(`insufficient_privilege`), sauf un DELETE dans la transaction où la fonction de purge a
posé le drapeau LOCAL `oto.purge_lectures_sensibles = 'on'` (`set_config(…, true)` : il
meurt avec la transaction). Fonctions et déclencheurs sont posés par la révision
`20261222_1200_lect_purge_definer` et par le démarrage (`db/lectures_sensibles.poser_ajout_seul`),
un déclencheur seulement s'il manque : un `CREATE TRIGGER` verrouille la table, on ne le
reprend pas à chaque boot. Le code est tenu en plus par
`tests/test_lectures_sensibles.py::test_ajout_seul` (seule la fonction de purge nomme un DELETE, aucun
UPDATE, la table hors de `_SUB_COLUMNS` de `migrate_sub`). Un `TRUNCATE` ne passe par
aucun déclencheur de ligne : un second déclencheur, `BEFORE TRUNCATE … FOR EACH
STATEMENT` (`lectures_sensibles_sans_truncate`), appelle la même fonction, qui le refuse
toujours (le drapeau n'ouvre qu'un DELETE) ; posé de même par la révision et le
démarrage. Testé contre PostgreSQL : UPDATE refusé, DELETE hors purge refusé (drapeau
posé hors transaction compris), TRUNCATE refusé (drapeau compris), purge passée.

**Les droits du service** : sous le rôle applicatif (`docs/role-applicatif.md`), SELECT et
INSERT sur le journal (`db/droits_du_role.AJOUT_SEUL`) et EXECUTE sur la fonction de
purge, rien d'autre. Testé sous le vrai rôle (`tests/test_role_applicatif_droits.py`) :
DELETE et UPDATE refusés, drapeau de purge posé compris.

**Conservation, posée par la plateforme.** L'org ne règle pas seule la durée de sa
propre trace. `PUT /api/admin/orgs/{id}/connector-reads/retention` (super admin : une
écriture sur une org tierce) pose la durée, de 180 à 3 650 jours ; en dessous, refus
`retention_below_minimum` (et la base le refuse aussi, `CHECK`). Chaque changement est
un fait du journal d'audit de l'org (`tool_calls`, outil
`org.connector_reads.retention.set`, `args` = `{org_id, avant, apres}`, `sub` = qui), écrit
dans la même transaction que la durée, donc lisible par `org.audit_log.export`.
L'administrateur de l'org garde la lecture : `GET /api/orgs/{id}/connector-reads/retention`.
Sans durée posée, la purge garde un an (`JOURS_DEFAUT`, 365 jours). Une durée plus courte
que la durée en vigueur ne prend effet qu'après 30 jours (`JOURS_DELAI_BAISSE`) : la purge
applique la durée d'avant jusque-là, et la lecture le dit (`effective_days`,
`lowering_effective_at`) ; une durée plus longue prend effet tout de suite. Le déclencheur
de la table (`lectures_sensibles_conservation_garde`) tient ce délai. La sonde du rôle
applicatif (`maintenance role-applicatif`, quotidienne) liste les baisses en attente, pour
information (`baisses_conservation`).
Durée par défaut d'un an, décision d'Alexis du 10/12/2026.
La purge est le travail de maintenance
`lectures-sensibles` (timer quotidien).

**Effacement d'une org : le journal reste.** `org_id` n'a ni clé étrangère ni cascade ;
l'archivage d'une org ne touche pas la table. L'effacement (RGPD art. 17, `effacement/`)
la CONSERVE (`disposition.EXCEPTIONS`) : c'est la preuve de qui a lu quel dossier, elle
suit sa purge datée — et le déclencheur refuserait de toute façon son DELETE. La table de
conservation est conservée aussi : sans sa durée, les lignes gardées ne seraient plus
jamais purgées.
La purge d'un tenant parti (`docs/purge-de-tenant.md`) garde les deux tables de même.

**Export de périmètre.** Les deux tables sont `possedee(ParOrg())` : le journal part avec
l'org. `xact_id` part VIDE (`transformation.DERIVEES`) : un xid n'a de sens que dans son
cluster ; une ligne importée est servie d'emblée. L'import n'écrit que dans une base
VIERGE, jamais démarrée (`importation.controler_vierge`, sans option qui le contourne),
en une seule transaction : aucune route ne lit le journal pendant qu'il se verse, et il
n'a pas à s'annoncer comme une écriture (`annoncer_ecriture`). Un curseur pris sur
l'instance d'origine y est refusé (ci-dessous).

## La route de service

`GET /api/service/orgs/{org_id}/connector-reads?after=<curseur>&limit=<n>&connector=<c>`
— capacité REST seule (`capabilities/lectures_sensibles.py`).

- **Identité** : un client machine de l'annuaire (identité de service, comme le
  commerce), portant le rôle `read_audit` du catalogue (`auth/service_identity.ROLES`).
  Sans ce rôle : `service_role_missing`. Le rôle seul n'ouvre rien : l'instance LIE
  chaque client à une liste fermée d'orgs (`OTO_SERVICE_READ_AUDIT_ORGS`, objet JSON
  `{"<client_id>": [<org_id>, …]}`) ; hors liste : `service_org_not_allowed`, jugé
  avant l'existence de l'org (aucun oracle).
- **Page** : 500 lignes par défaut, 1000 au plus (écrêté). Réponse
  `{lignes, curseur_suivant}`. `curseur_suivant` est OPAQUE et à repasser tel quel en
  `after`, même sur une page vide (il vaut alors celui reçu) : une page vide dit « rien
  de neuf », pas « fin du journal ». Un curseur illisible ou pris d'une autre org :
  `invalid_cursor`.
- **Base** : la position d'un curseur (`xact_id`) n'a de sens que dans le cluster qui
  l'a émise. Le curseur porte donc l'identifiant système du cluster
  (`pg_control_system()`, `db/lectures_sensibles.identite_du_cluster`, lisible sans
  privilège) ; après un déménagement de base, un curseur ancien est refusé
  (`invalid_cursor`) — relu, il sauterait les lignes de la nouvelle base dont la
  transaction est en deçà de sa position. Le lecteur repart du début et écarte les
  lignes déjà reçues par leur `id`, que l'export de périmètre conserve.
- **Filtre `connector`** : sous un filtre, la position du curseur est celle de la
  dernière ligne DU FILTRE ; la reprendre sous un autre filtre (ou sans) sauterait les
  lignes que le premier écartait. Le curseur encode donc son filtre, et un `after` repris
  sous un autre filtre est refusé (`invalid_cursor`) : changer de filtre repart du début.

### Curseur sans perte

Une séquence seule ne suffit pas : deux transactions concurrentes tirent leurs `id`
dans un ordre et valident dans l'autre. Le lecteur qui servirait « tout `id` > curseur »
verrait la ligne 11 validée, avancerait au-delà, et ne servirait jamais la ligne 10
validée une seconde plus tard.

Filtrer « `id` des transactions sous l'horizon » ne suffit pas non plus : l'ordre des
xid n'est pas celui des `id` (une transaction peut obtenir son xid avant une autre et
son `id` après). La règle retenue ordonne par la TRANSACTION :

- l'ordre est `(xact_id, id)`, et le curseur encode le couple de la dernière ligne
  servie (avec son org) ;
- une ligne n'est servie que si son `xact_id` est sous un HORIZON en deçà duquel aucune
  ligne ne naîtra plus : toute ligne qui deviendra visible plus tard a donc un couple
  au-delà du curseur.

**L'horizon** (`db/lectures_sensibles.horizon`). Le `xmin` de l'instantané
(`pg_snapshot_xmin(pg_current_snapshot())`) serait juste, mais il est celui de tout le
cluster : la base est partagée, et la moindre transaction longue d'une autre base
gèlerait la route sans rien protéger — c'est ce que la CI a montré au premier essai. On
ne retient donc que les transactions qui ÉCRIVENT ce journal :

- chaque écriture s'annonce, premier geste de sa transaction, par un verrou consultatif
  PARTAGÉ (`annoncer_ecriture`, `pg_advisory_xact_lock_shared`) — que personne ne prend
  exclusif : il ne bloque rien, il se voit dans `pg_locks` ;
- le lecteur, dans une première requête (instantané `S1`), regarde si une écriture est
  annoncée : aucune → l'horizon est `xmax(S1)` ; au moins une → `xmin(S1)`, qui la
  retient ;
- la page se lit par une SECONDE requête, sous un instantané plus tardif.

Pourquoi c'est juste : une écriture d'identifiant `X < xmax(S1)` a reçu `X` avant `S1`,
donc après son annonce. Quand `pg_locks` est lu, soit elle tient encore le verrou — et
l'horizon `xmin(S1) ≤ X` la retient —, soit elle est close, et la seconde requête voit
ses lignes. Une écriture annoncée après la lecture de `pg_locks` reçoit un identifiant
`≥ xmax(S1)`. Le pire cas n'est qu'un retard : pendant qu'une écriture est en vol (une
transaction de quelques millisecondes), la page attend le `xmin` du cluster.

Testé contre PostgreSQL (`tests/test_lectures_sensibles_live.py`) : deux écritures dont
la seconde obtient son xid après la première, tire son `id` avant elle et valide après ;
lues entre les deux validations puis après, chaque ligne est servie une fois, aucune
sautée. Et une transaction longue étrangère au journal ne retient rien.

## Refus nommés

| code | où | quand |
| --- | --- | --- |
| `sensitive_read_direct_only` | trois chemins, `data_write(via=…)` | recette, fonction, agent hébergé ou intégré, cascade, écriture dans un tableau |
| `sensitive_read_member_only` | trois chemins | l'appelant n'est pas membre de l'org de l'appel (admin plateforme compris) |
| `sensitive_read_patient_required` | trois chemins | l'argument qui désigne le patient manque |
| `sensitive_read_patient_unknown` | trois chemins | la réponse sert un dossier sans patient nommable |
| `sensitive_read_journal_failed` | trois chemins | le journal n'a pas pu être écrit : rien n'est rendu |
| `sensitive_read_not_kept` | `oto_run_thread op=append` | un tour d'outils porte le résultat d'un outil marqué |
| `result_not_kept` | `data_write(via=…)`, recettes | l'outil nommé est servi sans conservation |
| `service_org_not_allowed` | route de service | l'org n'est pas liée au client |
| `invalid_cursor` | route de service | `after` illisible, d'une autre org, d'un autre filtre `connector`, ou d'une autre base |
| `retention_below_minimum` | pose de la durée | moins de 180 jours |
