---
title: Projet — couche d'organisation (ADR 0030/0032)
type: reference
---

# Projet — couche d'organisation (ADR 0030/0032)

> Extrait du CLAUDE.md (refactor 2026-07-02) — domicile du détail ; le CLAUDE.md garde le résumé + pointeur.


Conteneur de travail **possédé** (owned resource ADR 0030) : un but + ses entités. Tables
`projects` (owner_type/owner_id, `brief_md` = doc d'entrée, soft-delete `archived_at`),
`project_links` (pointeur typé `target_type∈{tableau,procedure,connecteur,recette,base}` + `target_ref`
+ label, pas de FK cross-store), `docs` (pages markdown **en arbre** `parent_id`, héritent de
l'accès du projet — pas d'ownership propre), `project_activity` (journal best-effort).
Capacités co-déclarées : **`oto_project`** (`capabilities/projects.py`, op create/list/get/
update/archive/link/unlink/activity, `POST /api/me/projects`), **`oto_doc`** (`capabilities/
docs/`, op create/list/get/update/patch/delete/move/revisions/revert…, `POST /api/me/docs` —
un package depuis le 01/09, dispatcher et descripteur dans `docs/core.py`).
⚠️ Sur la face MCP, `oto_doc` et `oto_procedure` reçoivent le jeton d'appel `_project=`
(signal d'usage 1471, `call_axes._PROJECT_SPINE_TOOLS`) : la consigne dit « sur chaque
appel », et ils le refusaient. Sur `oto_doc`, il tient lieu de `project_id` pour
create/bulk_create/list/search (les deux différents : 400 `project_conflict`) ; sur
`oto_procedure`, il fait sortir le bloc `project_instance` de `op=get`. ⚠️ Sur ces deux
outils, le jeton pose le projet SEUL (`call_axes._pin_project_pour`) : ni l'org du projet,
ni son groupe, ni ses clés — leurs listes liraient l'org co-posée comme celle de
l'appelant, et un invité hors de l'org y verrait ses procédures et ses pages.
Partage/transfert via **`oto_resource`** (resource_type=`project` ajouté au dispatch `_OPS`).

> **Archiver se défait, et dit ce qu'il range (23/09/2026, oto#38).** `op=archive` pose
> `archived_at` : le projet sort de toutes les listes, rien n'est détruit. Jusque-là il
> n'avait **aucun inverse** — un choix assumé (oto-backend#929), rompu sur décision
> d'Alexis comme il l'avait été pour les procédures le 10/09 : le seul retour était un
> UPDATE SQL par un admin, et un projet archivé par erreur portait dans son brief
> les règles opérationnelles d'une mission. Désormais : `op=unarchive` (même garde,
> `can_govern` ; journalisé `project.unarchive` ; `was_archived_at` = ce qui a été annulé,
> `unarchived: false` n'est pas une erreur) ; `op=archive` rend `unreachable` (pages,
> procédures liées, liens, brief) et **refuse** (409 `confirm_required`, même compte dans
> `details.unreachable`) un projet qui porte un brief non vide ou une procédure liée, sauf
> `confirm=true` ; `op=list archived=true` rend les projets archivés de l'org consultée
> (mêmes propriétaires que la liste vivante, sans les partages reçus : qui reçoit ne
> gouverne pas).
>
> **Archiver retire la publication**, quel que soit son mode, dans la même transaction et par
> l'écriture de `unpublish_mcp` (`db/projects._depublier`) : accès, outils et opt-ins, et le nom
> d'un lien `secret`. **Le nom d'un projet `anonymous` ou `org` reste au sien**, publié ou non :
> `409 slug_taken` pour tout autre projet ; lui peut le reprendre en se republiant. Changer de
> nom ne libère pas l'ancien : il reste réservé au projet qui l'a porté en dernier (activité
> `project.mcp_name_kept`), et l'effacement d'une org n'en libère aucun
> (`db/noms_de_projet.py`). Non publié,
> aucune vue ne le sert (`mcp_slug`, `mcp_url` nuls).
> La réponse le dit (`unpublished`), l'activité aussi (`project.unpublish_mcp`). Tous les
> chemins passent par `db.archive_project`. `op=unarchive` rend un projet **non publié**,
> toujours : republier est un geste à part. Un projet archivé ne se publie pas : `409
> project_archived`, dans tous les modes et par toutes les portes (`publish_project_mcp`).
>
> **Changer de propriétaire retire aussi la publication**, par la même écriture et dans la
> transaction du transfert (`db.reparent_project`) : publier est la décision du propriétaire,
> elle ne suit pas le projet chez un autre. Toujours, une équipe et sa propre org comprises (une
> adresse publiée se sert au nom de l'org ou de l'équipe qui détient le projet). Un transfert au
> propriétaire en place ne retire rien. Dit avant (`transfer_notice` sur la fiche
> `oto_resource op=get`, message du 409 `confirm_loss_of_control`) et après (`unpublished`,
> `publication_note`, activité `project.unpublish_mcp`).

> **Une liste rend son INDEX, jamais les corps (14/08).** ⚠️ **Ce doc a laissé croire le
> contraire jusqu'au 14/08** : `op=list` a longtemps rendu la fiche entière de chaque
> élément, et rien ici ne le signalait. Mesuré en prod : `oto_doc(op=list)` = **201 170
> caractères** pour 37 pages, `oto_project(op=list)` = **73 K** pour 26 projets — au-delà du
> plafond d'un tool result, donc refusé par le client, qui devait déverser en fichier puis
> reparser au `jq`. Un agent sans shell (client MCP nu, n8n) calait simplement.
> Désormais, les deux `op=list` (+ `list_templates`) rendent une **vue de tri** :
> `body_md`/`brief_md`/`mcp_instructions_md` sont remplacés par `<champ>_length`, et la
> réponse porte un bloc **`projection`** qui NOMME ce qui a été écarté. Le brut reste
> atteignable — `fields=["*"]` (le dashboard le passe : un navigateur rend les corps et n'a
> pas de fenêtre de contexte), `fields=[…]` choisit des colonnes, `fields=[]` est **refusé**
> plutôt qu'avalé. Une colonne-corps explicitement nommée est servie **entière**.
> Le seam est partagé : `output_projection.summarize()`.
> **Projeter ≠ tronquer** — on retire des colonnes (réversible, et le retour le dit) ; on ne
> coupe jamais un texte à N caractères. Un extrait arbitraire tombe pile avant ce qui
> départage deux éléments et l'agent croit avoir lu (mesuré le 11/08 sur un feed coupé à
> 600 c. : deux cas limites sur cinq tranchés à l'aveugle). D'où la TAILLE, pas l'extrait.
> Budget figé par `tests/test_list_view_budget.py` : le retour d'une liste croît avec le
> NOMBRE d'éléments, jamais avec la taille de leur contenu.

> **Revenir en arrière sur une page, et savoir ce qu'une suppression emporte (#657, 31/08).**
> Le snapshot était pris depuis toujours (`update_doc` archive l'état antérieur dans
> `doc_revisions`) et **rien ne le reposait** : le retour arrière se faisait à la main —
> lire `op=revisions`, republier le corps par `op=update` — ce qu'un front tiers ne peut pas
> offrir comme un geste. **`op=revert`** (`doc_id` + `revision_id` = le `id` d'une ligne de
> `op=revisions` ; les pages ne portent **pas** de numéro de version, et un rang calculé sur
> une liste plafonnée désignerait une autre version au prochain appel) restaure titre + corps
> **EN AVANT** — même régime que `org.instruction.revert` : l'état courant est snapshotté à
> son tour, donc rien n'est perdu et un revert se re-revert ; la réponse porte `reverted_from`.
> Il passe par `update_doc` (donc backlinks re-résolus, renommage propagé) et honore
> `expected_rev` → 409, ce que les instructions n'ont pas : restaurer sans garde écrase
> l'édition d'un pair.
> ⚠️ **`revert` ≠ annuler une suppression.** `op=delete` cascade sur tout le sous-arbre via la
> FK auto-référente et emporte `doc_revisions`/`doc_change_requests`/`doc_links` avec lui :
> après coup il n'y a plus de ligne à restaurer (prouvé, pas affirmé —
> `tests/test_doc_revert_et_suppression_657.py`). Il n'y a **ni corbeille ni `deleted_at`**.
> La cascade était en plus **muette** : l'accusé dit désormais combien de pages sont parties
> (`descendants`, + un `warning` quand il y en a), et **`dry_run: true`** rend le même compte
> **sans rien supprimer** — de quoi annoncer « ceci supprimera N pages » avant de le faire.
> Le compte n'est pas une estimation prise à part : c'est le `RETURNING` de la suppression
> récursive elle-même. Un `archive` non destructif (le vocabulaire déjà en place pour les
> procédures et les projets) existe depuis le 23/10/2026 (§ suivant, signal #1087).
> ⚠️ **La FK auto-référente n'interdit AUCUN cycle** (2026-09-01) : elle exige que la page
> visée existe, pas que l'arbre soit acyclique — `UPDATE docs SET parent_id = <un
> descendant>` passait, et les trois descentes récursives (compter, supprimer, déplacer)
> tournaient alors sans fin en remplissant `pgsql_tmp`. `move_doc` et `move_doc_to_project`
> **refusent** désormais de ranger une page sous sa propre descendance (`DocParentCycle`), et
> les trois descentes partagent une définition unique **bornée** par la clause SQL `CYCLE`.
> Le raisonnement complet, la mesure et le relevé de production (0 cycle) sont dans
> `docs/noeuds.md` — même défaut, même correction, une table plus loin.

> **Une rafale d'enregistrements ne fait qu'une version (oto#274, 24/09).** Le dashboard
> enregistre une page après 4 s d'inactivité ; chaque enregistrement empilait un instantané.
> `update_doc` ne le prend plus quand l'écriture (`update`/`patch`, face REST) suit un
> instantané du **même compte**, par la **face REST**, vieux de **moins de 5 minutes** —
> fenêtre fixe, comptée depuis l'instantané qui a ouvert la rafale : une session continue
> produit une version toutes les 5 minutes, jamais une seule pour l'heure. L'état d'avant la
> rafale reste la version restaurable. Toujours une version : l'agent (MCP), un autre compte,
> un écrivain inconnu, une restauration (`revert`), une fenêtre dépassée. Aucune révision
> n'est effacée ni réécrite (on saute un `INSERT`) : les `revision_id` servis restent
> valides, et `expected_rev`, haché du contenu, n'en dépend pas. La porte de chaque version
> est gardée (`doc_revisions.face`) ; la page sert `updated_by`, l'auteur de la dernière
> modification (`null` après un déplacement), sur `op=get` et `op=list`.

> **Lire une section, ou le plan, sans payer la page (signal #1266, 23/10/2026).** Une
> ingestion de rattrapage lisait par `op=get` des pages de 127 à 175 K caractères pour en
> consulter une section : la réponse dépassait le plafond du client, et le run sautait de
> la source faute de budget. **`op=outline`** (`doc_id`) rend le plan — chaque titre, son
> niveau, sa ligne, la ligne où sa section finit et sa `length` (ce que coûterait sa
> lecture) —, plus `preamble_length` et `body_md_length`, jamais le corps.
> **`op=get section=…`** (ou `region="preamble"`) rend UNE région : le titre et tout ce que
> la section contient, sous-sections comprises (l'emprise de `op=patch mode=delete`), avec
> `from_line`/`to_line`, `subsections` et le `rev` de la page entière (à repasser au patch).
> ⚠️ **L'adressage est celui du patch, par le même code** : `doc_patch.read_section`
> résout par `_locate` (texte du titre, niveau et casse ignorés), et les refus passent par
> la traduction unique de `docs/region.py` (`_refus`) — une section introuvable rend
> `404 unknown_section` avec la liste des sections disponibles (et le rappel du
> préambule), plusieurs titres homonymes `409 ambiguous_section`. Une région lue est une
> forme FIXE : `fields`, qui projette une page, y est refusé (`unsupported_fields`). Même
> porte que `op=get` (une page partagée seule a donc aussi son plan) ; `outline` est servi
> au lecteur d'un projet publié. Banc : `tests/test_doc_lecture_section_1266.py`.

> **Les sources brutes à part de l'arbre de travail (12/11/2026).** `op=list` rend par
> défaut les pages de travail (`doc`, `note`) et dit combien de sources il laisse
> (`sources_hidden: N`) ; une source ancêtre d'une page de travail reste, pour que l'arbre
> soit entier. `kind="source"` liste les sources seules, les plus récentes d'abord,
> paginées (`limit`, `cursor` → `next_cursor`, `since`/`until`, `total`) ; ces quatre
> paramètres sont refusés ailleurs (`unsupported_pagination`). Détail, index et recherche :
> `docs/search-and-kb.md` §Les sources brutes.
>
> **Archiver une page, et dater sa vérification (signal #1087, 23/10/2026).** Des pages
> « Dernier état connu » datées en dur dans leur corps remontaient dans `oto_search` à
> égalité avec des pages fraîches, et la seule sortie était `op=delete`, irréversible.
> Deux gestes, chacun explicite, jamais déduits (`capabilities/docs/archivage.py`,
> `db/doc_archivage.py`) :
> - **`op=archive`** pose `docs.archived_at` sur la page ET son sous-arbre vivant, à UN
>   instant (`NOW()` d'une seule instruction, descente bornée par `CYCLE`) : ils sortent
>   d'`oto_search` (lexical et sémantique) et d'`op=list`, qui le DIT
>   (`archived_hidden: N`) et les remontre sur `include_archived: true` (refusé ailleurs,
>   `unsupported_include_archived`). Rien n'est détruit ; la page se lit par `op=get`,
>   son plan, ses versions, ses backlinks comme avant. Idempotent (la date reste celle du
>   premier retrait). **`op=unarchive`** rend exactement CE geste — les pages qui portent
>   le même instant —, pas une sous-page archivée avant, pour son compte.
>   ⚠️ **Pourquoi le sous-arbre** : une sous-page vivante sous une archivée serait listée
>   sous un parent que la liste ne montre pas, et cherchable sous un parent qui ne l'est
>   plus. D'où le pendant : on ne range pas une page vivante sous une archivée — `create`,
>   `bulk_create`, `move` et le désarchivage d'une enfant refusent en `409
>   parent_archived`, en nommant le parent.
> - **`op=verify`** pose `verified_at`/`verified_by` = « relue, et jugée encore vraie ».
>   Pas `updated_at`, qu'une coquille corrigée fait bouger : le geste ne touche ni le
>   corps, ni `updated_at`, ni les versions ; la réponse rend `previous_verified_at`. La
>   page sert les trois colonnes sur `op=get` et `op=list` quand elles sont posées —
>   absentes, elles disent « jamais archivée / jamais vérifiée », et la liste reste au
>   budget de son nombre de pages (`test_list_view_budget`).
> Droit des trois gestes : celui des autres gestes de page, `write` sur le projet
> (`common.can` → `ownership.can_access`) ; une page illisible reste un 404. Colonnes
> nullables sans défaut, révision `20261024_0900_docs_archivage` et démarrage sous garde
> de catalogue (même DDL). **Pas encore** : le TTL par type de page et le travail qui
> signale les pages en retard de vérification (demandés par le même signal) ; le rail du
> tableau de bord, l'export, l'app de pages et le fil des changements récents montrent
> encore une page archivée. Banc : `tests/test_doc_archivage_1087.py` (base réelle).

> **Un `unlink` qui n'a rien retiré le DIT (#699, 04/09).** `op=unlink` répondait `ok: true`
> sur un no-op — le lien visé figurait encore dans les `links` de la réponse à ce même appel.
> Deux causes, une seule correction. (1) Le **rowcount** de `remove_project_link` existait et
> personne ne le lisait : l'unlink rend désormais `removed` (nombre de bindings retirés) et
> **refuse** (`link_not_found`, 404) quand il n'a rien matché — un succès qui n'a rien fait est
> pire qu'un refus, et la face MCP ne rend que le *message*, donc celui-ci nomme les refs que
> le projet porte vraiment. (2) **Deux écritures désignent la même entité** : le stockage est
> canonique (id) depuis que `link` normalise nom/slug→id, mais les lignes d'avant portent le
> NOM du namespace ou le SLUG du guide — bien vivantes, résolues à la lecture (#117). L'unlink
> canonisait la réf demandée puis supprimait cet id : zéro ligne quand la ligne porte l'autre
> écriture, et le lien devenait **indélogeable** par le MCP (vécu en prod : un lien
> stocké sous le NOM du tableau, l'unlink visant son id). `_unlink_refs` confronte les deux côtés **canonisés** et
> vise les refs BRUTES stockées, dans les deux sens. `op=link` reste inchangé : il canonise, et
> refuse un nom introuvable (`unknown_tableau`) — on ne rouvre pas la porte aux liens morts.

> **Un lien par NOM se résout dans la portée du PROPRIÉTAIRE, une fois, et nulle part
> ailleurs (#365, 24/09/2026).** `db.list_project_links` est le seul lieu où un lien
> `tableau` posé par nom devient un tableau : dans la portée du propriétaire du projet
> (`_portee_du_projet` — le porteur et son org de contexte, l'org, ou l'équipe et son org
> PARENTE), rang du plus spécifique au plus large (perso, équipe, org, partages). Trois
> dérives fermées : (1) le libellé `datastore` se posait dès que le nom existait
> N'IMPORTE OÙ sur la plateforme — un lien « vivait » grâce au tableau d'une autre org ;
> il ne se pose plus qu'avec `datastore_id`, et l'audit voit ce lien mort ; (2) deux
> tableaux au MÊME rang (deux partages homonymes) donnaient le plus petit id en silence :
> le lien porte `datastore_ambigu: true`, n'a ni libellé ni identifiant, et l'audit le
> range dans `dead_links` en le disant ; (3) **`slot:` rendait le NOM du tableau bindé**,
> que le store résolvait ensuite chez l'appelant — son « vivier » perso passait devant
> celui du projet. Il rend désormais `datastore_id`, et refuse un binding ambigu en le
> nommant. L'endpoint MCP partagé et la page partagée lisent le même `datastore_id`
> au lieu de refaire chacun leur résolution (le premier cherchait dans l'org et
> exposait, sur un projet d'équipe, le tableau de l'org au lieu de celui de l'équipe).

> **Un lien par IDENTIFIANT se juge dans la même portée qu'un lien par nom (12/10/2026).**
> Nom et slug se résolvaient dans la portée du projet ; un identifiant numérique était
> stocké tel quel, sous la seule garde d'écriture du PROJET, puis servi tel quel par tous
> ses lecteurs : libellé et titre dans les liens, lignes et corps sur la page publiée,
> lignes recopiées par `op=copy` (mode `seeded`), corps recopié dans l'org de la copie,
> schéma posé par un slot. Le numéro d'un tableau ou d'une procédure de n'importe quelle
> org suffisait. Une seule règle, `db.refs_dans_la_portee` (le prédicat de
> `list_project_links`) : la cible appartient au propriétaire du projet, se range dans
> son org (l'org, une de ses équipes, un tableau perso créé en elle, la procédure perso
> d'un de ses membres — une procédure perso ne se range dans aucune org), lui est partagée
> (partage vivant à l'un de ses principaux), ou vient de la bibliothèque plateforme.
> (1) **À la pose**, `op=link` refuse en 404 (`unknown_tableau` / `unknown_procedure`,
> même message que pour un numéro inexistant) une cible hors de cette portée, ET une
> cible que le lieur ne LIT pas — même quand elle appartient au propriétaire du projet :
> écrire un projet n'est pas en être membre (un bénéficiaire extérieur d'un partage en
> écriture liait les tableaux de l'org, puis les recopiait chez lui). Exception au même
> message : une cible que le lieur LIT mais hors de la portée (le tableau d'une autre org
> dont il est aussi membre) est refusée en 403 `target_out_of_scope`, qui dit quoi faire —
> la copier dans l'org du projet, ou la partager à cette org ; l'existence ne lui apprend rien.
> Un lien posé avant
> la garde vers une cible qui existe ailleurs porte `hors_portee: true`, et l'audit le
> dit « hors de la portée du projet » plutôt que « n'existe plus ». **La copie** (`op=copy`)
> écarte, en le disant, tout tableau ou procédure que le COPIEUR ne lit pas
> (`duplicate_project(lisible=…)`) : lire le projet n'est pas lire ses tableaux. (2) **À la lecture**, `list_project_links` ne pose `datastore_id` (tableau)
> et `procedure_id` (procédure, clé neuve, même sens) que sur une cible dans la
> portée ; la page publiée, la copie, l'inventaire, l'audit et le schéma cible d'un slot
> lisent CES clés, jamais le `target_ref` brut — un lien posé avant la garde reste en
> base, mort pour tous. `slots.provision_tableau_schema` re-vérifie lui-même la portée
> (`project_id` obligatoire). L'unlink n'est pas gardé : un lien hors portée doit
> pouvoir se retirer.

> **Push out-of-bande de gros contenu par un agent (issue #105).** Écrire un GROS contenu
> via `oto_doc(body_md=…)`/multipart le fait transiter INLINE par le contexte du LLM (coût
> tokens + troncature/paraphrase sur du verbatim). **`oto_upload_url(target)`** (capacité
> `me.upload_url`, MCP-only) rend une **URL signée** à usage unique + TTL court (15 min) sur
> laquelle l'agent PUT le contenu **hors-bande** (`curl --data-binary @fichier`) ; le backend
> matérialise dans la cible (`PUT /api/upload/<token>`) et renvoie un accusé léger (id +
> longueur), **jamais le body**. Le jeton (`upload_tokens.py`) est **stateless** — HMAC
> signant `{typ:upload, jti, sub, org, target, exp}` (secret `OTO_MCP_OAUTH_STATE_SECRET`) —
> et **scelle la cible** (jamais acceptée d'un param client à la réception : verrou IDOR) ;
> l'autz d'écriture est **réappliquée** à la réception (`ownership.can_access(project, write)`)
> et l'usage unique est garanti par la table `upload_tokens_used` (`db.consume_upload_token`,
> consommée AVANT matérialisation → anti-rejeu). Cibles : `target='doc'` (op create/update
> d'une page Documents), `target='project_file'` (fichier brut « Autre document » — comble
> le gap upload multipart dashboard-only : un agent peut déposer un PDF/CSV, plafond
> `OTO_MCP_UPLOAD_MAX_BYTES`, déf. 25 Mo) et `target='datastore'` (lot de lignes NDJSON/CSV
> → batch-upsert sur clé `schema.key`/param `key`, ns_id résolu+scellé au mint sous l'org
> active, autz réappliquée org-agnostiquement via `ownership.can_access(datastore_namespace,
> write)`) et, depuis le 2026-08-29, `target='image'` (**une image publiée à une URL
> publique permanente** — `media_store.upload_image`, préfixe `images/<sub>/`, png/jpeg/
> gif/webp par magic bytes, 2 Mo, clé = hash du contenu ; aucune ressource cible, le
> porteur est la garde ; l'accusé rend `url` — la tête d'un `email_send`, cf.
> `docs/email.md`). **Double voie pour le MÊME lien** : un agent avec shell PUT le corps brut ; sans
> shell (claude.ai), il transmet l'URL à l'humain qui l'ouvre → **page d'upload HTML
> autoportée** (`GET /api/upload/<token>`, POST multipart `file`, jeton consommé au POST pas
> au GET). L'upload multipart humain dashboard (`POST /api/me/projects/{id}/files`) reste.
> ⚠️ **Un seul plafond pour un fichier de projet** : `upload_tokens.max_bytes()`
> (`OTO_MCP_UPLOAD_MAX_BYTES`) borne le dépôt par lien signé, le dépôt multipart du tableau
> de bord ET la lecture du worker d'extraction (`file_extract_worker`). Sans `max_bytes`,
> `media_store.upload_object`/`fetch_object` retombent sur le plafond d'une IMAGE (2 Mo) —
> jusqu'au 21/09/2026, un fichier de plus de 2 Mo était refusé au dépôt du tableau de bord
> et finissait `object_too_large` à l'extraction (ADR 0074, étape 0).
> ⚠️ **Une seule table pour un fichier de projet** (CASA 5.2.1) :
> `media_store.PROJECT_FILE_EXTENSIONS`, extension → type rangé, contrôle des octets, service.
> Documents (pdf, docx/xlsx/pptx, odt/ods/odp, doc/xls/ppt, dwg), messages (msg, eml),
> texte, données et code (txt, text, log, csv, tsv, md, markdown, json, ndjson, jsonl, xml,
> html, htm, py, sql, ps1, sh, patch), archives (zip, gz, tgz), images (png, jpg, jpeg,
> gif, webp, heic, heif, avif), audio (mp3, aac, wav, ogg, oga, opus, flac, m4a, weba),
> vidéo (mp4, m4v, mov, webm). `media_store.type_de_fichier_projet` juge l'EXTENSION du nom
> puis les OCTETS qu'elle exige (signature ; structure du conteneur ZIP, lecture bornée ;
> flux du répertoire OLE ; en-tête d'un message ; texte UTF-8 sans octet nul, ou UTF-16 à
> BOM / cp1252 propre, 95 % imprimable) ; le type DÉCLARÉ n'entre jamais dans la décision
> (un .pptx déclaré `application/zip`, un .json déclaré `application/octet-stream` passent
> par leur extension et leurs octets). Extension hors table, ou octets qui ne sont pas
> ceux de l'extension : **415 `file_type`**, rien n'est écrit, sur les trois chemins —
> dépôt du tableau de bord, lien signé (jugé AVANT de consommer le jeton) et `oto_import`
> (`deposer_fichier_projet`). L'extension jugée est celle du nom RANGÉ
> (`extension_finale` : `nom_sur`, points et espaces de fin retirés, sans casse, la
> dernière seule — `rapport.pdf.js` est un `.js`). Refus de principe
> (`EXTENSIONS_REFUSEES`) : ce qu'un double-clic lance ou monte, en binaire (exe, msi,
> com, scr, pif, cpl, dll, jar, lnk, chm, msix, appx, iso, img, vhd, vhdx, dmg, pkg) ou en texte
> (bat, cmd, hta, vbs, vbe, js, jse, wsf, wsh, wsc, sct, scf, url, inf, ins, isp, reg, msc,
> settingcontent-ms, appref-ms, application, library-ms, search-ms, desktop, command,
> terminal), et le SVG. Office à macros (docm, xlsm, pptm, dotm, xltm, xlam, ppam) : hors
> table.
> **Service** : une image, un PDF, un audio ou une vidéo de la table est servi sous son
> type ; tout le reste est écrit et signé `application/octet-stream` en téléchargement
> (`upload_fichier_projet`, `presign_fichier_projet` : `ResponseContentType` et
> `ResponseContentDisposition` dans la signature, donc aussi pour les fichiers rangés
> avant). La lecture côté serveur (extraction, `html_source` d'Outlook, imports) lit les
> octets et n'est pas concernée. Les fichiers PRODUITS par une fonction
> (`functions._ranger_les_fichiers`) passent par la même table, tous jugés avant d'en
> ranger un seul : un fichier refusé rend 415 `file_type` et rien n'est rangé. Une URL
> sans extension importée par `oto_import` : le 415 dit de passer `filename`.
>
> **Un GROS fichier de projet (une vidéo de plusieurs Go) ne passe pas par ce plafond :
> il ne passe pas par le backend du tout** (`large_uploads.py`). **Réservé aux orgs
> autorisées** (décision du 02/12/2026) : le droit déclaré `large_project_files`
> (`docs/droits-declares.md`), FERMÉ par défaut et ouvert org par org, se juge sur l'org
> où vit le projet, à l'ouverture et à la clôture — sans lui, 403 `large_files_not_enabled`
> (un projet sans org ne l'a jamais ; retiré pendant un dépôt, la clôture l'abandonne).
> `oto_upload_url target=project_file large=true` ouvre un dépôt multipart S3 et scelle la clé et
> l'`UploadId` dans un jeton `typ=upload_large` (24 h). L'EXTENSION du nom rangé
> (`extension_finale`) se juge à l'ouverture, avant rien d'ouvrir au stockage :
> `media_store.GROS_FICHIER_EXTENSIONS`, les MÉDIAS de `PROJECT_FILE_EXTENSIONS` (image,
> audio, vidéo, PDF), dont le contrôle d'octets est une signature en tête du fichier —
> tout autre fichier (texte, conteneur, message, archive, code) passe par le dépôt
> ordinaire, qui lit tout. Hors liste ou refusée par principe : 415 `file_type`, le type
> déclaré n'y entre pas. L'objet est ouvert avec les en-têtes de service de la table
> (`servi_fichier_projet`). **Plafond d'une org** (l'org où vit le projet), jugé à
> l'ouverture et à la clôture : `OTO_MCP_LARGE_UPLOAD_ORG_MAX_OPEN` dépôts ouverts (3 ;
> 429 `too_many_large_uploads`) et `OTO_MCP_LARGE_UPLOAD_ORG_MAX_BYTES` octets de gros
> fichiers non échus (20 Gio ; 413 `large_files_quota_exceeded`, qui ne dit que le
> plafond — à la clôture, jugé avant de clore : rien n'est clos ni consommé, le même lien
> reprend). Un dépôt compte tant qu'un lien peut le clore (vie du jeton + une heure d'URL
> de partie + une heure de marge, 26 h), la même borne que leur abandon. Les dépôts
> ouverts se comptent EN BASE, une ligne par dépôt (`large_upload_slots`, révision
> `20261202_1800_large_upload_slots`), jamais sur la liste du stockage. **Un verrou
> consultatif par org, pris DANS la transaction d'écriture** (`db.verrou_gros_fichiers`,
> `transaction_d_ecriture` : une seule connexion du pool, les lectures imbriquées la
> réutilisent), et **aucun appel au stockage dessous** : à l'ouverture, le droit, les
> octets, le compte des dépôts ouverts et la ligne du nouveau dépôt se décident ensemble,
> puis le dépôt s'ouvre au stockage (en échec, sa ligne est retirée) ; à la clôture, le
> dépôt est clos et son début contrôlé hors verrou, puis le droit et le plafond se
> rejugent, le jeton est consommé, la ligne du fichier écrite et celle du dépôt retirée,
> ensemble. Attente du verrou bornée à 2 s : au-delà, 429 `large_upload_busy`, et le même
> lien reprend. Le client demande l'URL présignée de chaque partie (`GET
> /api/upload/large/<token>/part/<n>?size=<octets>`, en texte) et y `PUT` les octets
> bruts : l'URL vit une heure et sa LONGUEUR est signée (`Content-Length`, de 1 à
> `part_size`, la partie finissant sous le plafond) — un jeton ne peut donc rien déposer
> au-delà de `max_bytes`. `OTO_MCP_LARGE_UPLOAD_PART_BYTES` (100 Mio), 1 000 parties au
> plus (limite Scaleway), `OTO_MCP_LARGE_UPLOAD_MAX_BYTES` (10 Gio : une heure de vidéo 4K). La clôture (`POST
> …/complete`) liste les parties CÔTÉ SERVEUR (aucun ETag à renvoyer), refuse un trou ou
> une partie de mauvaise taille sans consommer le jeton (le même lien reprend), clôt,
> consomme, relit les 64 premiers Kio : le contrôle d'octets que la table lie à
> l'extension (CASA 5.2.1) — sinon l'objet est RETIRÉ, toutes versions comprises
> (`media_store.supprimer_toutes_versions`), 415 `file_type` — et range
> la ligne `project_files`. Identité et écriture du projet rejugées à chaque partie et à
> la clôture. La page d'upload (`GET /api/upload/large/<token>`) découpe dans le
> navigateur et envoie au stockage : elle exige une règle **CORS** du seau (PUT depuis
> l'origine du backend) — sauf quand l'instance sert ses liens elle-même
> (`OTO_MCP_FILES_BASE_URL`) : chaque partie part alors sur `PUT /api/files/part/<jeton>`,
> relayée en flux au stockage à la longueur scellée (`docs/liens-de-fichiers.md`). Le début du fichier refusé (415 `file_type`), la clôture qui
> consomme le jeton retire l'objet ; une lecture du stockage en échec ne touche à rien,
> le même lien reprend. L'abandon (`DELETE`) libère la place, abandonne les parties et
> retire un objet déjà clos. Un dépôt jamais rangé est abandonné par la boucle
> `fichiers_echus` dès que plus aucun lien ne peut le clore (vie du jeton + une heure
> d'URL de partie + une heure) : ses parties, l'objet clos qu'aucun fichier de projet ne
> référence, puis sa place (le stockage refuse : la clé entre d'abord dans la file des
> objets à retirer, plus bas).
> À la clôture, seule la ligne refusée retire l'objet ; une erreur de la base avant elle
> ou à la validation ne retire rien.
> L'extraction de texte saute un fichier au-delà de `max_bytes()` (`unsupported`, sans le
> télécharger).
>
> **Un gros fichier est un TRANSIT, pas une archive : il est gardé 14 jours après son
> dépôt, puis supprimé automatiquement** (`OTO_MCP_LARGE_UPLOAD_KEEP_DAYS`, 1 à 365).
> La clôture pose `project_files.expires_at` (révision `20261202_1132_file_expiry`, NULL =
> gardé sans limite, tout autre fichier) ; la boucle `fichiers_echus` (horaire,
> `OTO_FILES_EXPIRY_ENABLED`) retire le fichier du projet, puis l'objet — TOUTES ses
> versions, sinon le seau versionné garderait le contenu — et l'écrit au journal du projet
> (`project.file_expired`). La durée est DITE partout où le fichier se dépose : la réponse
> d'`oto_upload_url` (`kept_days`, `notice`, et la consigne de le dire à l'utilisateur), la
> page d'upload (avant et après le dépôt), l'accusé de clôture (`expires_at`, `notice`), et
> `expires_at` dans les listes de fichiers (`oto_project_files`, REST). La copie d'un projet
> ne recopie PAS un gros fichier (le droit et le plafond de l'org ne se jugent qu'au
> dépôt) : un avertissement de la réponse le dit. Supprimé à la main (`oto_project_files
> op=delete` ou `me.project_file.delete`), un gros fichier part aussi avec toutes ses
> versions — toutes les voies passent par `large_uploads.supprimer_fichier_projet`. Il ne s'ouvre jamais au web
> (`me.project_file.set_public` : 409 `large_file_not_public`) : il se partage par son URL
> signée.

> **Supprimer un fichier : remis en privé, puis effacé, jamais perdu de vue.** Dans un seau
> versionné, une suppression pose un marqueur, et l'accès appartient à chaque version : on
> les referme toutes. Pour tout ce qui a pu être public (`project-files/`, `avatars/`, `org-logos/`, `app-images/`) :
> 1. la dernière référence part et la clé entre dans la file `objets_a_retirer`, d'une seule
>    transaction : le fichier ne se voit plus, sa clé ne se perd pas ;
> 2. chaque version publique est remise en privé et son accès RELU (`media_store.refermer`) ;
> 3. l'objet est effacé : un marqueur (les versions, privées, suivent la durée de vie du
>    seau), ou toutes les versions pour un gros fichier ;
> 4. la ligne de la file ne part que si 2 et 3 ont abouti.
>
> Un refus rend 500 `delete_failed` (fichier) — le message dit s'il se lit encore sans
> connexion — ou ne se voit que dans les journaux (image de profil ou logo remplacés, purges).
> La boucle `fichiers_echus` réessaie chaque heure, `maintenance app-files` chaque nuit ;
> l'attente double, d'une heure à un jour, et dix refus d'affilée arrêtent le passage. Un
> objet encore désigné par une autre ligne n'est pas effacé, seulement remis en privé si
> aucune ne le dit public. `me.project_file.set_public` à `false` referme de même TOUTES les
> versions, et rend 500 `acl_failed` si l'une reste ouverte ou ne se vérifie pas.
>
> **Droits de stockage de la clé** : `ListBucketVersions`, `GetObjectAcl`,
> `GetObjectVersionAcl`, `PutObjectAcl`, `PutObjectVersionAcl`, `DeleteObject`,
> `DeleteObjectVersion`. Il en manque un : rien n'est dit supprimé ni privé, et la file garde.
>
> **Le stock d'avant.** Ce qui était échu bien avant que la base ait la file (6 h pour les
> gros fichiers, 48 h pour les fichiers d'app et les pièces jointes de l'agent intégré) n'est
> pas purgé : il est compté (`anciens`, journaux) jusqu'à `OTO_EFFACEMENTS_ANCIENS=1`, posé par
> instance. Une base sans retard n'en a pas, et sa purge ordinaire ne demande aucun réglage.
> Les copies d'images d'apps qu'aucune organisation ne rattachait à l'arrivée de la file en
> sont aussi, faute de date. `oto-mcp maintenance app-files --dry-run` compte ce qui partira de
> soi-même d'ici un jour (`dans_24_h`).

> **Désigner un fichier du projet au lieu de le transporter (ADR 0074, étape 1).**
> `file_source.resolve` (le résolveur « fichier côté oto » des outils qui prennent une
> `source` : `lighton_*`, `pennylane_upload_file`, `gmail`/`gmail_act` `attachments`,
> `lemlist_lead op=upload_audio`) connaît le kind `{"kind":"project_file","project_id":…,
> "file_id":…}` (ids rendus par `oto_project_files op=list`, ou le `ref` d'un hit `fichier` d'`oto_search`) : les octets sont lus côté
> serveur dans le stockage objet (`media_store.fetch_object`), jamais par le contexte de
> l'agent. Garde = celle d'une lecture par-id d'un projet — `ownership.visible_in_org`
> (org active, ADR 0023) ET `can_access(read)` — et ⚠️ **un refus répond mot pour mot
> comme un fichier inconnu** (ou rangé sur un autre projet) : distinguer les deux dirait
> l'existence du fichier. Plafond = celui de `file_source` (`max_bytes`, 25 Mo par défaut),
> vérifié AVANT de matérialiser (`head_object`). Les fichiers Drive et Gmail suivent la même
> limite : la taille annoncée est jugée d'abord, sinon la lecture s'arrête à la limite (une
> pièce Gmail sans taille annoncée est jugée une fois reçue) ; le refus donne le lien Drive
> (`fichier_borne.py`).

> **Déposer par référence, et un fichier PRODUIT par l'agent (oto-backend#1149).** Le
> dépôt côté serveur est `oto_import(source=…, target="project_file", project_id=…)` :
> n'importe quelle `source` de `file_source` est résolue côté serveur et posée telle quelle
> dans les fichiers du projet (écriture, `me.import`), avec le contrat d'erreur du seam
> (`source_unreadable` : taille, source injoignable, type inconnu). Un fichier produit par
> un run (un `.xlsx`) passe EN LIGNE par `{"kind":"content","filename":…,"base64":…}` (ou
> `text` pour de l'UTF-8), borné à `file_source.CONTENT_MAX_BYTES` (256 Ko, vérifié sur la
> longueur encodée avant décodage) : au-delà, le PUT signé d'`oto_upload_url`.
> **Le retour** : une pièce jointe reçue sur une messagerie hébergée (`linkedin_unipile`,
> `whatsapp`, `telegram`, `instagram`, `op="read"`, une LECTURE) porte une
> `source` `{"kind":"unipile","channel":…,"url":…}` — l'URL que sert Unipile, qui exige la
> clé. `file_source` la résout avec le client du compte OPÉRÉ du canal et refuse une URL
> hors de `https://<dsn>/v2/<ce compte>/…` (une clé partagée lirait sinon la pièce d'un
> autre compte) ; redirection refusée, flux borné par `max_bytes`, budget de 90 s.
> **Le transit — une référence courte au lieu d'une URL signée (21/10/2026).** Un agent qui
> recopiait l'URL présignée d'un enregistrement d'appel (600 à 1 000 caractères, jeton de
> session compris) dans `transcription_create(source={kind:"url"})` l'altérait parfois :
> refus 403 ou 400 de l'hébergeur, sans rien qui dise pourquoi. Un outil qui sert un fichier
> qu'un autre consommera le dépose désormais EN TRANSIT (`oto_mcp/transit.py`, seul
> fabricant : `transit.deposer` → `media_store.upload_transit`, sous
> `tmp/<préfixe>/<sub>/<empreinte>`, purgé en un jour) et rend une `source`
> `{"kind":"transit","ref":"<préfixe>/<32 hex>"}` — `threecx_recording` (l'URL signée
> seulement sur demande, `link=true`, pour écouter), `aircall_calls`
> `op="recording"|"voicemail"`, `allo` `op="recording"`. `file_source` la relit dans le stockage (`transit.lire` →
> `media_store.lire_objet`), donc tout consommateur d'une `source` en hérite. Garde :
> **l'owner est l'appelant par construction** — la référence ne le porte pas, la clé se
> recompose avec le `sub` de l'appel, celui du dépôt ; une référence d'un autre utilisateur
> désigne une clé absente et reçoit le refus d'une référence expirée (les distinguer dirait
> qu'un fichier existe) ; forme stricte (`<préfixe>/<32 hex>`, préfixe de la liste fermée
> `media_store.PREFIXES_TRANSIT`) — ni `..`, ni `/` de tête, ni préfixe arbitraire. Et une URL
> refusée en 400/403 le dit : « link altered or expired — re-read / re-fetch ». Les noms de
> fichier ne sont plus `quote`-és dans une clé (boto ré-encodait le `%` : `%255B`) mais
> réduits à des caractères sûrs (`media_store.nom_sur`).

> **Une pièce jointe Outlook comme source (signal #1486, 27/11/2026).** Une équipe RH
> classait chaque jour des pièces reçues par mail dans SharePoint, sans chemin pour le
> faire. `file_source` connaît `{"kind":"outlook","message_id":…,"attachment_id":…}` (ou
> `"filename"` au lieu de l'id ; `"account"` pour un autre compte Microsoft que celui de
> l'appel) : la pièce est lue chez Graph par le lecteur d'`outlook(op="attachment")`
> (`_microsoft_graph.attachment`, mêmes refus : nom ambigu ou absent, id inconnu,
> courriel joint sans octets), la taille LISTÉE jugée avant de demander le contenu
> (Graph le sert en un seul corps JSON, sans flux), puis les octets. Tout consommateur
> d'une `source` en hérite : `sharepoint_file op=upload` (même effet que tout dépôt),
> `drive_file`, `oto_import`, les pièces d'`outlook`/`gmail`. `outlook(op="attachment")`
> rend cette `source` sur chaque pièce, et TOUJOURS un lien vers l'original (dépôt
> privé `upload_private`, comme le `raw_url` d'un PDF) — scans et images servis en
> image compris, dans leur ligne de texte. ⚠️ Ce lien est une URL signée du stockage
> objet, injoignable d'un bac à sable qui filtre sa sortie — sauf sur une instance qui sert
> ses liens sous son propre domaine (`OTO_MCP_FILES_BASE_URL`, `docs/liens-de-fichiers.md`) :
> c'est la `source` qui transmet sans passer par l'agent.

> **Livraison d'un projet COMPLET vers l'org d'un client (otomata-private#52).**
> `oto_resource` : share/unshare acceptent un principal **org** (`org_id`, sans exigence
> d'appartenance — on donne un accès) ; **`cascade=true`** sur share/transfer d'un projet
> répercute le geste sur les `project_links` avec rapport par entité — **tableau** = même
> geste (grant/transfert du namespace), **procédure** = grant `read` au partage (modèle
> licence : oto garde le master) / **copie chez la cible + re-pointage du lien** au
> transfert (`org_store.copy_instruction_to_org`, l'originale intacte), **connecteur** =
> `recipient_credential` (le client branche SA clé ; la surcharge identité/instructions du
> lien voyage avec le projet) ; docs/fichiers suivent d'office (héritage d'accès). Famille
> **`procedure`** de la primitive ownership (owner lu sur `org_instructions.owner_type/owner_id`,
> resource_id = id surrogate ; valeur stockée : `ownership.TYPE_RESSOURCE_PROCEDURE`, cf.
> `docs/ownership.md`) → lecture cross-org **par id** `oto_procedure(op='get', guide_id=…)` /
> `GET /api/me/guides/{guide_id}`, gatée `ownership.can_access`. Un projet
> livré remonte chez le client dans `oto_project(op=list)` (flag `shared`+`permission`) ET
> dans le bloc C du handshake (#50) — ouvrable en un message. Reste à cadrer : push des màj
> post-livraison (re-share = re-grant idempotent, mais pas de notification). UI : `oto-dashboard`
`/projects` + page dédiée `/projects/:id` (`ProjectDetailView`, ADR 0030). Reliquats du modèle
(MCP-App rendu, édition temps réel/lock, pré-set vendable=copie) **non faits**.

> **Une liste s'en tient à l'org consultée (07/10/2026, remplace le paragraphe suivant
> pour les projets perso).** Un projet perso se liste, pour moi seul, dans l'org où je l'ai
> créé (`context_org_id`) et **nulle part ailleurs, org perso comprise** ; l'org perso ne
> garde que mes projets perso sans org de création (legacy) et ce qui m'est partagé en
> personne. Détail : `docs/ownership.md` « Une liste s'en tient à l'org consultée ».

> **Partage nominatif (06/11/2026, projets, tableaux, pages, apps)** : il se liste dans l'org où le projet est
> rangé (propriétaire, org de l'équipe, org de création) si j'en suis membre, et là
> seulement ; sinon dans ma maison (l'org active). Une source,
> `ownership.projets_recus_ici`, lue par `op=list` et `accessible_project_ids`.
> Détail : `docs/ownership.md` « La maison ».

> **Dans une org, on ne voit QUE l'org (28/09/2026, ADR 0030 §9 — remplace le paragraphe
> suivant pour les projets perso et les partages faits à moi).** `op=list` (portée `org`)
> rend les projets de l'org consultée, de ses pôles, et ce qui est partagé à elle ou à mes
> équipes en elle — **aucun projet perso**, quel que soit son `context_org_id`, et aucun
> partage fait à moi. Dans mon **org perso**, s'y ajoutent **tous** mes projets perso et ce
> qui m'est partagé en personne (`shared: true`). `list_templates`, `archived=true`, la
> recherche et le rail suivent (`ownership.project_list_owners` / `principaux_de_liste`).
> `op=create`/`op=copy` sans `owner_type` : le projet reste « moi, org » (§8) depuis
> n'importe quelle org, et se LISTE, pour moi seul, dans l'org où je l'ai créé (et dans
> mon org perso). `scope="me"` est servi dans toute org (29/09/2026 : une org perso est une
> org comme une autre). Détail : `docs/ownership.md`.

> **Ce qu'une liste d'org montre des partages (21/09/2026).** `oto_project op=list` (portée
> `org`, le défaut) rend les projets de l'org consultée, ceux de ses pôles, mes projets
> perso qui y sont rangés (ADR 0030 amendé) et ce qui est partagé **à l'org ou à mes
> équipes en elle** — jamais un partage fait **à moi** : il n'appartient à aucune org, et
> l'afficher dans l'une le faisait lire comme un projet de celle-ci. La règle #5.1 le
> montrait encore dans l'org « maison » ; elle est retirée. Ces projets se listent par
> **`scope="me"`**, quelle que soit l'org consultée. Rien n'est devenu inaccessible : la
> garde par-id (`visible_in_org`) et la recherche (`accessible_project_ids`) gardent le
> principal personnel — lisible ⇒ cherchable tient, seule la liste d'org ne le nomme plus.
> `op=list_templates` suit la même borne : les modèles de l'org consultée et de ses pôles,
> mes modèles perso rangés dans cette org, et la bibliothèque plateforme — plus l'union de
> toutes mes orgs.

> ⚠️ **Le mode `secret` est en pause** (`db.projects.MCP_ACCESS_EN_PAUSE`). Publier dans ce
> mode est refusé par toutes les voies (`oto_project op=publish_mcp`, `oto_resource` et
> `oto_resource_v2` audience `secret`, faces MCP et REST) : 403 `secret_link_paused`, rien
> n'est écrit et aucun autre mode n'est pris à la place. Un projet encore dans ce mode n'est
> plus servi : `get_project_by_mcp_slug` ne le rend pas, l'adresse répond comme un nom
> inconnu, 404 sur tous les chemins, certificat et session déjà ouverte compris.
> Dépublier reste possible ; désarchiver ne le ressert pas. Sa vue le dit « en pause »
> (`visible_to`), sans nom ni adresse (`mcp_slug`, `mcp_url`, `share_url` nuls), et son
> historique non plus ne sert pas le nom. **Un nom de ce mode ne ressert jamais** : publier en
> `secret` en génère un neuf à chaque fois, et `set_project_mcp_publication` refuse à un autre
> mode celui que porte la ligne, ou tout nom de cette forme (400 `bad_slug`). Un mode ne
> rouvre que sur des projets republiés sous un nom neuf. À la place : partager à des
> personnes nommées, ou publier en `org`. Les colonnes, le slug et l'interface navigable
> décrits ci-dessous restent dans le code.

> **Partage NAVIGABLE d'un projet — `<slug>.share.oto.cx` (ADR 0032).** Un projet publié en
> `secret` est servi sur son sous-domaine `<slug>.share.oto.cx` comme un petit site rendu
> **server-side** (lisible humain ET agent WebFetch), en **lecture seule** : la racine = index
> (brief + procédures/tableaux/docs + carte « brancher »), `/procedures/<id>` (prose), `/data/<ns>`
> (table), `/docs/<id>` (page). Le MCP reste au path `/mcp`. Rendu par
> `share_ui.py` (routeur `build_page`, lectures DB en threadpool, contenu échappé, markdown sûr),
> **gating fail-closed** par appartenance au projet (seules les entités liées sont navigables).
>
> ⚠️ **Ce que la face web montre est décidé par le MÊME seam que la face MCP** — `project_exposure`
> (`docs_exposed` / `datastore_exposed` / `datastore_writable`), fonctions pures sur la ligne
> `projects`. Les **procédures** sont navigables du seul fait d'être **liées** (un acte explicite
> du propriétaire) ; les **tableaux** demandent en plus `mcp_expose_datastore`, et les **pages**
> l'opt-in explicite `mcp_expose_docs`. Sans l'opt-in, le refus est **identique des deux côtés** :
> la face MCP retire le tool de sa liste et refuse l'appel, la face web omet l'entrée de l'index
> et rend **404** sur l'URL directe — sans même lire la ligne.
>
> ⚠️ **Erreur corrigée le 2026-08-29 (oto-backend#557, sévérité haute).** Jusqu'à cette date, la
> face web ne consultait **aucun** des deux opt-ins : elle listait les pages du projet et rendait
> leur `body_md` entier dès que le projet était publié, y compris en `anonymous` — c'est-à-dire
> **annoncé** par l'annuaire public `GET /api/public/mcp-projects`. Le propriétaire, lui, avait lu
> la garde côté MCP et croyait avoir publié des outils, pas ses notes. Le paragraphe ci-dessus
> **affirmait déjà** que `/data/<ns>` était « gaté par `mcp_expose_datastore` » alors que le code
> ne gatait que sur `mcp_access == 'secret'` : une doc qui décrit une garde absente fait passer la
> relecture suivante sans s'arrêter. Mesuré en production au moment du correctif : **3 projets
> publiés, 9 pages** servies sans opt-in (0 pour les tableaux — l'écart y était théorique). Le
> correctif fait converger les deux faces sur `project_exposure` ; un cliquet AST
> (`tests/test_project_exposure_seam.py`) interdit désormais de relire ces colonnes ailleurs.
> Même dispatch que `.mcp.oto.cx` (`subdomain_project.HostDispatch`, suffixes `.mcp`/`.share`,
> URL de branchement path-aware). `oto_project(op=get)` expose `mcp_url` (per-mode : `secret` →
> `share.oto.cx/mcp`, sinon `mcp.oto.cx/mcp`) + `share_url` (base navigable, `secret` uniquement).
> Infra : wildcard `*.share.oto.cx` (grey) + Caddy on-demand TLS gaté par `/api/mcp/tls-check`.
> **Remplace** l'ancien partage public **chiffré** zero-knowledge (`/p/p`, `project_public_shares`,
> `lib/crypto.ts`, `PublicProjectView.vue`) — **retiré** (le navigable live le supplante).
>
> **Canal de démonstration / acquisition (otomata-private).** L'index `share_ui` est soigné
> pour « claquer » : un **hero** « brancher dans Claude/Mistral » (URL MCP + copie), les tools
> exposés **groupés par CONNECTEUR** (pastille logo + description au survol + lien vers la fiche
> marketplace `dashboard.oto.ninja/connectors?tab=marketplace&connector=<name>`, dérivé de
> `providers.connector_for_namespace`), et une vue **tableau** pleine largeur avec recherche
> globale + tri 3 états + filtres par colonne (JS inline, opère sur le DOM rendu — pagination
> serveur inchangée). Le CTA **« Ajouter à mon Oto »** du hero (deep-link
> `/import?slug=<slug>` du dashboard) a été **retiré le 13/09/2026** : l'écran `/import`
> l'avait été avant lui (oto#192) et le bouton retombait sur l'accueil.
>
> ⚠️ **`op=copy` rend une copie possédée par QUI la fait (ADR 0068, 04/09/2026).** Elle
> était possédée par l'**org active** (ADR 0032 §7 B5a), y compris en dupliquant un
> projet PERSONNEL : son propre travail se publiait à ses collègues, sans qu'aucun
> paramètre ne l'ait demandé. Le cas que 0032 visait — copier un MODÈLE pour l'équipe —
> n'a pas disparu, il se DIT : `owner_type='org'|'group'` + `owner_id`, gardé par
> l'appartenance comme `op=create`. Une copie perso garde son `context_org_id` : elle
> reste rangée dans l'org où on travaille sans y être partagée — sans quoi on aurait
> remplacé un excès de partage par une disparition.
>
> **« Ajouter à mon Oto » — import d'un projet publié par slug : RETIRÉ le 13/09/2026
> (oto#192).** La capacité REST-only `me.import_project` (`POST /api/me/projects/import`)
> n'avait plus d'appelant — l'écran `/import` du dashboard puis le CTA de la page de
> partage qui y menait avaient été retirés — et le journal `tool_calls` n'en montrait
> aucun `POST` depuis son ouverture (29/07/2026). Sont partis avec elle
> `find_copied_project` et les paramètres `copied_from` de `create_project` et
> `track_source` de `duplicate_project`. ⚠️ La colonne `projects.copied_from` et son index
> `idx_projects_copied_from` restent en base (vides en prod le 13/09/2026, aucune DDL dans
> ce retrait) : plus rien ne les écrit ni ne les lit. Copier un projet passe par `op=copy`.

> **Endpoint MCP par projet — `<slug>.mcp.oto.cx` (ADR 0032, amende #44).** Un projet
> se **publie** comme serveur MCP dédié sur son propre sous-domaine (le « preset » de
> l'ADR 0032 §7). Colonnes `projects.mcp_slug`/`mcp_access`(`off|anonymous|secret|org`)/`mcp_tools[]` ;
> capacité `oto_project` op **`publish_mcp`/`unpublish_mcp`** (autz `can_govern` ; publier
> exige EN PLUS d'être membre de l'org propriétaire, 403 `publish_requires_membership` —
> `docs/ownership.md` §Publier exige d'appartenir au propriétaire, #1176).
> ⚠️ **Publier au-delà de l'org ne sort pas d'une conversation (04/09/2026).** Décision
> d'Alexis après l'inventaire des chemins d'élargissement : « org = explicite, public =
> interdit à l'agent ». `mcp_access` **n'a plus de défaut** (il valait `anonymous` — le
> web entier, *et* listé dans l'annuaire public : publier sans rien préciser était le
> geste le plus ouvert) ; et un mode servi sans compte se publie depuis la **session d'une
> personne**, reconnue positivement : le canal que pose l'adaptateur (`ResolvedCtx.channel ==
> "rest"`) et la session du tableau de bord (`session_tableau_de_bord.ecart` : un JWT vérifié
> dont l'application cliente et l'émetteur sont déclarés par `OTO_DASHBOARD_CLIENT_IDS`, hors
> « en tant que »). Tout le reste est refusé (`publication_reservee_a_l_humain`, 403), origine
> inconnue et réglage absent compris — le démarrage avertit d'un réglage absent.
> La garde vit dans `publish_project_mcp` (`_publication.reserver_a_une_personne`), avant toute
> écriture : `oto_project`, `oto_resource`, leurs routes et tout appelant à venir la traversent,
> republier (changer la liste d'outils) compris. Le mode `org` n'est pas concerné.
> L'asymétrie est délibérée : un contenu d'org reste dans une population nommée et se
> reprend, un contenu servi sans login est indexable et ne se reprend pas.
> `oto_doc op=set_public` (l'OUVERTURE seule : `public=false` reste permis), le lien d'une
> procédure et `oto_procedure op=publish` (dont le `visibility` n'a pas de défaut) ont leur
> propre règle (`_publication.refuser_si_agent`) ; le canal se lit sur le MONTAGE
> (`tests/test_canal_d_appel.py`). `tests/test_ouvertures_sans_compte.py` joue chaque voie qui
> publie un projet. **Sonde de
> publication NON bloquante** (`_mcp_unresolvable_tools`) : pour un preset sans login, les tools
> **non credential-less** (`secret_kind≠none`) ou dont le connecteur n'a pas de clé résoluble pour
> l'org propriétaire sont **publiés quand même** mais **échouent proprement à l'appel** (McpError,
> pas de fallback) — la liste remonte en warning `mcp_unresolvable_tools` (choix produit : permettre,
> pas refuser). **Trois modes** :
> - **`anonymous`** (sans login + **listé** dans l'annuaire, contourne 100 % du blocage Logto #44) :
>   allowlist **figée = `mcp_tools`** (fail-closed, aucun autre tool visible), credential résolu via
>   l'**org propriétaire** du projet (`access.current_org(None)`→org du projet, `_resolve_credential_anon` :
>   org_secret > grant > clé plateforme, **sans quota**), rate-limité (token-bucket in-memory par IP+projet).
> - **`secret`** (**en pause**, ni publiable ni servi — voir plus haut) : **identique à `anonymous` côté serving** (même face anonyme du registre MCP — le même serveur monté sans auth, oto-backend#534 —, même
>   résolution de credential, même allowlist), mais **non listé** dans l'annuaire (`list_published_mcp_projects`
>   ne rend que `= 'anonymous'`) et **slug non devinable généré serveur** (`_gen_secret_slug` : préfixe
>   optionnel issu du slug saisi + suffixe `secrets.token_hex(16)`) → une **URL secrète**, neuve à chaque publication. Le dispatch traite `anonymous`/`secret` sur le même
>   chemin (`access_mode in ("anonymous","secret")`).
> - **`org`** : JWT Logto, **épingle l'org** ; le sous-domaine est enregistré comme **resource Logto**
>   (`auth.annuaire.ensure_api_resource`) + verifier **multi-audience** + PRM **host-aware**.
>
> **Host-routing** (`subdomain_project.HostDispatch`, monté `root_app` dans `server.main`) : une **2ᵉ app
> FastMCP sans auth** (`anon_mcp = mcp`, **réutilise l'instance no-auth module-level** — ne PAS en
> re-build une 3ᵉ, doublait `register_all`/`init_db` — et, jusqu'au 2026-09-09, le montage des
> connecteurs fédérés → boot timeout) sert les sous-domaines anonymes ;
> tout le reste → app authentifiée **inchangée**. **Même URL, 2 publics** : navigateur (`GET`+`Accept:
> text/html`) → **landing HTML** rendue **live depuis la ligne projet** (`anon_landing.render`, name/brief_md/
> mcp_tools) ; Claude/Mistral (`POST`) → MCP (rewrite path `/`→`/mcp`, `_root_to_mcp` — Claude tape la racine).
> Fichiers : `subdomain_project.py` (routing + rate-limit + `/api/mcp/tls-check` + `/api/public/mcp-projects`),
> `anon_visibility.py` (allowlist fail-closed, relue à **chaque requête** : une transformation du
> registre que consultent le listage et l'appel ; ni ressource ni prompt ; `oto_call` et
> `oto_tool_schema` exigent un compte), `auth/anon.py` (shim OAuth **auto-approve**, `.well-known/*`
> + `/register` + `/authorize`→302 sans login + `/token`→`anon-…`), `anon_landing.py` (HTML charté).
> **Infra** : **wildcard** `*.mcp.oto.cx` (CF-proxied) + Caddy **on-demand TLS** gaté par `/api/mcp/tls-check`
> (200 uniquement pour un slug **publié** → borne l'émission de certs). `publish_mcp` est la **seule** action
> par projet — **zéro DNS** à chaque publication. **Une session MCP ne sert que l'endpoint de projet
> qui l'a ouverte** (tous modes, `HostDispatch._http`) : présentée ailleurs, y compris sur l'adresse
> principale, elle reçoit le `404 Session not found` d'une session inconnue. **Un nom sans projet
> servi est refusé** : sous `*.mcp.<D>` et `*.share.<D>`, un nom inconnu, dépublié, archivé ou d'un
> mode en pause reçoit le même `404 not_found` sur tous les chemins (`/mcp`, `/.well-known/*`,
> `/api/*`), et une base illisible un `503` ; seul un projet `org` y atteint l'app authentifiée.
> `tls-check` suit la même résolution : 404 ou 503, donc pas de certificat. **Surface web** : annuaire public **oto.ninja/apps**
> (`web/AppsView.vue`) via `GET /api/public/mcp-projects` (CORS `*`, liste les projets `anonymous` publiés).

> **Corriger l'instruction servie sans republier (oto-backend#597, 24/09/2026).**
> `oto_project(op="update", project_id=…, mcp_instructions_md="…")` réécrit la prose que
> l'endpoint sert à son destinataire, et **elle seule** : slug, accès, outils et opt-ins
> ne bougent pas (`db.set_project_mcp_instructions`, une colonne). Autz **`can_govern`**
> — comme `publish_mcp` : c'est ce que l'agent d'un tiers lit au branchement —, journal
> `project.update_mcp_instructions`, `""` efface. Avant, la seule voie était de rejouer
> `publish_mcp` en redéclarant accès et outils ; une session prudente s'en abstenait pour
> une phrase, et une instruction périmée restait servie (29/08 : une clause retirée du
> brief, encore servie au destinataire). Les AUTRES champs de publication (`mcp_slug`,
> `mcp_access`, `mcp_tools`, `mcp_expose_*`) sont **refusés** sur `op=update`
> (`publication_field_on_update`, rien d'écrit) plutôt qu'ignorés : ils se redéclarent
> par `publish_mcp`.

## Profondeur de l'audit d'`op=get` — `audit="links"` (2026-11-11)

**Le besoin.** L'écran qui ouvre un projet lit `op=get` à chaque ouverture et n'utilise de
l'audit que les liens morts (il cache les procédures mortes de ses comptes). Il payait
pourtant l'audit complet : 0,45 à 0,75 s mesurées dans le navigateur, en production, sur
un projet d'org de 81 liens (44 procédures, 32 tableaux, 5 connecteurs) et 2 218 runs.
Mesuré en production (lecture seule) : un aller-retour vers la base coûte 2,4 à 5,8 ms, et
la seule lecture de l'inertie (`project_run_stats`), chronométrée seule : 60 ms juste après un
échauffement, 3,3 s dix minutes plus tard (la table, très écrite, sort vite du cache), 33 s à
froid (ci-dessous) — compatible avec les appels de 10 à 66 s relevés ce jour-là sur la route,
sans le prouver (l'op n'y est pas journalisée). Prédit par un banc local de forme voisine (86 liens : 48 / 33 / 5,
4 équipes, aucun connecteur résolu au niveau de l'org — le cas le plus cher, non mesuré
en production) : 71 requêtes par lecture, dont 53 pour `unresolvable_connectors` — une
lecture par équipe **et** par connecteur lié (un connecteur que l'org résout s'arrête avant
ce parcours) — ; et les corps des procédures relus pour n'en garder que slug et slots.

**Ce qui change pour tous, sans rien changer à la réponse.** L'audit complet lit les
équipes qui détiennent une clé EN LOT (`group_store.groups_holding`, deux requêtes par
connecteur distinct quel que soit le nombre d'équipes), juge un connecteur lié sous
plusieurs identités une seule fois, lit des procédures leur slug et leurs slots seulement
(`org_store.get_instruction_slots_by_ids`), et réutilise la ligne du projet déjà lue. Mêmes
quatre listes, mêmes valeurs (`tests/test_project_get_audit_depth.py`).

**Le choix offert à un lecteur.** `audit="links"` (MCP et `POST /api/me/projects`, ou
`GET /api/me/projects/{id}?audit=links`) rend `dead_links` seul — et tous, procédures
comprises : une procédure est morte quand `list_project_links` ne lui a pas posé de
`procedure_id`, ce que l'audit complet juge aussi, l'existence ayant été lue par la requête
des titres. Aucune requête de plus que les liens. Les trois autres listes sont ABSENTES,
pas vides — vides, elles se liraient « rien à signaler » —, et `checked: ["dead_links"]` le
dit. Omis (ou `full`), l'audit complet, tel qu'il a toujours été servi : aucun appelant
existant ne voit sa réponse changer. ⚠️ Un backend d'avant ce lot REFUSE le champ en
REST (400 `unknown_fields`) : un écran ne l'envoie qu'une fois ce backend servi. Hors
`op=get`, le champ est refusé (`unsupported_audit`).

**L'inertie : un index, et une lecture qui s'en sert.** `project_run_stats` cherche les
ouvertures `run_start` des 500 derniers runs du projet par une semi-jointure
`run_id IN (…)`. Aucun index ne partait du `run_id` d'une ouverture : le planificateur,
qui estimait les ouvertures à 740 (il y en a ~21 000 sur ~15 M lignes de journal), lisait
TOUTES celles de la plateforme par `idx_tool_calls_run_start`, une par page de tas, puis
les hachait — 19 877 buffers ; 60 ms juste après un échauffement, 3,3 s dix minutes plus
tard, 33 s à froid (production, 11/11/2026). Les
réécritures sans index faisaient pire (sonde par run : 4 s ; jointure qui écarte l'index
d'outil : plus de 15 s). Remède en deux pièces, livrées ensemble :
- `idx_tool_calls_run_start_run (run_id) WHERE tool = 'run_start' AND run_id IS NOT NULL`
  (`index_releve.OUVERTURE_PAR_RUN`, révision `20261111_1400_ouvertures_par_run`,
  CONCURRENTLY — geste manuel sur la base servie, `oto-mcp maintenance index-concurrents
  20261111_1400_ouvertures_par_run`) ;
- une sonde par run (`LATERAL … OFFSET 0`, que le planificateur ne peut pas aplatir),
  employée SEULEMENT quand cet index est là et valide (`usage._ouverture_par_run_prete`,
  relu au plus toutes les 60 s) : l'index seul ne suffit pas — sur la semi-jointure, à
  estimation égale, le planificateur parcourt le nouvel index en entier au lieu de l'autre
  —, et la sonde sans l'index est pire que la semi-jointure. L'ordre entre le code et le
  geste reste donc indifférent. Banc local aux proportions de la production (10,4 M lignes,
  3,9 % portant un `run_id`, 0,2 % d'ouvertures, 19 appels par run, dispersés) et à ses
  statistiques (`n_distinct` de `run_id` forcé à 1 382 : ~290 lignes estimées par run, 732
  ouvertures estimées pour 21 300) : semi-jointure ~21 300 buffers, avec ou sans l'index ;
  sonde par run SANS l'index 290 ms (le croisement `idx_tool_calls_run` × index d'outil,
  celui des 4 s de production) ; sonde par run AVEC l'index, 1 551 buffers, 0,4 ms.
- `audit="links"` saute cette lecture : l'écran qui ouvre le projet ne la paie plus du
  tout. L'index sert les agents et tout lecteur de l'audit complet.
- Les runs d'un projet (`op=runs` avec `project_id`, `usage.project_runs`) faisaient le même
  parcours de toutes les ouvertures (semi-jointure `_PROJECT_SCOPE`). Ils passent à la même
  sonde par run, sous la même garde (`_runs_from_journal(ouvertures=…)`), la clôture
  (`idx_tool_calls_run_finish_ref`) et le dernier signe de vie (`idx_tool_calls_run`)
  restant des sondes par run. Mêmes lignes, même ordre. Banc (mêmes proportions et
  statistiques) : 25 964 buffers (19 808 lus), 39 ms → 6 055 buffers, 2,3 ms ; la sonde
  sans l'index, 264 ms. Les autres listes (`recent_runs`, `list_runs`) choisissent déjà
  leur page par les index d'ouvertures (infra#9) ; `my_runs` (mes runs, toutes orgs)
  reconstruit tous les runs du compte, par `idx_tool_calls_run_start_sub` — borné par le
  compte, pas par la plateforme, à traiter à part pour un compte très actif.

## Rendre privé ce qu'un projet privé lie — `make_private=true` (2026-11-09)

Le défaut constaté : un projet possédé par une personne, partagé à deux collègues, liait
des procédures et des tableaux possédés par l'ORG. Un autre membre de l'org, sans aucun
partage du projet, les lisait tous par le catalogue de l'org : le projet était privé, ce
qu'il liait ne l'était pas, et rien ne le disait.

**Sur demande seulement.** `op=link` sans `make_private` garde son comportement : il ne
change aucune propriété. Avec `make_private=true` (procédure ou tableau ; ailleurs,
refus `make_private_not_applicable`), la règle (`capabilities/_liens_prives.py`)
s'applique : une cible **possédée par l'org** liée à un projet **privé** — possédé par
une personne ou une équipe, et partagé (partage vivant) à aucune org — est
**transférée** au propriétaire du projet (`ownership.transfer`, même id, même
historique, mêmes liens), et chaque bénéficiaire vivant du projet reçoit un accès sur
elle : sur un tableau, le même (`viewer` → `viewer`, `editor`/`manager` → `editor`) ;
sur une procédure, `viewer` toujours — une procédure personnelle ne s'écrit que par son
propriétaire, aucun chemin servi n'édite la copie d'un autre. Un tableau devenu
personnel se range dans l'org du projet (`context_org_id`). Le journal du projet note
`project.link_private`.

**Une seule transaction** (`db.transaction_d_ecriture`) : les sondes, le transfert, le
rangement, les partages et le journal sont validés ensemble ou annulés ensemble. Aucun
état où la cible est transférée sans ses partages, ou l'inverse. Le lien lui-même est
posé avant, comme sans `make_private` ; relier rejoue la règle.

Une personne partagée sur le projet APRÈS le transfert ne reçoit rien sur les cibles :
le geste est `oto_resource op=share resource_type=project cascade=true`.

Relier un lien déjà posé (`link_status: unchanged`) avec `make_private=true` applique la
même règle : c'est le geste qui ramène un projet d'avant.

La réponse le dit toujours sous `privacy` : `made_private: true` avec `owner`,
`moved_from` et `shared_with`, ou `made_private: false` avec `reason` (le lien est posé
dans les deux cas) :

| `reason` | pourquoi |
|---|---|
| `project_not_private` | le projet est à l'org, ou partagé à une org |
| `not_org_owned` | la cible n'est pas à l'org (déjà personnelle ou d'équipe) |
| `linked_by_other_projects` | un autre projet vivant lie la cible : la rendre privée la lui retirerait |
| `needs_org_admin` | sortir une ressource de l'org est un transfert (`ownership.can_transfer`) |
| `agents_depend_on_it` | un agent hébergé ACTIF de l'org lit la cible et ne la lirait plus ; `agents` les liste (`id`, `label`). Même règle pour les deux cibles : tout agent pour un projet d'équipe (palier qu'un agent ne résout jamais), ceux des autres porteurs pour un projet personnel. Procédure : les agents qui l'exécutent (par slug chez leur porteur puis à l'org, `_procedure_du_travail`). Tableau : les agents qui travaillent dans le projet (`_projet_de_l_agent.servis`), dont les slots le désignent |
| `slug_taken_at_owner` / `name_taken_at_owner` | le propriétaire a déjà une procédure de ce slug (le transfert la suffixerait et ses agents liraient l'autre) ou un tableau de ce nom |

⚠️ **Limite connue** : une procédure atteinte par une CHAÎNE (citée entre accents graves
par une autre procédure d'un agent), ou un tableau qu'une procédure nomme sans passer
par un slot du projet, n'est pas cherché ; l'agent d'un autre porteur qui l'atteint
ainsi ne le lirait plus.

⚠️ `can_access` ne change pas : la règle déplace la propriété, elle n'invente pas d'état
« à l'org mais caché ».

## Responsable d'une page — `owner_sub` (2026-11-25)

**Le besoin.** Une équipe qui partage ses procédures et ses pages de mémoire veut savoir
à qui poser une question sur l'une d'elles, sans demander à un agent qui l'a écrite.

**La forme.** Colonne `owner_sub` (TEXT, nullable, sans défaut) sur `docs` et sur
`org_instructions` (`oto_mcp/db/responsables.py`), posée par la révision
`20261125_1700_responsables` et par le démarrage, sous garde de catalogue (même DDL).
Elle nomme un compte. **C'est un nom, pas un droit** : elle n'ouvre ni ne ferme rien ;
quiconque pouvait écrire la page ou la procédure le peut toujours, et peut la confier à
quelqu'un d'autre. À ne pas confondre avec le palier propriétaire d'une procédure
(`owner_type` / `owner_id`, ADR 0030) : `owner_sub` est une personne de ce palier.

- **Lu** : chaque lecture de page (`oto_doc` / `POST /api/me/docs` : `list`, `get`, reçus
  d'écriture) rend `owner_sub` ; `GET /api/me/instructions/{slug}` le rend sur la version
  courante (pas sur `?version=N`).
- **Par défaut** : tant que personne ne l'a posé (`NULL`), le responsable lu est
  l'auteur — `created_by` pour une page, l'auteur de la première version rangée pour une
  procédure (à défaut, `set_by` de la ligne vivante). Rien n'est rempli d'avance.
- **Poser celui d'une page** : `oto_doc op=set_owner doc_id owner_sub`. Garde : `write`
  sur le projet. Le compte doit pouvoir lire le projet, sinon 422 `owner_cannot_read`.
  Ni le corps, ni `rev`, ni `updated_at`, ni les révisions ne bougent.
- **Poser celui d'une procédure** : `POST /api/me/instructions/{slug}/owner
  {owner_sub, org?}`, capacité `org.instruction.set_owner`. Garde : `ORG_ADMIN_OPT("org")`,
  celle de l'écriture du corps. Le compte doit être membre de l'org, sinon 422
  `owner_not_member`. La version ne bouge pas, aucun instantané n'est écrit.

Les deux colonnes suivent la fusion de comptes (`db/users.py`).

## Lien public d'une page — le jeton est rangé chiffré (2026-11-19)

`oto_doc op=set_public public=true` ouvre UNE page au web par un lien `/p/d/<jeton>`
(lecture publique : `db.get_doc_by_public_token`, servie par `/api/public/docs/{token}` et
`/p/d/{token}`). Le jeton n'est pas rangé en clair (`oto_mcp/db/jetons_de_lien.py`) :

- `docs.public_token_enc` : le jeton chiffré par la clé maître, sous l'AAD de la ligne
  (`docs:<id>:public_token`) — il sert à réafficher le lien (`public_url` d'`op=get`) ;
- `docs.public_token_hash` : son empreinte (`_hash_token`, celle des invitations), unique —
  un lien entrant se résout par elle, sans rien déchiffrer.

Rien ne change côté produit : `set_public` rend le même lien tant que la page reste
publique, `op=get` rend `public_url`. L'export de périmètre rechiffre l'enveloppe pour
l'instance cible (`export_perimetre/rechiffrement.py`) et emporte l'empreinte : le lien
continue de répondre là-bas. La colonne d'avant `public_token` n'est plus écrite ;
`oto-mcp maintenance jetons-de-lien` scelle ce qu'elle porte encore et la vide
(`docs/commands.md`), une révision la retirera.

## Nom et icône d'un projet — leurs bornes (2026-11-29)

**Le besoin.** Le nom et l'icône s'affichent dans les listes et dans la barre du haut de
chaque écran de projet, et le serveur n'en bornait aucun : une icône longue débordait de
la barre.

**La forme.** Même modèle que le dossier (`capabilities/_bornes_projet.py`, voisin de
`_dossier.py`) : `name` au plus 200 caractères une fois rogné (`name_too_long`), `icon`
au plus 32 points de code (`icon_too_long`) — de quoi passer tout emoji composé
(séquence ZWJ, drapeau, teinte de peau) et les noms d'icône en texte que des agents en
place écrivent déjà (jusqu'à 23 caractères relevés), pas un paragraphe. Jugés AVANT toute écriture par
chaque geste qui reçoit la valeur : `create`, `update`, `copy` (le nom de la copie) ;
refus nommés déclarés au document OpenAPI. `icon=""` garde son sens : retirer l'icône ;
`name=""` aussi : à `update`, le nom n'est pas touché. Un nom fait SEULEMENT de blancs
(`"   "`) effaçait le nom : il est refusé (`name_empty`).
Seule la valeur ÉCRITE se juge : un projet déjà hors borne reste lisible, et modifiable
tant qu'on ne repasse pas le champ fautif. Les noms posés par le serveur (« Découverte »,
« Knowledge base ») sont des constantes courtes, hors de ce chemin.

**Un nom tient sur une ligne (2026-12-18).** Un nom se lit aussi dans le contexte servi
à chaque session (« Recent projects », les en-têtes des README, le texte « reprendre dans
Claude ») : sur plusieurs lignes, il y ajoutait des lignes de mise en forme. Deux moitiés :

- **à l'écriture**, un nom de projet (`create`, `update`, `copy`), d'org (création
  libre-service, création par l'opérateur, `update`) ou d'équipe (`create`, `update`) qui
  porte un saut de ligne, une tabulation, un autre caractère de contrôle, un séparateur
  Unicode (U+2028, U+2029), un caractère de format invisible (catégorie Cf : U+200B,
  U+200E/F, U+061C, U+FEFF, U+2060, contrôles de direction…) ou ignorable
  (`texte_tiers.IGNORABLES`, la propriété Unicode Default_Ignorable_Code_Point : U+034F,
  sélecteurs de variante autres que texte / emoji, U+180B–U+180F, U+17B4–U+17B5,
  remplisseurs hangul U+115F, U+1160, U+3164, U+FFA0, tout le plan 14 U+E0000–U+E0FFF…)
  est refusé : `400 name_not_single_line`, dont le message nomme le premier caractère
  fautif (`U+XXXX`), rien n'est modifié ; l'icône d'un projet de même
  (`icon_not_single_line`). Gardés : le liant des emoji composés
  (U+200D), les sélecteurs U+FE0E/FE0F, et les trois drapeaux de sous-division de la liste
  d'emoji recommandée (Angleterre, Écosse, pays de Galles) — des icônes déjà acceptées.
  Prédicat unique : `texte_tiers.tient_sur_une_ligne`, appelé par les capacités
  (`_bornes_projet.une_ligne_exigee`) et, pour les orgs et les équipes, par les magasins
  eux-mêmes. L'org posée à l'inscription prend le nom de l'annuaire mis sur une ligne ;
- **à la reprise**, parce que la base porte des noms d'avant la règle, tout libellé écrit
  par le propriétaire d'un objet et repris dans le contexte passe par
  `texte_tiers.une_ligne` (invisibles retirés, une ligne, 200 caractères, lien Markdown lu
  `texte (adresse)`, accent grave en apostrophe, `<` de balise en `‹`, marqueur de titre,
  de citation ou de puce en tête retiré) et, dans les lignes du contexte, `texte_tiers.cite`
  (entre guillemets droits) : noms d'org et d'équipe (lignes du contexte, en-têtes des
  README, `{{org}}`, `{{équipe}}`, rappel de contexte), libellé et compte d'un connecteur
  personnalisé, titre d'un projet publié, texte « reprendre dans Claude ». Les noms des
  projets récents (ligne « Recent projects (names) » et `{{projets_récents}}`) partent dans
  le bloc de `texte_tiers.noms_de_projets` : la clôture de `texte_tiers.cloture`, qui dit
  que ce sont des noms choisis par leurs propriétaires, à lire comme des libellés. Les
  titres et descriptions des procédures d'équipe et personnelles de l'index servi dans la
  description d'`oto_procedure` passent par `une_ligne` (description non bornée).

Un projet, une org ou une équipe dont le nom en base est hors d'une ligne reste lisible et
modifiable ; le renommer demande un nom sur une ligne.

## Dossier d'affichage d'un projet — `folder` (2026-10-16)

**Le besoin.** Une org de conseil tient un projet par client ; à quinze projets, la
sidebar se lit nom par nom et chaque consultant y cherche les siens. Ce qui manquait
n'est pas une hiérarchie, c'est un **regroupement visuel** : « les clients de X », « les
clients de Y ».

**La forme.** Colonne `projects.folder` (TEXT, NULL = hors dossier), posée par
`oto_project op=update folder="…"` — rognée, `""` la retire, plus de 80 caractères
refusé (`folder_too_long`, rien d'écrit : un libellé, pas une phrase). Servie par
`op=get`/`list` (`ProjectRead.folder`). Les projets au même libellé forment un dossier :
**il n'existe pas d'objet dossier** — ni table, ni id, ni dossier vide ; renommer un
dossier, c'est reposer le libellé sur chacun de ses projets.

**Ce que ce n'est pas.** Aucune règle d'accès (un dossier ne partage ni ne masque rien —
la visibilité reste celle du propriétaire et des grants), aucune imbrication, aucun
effet sur le contexte MCP. Même garde que le renommage : `write` sur le projet. Partagé
par tous ceux qui voient le projet — c'est un rangement d'équipe, pas une préférence
personnelle.

## Rang d'affichage d'un projet — `position` (2026-10-19)

**Le besoin.** Une org numérote ses projets (« 00 · Contexte partagé », « 01 · Audit »…)
et veut les lire dans cet ordre ; une autre veut le sien, sans numéros. L'ordre des
listes (`updated_at` décroissant) rebattait la sidebar à chaque modification. Ce qui
manquait : **ranger à la main**, par glisser-déposer.

**La forme.** Colonne `projects.position` (DOUBLE PRECISION, NULL = non rangé), posée
par `oto_project op=update position=<nombre>` — fini, sinon `invalid_position` (rien
d'écrit) ; retiré par `clear_position=true` (retour à NULL, non rangé), jamais avec
`position` dans le même appel (`invalid_position`). Servie par `op=get`/`list` (`ProjectRead.position`). Croissant parmi les
projets du même dossier ; les fractions sont permises pour qu'un glisser n'écrive QUE le
projet déplacé (le milieu entre ses deux nouveaux voisins), pas tous ses frères. Les
non rangés viennent après les rangés ; l'ordre entre eux est celui du client (par
exemple, par nom). Le serveur ne trie pas sur ce rang : `op=list` garde son
ordre.

**Ce que ce n'est pas.** Aucune règle d'accès, aucun effet sur le contexte MCP. Même
garde que le dossier : `write` sur le projet ; partagé par tous ceux qui voient le
projet. Posé SEUL, le rang ne touche ni `updated_at` ni le fil d'activité : ranger la
sidebar n'est pas modifier le projet, et « récemment modifié » le remonterait à chaque
glisser.

## Rang d'affichage d'un lien — `rank_link` (2026-10-21)

**Le besoin.** Le même que pour les projets, un cran plus bas : les tableaux d'un projet se
listent dans l'ordre des liens (`label`, puis `target_ref` comparé en TEXTE — « 10 » avant
« 9 »), qui n'est ni l'ordre des noms affichés ni celui que l'équipe veut lire.

**La forme.** Colonne `project_links.position` (DOUBLE PRECISION, NULL = non rangé), posée
par `oto_project op=rank_link target_type=… target_ref=… position=<nombre>` (`target_ref`
tel que `op=get` le rend ; `identity_ref` pour un binding de connecteur précis), retirée par
`clear_position=true` — l'un des deux, fini (`invalid_position` sinon, rien d'écrit) ; un
lien introuvable est refusé (`link_not_found`, 404). Servie dans les liens d'`op=get` et
d'`op=list include=["links"]`. Les liens d'un même type se listent rangés d'abord, par
rang, puis comme avant : tant qu'aucun rang n'est posé, l'ordre ne change pas.

**Pourquoi une op, et pas `position` sur `op=link`.** `op=link` est un upsert qui contrôle
que la cible est dans la portée du projet et lisible par l'appelant, remonte
`projects.updated_at` et écrit `project.link` au fil. Ranger un lien n'est rien de tout
cela : `rank_link` n'écrit que le rang. À l'inverse, reposer un lien (`op=link`, un
dossier de procédure par exemple) ne touche pas son rang.

**Ce que ce n'est pas.** Aucune règle d'accès : `write` sur le projet, partagé par tous ceux
qui voient le projet. Vaut pour tout type de lien ; une liste de tableaux est le premier
usage. `op=copy` ne reporte pas les rangs (la copie repart dans l'ordre par défaut).

## Périmètre d'URL d'un projet — `excluded_url_prefixes` (#605, 2026-08-29)

**Le besoin.** Un contrat client peut exclure la CONSULTATION de certaines pages — le cas
fondateur : les profils personnels d'un réseau social professionnel. La consigne le disait
en toutes lettres ; sur cent fiches d'une campagne, **deux** ont consulté un profil quand
même (et trois autres ont refusé explicitement un profil qu'elles avaient sous les yeux).
Hiérarchie : *le chemin n'existe pas > la machine refuse > un contrôle détecte > la consigne
interdit*. On était au quatrième cran sur un engagement contractuel ; ceci est le premier.

**L'option.** `oto_project(op="update", project_id=…, excluded_url_prefixes=[…])` — une liste
de motifs d'URL, posée **sans republication**, affichée par `op=get`/`op=list`, et **portée
par l'endpoint publié** du projet (le projet de l'endpoint est celui de l'appel). `[]` retire.
Nommée en anglais comme les autres options de projet (`is_template`, `mcp_expose_docs`) ; pas
`excluded_domains`, parce que le nom dirait le contraire de la règle ci-dessous.

**Grammaire d'un motif — hôte + préfixe de chemin, jamais une regex.**
- `linkedin.com/in/` (≡ `https://www.LinkedIn.com/in`) : l'hôte ou l'un de ses
  sous-domaines (`fr.linkedin.com`), `www.` ignoré, casse ignorée ; le chemin se compare
  **segment par segment** (`/in/` couvre `/in/jane`, pas `/inbox`). Stocké sous forme
  canonique `linkedin.com/in/`.
- **Un domaine entier n'est jamais implicite.** `linkedin.com/company/` reste rendu sous
  `linkedin.com/in/`. Pour exclure tout un site, la forme est **explicite** : `exemple.com/*`.
  Un hôte nu (`exemple.com`, `exemple.com/`) est **refusé à la pose** (`invalid_url_prefix`,
  message qui donne les deux formes à écrire) — l'oubli d'un chemin ne doit pas devenir
  l'exclusion d'un site.
- Refusés aussi : `*` ailleurs que seul après l'hôte, requête/fragment, schéma non http(s),
  hôte sans point ; 50 motifs max, 200 caractères chacun ; un lot dont UN motif est faux
  n'est **pas** stocké (une pose partielle serait une exclusion partielle silencieuse).

**Un seul seam : `oto_mcp/url_perimeter.py`** (pur, sauf `perimeter_of_call()` = une lecture
`db.get_project_by_id`). Résolution du projet de l'appel : le jeton `_project=`
(`access.current_project`), sinon le projet de l'endpoint publié
(`subdomain_project.current_anon_project_id`). **Sans projet ou sans option, aucun changement**
— prouvé par différentiel deux clones sur 27 appels des outils couverts (diff vide), et par
identité d'objet dans `tests/test_url_perimeter.py`. Deux effets :
- **(a) sortie d'un outil de RECHERCHE** — `filter_results` : les résultats dont l'URL
  correspond ne sont pas rendus (à toute profondeur : liste de résultats, sitelinks, PAA,
  `data.web`, `metadata.sourceURL`, listes d'URLs nues), et la réponse porte
  `excluded_by_perimeter = {count, project_id, project, prefixes: {motif → n}}` — **jamais en
  silence, même à zéro** : l'agent sait qu'un périmètre est en force. Le filtre agit **avant**
  la projection `fields=` (sinon un profil sans son `link` passerait). Il ne filtre pas la
  prose (une `answer` synthétique qui cite une URL en texte).
- **(b) entrée d'un outil d'EXTRACTION** — `refuse_if_excluded` / `refuse_if_any_excluded` :
  l'URL est refusée **avant tout appel amont**, en nommant le motif et le projet (« relève du
  motif `linkedin.com/in/`, exclu par le périmètre du projet « X » — ne la contourne par
  aucun autre outil ») ; pour un lot, tout le lot est refusé en nommant chaque URL. Là où
  l'outil observe une URL finale après redirection (`web_read` cran ①/③, `browser_fetch`),
  elle repasse le seam : un `acme.fr/equipe/x` qui atterrit sur un profil est un profil.

**Couverture — relevée sur l'inventaire AST des tools à paramètre URL ou de recherche web.**
Critère : *couvert* = l'outil rend des pages du web ouvert ou lit une URL fournie par
l'appelant. *Non couvert* = l'URL y est un identifiant passé à un fournisseur, une
configuration, ou une page d'une plateforme propre — le cran pour ces connecteurs-là est
l'activation par org / l'allowlist `mcp_tools` de l'endpoint (ADR 0010/0011), pas un motif
d'URL. Le cliquet `test_every_covered_module_calls_the_seam` fige la liste des couverts.

| outil | point d'application | statut |
|---|---|---|
| `serper_search` (web, news, images, videos, places, shopping, scholar, patents) | sortie, avant projection | couvert (`autocomplete` : suggestions, pas d'URL) |
| `serper_lens` | entrée (URL d'image) + sortie | couvert |
| `serper_scrape` | entrée + URL finale de notre lecture directe | couvert |
| `serpapi_search` (tout moteur) | sortie | couvert |
| `searchapi_search` (tout moteur) | sortie | couvert |
| `tavily_search` | sortie | couvert (`answer` = prose, non filtrée) |
| `tavily_extract` | entrée (lot) | couvert |
| `tavily_map`, `tavily_crawl` | entrée (racine) + sortie (URLs/pages) | couvert |
| `firecrawl_search`, `firecrawl_crawl_status` | sortie | couvert |
| `firecrawl_scrape`, `firecrawl_map`, `firecrawl_crawl` | entrée (+ sortie pour `map`) | couvert |
| `firecrawl_extract` | entrée (lot) | couvert |
| `cloro_google` (serp, news), `cloro_ask` (sources) | sortie | couvert (la réponse IA = prose) |
| `web_read` | entrée + URL finale observée | couvert |
| `browser_fetch`, `browser_eval` | entrée (+ URL finale pour `fetch`) | couvert |
| `lighton_parse`, `pennylane_upload_file`, `gmail`/`gmail_act` (`{kind:"url"}`) | entrée, via `file_source.resolve` | couvert |
| `serper_maps_sample/census`, `serper_reviews`, `serpapi_jobs/trends/finance/flights/hotels` | — | non couvert : lieux, offres, séries — pas des pages ; `website` d'un lieu n'est pas un résultat |
| `firecrawl_extract_status` | — | non couvert : données au schéma de l'appelant, pas des pages (l'entrée l'est) |
| `reddit_search`, `reddit_post`, `linkedin_unipile_*`, `linkedin_aiark_*` | — | non couvert : objets d'une plateforme propre ; exclure = ne pas activer le connecteur |
| `kaspr_enrich_linkedin`, `fullenrich_enrich_linkedin`, `apollo_match_person`, `cognism_enrich_*`, `lemlist_enrich`, `forager_organization` | — | non couvert : l'URL est un IDENTIFIANT passé à un fournisseur de données, pas une page lue |
| `apify_run*` | — | non couvert : `run_input` opaque d'un acteur tiers ; cran = activation |
| `api_get/post` | — | non couvert : chemin relatif à une `base_url` configurée par l'org (client d'API) |
| `api_act` (`op=call`, `op=request`, `op=import` avec `source="url"`) | — | non couvert : chemin relatif à la `base_url` de l'org ; l'import lit un document de description d'API (garde d'egress sans exception nommée), pas une page |
| `browser_connect_start` | — | non couvert : page de login ouverte à l'humain, pas une lecture |
| `email_send(cta_url, image_url)`, `brevo_import_contacts(file_url)`, `fireflies_transcript(url)`, webhooks (`folk`/`linear`/`grain`/`granola`/`webflow`), `ahrefs_*`, `promptwatch_*`, `snitcher_*` | — | non couvert : URL écrite, importée par le fournisseur, ou de configuration — rien n'est lu par nous. (`apollo_reveal_phone`/`apollo_bulk_match` ne prennent plus d'URL depuis le 28/09/2026 : la réception est la nôtre, `docs/donnees-par-reference.md`.) |

**`serper_scrape` a DEUX amonts depuis le 2026-09-03 (#681).** Le scraper hébergé ne
rend aucun champ HTML, et les adresses obfusquées (base64 d'un `joomla-hidden-mail`,
`mailto:` en entités, `cloudflare-email-protection`) n'existent QUE là : l'outil relit
donc la page lui-même — sur `format="html"`, en repli après un refus du fournisseur, et
en sonde quand la page servie ne montre aucune adresse. Cette seconde lecture, elle,
observe une URL finale : le périmètre s'y applique aussi. Sur les deux chemins qui
SERVENT du contenu (`html`, repli), un atterrissage hors périmètre refuse ; sur la sonde,
qui ne sert que des adresses en complément d'un scrape déjà réussi, il l'ÉCARTE et le dit
dans `sonde_obfuscation` — un scrape réussi ne doit pas tomber à cause de son complément.

**Le refus du périmètre parle en premier (#632, 2026-08-29).** Sur une campagne,
`serper_scrape` d'un profil personnel a été refusé par une règle interne du client amont
(« se lit avec les outils `unipile_*` ») : un refus qui ouvre une porte — vers des outils que
l'appelant n'a pas forcément (famille de #613). Quand le périmètre exclut l'URL, c'est LUI qui
répond : il dit la vraie raison et n'indique aucun outil. Règle mécanique : dans chaque handler
couvert (`serper_scrape`, `serper_lens`, `web_read`, `browser_fetch`/`browser_eval`,
`firecrawl_scrape`/`map`/`crawl`/`extract`, `tavily_extract`/`map`/`crawl`,
`file_source._from_url`), **le seam est le premier geste** — rien avant `url_perimeter.refuse_*`
sinon la docstring et la résolution du périmètre. Cliquet AST
`tests/test_url_perimeter_order_632.py`, doublé d'un test par outil qui déclenche AUSSI une
règle interne (validation de `format`, d'hôte, taille du lot, `limit`, clé absente, substrat non
configuré, règle LinkedIn du client) et exige le message du périmètre. Cinq handlers passaient
une règle interne devant : `serper_scrape` (`format`), `browser_*` (l'hôte — une URL sans
schéma sortait « URL invalide »), `tavily_extract` (« 20 maximum », une porte : scinder le lot),
`tavily_map`/`crawl` (`limit`), `_from_url` (forme http(s) puis anti-SSRF — dont l'ordre
dépendait du RÉSEAU : hors ligne, la résolution DNS parlait à sa place). La règle LinkedIn
elle-même vit dans oto-core (`SerperClient._NEVER_SCRAPABLE`, épinglé par tag) : reformulée là
sans nommer d'outil, servie ici au prochain bump du pin.

**Ce qui n'est pas fait.** L'option n'est pas rappelée dans le préambule servi au destinataire
d'un endpoint publié (`compose_published_project`) : le refus et le compte sont le texte le
plus proche du geste, et c'est celui-là que l'agent lit. Le dashboard n'affiche pas encore
l'option (elle est dans le payload de `GET /api/me/projects/{id}`).

## Le projet — ce que la carte en disait (migré le 2026-08-27)

Conteneur de travail **possédé** : brief + liens typés (`project_links` : tableau/
procédure/connecteur/**doc** — `doc` = une page Documents attachée) + docs en arbre. Capacités `oto_project`/`oto_doc` ;
partage/transfert via `oto_resource`.
⚠️ **« C'est où ? » a une réponse SERVIE** (#599, 28/08) : un projet et une page portent
`url`, l'adresse pour les LIRE chez le lecteur — dérivée du seam `links.link_for`, comme
celle d'un tableau (`data_url`), donc elle suit le front du tenant et vaut `null` quand
son produit n'a pas cette vue. Elle survit à toutes les projections (l'accusé d'écriture
est justement le moment où l'on demande où aller). **Ne jamais la reconstruire côté
appelant** : un patron d'URL appris par cœur fabrique des liens plausibles et faux le
jour où la route bouge — c'est ce que faisait le contournement qui a produit le signal.
À ne pas confondre avec `mcp_url`/`share_url`, qui décrivent la PUBLICATION du projet
vers l'extérieur ; `url`, c'est où on le lit chez soi. S'y greffent : **livraison client cascade**
(#52), **endpoint MCP + partage navigable par projet** — un projet publié est servi sur
son sous-domaine dédié, modes **anonymous** (`<slug>.mcp.oto.cx`, sans login + listé) /
**secret** (**en pause**, ni publiable ni servi ; `<slug>.share.oto.cx`, URL non devinable = **UI navigable** lecture seule des
procédures/tableaux/docs, rendu server-side `share_ui`, + MCP au path `/mcp`) / **org**
(authentifié) ; sonde credential-less **non bloquante** → `mcp_unresolvable_tools` en
warning ; annuaire oto.ninja/apps. (Le partage public **chiffré** `/p/p` a été retiré,
supplanté par ce partage navigable live.) La page navigable (`share_ui`) est un **canal
d'acquisition** : hero « brancher », connecteurs en pastilles (logo + tooltip + lien fiche),
tableau riche (recherche/tri/filtres). Son CTA « Ajouter à mon Oto » a été retiré le
13/09/2026 (oto#192), et avec lui la capacité `me.import_project`
(`POST /api/me/projects/import`) qu'il servait.
**Détail : `docs/projects.md`**.


## Lien `recette` (27/11/2026)

Une recette (`docs/recettes.md`) se lie à un projet par son **slug** : `op=link
target_type="recette" target_ref="<slug>"`. Elle doit appartenir à une ORG de la portée du
projet (`db.recettes_dans_la_portee` : l'org d'un projet d'org, l'org parente d'une équipe,
l'org de contexte d'un projet perso) et le lieur doit être membre de cette org ; sinon 404
`unknown_recipe`, même message pour « absente » et « ailleurs ». Une recette de la
plateforme ou d'un membre ne se lie pas. La lecture pose `title` (le titre de la recette)
sur un lien qui résout ; sans `title`, l'audit le rend dans `dead_links` (« la recette
pointée n'existe plus dans l'org du projet »), audit léger compris. `make_private` ne s'y
applique pas ; le partage d'un projet saute ses recettes (`external_or_unresolved`) : elles
sont lues par les membres de l'org. La copie d'un projet garde le lien seulement si la
recette résout dans la portée de la copie — une recette ne se recopie pas (c'est du code,
publié par une personne).
