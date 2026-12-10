---
title: Recherche transverse & KB projets
type: reference
description: >-
  `oto_search` : un seul chemin de code (RRF lexical + sémantique), les grains matchés (page
   / ligne / tableau / fichier), l'invariant « cherchable ⇔ lisible » et son tripwire, les e
  mbeddings Mistral, l'épine de projet et les backlinks.
---

# Recherche transverse & KB projets (`oto_search`)

> Extrait de `CLAUDE.md` le 2026-08-27 — le contenu n'a pas changé, seule sa place a bougé.
> La carte garde le résumé + le pointeur ; le détail (schémas, incidents datés et leurs
> leçons) vit ici.

## `oto_search` — le verbe « retrouver »

**`oto_search`** (capacité `me.search`, MCP + `GET /api/me/search`) = LE verbe « retrouver »,
un seul chemin de code (`search.py` orchestration RRF k=60 · `db/search.py` SQL par source +
**expressions d'index = source unique index↔requête**, GIN d'expression, config `french` +
repli d'accents `translate`). Sources : pages/briefs/procédures/guides (passages, ts_headline
sur la saisie BRUTE) ∪ tableaux/fichiers/connecteurs (conteneurs, matchés en mémoire).
⚠️ **Deux grains distincts pour un tableau** : `tableau` = le CONTENEUR, matché en mémoire
sur le seul **nom du namespace + les labels de colonnes** ; `ligne` = le CONTENU des
tableaux (#67 V2.1, `_match_rows`), FTS sur les lignes elles-mêmes. Chercher « tableau »
seul ne trouvera donc jamais une valeur DANS une ligne — c'est `ligne` qu'il faut. Un
**fichier** reste matché sur `filename+title+description`, **jamais son contenu**.
**Invariant « cherchable ⇔ lisible »** : docs/briefs/fichiers scopés
`ownership.accessible_project_ids` (factorisation du scoping d'`op=list` — JAMAIS
`can_access`, cross-org) ; **tripwire par source = critère de merge**
(`test_search_scope_tripwire.py`). ⚠️ **Dans une org, on ne cherche QUE l'org**
(28/09/2026, ADR 0030 §9) : projets, tableaux, lignes et guides personnels, et ce qui est
partagé à une personne, ne se cherchent que depuis l'org perso — même seam que les listes
(`ownership.principaux_de_liste` / `project_list_owners`). Le catalogue connecteurs est INJECTÉ par la capacité
(pas d'inversion de couche). `oto_doc(op=search)` = rerouté, déprécié. Fichiers matchés sur
`filename+title+description` (jamais `summary`, colonne morte).

## Une page archivée : hors de la découverte, pas hors de l'accès (23/10/2026)

Signal #1087 : `oto_doc op=archive` (`docs/projects.md` §Archiver une page) retire une
page — et son sous-arbre vivant — d'`oto_search`, lexical (`search_docs_fts`) et
sémantique (`search_docs_semantic`, les deux kNN), par la même clause `archived_at IS
NULL` que les briefs et les procédures portent déjà.

⚠️ **Ce que devient l'invariant « cherchable ⇔ lisible ».** Il protège l'ACCÈS : rien ne
se trouve qu'on ne puisse lire, et le scope de chaque source est celui de sa lecture
(`accessible_project_ids`). L'archive ne touche pas à l'accès — une page archivée reste
lisible par son id, par quiconque lit son projet (ou la page partagée seule) — et ne
retire que la DÉCOUVERTE. Le sens « cherchable ⇒ lisible » est donc intact (on cherche
moins, jamais plus large) ; le sens réciproque est **levé pour les seules archivées, par
décision** : une page archivée est lisible sans être cherchable, et c'est exactement ce
que le geste promet. Elle se retrouve par `oto_doc op=list include_archived=true`, ou par
une page qui la cite (`[[…]]`, `op=backlinks`). Aucune option de recherche ne la remontre :
la réponse serait un second chemin de découverte à scoper et à garder, pour un besoin
que la liste sert.

## Les sources brutes : un genre à part, à la demande (12/11/2026)

`docs.kind = 'source'` (transcriptions, imports) se verse en continu : un projet peut en
porter des dizaines de milliers pour une centaine de pages de travail (`doc`, `note`).
Elles noyaient la recherche et la ralentissaient. Décision du propriétaire du produit :
elles sont traitées **à part**.

- **`oto_search`** : `page` ne couvre plus que `doc` et `note`, au lexical
  (`search_docs_fts`) comme au sémantique (`search_docs_semantic`). Un genre `source`
  s'ajoute à `kinds`, **absent du défaut** (`search.KINDS_A_LA_DEMANDE`) : on le
  demande (`kinds=['source']`, ou `['page','source']`). Lexical seul : une source se
  retrouve par ses mots. Le hit a la forme d'une page (`ref` = l'id d'`oto_doc op=get`).
- **Pas de silence** : quand les pages sont cherchées sans `source` et que le périmètre
  en porte, la réponse porte `sources_skipped: true` et `hint_sources` (comment les
  inclure). Une sonde `EXISTS` par l'index partiel des sources, jamais un compte.
- **`oto_doc op=list`** (la liste que lit l'arbre du dashboard) : par défaut l'arbre de
  TRAVAIL, sans les sources — sauf une source qui est l'ancêtre d'une page de travail,
  gardée pour que l'arbre reste entier — et `sources_hidden` dit combien il en laisse,
  comme `archived_hidden`. `kind="source"` liste les sources seules, les plus récentes
  d'abord (`created_at`, puis `id`), paginées : `limit` (50, au plus 200), `cursor` (le
  `next_cursor` précédent, `null` sur la dernière page), `since`/`until`, et `total`
  sur la période. Une source se lit toujours par son id (`op=get`).
- **Index** : les prédicats `kind <> 'source'` et `kind = 'source' AND archived_at IS
  NULL` (`db/projects.py`) sont la source unique de quatre index partiels — les deux
  GIN des pages de travail (`db/search.py::INDEX_PAGES_DE_TRAVAIL`), l'arbre de travail
  par projet, les sources récentes par projet —, posés CONCURRENTLY par la révision
  `20261120_2240_docs_par_genre` (au-delà de 10 000 lignes : `oto-mcp maintenance
  index-concurrents 20261120_2240_docs_par_genre`). Les GIN de la table entière restent
  et servent la recherche des sources. Sans les index partiels, tout répond juste, plus
  lentement.

## L'org d'un résultat : où vit l'objet, pas par où on l'atteint (21/09/2026)

Signal #1005 (et #1006, son doublon sur `data_list_datastores`) : un agent qui audite
l'org A restituait des résultats d'autres orgs sans pouvoir les distinguer. Chaque hit
porte désormais `origin_org_id` (l'org où vit l'objet) et `other_org` (`true` = une
AUTRE org que l'org active ; `false` = l'org active, ou aucune org — guide plateforme,
connecteur ; `null` = **inconnue**). Jamais omis, `null` compris.

⚠️ **Le critère est l'org de l'objet (ADR 0071), jamais le chemin d'accès.** Une
première version déduisait l'org de « possédé par le contexte » contre « reçu par un
partage » : le tableau personnel du visiteur né dans une autre org passait pour « d'ici »,
le projet d'un collègue de la même org partagé nommément pour « d'ailleurs », et la
réponse changeait selon que l'acteur était admin d'org. Règle (`org_origin.org_of`) :
`org` → elle ; `group` → l'org parente ; `user` → `projects.context_org_id`, sinon
inconnue (tableaux et nœuds personnels ne portent pas encore leur org, ADR 0071 §3 —
on le dit, on ne devine pas) ; `platform` → aucune. Page/brief/fichier → leur projet ;
une page partagée seule (#1084) ne sort pas de la recherche, gardée par son projet.

Coût : les namespaces du contexte sont lus UNE fois par recherche (ils l'étaient jusqu'à
trois fois, une par source tableau/ligne/ligne sémantique) ; l'org des projets vient de
la requête qui lisait déjà leurs noms (`db.project_labels`) ; une seule requête groupée
de plus, et seulement si un propriétaire est une équipe. Bancs :
`tests/test_search_org_origine.py` (base réelle).

## Requêtes longues : repli « le plus de termes », sources en parallèle (12/11/2026)

Les agents envoient des phrases de cinq à dix mots. Trois règles, mesurées par
`scripts/banc_recherche_volume.py` (une org synthétique de 26 500 pages, 27 000 lignes
de tableau, 200 textes de fichier) :

- **Repli borné** (`db/search.py::_repli_plus_de_termes`) : quand le ET de tous les
  termes ne trouve rien, la source rend les contenus qui portent le PLUS de termes,
  jamais « n'importe lequel ». Les candidats sont choisis dans le GIN par les termes
  les plus RARES (fréquence lue bornée à `CANDIDATS_MAX`), le comptage des termes et
  le classement lisent le vecteur matérialisé. Un contenu qui ne porte qu'un terme
  fréquent (« ca ») ne sort plus devant un contenu qui en porte six. Limite connue :
  si tous les termes sont fréquents, le seul terme le moins fréquent pilote, ce qui
  borne le coût sans garantir le maximum.
- **Sous-chaîne réservée aux saisies courtes** (`MOTS_MAX_SOUS_CHAINE` = 3) : au-delà,
  l'`ILIKE '%saisie entière%'` (trigramme) ne trouve jamais rien et coûte cher.
- **Sources en parallèle** (`search.py::_interroger`) : au plus `concurrence()` sources à
  la fois (un huitième du pool, plafonné à 4 ; une seule sous une portée de connexion
  partagée), une connexion par source, fusion dans l'ordre fixe des sources. L'embedding
  de la requête part sur la boucle sans être attendu : les sources lexicales tournent
  pendant ce temps, les sémantiques partent quand le vecteur arrive.

## Sémantique + RRF (20/07)

**Sémantique + RRF (20/07, LIVE preprod)** : fusion LEXICAL + SÉMANTIQUE des pages.
`embeddings.py` = client Mistral `mistral-embed` (1024) — **sync `embed_requete`** (worker, une
requête, rend les tokens facturés) + **async `embed_query`** (chemin requête). Outbox `docs.embed_dirty` (marqué à
create/update, coût nul) + `doc_embeddings(halfvec(1024))` + index HNSW cosine ; worker
`embed_worker` (boucle de fond composée au lifespan, embed HORS event loop via
`run_in_threadpool`) draine — voir « Ce que l'indexation dépense » ci-dessous. Handler `oto_search` ASYNC :
embed la requête hors boucle → `search.search(query_embedding=…)` ajoute la source
`page`/`matched_by='semantic'`, la fusion RRF DÉDUPLIQUE (kind,ref) + SOMME les rangs
(une page trouvée par les deux remonte ; passage lexical conservé). **Dégradation
gracieuse** : sans `MISTRAL_API_KEY` ou sur échec → lexical seul, jamais un prérequis.
pgvector 0.8.2 sur l'instance PG managée (`CREATE EXTENSION vector` AVANT `_SCHEMA` car halfvec en
dépend). Le **golden set** cale désormais la QUALITÉ (plus le *si*).

## Ce que l'indexation dépense (23/11/2026)

Novembre 2026 : 6,4 milliards de tokens `mistral-embed` en 23 jours (548 € HT), contre
59 millions en octobre, et aucun vecteur écrit après le 19/11. La file se lisait par id
croissant, 16 pages par tour, tous leurs morceaux embarqués d'un bloc ; un morceau de
16 000 caractères (« ~4 caractères par token ») dépasse les 8 192 tokens du modèle dès
que le texte est dense (code, JSON, URL, base64, non latin) : la requête faisait 400,
tout le lot était jeté APRÈS paiement des requêtes précédentes, et le même lot repartait
20 s plus tard. Le worker est coupé (`OTO_EMBED_WORKER_ENABLED=0`) depuis le 23/11. Ce
qui le borne depuis :

| garde | où |
|---|---|
| un morceau ≤ 6 000 octets UTF-8, une requête ≤ 8 000 : le tokenizer ne fait jamais plus d'un token par octet | `embeddings.MAX_OCTETS_MORCEAU`, `chunks`, `lots` |
| chaque requête payée est écrite aussitôt ; un échec plus loin ne jette rien | `embed_worker._indexer` |
| empreinte PAR MORCEAU (`content_sha` de chaque ligne de vecteur) : une retouche ne paie que les morceaux changés, un morceau déplacé reprend son vecteur | `embed_worker._plan` |
| refus (400/413/422) d'une requête à plusieurs morceaux : chacun repart seul ; d'un morceau seul : la source sort de la file, raison notée, et le démarrage ne l'y remet pas | `embed_sources`, `db/_init.py` |
| écriture ratée après un appel payé : comptée, 5 d'affilée et la source sort de la file | `embed_sources.tentatives` |
| fournisseur indisponible (429, 5xx, réseau ; non facturé) : rien ne se compte, l'attente entre deux tours double jusqu'à 30 min | `embed_worker.prochaine_attente` |
| une source n'est indexée qu'inchangée depuis `OTO_EMBED_STABILITE_S` (défaut 600 s) : une rafale d'écritures se paie une fois | listes `list_dirty_*` |
| un seul processus : verrou de boucle (`pg_try_advisory_lock` de session) + bail par source | `verrou_de_boucle`, `db/embed_file.py` |
| plafond de tokens FACTURÉS (`usage.prompt_tokens`) par jour UTC et par instance, compté en base, indexation et recherche confondues : `OTO_EMBED_PLAFOND_TOKENS_JOUR` (défaut 5 000 000). Atteint : indexation arrêtée jusqu'à minuit UTC, courriel aux admins de plateforme une fois par jour ; la recherche passe en lexical seul et le journalise (WARNING, une fois par jour et par processus) | `embed_consommation` |

Une source sortie en échec revient dans la file quand son texte change. Pour la remettre
sans l'écrire : supprimer sa ligne d'`embed_sources` et relever son drapeau
(`docs.embed_dirty = TRUE`).

## Se repérer : chapô, ordre curé, épine, backlinks

**Se repérer** : `docs.description` (chapô ; fallback DÉRIVÉ À LA LECTURE `derive_description`,
jamais stocké) + `docs.position` (ordre curé, entiers ×16 ; `move_doc(parent?, position=INDEX)`
réindexe la fratrie ATOMIQUEMENT) + **épine** `oto_project(op=get, include=['spine'], from_doc?,
depth?)` bornée (N+2, plafond 200, compteurs `more`) — la carte que l'agent lit avant
`oto_doc(op=get)`, jamais `op=list` de tout. **KB d'org ancrée PAR ID** (`orgs.kb_project_id`,
claim optimiste anti-doublon, auto-réparation transfert/archive — le nom n'est plus un marqueur).
⚠️ **Le concept se retire (09/09/2026) : le RECRUTEMENT est coupé.** Plus aucun texte
servi n'envoie un agent écrire dans une « base de connaissance » — le savoir durable se
capture en **doc, dans son projet** (`oto_doc op=create` + `project_id`). **Le verbe MCP
`oto_kb` est RETIRÉ depuis le 10/09/2026** : il refuse — appel direct, `oto_call`,
`oto_tool_schema` — en nommant le chemin qui aboutit (`oto_project op=list`, puis `oto_doc`
avec le `project_id`) ; le texte vit dans `oto_mcp/outils_retires.py`. Retiré plutôt que
laissé dormir parce qu'il recrutait par sa RÉPONSE : `op=get` rendait le numéro du projet et
le résumé « The org-wide knowledge base » — dans 4 des 6 orgs où des agents ont écrit dans
une KB après la coupure, l'agent venait de l'appeler. **La route REST `POST /api/me/kb`
reste** (capacité `me.kb`, `mcp=None`) : le tableau de bord la consomme (étape d'accueil,
écran Documents, sélecteur de documents). Une KB est déjà un projet ordinaire (465 pages,
31 orgs), il n'y a rien à migrer ni à supprimer. Ne réintroduis pas
la recommandation — ni dans une description d'outil, ni dans le socle, ni dans un guide,
et sur AUCUN des deux canaux (le code, et la base qui l'écrase).

⚠️ **Le verbe qui CRÉE cette base s'appelle `create` depuis le 04/09 ; il s'appelait
`ensure`, et le nom était le bug.** « ensure X » est un idiome de développeur —
*get-or-create* — dont le mot ne porte aucune trace de l'écriture : un agent qui entend
« ma knowledge base » l'appelait en croyant vérifier, et posait un projet possédé par
l'org, visible de TOUS ses membres. Vécu : un document présenté comme personnel et
marqué non diffusable, exposé le temps qu'on s'en aperçoive. Les deux verbes disent
désormais ce qu'ils font — `op=get` lit l'ancre et ne crée rien (`project_id: null` si
l'org n'a pas de base), `op=create` crée la base de l'ORG et la ré-ancre si la
précédente a été archivée ou transférée. `create` est idempotent : une org qui en a
déjà une la récupère avec `created: false`, jamais un doublon. `op=ensure` reste dans
l'énumération (`kb.OPS_RETIREES`) pour REFUSER en nommant les trois chemins — lire,
créer la base d'org, ou faire un espace à soi (`oto_project op=create`,
`owner_type='user'`) : retiré du `Literal`, pydantic rendrait « Input should be 'get'
or 'create' », qui n'apprend rien. ⚠️ **Ce verbe est le seul qui pose l'ancre**
(`claim_kb_project`) — le retirer sans successeur laisserait toute org neuve sans base
possible. Toute vue de projet porte `visible_to`, en clair, la portée réelle.
Le lien `project_links.target_type='doc'` est RETIRÉ ; relier des pages =
les **backlinks `[[…]]`** (Ship 4, LIVE) : résolus À L'ÉCRITURE (hook `db.create/update/
delete_doc` — JAMAIS capacité), précédence projet >
KB (`db/backlinks.py`), table dérivée `doc_links` (CASCADE 2 côtés), `oto_doc op=backlinks`
= « Cité par » filtré accès.
⚠️ **Le graphe n'est PAS symétrique, et ce n'est pas un bug d'index (#611, 03/09).** La
portée de résolution EST le scope `[projet, KB]` — donc une page qui vit dans la **KB**
résout contre la KB SEULE et ne peut jamais lier une page de projet, pendant que cette
page de projet la lie sans peine. Signalé le 28/08 sur une carte de tête citant six pages
en tableau ET en ligne de liens, dont aucune ne la voyait en retour ; quatre hypothèses
avaient été éprouvées et écartées avant d'arriver ici, et **un `op=update` complet ne
répare rien** puisque la résolution est la même. Conséquence à connaître : *`op=backlinks`
ne vaut pas comme contrôle de complétude ni d'orphelin* — une page bien citée depuis la
carte de l'org s'y lit comme orpheline. Élargir la portée à tous les projets a été écarté :
« Start Here » résoudrait n'importe où, et chaque écriture deviendrait un scan de toute
l'org. **Ce qui manquait n'était pas la portée, c'était de SAVOIR** : un lien-souche n'est
stocké nulle part et n'était dit nulle part. Toute écriture rend donc
`citations_sans_cible` (+ son hint, qui dit la conséquence ET la cause), et la description
servie porte l'asymétrie. Reproduit sur banc factice, pas déduit.
⚠️ **La portée d'ÉCRITURE n'est pas celle de LECTURE, et les deux surfaces se
contredisaient (#696, 03/09, mesuré sur vrai PG).** `refresh_links` résout dans
`[projet, KB]` ; `backlinks_of` rend **toute** ligne `doc_links` pointant vers la page,
**sans aucun filtre de projet** — seul l'accès borne, au call-site. Et rien ne recale les
liens **entrants** d'une page déplacée (`move_doc_to_project` ne re-résout que les
**sortants** des pages déplacées) : une ligne stockée **survit** au déplacement de sa
cible, hors de toute portée de résolution, et ne meurt qu'à la prochaine écriture de la
page qui cite. D'où le signal : l'accusé d'écriture jurait « ce projet puis la KB — et
rien d'autre » pendant qu'`op=backlinks` affichait des entrants venus d'un autre projet ;
faute de savoir laquelle fait foi, un agent a réécrit **tous** ses renvois inter-projets
en clair et perdu la navigation. Les deux disaient vrai de périmètres différents (et la
KB *est* un projet : un backlink ordinaire est déjà inter-projets). Les deux surfaces le
DISENT désormais — hint d'écriture, description servie — et le cran est en outre porté par
`op=move`, **du côté qui le subit**. ⚠️ Corollaire à démentir partout où il traîne :
« déplacer une page est gratuit, le titre est la clé » est **faux** ; après une
réorganisation, réécrire les pages qui citent et lire leur `citations_sans_cible`. Banc :
`tests/test_backlinks.py::test_un_lien_STOCKE_survit_au_deplacement_de_sa_cible_et_reste_rendu`
(base PG dédiée, chemin servi).
**Propositions modif+création + inbox** : RETIRÉES le 14/09/2026 (oto#191), mortes à
l'usage. Un lecteur sans écriture qui crée une page prend un 403 au lieu d'une
proposition ; l'accueil du tableau de bord lit `GET /api/me/recent-changes`. La table des
propositions reste jusqu'à sa suppression, en lot séparé.

### Le classement est un cache, pas une seconde source

`search_vec` accélère le classement ; le filtre, lui, reste l'expression indexée du
contenu courant. Les écritures de docs, lignes, textes extraits, briefs/projets,
procédures et pages/guides natifs maintiennent ce cache **dans leur transaction**.

`stamp_rank_vector` **invalide d'abord à NULL**, puis recalcule sous savepoint.
L'ordre n'est pas un détail : le rattrapage de fond ne reprend que les vecteurs
absents. Une ligne qui gardait son ancien vecteur après un recalcul raté n'était
donc **jamais** reprise — le classement n'était pas « daté de quelques secondes »
comme le promettait le commentaire, il était faux indéfiniment.

Donc : l'invalidation est **obligatoire** — si elle échoue, l'écriture échoue, parce
qu'une colonne absente est une erreur de schéma et non une optimisation qu'on saute.
Le recalcul, lui, reste best-effort et **journalisé** : le contenu reste écrit, le
`COALESCE` calcule le rang sur le texte courant, et le worker reprend les NULL.
C'est un coût de calcul explicite, jamais une lecture périmée tolérée.

**Le worker a une cadence par source** (`rank_backfill_worker.py`) : `search_vec`
n'a pas d'index, donc chercher ses NULL relit la table entière. Un tour vide double
l'attente de sa source jusqu'à 15 min, un tour qui remplit la ramène à 15 s. Sans ce
recul, une base à jour relisait toute la table des lignes toutes les ~17 s pour ne
rien trouver.

Ce maintien ne recopie aucun ancien contenu vers `nodes` : il tient une projection
du contenu actif, ce qui est l'inverse d'une synchronisation entre deux modèles.

## Seam `pending_action`

**Seam `pending_action`** (`status_hints.py`, patron connector_verify) : un connecteur à
connexion en deux temps enregistre un hook « quelle étape manque ? » → `ProviderStatus.
pending_action` (fail-open) que le front rend tel quel en verdict+CTA. La spécificité vit
DANS le module connecteur (unipile : « Connecte un canal »), jamais dans le modèle commun.
