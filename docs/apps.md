# Apps — des écrans bâtis sur la plateforme

Une **app** est un écran qu'un utilisateur (ou un agent, pour lui) bâtit sur ses
tableaux et ses agents : tableau de bord, file de revue, formulaire, dépôt de fichier
qui lance un agent. Capacité `me.app` : outil MCP `oto_apps`, REST `POST /api/me/apps`
(une route, un `op`, comme `/api/me/docs`).

## Ce qu'est une app

- **Un manifeste** (JSONB) : les tableaux et champs qu'elle lit, les valeurs qu'elle
  peut poser sur un champ (`set` : la liste de ses valeurs, `"text"` pour un texte
  libre — email, téléphone, poste…, ou un type : `"number"`, `"boolean"`, `"date"`), les colonnes qu'un formulaire peut remplir (`add`),
  la suppression d'une ligne montrée (`remove: true`),
  `me: true` pour lire qui l'ouvre (`oto.me()`),
  les agents qu'elle lit — ou lance, avec `run: true` (et `input: true` pour leur
  passer un texte) —, `files: true` pour déposer des fichiers dans l'app.
- **Du HTML**, exécuté par le front dans un cadre isolé (origine opaque, sans réseau,
  derrière un document-garde qui interdit toute navigation sortante), qui ne parle à
  la plateforme que par le pont exposé sur `window.oto` (`oto.rows()`, `oto.set()`,
  `oto.upload()`, `oto.files()`, `oto.runAgent()`, `oto.runRecipe()`, `oto.open()`…). Le serveur ne
  l'exécute jamais.
- **Une vignette** (image publiée sur le stockage média, ou couleur + emoji, et les
  réglages du dessin qui l'a produite). ⚠️ L'image doit être sous la base publique
  du stockage média de l'instance (`media_store.public_base()`) : la liste l'affiche
  hors du cadre isolé, une adresse libre ferait appeler un tiers par chaque lecteur.

Ce **n'est pas une page de mémoire** : ni dans l'arbre des pages, ni dans la base de
connaissance ; `oto_search` la trouve par son TITRE seul (kind `app`, celles que
`op=list` rend : « cherchable ⇔ lisible »), jamais par son HTML. Tables `apps`, `app_revisions`,
`app_projects`, `app_consents`, `app_files` (`db/schema/apps.py`) ; lectures et écritures dans
`db/apps.py` (`db.apps.<fn>`).

## À qui est une app, qui l'ouvre

**Une app a son propriétaire et ses partages, comme un tableau** — kind `app`
d'`ownership` (`apps.owner_type/owner_id`, partages dans `resource_grants`,
`resource_type='app'`). Décision du 28/10/2026 :

- **Une app neuve appartient à qui la crée, dans l'org active** (`context_org_id`),
  **privée** — sauf si un admin de l'org a réglé le partage par défaut des apps
  (`oto_org_settings domain=partage_par_defaut`, type `app` : `aucun` | `lecture` |
  `ecriture`) ; ce partage d'office est MARQUÉ et se retire seul. `ecriture` est
  permis pour une app (un agent n'a pas de partage par défaut) : une app n'a pas d'identité à elle,
  chaque geste agit au nom de son lecteur, borné par son auteur. `lecture` pose un
  partage `viewer` : l'org OUVRE l'app sans en cliquer les boutons (View, ci-dessous).
- **View / Use / Edit / Manage** — `viewer`, `contributor`, `editor`, `manager`, par
  `oto_resource_v2` (`resource_type=app` : `get`, `share`, `unshare`, `transfer` ;
  l'héritée `oto_resource` est sous cliquet et ne prend pas `contributor`) — le même
  écran « Partager » qu'un projet. View = `can_access` lecture (l'ouvrir, la lire) ;
  **Use** = l'ouvrir ET cliquer ses boutons (`apps_appel.peut_cliquer` : écriture sur
  l'app, ou un partage `contributor`, nominatif, d'équipe ou d'org), sans la modifier —
  projection contenu `read`, refusé hors d'une app (400 `role_for_apps_only`) ; Edit = la
  modifier ; Manage = la repartager (gouvernance : propriétaire, admin, gérant). Use ne
  donne aucun droit sur ce que l'app touche : chaque geste reste jugé auteur ∩ lecteur
  (ci-dessous), sauf quand l'app PRÊTE l'accès d'une personne nommée (§ Une app qui
  prête l'accès de quelqu'un). Un partage `viewer` d'avant ce rôle reste View : il ne clique plus —
  `oto-mcp maintenance apps-lecteurs-actifs` liste ceux qui cliquaient et, avec
  `--appliquer`, les passe en Use (`docs/commands.md`). Transférer l'app à l'org ou
  à une équipe la rend à tous leurs membres (propriétaires : ils cliquent).
- **L'org de l'app suspendue** ferme l'app à tous ses lecteurs, ceux d'une autre org
  compris (`docs/orgs-suspendues.md` §2) ; l'org de l'appel reste gardée comme toute
  capacité.
- **L'org d'une app** (`apps_manifeste.org_de_l_app`) est celle de son propriétaire :
  l'org, l'org de l'équipe, et pour une app perso l'org où elle a été créée (sinon
  l'org perso de la personne). C'est là que vivent ses tableaux et ses agents, et là
  qu'elle se liste.
- **Un projet RANGE une app, il ne l'ouvre pas** (`app_projects`, 0..n projets) :
  `op=file` / `op=unfile` (écrire l'app ET le projet ; des écritures pour la garde de
  lecture seule) l'affichent sur la page du projet ; une app rangée dans un projet
  qu'on lit reste invisible si elle n'est pas partagée. Une carte ne nomme
  (`project_ids`) que les projets que son lecteur LIT : ranger ne révèle pas un projet.
- **`op=list`** sans projet : les apps de l'org active — possédées par l'org ou ses
  équipes, mes apps perso créées ici, partagées à l'un des principals de la liste
  (mêmes seams que la liste des projets, « listé ⇔ lisible »). Avec `project_ids` :
  celles qui y sont rangées et que je lis. Chaque carte porte `project_ids` et
  `can_edit`.
- **Migration** (`20261030_1200_apps_owned`) : les apps d'avant prennent le
  propriétaire et l'org de leur projet, y restent rangées, et reçoivent une copie des
  partages du projet — personne ne perd l'accès qu'il avait. ⚠️ **Entre le tag et
  `migrer upgrade head`, les apps sont invisibles** (fail-closed : sans propriétaire,
  personne ne les lit) — le démarrage ne joue que le DDL : jouer la migration juste
  après le tag. Index `apps (owner_id)` et `app_projects (filed_by)` : la fusion de
  comptes repointe ces colonnes d'un bloc.

## Rôles d'une app (`manifest.roles`, `capabilities/apps_roles.py`)

Une app peut dire **qui, parmi ses lecteurs, voit et fait quoi** : le manifeste déclare
des rôles (`roles: {admin: {…}, user: {…}}`) et un `default_role`, OBLIGATOIRE dès
qu'un rôle existe. Chaque rôle **resserre** le manifeste, jamais plus :

- `tables` absent = tous les tableaux déclarés ; présent = ceux-là seuls, chacun `true`
  ou `{fields?, set?, add?, remove?, files?}` — une clé absente hérite du manifeste, une
  clé présente en est un sous-ensemble (`set: {}`, `add: []`, `remove: false` : aucune
  écriture ; `files` : voir « Des fichiers sur une ligne »). Jugé à l'écriture
  (`apps_manifeste.forme`) : un rôle qui nomme ce que le manifeste n'ouvre pas est
  refusé, 400 `invalid_manifest` ; ses champs sont jugés contre le schéma comme ceux
  du manifeste.
- `agents` (liste de noms, ou `{nom: true | {run?, input?}}`), `files` (`false` = ni
  dépôt ni liste des fichiers d'APP ; ceux joints aux lignes se ferment tableau par
  tableau), `sections` (noms libres, retirés du HTML marqué — ci-dessous), `label`,
  `rows` (périmètre de lignes, plus bas).

**Qui tient quel rôle.** Le rôle d'app d'un PARTAGE de l'app
(`resource_grants.app_role`, révision `20261209_0852_app_roles`) : posé par qui
GOUVERNE l'app (`oto_apps op=set_role`, `principal_type`, `principal_id`, `role` ;
sans `role` = retour au défaut ; 404 `not_shared` sans partage, 400 `unknown_role` pour
un rôle que ni l'app publiée ni son brouillon ne déclare), lu par `op=roles`. Il part
avec le partage (retrait) et suit la fusion de comptes comme lui. Un partage ÉCHU ne
donne plus rien ; `op=roles` le liste à part (`expired_grants`, de même forme que
`grants`, qui ne porte que les vivants). Repris, il garde son rôle et son périmètre de
lignes (`db.grant_resource`), et la réponse d'`op=share` le dit : `reopened: true`,
`app_role`, `scope`, absents de tout autre partage. Une reprise se juge et se dit de la
même façon quel que soit le chemin — `op=share`, ou l'acceptation d'un partage en
attente par un compte dont le partage a échu (`capabilities/apps_reprise.py`). **Jugée** :
en Utiliser, le standard de sécurité porte sur les périmètres vivants et celui que la
reprise retrouve ; sous tout autre rôle de partage, un périmètre retrouvé se juge comme
`op=set_scope` le poserait (sur une app exposée, refusé pour ce qu'il ajoute). **Dite** :
qui gouverne l'app lit le rôle et le périmètre dans la réponse d'`op=share` et dans
`op=roles` (`grants`, dès l'acceptation) ; la personne qui accepte reçoit
`reopened: true`, `app_role` et `scoped_tables`, les tableaux que l'app lui montre et
dont elle n'a qu'une partie des lignes — ni colonne ni valeur du périmètre. Changer
le rôle de PARTAGE (Voir → Utiliser) ou l'échéance d'un partage vivant (la poser, la
repousser, la retirer par `clear_expiry`) garde le rôle d'app. Un rôle ne se pose que
sur un partage vivant. Nominatif d'abord, puis équipe, puis org ; à type égal, le
premier dans l'ordre du manifeste. Sans rôle posé, ou un rôle que le manifeste ne
déclare plus : `default_role` — jamais le manifeste entier.
**Qui peut modifier l'app n'est borné par aucun rôle** (il
réécrirait le manifeste) ; il l'essaie sous un rôle par `as_role` sur l'appel
(403 `as_role_editors_only` sinon). Une app possédée par une org est modifiable par
tous ses membres : pour des rôles entre collègues, la garder possédée par une personne
ou une équipe et la PARTAGER à l'org (Use).

**Où il s'applique : une fois, à l'entrée de l'appel** (`apps_appel._app_pour` →
`_au_role`). Toute action lit le manifeste après ce point — lectures, lot, agrégats,
gestes et leur consentement, dépôt et liste de fichiers, runs — donc toutes sont
bornées sans le savoir. `op=get` sert au lecteur le manifeste de SON rôle, sans la
définition des rôles, et `access` `{role, role_label, sections}` (ce que l'app lit par
`oto.access()`) ; à qui peut la modifier, le manifeste entier et `role: null`.

**Sections : le balisage marqué est retiré au serveur** (`capabilities/apps_sections.py`).
L'auteur marque une partie du HTML par `data-oto-section="nom"` (plusieurs noms séparés
par des blancs : visible si le rôle en ouvre UN). Servi à un lecteur borné par un rôle
(`op=get` — le seul chemin qui rend du HTML à qui ne peut pas modifier l'app : le
brouillon, `revision` et `restore` sont réservés aux éditeurs, `revisions` ne porte
pas de HTML), le HTML perd **l'élément entier** — balise, contenu, `<script>` et
`<style>` intérieurs — de chaque section que son rôle n'ouvre pas : il n'atteint pas le
navigateur, « afficher la source » comprise. Un `<script data-oto-section="admin">` part
aussi. Rôle sans `sections` : rien n'est retiré ; `sections: []` : tout élément marqué
part ; qui peut modifier l'app, ou une app sans rôle : le HTML entier. `oto.access()`
dit toujours à la page ses sections. Le reste du HTML est recopié à l'octet, et `rev`
reste celui de l'app.

- **Fermé du côté sûr.** Un lecteur linéaire suit le découpage du tokenizer HTML
  (commentaires, valeurs entre guillemets contenant `>`, texte brut de `script` et de
  ses états échappés, `style`, `textarea`, `title`, CDATA et `/>` en SVG/MathML) ; un
  élément marqué ne finit qu'à SA balise fermante, et seulement si le navigateur la
  suivrait (une fermeture ignorée à travers un tableau, une liste, un `select`, un
  `template`… est ignorée ici aussi), jamais par la fermeture d'un ancêtre. **Jamais
  fermé — ou un élément marqué intérieur fermé par celle d'un autre — : tout jusqu'à la
  fin du document part** (un avertissement le dit à l'écriture). Retirer trop casse l'affichage d'un
  rôle ; retirer trop peu fuirait. Fermer explicitement chaque élément marqué (`</li>`,
  `</p>`, `</td>` compris).
- **Ce qui n'est PAS protégé** : tout ce qui vit hors d'un élément marqué — une
  constante ou un appel dans un `<script>` non marqué, un gabarit HTML construit en JS
  (`'<div data-oto-section="admin">'` dans une chaîne n'est PAS lu), le CSS, les
  attributs d'éléments non marqués. Mettre ce qui n'appartient qu'à une section DANS un
  élément marqué (un `<script data-oto-section="admin">` pour son code, un
  `<template data-oto-section="admin">` pour son gabarit). Les données des tableaux sont
  protégées par le rôle de toute façon : ce qu'il ne lit pas n'est jamais servi.
- **Le mode STRICT** (`apps_sections.strict`, `non_classes`) — dès qu'un rôle déclare
  `sections`, sauf `strict_sections: false` au manifeste : **chaque `<script>`, chaque
  `<style>`, chaque balise à gestionnaire `on…=`, à `srcdoc` ou à URL `javascript:` (lue
  comme le navigateur la lit : entités décodées, blancs retirés, sans casse) doit être
  classé** — marqué d'une
  section, ou déclaré COMMUN par `data-oto-section="*"` (servi à tous les rôles, même à
  `sections: []` ; `*` est réservé, aucun rôle ne le déclare). Jugé sur ce qui reste une
  fois retirés les éléments marqués d'une section, découpé comme le navigateur du côté
  sûr : un commentaire finit où il finit pour lui (une balise lue dans un commentaire
  n'avale jamais ce qui le suit), le texte d'un script ou d'une feuille n'est sauté que
  là où le navigateur le lit comme du texte (ni `<style/>` auto-fermé, ni dans un
  `select`, ni dans du SVG / MathML). ⚠️ **C'est la seule exception à « le HTML avertit, ne refuse
  jamais »** : à CHAQUE écriture (`create`, `update` — y compris un manifeste seul sur le
  HTML gardé —, `patch`, `restore`, `publish`), 400 `sections_not_classified` qui nomme
  chaque ligne, rien d'écrit ; `op=validate` le rend dans `problems`. Au service, en
  dernier recours (une app écrite avant la règle, ou base modifiée à la main), un
  lecteur borné reçoit 403 `app_unavailable`, sans nom de rôle ni de section ; qui
  modifie l'app l'ouvre et voit le problème en écrivant. Ce que le mode strict ne
  couvre PAS : le balisage et le texte non marqués (communs par définition), les
  attributs `style=` et le CSS, les autres URLs (`data:` comprises) — et ce qu'un script
  COMMUN fait : un avertissement
  signale une section nommée en clair dans le commun (`noms_dans_le_commun`).
- **À l'écriture**, en `warnings` (jamais un refus) : une section qu'un rôle ouvre sans
  qu'aucun élément ne la porte (ce que la page cache pour elle par script part chez
  tous), une marque qu'aucun rôle ne déclare (retirée pour tout rôle à `sections`), un
  élément marqué jamais fermé. `op=validate` ne les rend qu'à qui peut modifier l'app.

⚠️ Le rôle ne fait que retirer : Use reste nécessaire pour cliquer, et
chaque geste reste jugé auteur ∩ lecteur. Un lecteur qui tient le tableau par un
partage ORDINAIRE le lit en entier hors de l'app : pour que le rôle soit la seule
porte, ouvrir le tableau **par l'app seulement** (ci-dessous) au lieu de le partager.

### Accès par l'app (`app_table_access`, `datastore/par_l_app.py`)

Un tableau peut être ouvert à quelqu'un **à travers une app seulement** : `oto_apps
op=grant_through_app` (`app_id`, `principal_type`, `principal_id`, `tables` optionnel —
par défaut tous ceux que l'app déclare), `op=revoke_through_app` pour le retirer,
`op=roles` le liste par partage (`through_app`). Règles :

- **Poser = partager le tableau** : qui gouverne l'app ET peut partager chaque tableau
  (`can_govern`) ; un tableau qu'il ne peut partager est sauté et nommé (`skipped`).
  Seulement à un principal qui tient un partage VIVANT de l'app (404 `not_shared`), et
  jamais sur un partage Edit ou Manage (400 `editor_share`, comme `set_scope`) : qui
  modifie l'app n'est borné ni par un rôle ni par un périmètre, et l'app ne lui ouvre
  aucun tableau — il lit par ses propres partages.
- **Sous les partages retenus seulement** : l'accès ne se prend que sous les partages
  qui donnent au lecteur son rôle et son périmètre (`apps_roles.choix_du_lecteur`,
  « Quel partage » ci-dessous) — rôle, périmètre et accès se jugent sur le même
  ensemble. Un membre d'une org qui tient l'app par un partage d'org (accès par l'app,
  périmètre) ET par un partage nominatif (sans l'un ni l'autre) ne lit rien par l'app :
  c'est le partage nominatif qui dit ce qu'il voit, et il n'ouvre aucun tableau.
- **Droit** : `write` si l'app écrit dans ce tableau (`set`, `add`, `remove` ou `files`),
  sinon `read` ; à l'appel, `write` retombe à `read` si le manifeste resserré au rôle n'y écrit plus.
- **Ne vaut que dans l'appel de CETTE app** : `apps_appel._par_l_app` ouvre une portée
  (`ContextVar`) le temps de l'appel, pour les seuls tableaux du manifeste resserré ;
  `DatastorePg._trouver` la consulte quand le lecteur ne tient pas le tableau lui-même
  assez. **Aucune autre lecture ne voit `app_table_access`** : outils `data_*`, face
  REST des tableaux, écran Tableaux, recherche, une autre app — rien. Le reste de
  l'appel est jugé comme avant (manifeste, rôle, auteur ∩ lecteur, consentement) ;
  l'historique des lignes garde le lecteur.
- **Part avec le partage de l'app, et ne revient pas avec un autre.** L'accès est lié
  à l'IDENTITÉ du partage sous lequel il a été ouvert (`share_id` : un numéro jamais
  repris, tiré par `db.grant_resource`, posé aussi sur `app_table_access`) et ne compte
  que tant que le MÊME principal tient CE partage, vivant (`db.apps._sous_son_partage`).
  Un partage vivant garde son identité quand on change son rôle (Voir → Utiliser,
  Manage) ou son échéance : l'accès reste. Un partage reposé en a une neuve — après un
  retrait, une échéance passée (il n'y a pas d'événement : la ligne échue reste, et la
  reprise par `ON CONFLICT` change l'identité), un transfert qui fait du principal le
  propriétaire puis l'en retire, un lien d'invitation, un partage d'org par défaut
  (`partage_par_defaut` : changer le réglage ne retire aucun partage ; retirer celui
  d'une org est un retrait ordinaire) — : **rien de ce qui avait été ouvert ne revit,
  il se rouvre** (`grant_through_app`). Deux gardes, la seconde de propreté : la
  liaison (aucun chemin qui termine un partage ne peut l'oublier, puisqu'elle ne
  dépend d'aucun) et le retrait des lignes avec le partage au point unique
  `db.revoke_resource_grant` (`oto_resource op=unshare` et sa cascade, `ownership.revoke`,
  le nouveau propriétaire d'un `transfer`) et avec une équipe supprimée
  (`group_store.delete_group`). Les listes (`op=roles`, `through_app` du tableau) ne
  montrent que les accès qui valent. Une app supprimée emporte les siens (FK) ; une
  équipe ou une org n'a jamais son numéro repris. La fusion de comptes déplace partage
  et accès ensemble (même identité) ; si les deux comptes tenaient la même ligne, celle
  du survivant reste, et ne vaut que sous SON partage. Un transfert de l'app laisse
  aux AUTRES principaux leur partage, donc leur accès — toujours borné par l'auteur
  du manifeste, qui doit pouvoir partager le tableau. Un partage d'avant `share_id`
  (NULL) est numéroté au premier accès ouvert sous lui ; une ligne sans partage
  numéroté ne vaut rien.
- **Un agent lancé depuis l'app en hérite, en LECTURE** (`apps_appel._droit_du_run`) :
  le run d'un travail sur lequel le lecteur a brûlé un consentement `start_agent` de
  cette app (`app_consents.job_id`, travail de la requête `verrou_org`) lit ce que ce
  lecteur lit par l'app, rejugé à chaque résolution (partage vivant, rôle, auteur qui
  peut partager le tableau, org de l'app non suspendue, tableau toujours dans cette org).
  Deux bornes de plus, parce que l'agent lit par les outils
  de tableau, qui ne projettent pas : **lecture seule**, et seulement d'un tableau que
  le rôle ouvre **entier** (sans liste de champs). Un tableau aux champs bornés ne lui
  est pas ouvert.
- **Le gérant du tableau le voit et le retire** : `oto_resource op=get` d'un tableau
  rend `through_app` (app, principal, droit) ; `oto_apps op=revoke_through_app` avec
  `tables` (numéros) lui suffit, sans aucun droit sur l'app.

### Périmètre de lignes (`roles.<r>.rows`, `resource_grants.app_scope`)

Un lecteur peut ne voir d'un tableau que **SES lignes** — un partenaire sa fiche, jamais
celle du voisin. Deux façons de le dire, cumulables :

- **Une valeur posée sur le partage** : `oto_apps op=set_scope` (`app_id`,
  `principal_type`, `principal_id`, `scope` `{tableau: {champ: valeur}}` ; sans `scope`
  = retiré). Rangé par NUMÉRO de tableau (`resource_grants.app_scope`, même révision
  `20261209_0852_app_roles`) : renommer le tableau dans le manifeste ne l'éteint pas ;
  `op=roles` le rend par nom (`grants[].scope`). Gardes : gouverner l'app ET pouvoir
  partager chaque tableau du périmètre posé et de celui qu'il remplace (403
  `forbidden`) ; un partage existant (404 `not_shared`) ; chaque champ une colonne
  déclarée d'un type qu'une égalité compare (texte, nombre, email, url, téléphone, enum,
  lien, booléen — ni date, ni JSON, ni formule, ni composite) et chaque valeur un
  scalaire non vide (400 `invalid_scope`, rien d'écrit). Il part avec le partage et suit
  la fusion de comptes comme lui.
- **Une colonne déclarée par le rôle** : `roles.partner.rows = {fiches: {contact_email:
  "$email"}}` — l'adresse VÉRIFIÉE du lecteur (celle de l'annuaire, seulement quand le
  jeton de la requête porte `email_verified: true`) — ou `"$share"` — la valeur posée
  sur son partage pour ce champ. Jugé à l'écriture : tableau déclaré ET ouvert par le
  rôle, nom de colonne nu, valeur `$email` ou `$share`, champ que le rôle ne peut PAS
  poser (`set` : sinon il déplacerait une ligne vers le voisin), puis contre le schéma
  (`apps_manifeste.auteur`, même sur un tableau sans liste de champs) : déclaré, d'un
  type comparable.

**Ce qui s'applique, une fois, à l'entrée de l'appel** (`apps_appel._au_role` →
`apps_roles.lignes_du_lecteur`, rangé dans `app["row_scope"]`) : UN périmètre par
NUMÉRO de tableau, quel que soit l'alias qui le déclare — les `rows` du rôle sous tous
les alias de ce tableau et chaque valeur posée sur un partage retenu se combinent en ET
dans un même jeu de contraintes ; deux valeurs différentes pour un champ = aucune ligne.
Le résultat ne dépend ni de l'alias par lequel l'app lit ou écrit, ni de l'ordre des
clés du manifeste : une colonne qui borne un alias ne s'écrit par aucun autre alias du
même tableau (403 `row_scope_field`).
**Fail-closed** : `$share` sans valeur posée, `$email` sans adresse vérifiée (jeton API,
« voir en tant que », claim absent) = le tableau ne sert AUCUNE ligne et refuse tout
geste. L'égalité est exacte ; pour `$email`, l'adresse telle que l'annuaire la tient
ou en minuscules.

**Quel partage** : celui dont le rôle a été retenu (nominatif > équipe > org, puis ordre
du manifeste) ; au rôle par défaut, ou sans rôles, les partages du type le plus précis
qu'il tient. Plusieurs partages retenus (deux équipes, même rôle) : tous leurs
périmètres s'appliquent (ET). Un partage nominatif sans périmètre l'emporte donc sur un
partage d'org qui en porte un : c'est le partage le plus précis qui dit ce qu'il voit.

**Toutes les portes** :
- `read_rows`, `read_aggregate`, chaque lecture d'un `batch` : le périmètre part au
  store en `filters` (la forme riche), en ET avec le `filter` de l'app et la recherche
  `q` — l'app ne peut ni le remplacer (nommer le même champ ne fait que restreindre) ni
  en sortir par la recherche.
- `write_cell` : la ligne visée est relue au serveur par la même requête (périmètre +
  `_id`) avant tout — hors du périmètre, 404 `row_not_found`, le refus d'une ligne qui
  n'existe pas (jamais le 409 de révision qui citerait celle du voisin) ; un champ du
  périmètre ne se change pas (403 `row_scope_field`). La révision attendue couvre la
  course : une ligne sortie du périmètre entre le contrôle et l'écriture a changé de
  révision.
- `remove_row`, `update_row` : même relecture que `write_cell` — hors du périmètre, 404
  `row_not_found`, rien n'est supprimé ni écrit ; aucun des champs d'un `update_row` ne
  peut être un champ du périmètre (403 `row_scope_field`).
- `upsert_row` : un lecteur au périmètre ne choisit pas la clé métier (403
  `row_scope_key`, comme `add_row`) — il ne fait donc jamais d'upsert ; sinon la ligne
  de la clé se cherche dans le périmètre (mêmes clauses), jamais par la désignation
  par clé du store.
- `add_row` : les champs du périmètre sont IMPOSÉS — la valeur du lecteur remplace la
  sienne, qu'ils soient dans `add` ou non ; le résumé du consentement montre la valeur
  imposée ; périmètre non résolu → 403 `row_scope_unresolved`.
- les fichiers joints à une ligne (`list_files`, `file_url`, `upload_file`, `delete_file`
  avec `table` + `row_id`) : la ligne est cherchée par la même requête — hors du
  périmètre ou périmètre non résolu, 404 `row_not_found`, même avec un `file_id` juste.
- le consentement juge exactement comme l'appel (`_geste`), et l'appel rejuge.
- **un run d'agent n'hérite JAMAIS d'un tableau à périmètre** (`_droit_du_run`) : l'agent
  lit par les outils de tableau, qui ne posent pas ce filtre.

**Qui n'est pas borné** : qui peut modifier l'app (il réécrirait le manifeste). Par
`as_role`, il essaie un rôle sans partage retenu : `$email` se résout sur SA propre
adresse vérifiée, `$share` ne trouve rien (aucune ligne). Poser un périmètre sur un
partage Edit ou Manage est refusé (400 `editor_share`) plutôt qu'ignoré. ⚠️ Comme le rôle, le
périmètre ne borne que l'appel de l'app : un lecteur qui tient le tableau par un partage
ordinaire le lit entier ailleurs — ouvrir le tableau **par l'app seulement**.
⚠️ Résidu connu : `add_row` sur un tableau à clé métier rend 409 `business_key_exists`
si la clé est déjà portée, y compris par une ligne hors du périmètre — choisir une clé
qui contient le champ du périmètre, ou aucune.

## Ce que le serveur juge

- **À l'écriture** (`capabilities/apps_manifeste.py`) — `create`, `update` ET
  `restore` : la forme du manifeste (mêmes règles que le front, au plus 300 tableaux,
  100 agents et 400 000 caractères de JSON — un ERP migré, un tableau par table
  métier, avec ses champs et ses rôles), puis que chaque tableau déclaré se résout **pour l'auteur**,
  que chaque champ déclaré existe dans son schéma, et que chaque tableau et chaque
  agent **vivent dans l'org de l'app** (`org_de_l_app`) — jamais dans l'org active de
  l'auteur ni du lecteur. Un manifeste qui nomme ce que l'auteur ne voit pas,
  ou ce qui vit ailleurs, est refusé, 400 `invalid_manifest`, chaque problème listé ;
  `op=validate` (`app_id`, sinon l'org active ; `html` optionnel) rend la liste sans
  rien écrire.
  **Ce jugement ne coûte pas une requête par tableau.** Les tableaux se résolvent pour
  l'auteur en une requête groupée (`DatastorePg.trouver_plusieurs`, même prédicat de
  visibilité que la résolution d'un tableau, `db.resolve_datastore_ns_many`) et leur
  org se juge d'un coup (`ownership.orgs_ou_vivent_les_tableaux`). Une adresse que la
  requête groupée ne tranche pas sans hésiter — homonyme en chiffres, forme non
  canonique, `slot:`, adresse sans ligne visible pendant un run (qui peut la tenir) —
  et tout le lot sous la vue bornée, un store d'org ou d'endpoint, ou dans la portée
  d'un appel d'app, repassent tableau par tableau, par la résolution même
  (`_resolve`). Les agents restent jugés un par un (au plus 100). De même, l'ouverture
  par un éditeur d'une app qui prête juge le prêt de tous ses tableaux d'un coup
  (`apps_appel._preteurs`, la règle de `_preteur`), et `op=reads` la gouvernance de
  tous les tableaux nommés (`can_govern_many`). Les verdicts sont ceux du jugement
  tableau par tableau, cellule par cellule (`tests/test_apps_acces_equivalence_db.py`),
  et le nombre de requêtes est le même à 3 et à 300 tableaux
  (`tests/test_apps_acces_groupe_db.py`).
  **Le jugement se refait à CHAQUE écriture, même d'un manifeste inchangé** : il ne
  garde pas seulement l'appel — qui rejuge de toute façon l'auteur sur chaque tableau
  (`app_author_lost_access`) —, il désigne aussi QUI devient l'auteur (`updated_by`,
  `_auteur_garde`), refuse une écriture que personne n'atteint plus, et juge champs,
  périmètres et clé métier contre le schéma d'aujourd'hui.
- **Le HTML se LIT à l'écriture, sans refuser** (`capabilities/apps_html.py`) —
  `create`, `update`, `patch`, `restore` et `validate` (qui prend aussi `html`) rendent
  `warnings` : chaque appel `oto.rows` / `oto.aggregate` écrit en clair (le pont
  sous un autre nom compris, `const T = window.oto`, et le nom sous lequel le produit de
  l'org sert la plateforme : le préfixe d'outils que son tenant déclare, `apps._ponts`) qui trie, filtre, regroupe,
  mesure ou cherche hors de ce que le manifeste déclare, avec sa ligne ; et chaque
  `oto.set` / `update` / `add` / `upsert` qui écrit un champ hors de `set` / `add`, ou une
  valeur littérale que `set` n'admet pas (la règle même du geste, `_valeur_permise`). La
  clé d'un `upsert`, lue sur le schéma vivant, n'est pas connue de cette lecture : un seul
  champ d'`add` absent de `set` peut être elle, rien n'est dit ; à partir de deux, si. Ce sont
  exactement les appels que l'app ouverte se verrait refuser (« An app can only sort
  on a field it declares. ») devant son premier lecteur : l'agent qui écrit les
  corrige tout de suite. Seul le contenu des `<script>` est lu, commentaires blanchis ;
  un appel par variable n'est pas jugé, un `orderBy` / `groupBy` hors appel l'est
  contre tous les tableaux. Avertir, jamais refuser : c'est une lecture du texte, pas
  une exécution. Les avertissements se calculent AVANT l'écriture (un défaut du lecteur
  refuse sans rien écrire, jamais après une création commitée), et la lecture est
  bornée (`MAX_APPELS` appels examinés, `MAX_ARGS` caractères d'arguments par appel).
- **Le JavaScript se COMPILE à l'écriture, sans s'exécuter** (`capabilities/apps_js.py`) —
  mêmes gestes, `publish` compris, mêmes `warnings` : un `<script>` en ligne (classique
  ou `type=module`) qui ne se compile pas est jeté en entier par le navigateur et laisse
  une page morte. Un avertissement par script, avec la ligne dans le HTML complet et la
  raison. Le juge est V8, par le `node` que livre `patchright`, dans un processus à part
  (3 s au plus, deux à la fois, sans environnement, sous `--permission`). Ne sont pas
  jugés : `src`, blocs de données (JSON, import map, gabarit), `nomodule`, scripts d'un
  commentaire, d'un `<template>` ou d'un SVG, et au-delà de 1 000 000 de caractères par
  script (2 000 000 par page). Juge absent, lent ou en échec : aucun avertissement,
  l'écriture passe, le journal le dit.
- **Une page hors de la marque de l'org, dite à l'écriture** (`capabilities/apps_marque.py`)
  — sur les mêmes gestes, `publish` compris. Quand l'org de l'APP a un guide `brand`
  (portée org) qui pose une marque (`accent`, `hero`, `font` ou un logo), un HTML sans la
  couleur `accent` ni `var(--brand-` rend un avertissement, avant ceux que la borne
  `MAX_WARNINGS` peut couper. Il ne va qu'à qui écrit : l'écran qui ouvre l'app n'en dit
  rien. Jamais un refus ; un guide illisible ne dit rien.
- **Le standard de sécurité REFUSE l'app exposée qui ne le respecte pas, sur une
  instance qui l'exige** (sinon il avertit) — § App security standard, juste en dessous.
- **`op=patch` édite le HTML sans le réémettre** (`capabilities/remplacements.py`,
  moteur partagé) : `edits = [{find, replace, all?}]`, appliqués dans l'ordre, tout ou
  rien ; chaque `find` exact et unique (deux occurrences qui se chevauchent sont
  ambiguës aussi ; sinon `all: true`), absent ou ambigu → 400 `invalid_edits` qui
  nomme l'edit, rien d'écrit ; la longueur que le HTML AURAIT est jugée avant chaque
  remplacement (au plus 5 000 000 de caractères, `MAX_HTML`). Mêmes gardes que `update` : bêta,
  écriture sur l'app, un auteur qui lit ce que l'app déclare — l'appelant, sinon celui
  d'avant (§ Modifier une app sans ses tableaux ; personne → 403 `would_break_app`),
  révision ; `expected_rev` → 409, et sans `expected_rev`, la révision LUE (une
  écriture concurrente n'est jamais écrasée sans un mot). Il rend un **reçu** (`rev`,
  `replaced`, `warnings`), jamais le HTML : l'op existe pour qu'un agent change une
  ligne d'une app de 40 000 caractères en deux cents jetons, au lieu de la réécrire
  entière — ce qui coupait l'agent intégré à `max_tokens`. Un `find` ambigu nomme les
  lignes de ses premières occurrences (`lines 120, 480, …`), à relire avec `op=source`.
- **`op=source` lit le HTML par morceaux** (`capabilities/apps_source.py`) — de quoi
  écrire un `find` sans `op=get`, qui sert l'app entière (une app de 500 000 caractères,
  quelque 150 000 jetons, ne passe plus dans un tour de modèle). Seule : le **plan**, en
  texte compact (chaque `<style>`/`<script>`, fonction et classe aux deux premiers niveaux,
  grande déclaration, commentaire de section décoré, élément à `id`, avec ses lignes et sa
  taille ; au-delà de `MAX_PLAN` entrées tombent les plus petites, jamais la fin). Les
  fins suivent un compte d'accolades qui saute chaînes, gabarits, commentaires et
  regex — le code d'un agent est souvent sans retrait. `search` : un texte LITTÉRAL, sans
  casse (jamais une regex d'agent sur un million de caractères), en lignes numérotées avec
  `context` lignes autour ; `exact` compte les occurrences à la casse près. `lines` :
  [première, dernière], numérotées comme `cat -n`. 40 000 caractères par réponse ; une
  ligne au-delà de 4 000 est coupée, ou fenêtrée autour de l'occurrence (texte exact).
  **Le texte lu est celui qu'un `patch` écrirait** : pour un éditeur d'une app à
  brouillon, le brouillon s'il existe, sinon l'état vivant dont il naîtra, avec le `rev`
  et la `target` à reprendre ; `draft: true` exige le brouillon (éditeurs), `draft:
  false` lit le vivant ; un lecteur ne lit que le vivant. Lecture : ni bêta ni écriture.
- **Chaque tableau déclaré est rangé par son NUMÉRO** (résolu à l'écriture pour
  l'auteur) : un nom résoudrait dans l'org active de qui le lit.
- **`set`, `add`, `remove`, `agents` bornent les gestes** de l'appel d'une app (plus bas).

## App security standard (`capabilities/apps_garde_fous.py`)

Un **préalable**, pas un conseil, sur une instance qui l'exige : une app que quelqu'un
d'autre que ses éditeurs atteint ne s'écrit que si son manifeste respecte ce standard.
Avant, ces règles n'étaient que des avertissements, et des apps partagées en lecture
laissaient chaque lecteur écrire les droits de tous.

**Un réglage d'instance, éteint par défaut** : `OTO_APPS_STANDARD_SECURITE_EXIGE`
(`apps.standard_exige`, grammaire d'`interrupteurs.oui_non` : `1`, `true`, `yes`, `on`
l'allument ; absente, vide ou un non l'éteignent ; toute autre valeur refuse le
démarrage, car la description d'`oto_apps` le lit à sa construction). Aucun réglage par
org. **Éteint**, rien n'est refusé : les mêmes violations, jugées aux mêmes gestes,
partent en UN avertissement EN TÊTE de `warnings` (« This app is shared as Use …, and
its manifest does not meet the app security standard (warned, not refused, on this
instance …) », leur compte et leurs règles) ; `act_as`, `set_role`,
`grant_through_app`, `set_scope` et le partage en Utiliser passent sans rien dire ; la
description d'`oto_apps` dit « warned, not refused, on this instance ». **Allumé**, tout
ce qui suit refuse. L'allumer sur une instance se décide après le comptage des apps
exposées hors standard (`oto-mcp maintenance apps-standard`, lecture seule,
`docs/commands.md`) : celles-là cessent de s'écrire au premier geste.

**Allumé, cinq gestes de plus** :
- un partage EN ATTENTE que le standard refuserait à `op=share` (Utiliser d'une app hors
  standard en ligne, ou reprise d'un périmètre qui l'en sort) n'est pas honoré
  (`partage_en_attente.retenu`) : ni consommé ni accordé, il reste en attente
  (journalisé avec l'identifiant du partage et de l'app) et s'honore une fois l'app
  corrigée. L'invité qui l'accepte reçoit 409 `app_pending_security_fix`, sans détail
  (une invitation consommée, échue ou retirée garde son 410) ; l'émetteur est prévenu
  par courriel (`send_app_share_on_hold_email`, au plus un par jour et par partage dans
  un processus, et seulement s'il gouverne toujours l'app) ;
- `oto_resource op=transfer` d'une app se juge comme un partage Utiliser à l'ancien
  propriétaire : app hors standard, 400 `app_security_standard` ;
- le partage par défaut de l'org à la naissance se pose sous le verrou de l'app, rejugé
  sur l'app relue : refusé, il n'est pas posé, l'app reste privée et un avertissement
  le dit (la création, déjà faite, n'est pas refusée après coup) ; l'app occupée
  (`conflict` du verrou), même issue ;
- `apps-lecteurs-actifs --appliquer` tient chaque app de sa sélection (verrou de
  transaction sur la clé du verrou des gestes), la rejuge, et ÉCARTE les partages des
  apps hors standard en ligne (rapportés, jamais promus en Utiliser) ;
- les gestes qui jugent puis écrivent sur une app existante se SÉRIALISENT par app
  (`apps_verrou`), pris APRÈS le contrôle d'accès, l'app relue sous le verrou :
  `oto_resource op=share` d'une app (le courriel d'un partage en attente part après),
  `update`, `patch`, `restore`, `publish`, `unarchive`, `act_as enabled=true`,
  `set_role`, `set_scope`, `grant_through_app`, `transfer` et les gestes sur les
  fichiers ; `set_role`, `set_scope`, `grant_through_app` et `act_as` exigent de
  gouverner l'app AVANT le verrou. Pas les retraits (`archive`, `act_as enabled=false`,
  `revoke_through_app`), ni `file` / `unfile`, ni les brouillons. Deux étages : un
  verrou par app dans le processus, attendu au plus 3 s sans connexion ; puis le verrou
  consultatif de session (`pg_try_advisory_lock`) sur la connexion PORTE-VERROUS du
  processus — une seule connexion hors pool, qui tient les verrous de toutes ses apps,
  sans prendre de place du plafond hors pool (laissé au DDL à chaud). Tombée, elle est
  rouverte sans rien reprendre : PostgreSQL a rendu ses verrous à la coupure, chacun
  passe donc à « perdu », et le jugement du standard (`apps_verrou.confirmer`, avant
  l'écriture) refuse alors le geste, qui se rejoue. L'accès à cette connexion s'attend
  au plus jusqu'à l'échéance du geste ; elle porte `connect_timeout`, `tcp_user_timeout`
  (3 s), `statement_timeout` (2 s) et `idle_session_timeout=0` (elle reste ouverte,
  inactive, tant qu'elle tient des verrous). Connexion impossible ou occupée, ou verrou
  tenu ailleurs au-delà des 3 s : 409 `conflict`, journalisé « verrou refusé » avec sa
  raison ; rien n'est écrit, le geste se rejoue. Les courriels (à l'auteur d'une app
  modifiée par un autre) partent une fois le verrou rendu (`apps_verrou.apres`). Sans lui, un
  partage Utiliser et une écriture hors standard simultanés se jugeraient chacun sur
  l'état d'avant l'autre.

**Exposée** = quelqu'un ÉCRIT par l'app sans pouvoir la modifier : un partage Utiliser
(`contributor`) vivant, ou EN ATTENTE (une adresse sans compte, `partage_en_attente` :
il devient vivant à l'inscription sans repasser par le standard, donc il expose dès qu'il
est posé), un prêt d'accès (`acts_as`), ou le partage par défaut de l'org en
Utiliser à la naissance (`partage_par_defaut`). Un partage Voir n'expose pas : il ne
fait rien par l'app (403 `app_view_only`). Un partage Modifier / Gérer non plus : son
titulaire réécrit le manifeste et aucun rôle ne le borne — c'est une limite connue du
standard (les membres d'une org qui possède l'app, ou qu'un partage par défaut fait
éditeurs, écrivent tout ce qu'elle déclare). Un partage à qui possède l'app, ou échu,
n'expose rien. Une app n'est jamais
publique (seuls les projets le sont).

**Les règles** (`violations`, sur le manifeste normalisé, rôles résolus par
`apps_roles.resserrer` — une clé absente d'un rôle hérite du manifeste) :

| règle | quand |
|---|---|
| `writes_without_roles` | le manifeste écrit (`set`, `add`, `remove`, ou `files: true`, au manifeste ou sur un tableau) sans `roles` |
| `default_role_writes` | le rôle par défaut écrit un tableau sans périmètre de lignes (`rows`, `$email` / `$share`) : lecture seule, ou les lignes du lecteur seules |
| `access_table_write` | un tableau qui donne des droits écrit par le rôle par défaut ou un rôle non administrateur, **périmètre ou pas** (ajouter « moi, admin » dans sa propre ligne est une élévation). Nom : `permissions`, `privileges`, `acls`, droits, habilitations, `memberships`, `entitlements` avec n'importe quel préfixe ; `roles` seul ou préfixé par un porteur de droits (`user_roles`, `team_roles`…) ; `grants`, `admins`, `access`, `acces`, `capabilities` préfixés ainsi (`team_access`). Avec n'importe quel préfixe ou seuls, `roles`, `access`, `acces`, `admins`, `grants`, `capabilities`, ainsi que `acl_entries`, `user_groups` et `group_members`, comptent dès que le tableau RELIE UNE PERSONNE : une de ses colonnes connues du manifeste (`fields`, `set`, `add`, `rows`, réunis par numéro de tableau) désigne un compte (`email`, `sub`, `uid`, `login`, `owner`, `user`, `member` et leurs `*_id` / `*_email`, `account_id`, `person_id`, `principal_id`, `staff_id`…). Sans telle colonne, ce sont des données, et leur écriture par un rôle non administrateur reste un avertissement (`a_surveiller`). Les noms en camelCase se lisent en snake_case (`userRoles`) |
| `access_field_write` | un champ qui décide d'un accès (`is_admin`, `permissions`, `access_level`, `user_role`…, camelCase compris : `isAdmin`) posable ou ajoutable par ces mêmes rôles ; un nom qui est aussi une donnée ordinaire (`role`, `roles`, `role_id`, `admin`, `access`, `scope`, `grants`) seulement sur un tableau de comptes, de profils ou de membres (`users`, `profiles`, `accounts`, `members`, `membres`, `staff`, `employees`, `equipe`, `participants`, `collaborateurs`, `team_members`, `workspace_members`, `tenant_members`…) ; sur ces tableaux comptent aussi `is_manager` et `permission_level` — le `role` d'un contact dans un CRM est son poste, et l'app ne tire aucun droit d'une ligne (ses rôles viennent des partages) |
| `scope_field_write` | une colonne qui borne des lignes d'un tableau — le `rows` d'un rôle, ou le périmètre qu'`op=set_scope` pose sur un partage vivant —, posable ou ajoutable par un rôle non administrateur qu'elle ne borne pas lui-même (il déplacerait des lignes chez un autre). Sa propre colonne : l'exécution la refuse sous TOUT alias du tableau (403 `row_scope_field`), le manifeste seulement sous l'alias même qui la borne |

**Les périmètres se rangent par NUMÉRO de tableau**, comme à l'exécution
(`apps_roles.lignes_du_lecteur`) : deux alias d'un même tableau partagent son périmètre,
et le standard juge leur UNION — une colonne qui borne « fiches » borne aussi « fiches2 »
si les deux nomment le même tableau. Refuser deux alias sur un tableau aurait refusé des
apps légitimes (deux vues d'un tableau, l'une en lecture) ; l'union est ce que
l'exécution applique : pour un rôle, les `rows` de TOUS les alias d'un tableau le
bornent en ET sous chacun de ses alias.

Un rôle d'**administration** se reconnaît à son NOM (`admin`, `administrator`,
`superadmin`, `owner`…), comme dans `tools/migrate` (front), et jamais s'il est le
`default_role`. Les noms suivent `tools/migrate/src/security/sensitive.ts` : un manifeste
que son générateur produit (rôle par défaut `viewer` sans écriture, `member` donné par
partage, identité et droits à `admin` seul) est au standard ; son `audit` est plus
strict sur deux points (il ne demande pas un rôle par défaut en lecture seule, mais il
refuse aussi une écriture à périmètre d'un tableau d'identité par un non-admin).

**Où il se juge** — toujours sur l'état que le geste LAISSE (le manifeste écrit, ou
celui en place ; le brouillon pour une écriture au brouillon et une publication) ;
`op=set_scope` seul compare à l'état qu'il quitte :

- `create` (avec le partage par défaut de l'org), `update` (direct et au brouillon),
  `patch` (un fichier ou l'arbre), `restore`, `publish` : refusés AVANT d'écrire ;
- `oto_apps op=unarchive` (l'app redevient servie à ses partages) ;
- `oto_apps op=act_as enabled=true`, `op=set_role` (sur la version en ligne quand elle
  déclare ce rôle ; sur le brouillon quand lui seul le déclare : on y prépare les rôles
  avant de publier la version qui corrige ; sans rôle, jugé comme `role=<default_role>` :
  le rôle par défaut peut écrire plus que celui qu'il remplace), `op=grant_through_app`,
  `op=set_scope` (lever un périmètre, changer une valeur ou retirer un champ ÉLARGIT :
  jugé sur tout l'état qu'il laisse, donc refusé sur une app exposée hors standard ; un
  périmètre qui ne fait que RESTREINDRE — chaque contrainte en place gardée — n'est
  refusé que pour ce qu'il ajoute, aux violations des périmètres en place comme à celles
  de l'app sans périmètre pour le sien), et `oto_resource op=share` d'une app en Utiliser (partage en attente d'une
  adresse sans compte compris) : jugés sur l'app EN LIGNE ;
- `op=validate` rend les violations dans `problems` (`ok: false`) et
  `security_violations` quand le geste serait refusé ; sinon (app privée, ou instance qui
  n'exige pas le standard) `ok: true`, l'avertissement en tête de `warnings` et chaque
  violation avec sa correction dans `security_violations` (et `roles_example`) — sans
  rien écrire.

Ce qui ne se bloque **jamais** : retirer une exposition (retirer un partage, `act_as
enabled=false`, `revoke_through_app`), archiver, ranger, brouillons
(`set_drafts`, `delete_draft`), `put_file`, et **l'appel de l'app** (`apps_appel`).

**Les apps d'avant le standard continuent de servir** : rien ne change pour leurs
lecteurs. Toute écriture qui les laisse hors du standard est refusée — même un titre ou
un `patch` du HTML ; l'écriture qui les y fait entrer passe. Pour en sortir : écrire le
manifeste corrigé (`update` avec `manifest`), ou cesser de l'exposer.

**Le refus EST l'alerte** : 400 `app_security_standard`, message qui commence par
`APP_SECURITY_STANDARD:`, nomme le geste, l'exposition, et chaque violation `[règle]
tableau, champ, op, rôle. Fix: …` avec la correction exacte à écrire dans le manifeste
(au plus 12 dans le message) ; sans `roles`, les rôles à ajouter (`roles_example`, qui
nomme chaque tableau) une seule fois, pas dans chaque violation ; tout dans `details =
{code, exposure, violations: [{rule, table, op, role, field?, fix}], roles_example?}`, que la face REST rend dans l'enveloppe d'erreur
et la face MCP dans les données de l'erreur, à côté de `code` et `status`.

**Une app que personne d'autre n'atteint** (un brouillon privé de son auteur) n'est pas
bloquée : ses violations reviennent en UN avertissement EN TÊTE de `warnings` (« Not
exposed yet, but … », leur compte et leurs règles ; `op=validate` les détaille), avant
ceux du HTML. Restent aussi des
**avertissements**, jamais des refus (`a_surveiller`) : les tableaux dont le nom
ressemble à des comptes, profils, sessions, jetons, invitations ou clés, et les champs
secrets (`password`, `*_token`…), écrits par un rôle non administrateur — un nom ne dit
pas assez (« sessions » de formation, « accounts » d'un CRM) pour refuser.

Lecture des NOMS (alias, champs), pas du contenu. Aucune exception par org.

## Qui écrit une app

- **Toute org** depuis le 2026-11-04 : `create`, `update`, `patch`, `archive`,
  `unarchive`, `restore`, `file`, `unfile` ne demandent plus l'option `beta` (le refus
  403 `apps_beta_only` est retiré, `oto_apps` est sorti de `BETA_TOOLS`). Ce qui borne
  une app reste le manifeste, jugé contre la portée de l'AUTEUR et l'org de l'app, et
  les droits de chacun sur l'app (écriture pour la changer, lecture pour l'ouvrir).
- **REST : session interactive seule** (`allow_api_token=False` sur `/api/me/apps`
  et sur l'appel) : un jeton `oto_`, délégation d'agent hébergé comprise, est refusé
  en 403 `api_token_forbidden`. Un agent écrit une app par `oto_apps`, en MCP.

## Modifier une app sans ses tableaux

**Un éditeur d'une app la modifie même s'il n'a pas reçu ses tableaux.**

- Qui atteint tout ce que l'app déclare en devient l'auteur : ses droits bornent chaque
  lecteur (auteur ∩ lecteur).
- Qui ne l'atteint pas modifie le HTML, le titre, la vignette et la hauteur ; l'auteur
  reste celui d'avant. Il ne change pas ce que l'app ouvre : ses tableaux, ses champs,
  ses écritures (`set`, `add`), ses agents, le dépôt de fichiers (`files`) et ses rôles.
  Il ne publie ou ne restaure qu'une version qui déclare la même chose que la version en
  ligne. Il ne lit rien de plus par l'app.
- Tant que la version servie a été écrite par une autre personne que son auteur, chaque
  geste de l'app (écrire dans un tableau, lancer un agent, déposer un fichier) demande
  l'accord du lecteur, avec ce qui part affiché : le clic dans l'app ne suffit plus
  (§ Contrat de l'écran hôte, `confirm`). Le serveur l'EXIGE : sans `confirmed: true`,
  posé par l'hôte après sa confirmation, le geste est refusé (403
  `confirmation_required`). Une écriture de l'auteur lui-même (HTML, manifeste,
  publication) reprend la version à son nom. Une personne qui atteint tout et ne change
  que la carte (titre, vignette) en devient l'auteur, mais `edited_by` garde qui a écrit
  le code servi : l'accord reste exigé.
- L'auteur est prévenu par email quand une autre personne modifie son app.
- Chaque version gardée nomme son auteur (`author`) et qui l'a écrite (`edited_by`).
- Une app qui prête l'accès d'une personne (`op=act_as`) cesse de le prêter dès qu'une
  autre personne la modifie, même en gardant l'auteur.

## Une app ouverte — auteur ∩ lecteur (`me.app.call`)

Une app ouverte ne parle qu'à `POST /api/me/apps/{app_id}/call` (face REST seule, pas
d'outil MCP : un agent n'est jamais le lecteur d'une app). **Actions servies :**
`read_rows`, `read_aggregate` (lire), `write_cell`, `update_row`, `add_row`, `upsert_row`,
`remove_row`, `start_agent`, `start_recipe`, `upload_file` (gestes, avec consentement), `list_files`,
`agent_runs`, `run_result`, `me` — et `batch`, un lot de lectures (plus bas).

- **`me` : qui ouvre l'app** (`oto.me()`), pour une app qui le DÉCLARE (`me: true` au
  manifeste, rangé seulement quand il est vrai ; 403 `identity_not_declared` sinon) :
  `{id, email, name, role}` du LECTEUR LUI-MÊME — son identifiant, son adresse VÉRIFIÉE
  (celle que `$email` compare ; null sans le claim), son nom, son rôle d'app (celui
  qu'essaie un éditeur par `as_role` ; null pour qui modifie l'app ou une app sans
  rôle). Jamais un autre utilisateur, rien d'écrit ; une lecture sans consentement,
  hors d'un lot. L'app n'en tire aucun droit : le serveur juge chaque appel au lecteur.

- **Droits d'une app = droits de son auteur ∩ droits de son lecteur.** L'auteur est
  `updated_by` ; il est jugé par l'ownership SEUL (numéro du tableau), jamais par sa
  session. Le lecteur est jugé en exécutant POUR LUI les capacités existantes (lignes,
  agrégat). Auteur inconnu ou qui a perdu l'accès : 403 `app_author_unknown` /
  `app_author_lost_access` ; tableau sorti de l'org du projet depuis l'écriture :
  403 `table_outside_project_org`. Un lecteur sans accès propre au tableau (jugé
  avant le store, COMME le store : `ownership.can_access`, et pour lire la résolution du
  store dans l'org consultée, qui couvre les partages reçus par toutes les équipes de
  l'org pour son admin et l'org consultée par un superadmin) le lit si l'app le lui PRÊTE
  (§ ci-dessous), sinon 403 `app_author_not_lending`, dont le message dit pourquoi —
  l'écran hôte le montre tel quel (préfixe `app_author_`).
- **Borné au manifeste, côté serveur** : projection aux champs déclarés (plus `_id`,
  `_revision`, les dates), filtre / tri / regroupement / mesure sur ces champs seuls,
  recherche plein texte seulement sans liste de champs. `limit` et `offset` sont des
  entiers (sinon 400 `invalid_options`), `limit` ≤ 200.
- **Le filtre d'une app** (`options.filter`, `_clauses_de_l_app`) : un objet
  `{champ: valeur | {op: valeur, …}}` — chaque entrée en ET, une valeur nue est une
  égalité, un objet porte un OU PLUSIEURS opérateurs du store sur ce champ (`gte` et
  `lte` ensemble : un intervalle) — ou une LISTE de tels objets, en ET, où un élément
  `{"any": [filtre, …]}` est un groupe OU (chaque branche un objet ou une liste, 3
  niveaux au plus ; une branche vide est refusée, elle vaudrait pour toutes les lignes).
  Traduit au serveur en clauses du store (`filters`, la forme riche ; le groupe y est
  `{"any": [[clauses], …]}`, `db.query.ds_feuilles`), le périmètre de lignes du lecteur
  ajouté EN ET, en clauses à part : aucun groupe de l'app ne l'englobe. Chaque champ
  nommé, à toute profondeur, est un champ déclaré ou une date de la ligne. Un backend
  d'avant refusait la liste (400 `invalid_filter`) : l'écran hôte le traduit en « pas
  encore disponible ».
- **Le tri d'une app** (`options.order_by`, `_tri`) : un champ (et `order_dir`,
  `desc` par défaut), ou une LISTE de 1 à 5 clés — `"champ"`, `"-champ"` ou
  `{field, dir}` (`asc` par défaut) —, la première triant, les suivantes départageant
  (`page_rows(then_by=…)`, chacune triée par son type déclaré comme `order_by`, servie
  par le chemin historique de `datastore_list_rows`).
- **Les colonnes d'UNE lecture** (`read_rows`, `options.fields`, seule ou dans un `batch`) :
  une liste non vide de noms de colonnes ; les lignes ne portent alors qu'elles, plus
  `_id`, `_revision`, `_created_at`, `_updated_at`. Absent (ou `null`) : rien ne change,
  la lecture rend tout ce que le manifeste ouvre. Elle ne fait que RESSERRER : un champ
  que le manifeste (et le rôle du lecteur) n'ouvre pas est refusé comme au filtre et au
  tri (403 `undeclared_field`), une forme invalide — pas une liste, vide, un élément qui
  n'est pas une chaîne non vide, un nom qui contient `.` ou `[` (couche, chemin de liste) — est
  un 400 `invalid_fields`. Filtre, tri et périmètre
  de lignes portent sur la ligne entière : un champ déclaré absent de `fields` y sert
  toujours, et la règle de `q` (tableau déclaré sans liste de champs) ne bouge pas. La
  projection descend jusqu'à PostgreSQL (`page_rows(fields=…)`, `cles_data`) : une
  colonne lourde qu'un écran n'affiche pas ne quitte pas la base. Tableau déclaré sans
  liste de champs : un nom qui n'est celui d'aucune colonne n'est pas refusé, il est
  absent des lignes.
- **`read_rows` : un total BORNÉ** (`page_rows(total_max=…)`) — une app pagine en boucle,
  et chaque page recomptait tout le jeu (avec `q`, le compte coûte autant que de lignes
  trouvées). Borne : `max(TOTAL_MAX_APP, offset + limit + 1)` (5 000 ;
  `TOTAL_MAX_APP_RECHERCHE`, 1 000, avec `q`). Elle glisse avec la page : un lecteur
  séquentiel (`offset >= total`) va jusqu'au bout ; au-delà, `total` vaut la borne et
  `total_capped: true` le dit (aussi dans chaque lecture d'un `batch`). Le compte exact
  reste servi par `read_aggregate` (`count_rows`).
- **Route lourde** (`api/routes_lourdes.py`) : 240/min par jeton, 8 en parallèle — une
  app laissée ouverte relit ses tableaux en fond. L'appel relit le manifeste sans le
  HTML (`db.apps.get_for_call`).
- **Une lecture = UN emprunt au pool** : `read_rows` et `read_aggregate` tiennent leur
  chemin dans `db.reuse_connection()` (17 emprunts mesurés avant, ~3 allers-retours
  chacun, pour une app qui ouvre son écran par huit à quinze lectures), une question déjà
  posée dans l'appel n'y repart pas (`lecture_d_appel` sur le propriétaire et la ligne du
  tableau), et la projection aux champs déclarés DESCEND au store
  (`page_rows(fields=…)`) au lieu d'être faite après coup. Le chemin ne fait que lire —
  condition de la portée, gardée par `tests/test_apps_appel_une_connexion.py`. Les
  gestes restent hors de la portée : ils écrivent.
- **Un lot de lectures** (`action: "batch"`) : l'écran d'une app s'ouvre sur huit à
  quinze lectures, et chacune prenait une des 8 places de la route — pour tout le
  processus, tous lecteurs confondus (503 `route_busy` au-delà) — et rejouait
  l'authentification, l'appartenance, l'app, son partage et le jugement de son tableau.
  Corps : `{action: "batch", draft?, reads: [{id, action, table, options}]}`, au plus
  `MAX_LECTURES_PAR_LOT` (10) lectures, `action` ∈ `read_rows` | `read_aggregate`.
  Réponse : `{results: [...]}`, une par lecture, dans l'ordre, sous son `id` :
  `{id, ok: true, rows, total, total_capped}` ou `{id, ok: true, groups}` — ce qu'un appel seul aurait
  rendu —, ou `{id, ok: false, status, code, detail}` — le refus qu'un appel seul aurait
  rendu (`details` quand il en porte). Ce qui se juge UNE fois pour tout le lot : la
  forme du lot (400 `invalid_batch` : `reads` vide ou absent, une lecture sans `id` de 1 à
  64 caractères, deux `id` égaux, un champ d'appel à côté de `reads` ; 400
  `batch_too_large`), l'app, son partage et son brouillon (`_app_pour` : un refus là
  refuse tout le lot, comme il refuserait chaque appel). Chaque lecture est ensuite
  jugée par le MÊME code qu'un appel seul (`_lire`) — son tableau, son org, l'auteur, le
  lecteur, sans rien partager avec les autres lectures : un champ inconnu
  (`unknown_fields`), une forme invalide (`invalid_input`), un champ non déclaré, un
  auteur qui a perdu le tableau sont SA réponse, les autres lectures sont servies. Une
  lecture que la borne `statement_timeout` du pool coupe rend SA réponse
  `{ok: false, status: 503, code: "read_timeout"}` : l'emprunt est en autocommit, les
  suivantes restent servies. Un geste, ou toute action qui n'est
  pas une lecture (`list_files`, `file_url`, `agent_runs`, `run_result`), est refusé
  dans le lot (400 `batch_reads_only`) : un geste a son jeton et reste seul. Tout le
  lot tient UN emprunt au pool (`db.reuse_connection`), sur un chemin qui ne fait que
  lire. **Débit** : le lot prend une place de concurrence, mais chaque lecture coûte
  au débit par jeton ce que coûte un appel — la garde compte la requête, la capacité
  débite les lectures suivantes sur la même fenêtre (`routes_lourdes.debiter_en_plus`) ;
  si ce qui reste ne les couvre pas, le lot est refusé entier (429 `rate_limited`,
  `Retry-After`). Une erreur imprévue (ni refus nommé ni réponse) d'une lecture rend le
  lot entier en 500, comme elle rendrait son appel seul. ⚠️ Un lot tient sa place et sa
  connexion le temps de toutes ses lectures, l'une après l'autre : dix lectures lentes
  la tiennent dix fois plus longtemps qu'une. Gardé par
  `tests/test_apps_appel_lot.py`.
- **Des comptes réunis dans un lot** (`capabilities/apps_fusion.py`) : un écran qui compte
  six colonnes d'un tableau (« par état », « par pays »…) relisait le tableau six fois. Les
  `read_aggregate` d'un lot qui lisent les MÊMES lignes partagent une requête : même
  tableau (son numéro, quel que soit l'alias), même identité de lecture (lecteur ou
  prêteur, org, accès par l'app), mêmes filtres tels que PostgreSQL les reçoit — le
  périmètre de lignes en est —, regroupement par une colonne simple, et seulement `count`
  ou `count_rows` sans champ. Tout le reste (une somme, une liste, une couche, un compte
  sans `group_by`, un filtre écrit autrement) se lit seul. Chaque lecture est jugée AVANT,
  par `_lire`, comme un appel seul : rien n'est partagé que la lecture des lignes, et la
  réponse, l'ordre, la limite de 1 000 groupes, le débit et le journal sont les mêmes.
  ⚠️ Coupée par `statement_timeout`, la requête réunie rend `read_timeout` à TOUTES ses
  lectures, sans rien relancer ; une panne du serveur remonte ; un défaut de la requête
  réunie est journalisé en erreur et chaque lecture est refaite seule. Interrupteur :
  `OTO_APPS_LOT_SANS_FUSION` (`1`, `true`, `yes`, `on` = chaque compte relit son tableau, comme avant ;
  absente = réunis ; illisible = refus au démarrage). Gardé par `tests/test_apps_fusion.py`.
- **Journal** : l'appel est tracé comme toute requête REST (`tool_calls`, `kind=rest`),
  mais la route y est réduite (`/api/me/apps/:id/call`) : le numéro de l'app et le
  tableau lu n'y sont pas. Qui a lu quel tableau par quelle app se lit dans le **journal
  des lectures** (§ suivant).


**La clé métier ne se choisit pas d'un périmètre** (`apps_appel._cle_hors_perimetre`) :
unique sur TOUT le tableau, le refus d'une clé déjà portée (« existe déjà ») dirait à un
partenaire qu'une ligne hors de son périmètre la porte. Un lecteur au périmètre de lignes
ne peut donc ni ajouter une ligne qui porte la colonne clé, ni la réécrire (403
`row_scope_key`) — sauf si son périmètre IMPOSE cette colonne. Jugé à chaque geste sur le
schéma VIVANT (une clé déclarée après le manifeste compte), sans regarder les données :
clé libre ou prise, le même refus. Ajouter SANS la clé reste permis (la ligne naît sans
clé, non rapprochable) ; un partenaire ne peut plus enregistrer une ligne par une clé
qu'il tape. À l'écriture du manifeste, un rôle à `rows` qui ajoute ou pose la clé est
refusé. Et le 409 `business_key_exists` d'un ajout — qui nomme la ligne en place (`id`,
`details`) — devient 409 `row_conflict`, sans rien d'elle, pour un lecteur qui ne lirait
pas cette ligne par l'app : son rôle, son périmètre ou ses champs (la colonne clé) la lui
cachent (`apps_appel._ligne_en_place_lisible`, jugé comme `_lire`). Qui la lit par l'app
— l'auteur, un lecteur sans rôle ni périmètre qui la borne — garde `business_key_exists`
avec la ligne nommée : son app peut la désigner pour la modifier.

### Journal des lectures (`app_reads`)

Le gérant d'un tableau ouvert à un partenaire — par un partage ou À TRAVERS l'app
seulement (§ Accès par l'app) — doit pouvoir répondre à « qui a lu quoi ». Les gestes ont
leur journal (`app_consents`) ; les lectures ont celui-ci.

- **Des compteurs, pas une ligne par lecture.** Une app ouvre son écran par huit à quinze
  lectures et se rafraîchit ; la route en admet 240 par minute et par jeton. Une ligne
  par **(app, jour UTC, tableau, lecteur, accès)** : `row_reads` (lectures de lignes),
  `aggregate_reads` (agrégats), `rows_served` (lignes rendues), `first_at` / `last_at`.
  `access` dit par où le lecteur atteignait le tableau : `own` (son propre partage),
  `app` (l'accès par l'app seul, `Portee.servis`), `lent` (l'accès que l'app PRÊTE,
  `op=act_as`, `Portee.pretes`), `run` (un agent lancé depuis l'app, par l'accès par
  l'app). Avant la révision `20270102_1400_app_share_lends`, une lecture prêtée se notait
  `own` : ces lignes-là restent telles quelles, rien ne dit après coup lesquelles.
- **Écrit APRÈS l'appel, hors de son emprunt.** Le chemin de lecture reste lecture seule
  et à UN emprunt au pool (`tests/test_apps_appel_une_connexion.py`) : chaque lecture
  SERVIE — seule, ou chacune d'un lot — est notée en mémoire pendant l'appel, puis le
  handler de la route (`apps_appel._call_journalise`) écrit le tout en UNE requête
  (`db.apps.note_reads`, `INSERT … ON CONFLICT DO UPDATE`, sommée par tableau et accès),
  sur un second emprunt. Rien n'est tamponné entre deux appels : un processus qui
  tombe ne perd que l'appel en cours. Une écriture du journal qui échoue est
  journalisée (Sentry) et la lecture est servie quand même. Une lecture refusée, ou
  coupée par la borne de durée, n'a rien servi : elle n'est pas notée.
- **Les runs** : un agent lancé depuis l'app qui lit un tableau par l'accès de l'app
  (`_droit_du_run`) est noté au point où le store SERT le tableau (`par_l_app.servi`),
  sous l'app et le lanceur, `access = 'run'` : `row_reads` y compte les **ouvertures**
  du tableau (une résolution par le store, pas une page), `rows_served` reste 0 — le run
  lit par les outils de tableau, qui ne remontent pas leur compte. Une ouverture faite
  dans une portée de connexion partagée (lecture groupée, transaction d'écriture) n'est
  pas notée, et le dit (journal du processus).
- **Ce qui n'est PAS noté** : les lectures d'un run par son propre partage du tableau
  (c'est le journal d'appels, `tool_calls`, qui les porte), les fichiers (`list_files`,
  `file_url`) et les runs (`agent_runs`, `run_result`) lus par l'app, la lecture que fait
  le jugement d'un geste, et QUELLES lignes ont été servies : un ensemble d'identifiants
  borné serait faux dès qu'il déborde, et réécrirait la ligne chaude à chaque lecture.
  La fusion de deux comptes qui ont lu le même tableau le même jour par la même app
  garde les compteurs du survivant pour ce jour-là.
- **Qui le lit** (`oto_apps op=reads`, `days` ≤ 180, 30 par défaut ; session
  interactive, comme tout `oto_apps`) : qui **gouverne l'app** (propriétaire, admin,
  Manage) lit toutes ses lignes (`tables` : celles-là) ; qui gouverne un **tableau**
  seulement lit les lignes de ce tableau — par `app_id`, sans même pouvoir lire l'app,
  ou sans `app_id`, `tables` = des numéros de tableaux qu'il gouverne, toutes apps
  confondues. Ne gouverner ni l'app ni aucun de ses tableaux : 404 `unknown_app` (403 à
  qui lit l'app sans la gérer). Un nom de tableau que l'app ne déclare pas est refusé
  (400 `undeclared_table`), jamais ignoré ; qui ne gouverne pas l'app nomme ses tableaux
  par numéro. `app_title` n'est rendu qu'à qui lit l'app (sinon `null`). Au plus 2 000
  lignes, les plus récentes d'abord.
- **Rétention : 180 jours**, purgés par `oto-mcp maintenance app-reads` (timer
  quotidien, `all`), jamais au démarrage. L'effacement d'une app ou d'un tableau emporte
  ses lignes (`ON DELETE CASCADE`) ; une app ne se supprime pas hors l'effacement de son
  org (on l'archive).

### Une app qui prête l'accès de quelqu'un (`oto_apps op=act_as`)

**Le cas** : une app partagée à quelqu'un — un invité d'une autre org surtout, qu'un
partage en attente fait entrer par CETTE app et rien d'autre — qui n'a reçu aucun de
ses tableaux. Auteur ∩ lecteur : l'app s'ouvre, chaque lecture échoue. Partager les
tableaux un par un ouvre bien plus que l'app n'en montre (toutes les colonnes, sans
borne de temps). **Le prêt** : l'app montre ce qu'elle déclare avec les droits d'une
personne NOMMÉE, à qui elle est partagée, bornée par son manifeste — ce que cette
personne pouvait déjà faire en partageant les tableaux elle-même, réduit à ce que l'app
en montre.

- **Une personne nommée, qui se nomme elle-même** : `op=act_as enabled=true` pose
  `apps.acts_as` = l'appelant — on ne prête que ses propres droits, jamais « le dernier
  à avoir écrit l'app ». Il faut GOUVERNER l'app (propriétaire, gérant, admin), être
  membre de son org, et que l'org le permette (403 `act_as_off` sinon). `enabled=false`
  retire le prêt (qui gouverne l'app, ou la personne nommée) et le retient (ci-dessous).
  Un agent hébergé agit comme son propriétaire : l'autorisation se juge sur l'identité,
  pas sur le canal.
- **Un prêt vivant ne se remplace pas** : `enabled=true` par une AUTRE personne est
  refusé (409 `already_lent`) tant que la personne nommée peut prêter ET que son prêt vaut
  pour la version en ligne (`apps_pret.pret_vivant`). Suspendu, ou d'une personne sortie
  de l'org ou ne gérant plus l'app, il se remplace d'un geste explicite.
- **Pour le code que la personne nommée a approuvé** : prêter se fait sur la version
  qu'elle a LUE (`expected_rev`, qui couvre titre, manifeste, HTML et vignette).
  `acts_as_manifest` = l'empreinte du manifeste vivant à cet instant,
  `encode(sha256(convert_to(manifest::text, 'UTF8')), 'hex')` calculée par PostgreSQL
  (le texte d'un jsonb est canonique) et comparée par lui (`acts_as_current`) : une
  liste dit l'état d'un prêt sans lire ni manifeste ni HTML. **Toute écriture de l'état
  vivant par quelqu'un d'autre** — HTML (un patch compris), titre, vignette, manifeste,
  restauration, publication d'un brouillon — remet l'empreinte à NULL
  (`ecrire_sous_verrou`, le seul point d'écriture de l'état vivant) : le prêt est
  SUSPENDU, l'écriture le dit dans ses `warnings`, jusqu'à ce que la personne approuve
  la nouvelle version en prêtant à nouveau (`op=act_as enabled=true` contre la rev
  qu'elle a lue). Écrite par elle, l'empreinte la suit — si le prêt valait encore : sa
  propre écriture n'approuve pas ce qu'un autre a changé avant elle. **Sous un jeton
  d'API**, sa propre écriture suspend aussi le prêt quand le manifeste OUVRE DAVANTAGE
  (`db/app_elargi.py` : un tableau, un champ, une écriture de plus, des rôles changés),
  publication et restauration comprises ; la réponse le dit. Un brouillon
  écrit par un autre ne change rien tant qu'il n'est pas publié ; publié par la personne
  nommée, il est le sien (elle publie contre la rev du brouillon qu'elle a lu). Un
  aperçu de brouillon ne prête jamais.
- **Un réglage d'org, éteint par défaut** : `orgs.apps_act_as` (`oto_org_settings
  domain=apps_act_as`, REST `/api/orgs/{id}/apps-act-as`) — le choix d'un admin, sinon
  le défaut de l'instance `OTO_APPS_ACT_AS_DEFAULT` (éteint s'il n'est pas déclaré).
  Éteint, aucune app de l'org ne prête ; le réglage de chaque app reste, inerte.
- **Des champs bornés** : seul un tableau déclaré AVEC sa liste de champs se prête — un
  tableau déclaré sans liste (tout lire, la recherche plein texte) non. Les écritures
  restent celles du manifeste (`set` : champ et valeurs, `add` : colonnes).
- **La personne pourrait partager CE tableau** (`ownership.can_govern`) et en a le droit
  demandé : prêter, c'est partager ce que l'app en montre.
- **Jamais un agent** : un lancement reste au nom du lecteur, avec ses droits
  (`_agent`) — un invité ne fait pas agir les connexions, le forfait ou les clés d'un
  autre. Pas de plafond de lancements à tenir : il n'y en a aucun.

**Comment le store lit au nom de la personne** (`apps_appel._sous`) : un contexte neuf
(`ResolvedCtx(sub=prêteur)`) — jamais sa session — et l'org de l'APPEL épinglée sur
l'org de l'app (`session_org.set_call_org`) le temps du geste : sans elle,
`access.current_org(prêteur)` rendrait l'org que le LECTEUR consulte (l'org de
consultation REST n'est pas propre à un `sub`), où le prêteur n'est pas, et le tableau
ne se résoudrait pas. Le journal des révisions garde le lecteur (`geste`, le porteur de
la session) ; la réponse d'un geste prêté porte `through_app: true` — l'hôte ne propose
pas de l'annuler par les routes de tableau, qui le refuseraient au lecteur.

**Avec un rôle et un périmètre de lignes** : le prêt change QUI lit, jamais QUOI.
Le manifeste est resserré au rôle du lecteur avant tout (`_au_role`), et son périmètre
part au store en `filters` sous les droits prêtés comme sous les siens (`_lire`) ; la
ligne d'un `write_cell` se cherche dans le périmètre sous ces mêmes droits, et `add_row`
impose ses valeurs. L'ordre de `_table` : l'accès propre du lecteur, puis l'accès par
l'app, puis le prêt.

**Ce que voient les éditeurs** : `op=get` (et la réponse d'`op=act_as`) porte
`acts_as` = `{sub, email, at, current, tables: {alias: null | pourquoi pas}}` — le
jugement même de l'appel, tableau par tableau ; chaque carte d'`op=list` porte `lends`
= `{sub, email, current}` (l'écran Apps › Settings) ; un lecteur n'en voit rien — et
n'en paie pas le jugement : `_pret_vu` ne tourne que pour un éditeur, et ce qui ne
dépend pas du tableau (`_pret_de_l_app` : org, appartenance, gestion de l'app) se juge
une fois, pas une fois par tableau déclaré.

**Qui décide de qui voit** : la personne nommée prête SES droits, et le prêt suit
l'audience de l'app. Qui peut l'étendre (un autre gérant selon « Par qui », ci-dessous, le
partage par défaut de l'org, un transfert à l'org) le fait **sans suspendre le prêt** : il
sert aussi les lecteurs ajoutés après lui. Seule une
écriture de l'état vivant par un autre le suspend (ci-dessus). La personne nommée le
retire par `op=act_as enabled=false` ; le prêt tombe aussi quand elle ne gère plus
l'app. L'écran le dit à qui prête. Gardé par
`test_un_repartage_par_un_autre_gerant_ne_suspend_pas_le_pret`.

#### Partager prête les données (`capabilities/apps_pret.py`)

Un partage d'app réussi — `oto_resource` ou `oto_resource_v2` `op=share`, à une personne
(adresse sans compte comprise), une équipe ou une org, et le partage par défaut de l'org à
la création — prête l'accès de QUI PARTAGE, comme son `op=act_as enabled=true` l'aurait
fait et jamais plus que lui : l'écran, un agent et l'API ont le même résultat.

- **À qui** (`retenue`) : dans l'organisation de l'app, partager prête. HORS d'elle (une
  personne qui n'en est pas membre, une adresse sans compte, une autre org), rien sans
  `lend_data=true` dans l'appel : l'app est partagée, ses données non (`outside_org`).
  `lend_data=false` partage sans prêter partout (`not_asked`). Un partage VIVANT garde ce
  qu'il montrait quand on ne fait que changer son rôle ou son échéance.
- **Par qui** (`qui_manque`, jugé avant toute écriture, à l'identique pour un compte et pour
  une adresse sans compte). Étendre un prêt en place HORS de l'organisation : la personne
  qui prête, ou un gérant membre de l'organisation de l'app qui peut lui-même partager
  CHACUN des tableaux. Personne n'étend, à soi ou à un autre, dans l'organisation ou dehors,
  un prêt qu'il ne reçoit pas (`_recoit` : il possède l'app ou en tient un partage vivant
  fait avec ses données ; la gouverner ne suffit pas). Les autres partagent l'app SANS ses
  données : `recipient_reason: ask_lender`, et `ask` dit à qui s'adresser. Leur
  `lend_data=true` explicite est refusé (403 `cannot_extend_lending`), rien n'est partagé.
  Quand personne ne prête, `lend_data=true` demande de pouvoir prêter soi-même (gérer l'app,
  être membre de son organisation), et hors d'elle de le faire dans ce partage ou de pouvoir
  partager chaque tableau.
- **À l'inscription d'une adresse en attente**, le droit de qui a partagé est rejugé
  (`sans_a_l_inscription`) : s'il ne l'a plus, l'app arrive sans ses données. Les ajouter à
  une attente déjà posée la met au nom de qui les ajoute.
- **Le prêt ne sert que les partages qui le portent** (`resource_grants.app_sans_pret`,
  `apps_appel._table`) : posé par un partage, il ne sert que son destinataire ; ceux qui
  avaient l'app sans ses données restent sans elles. Posé par `op=act_as enabled=true`, il
  sert toute l'organisation et garde SANS les données ceux qui, hors d'elle, avaient l'app
  sans elles : `people_outside_without` dit combien (adresses en attente comprises), dans
  `op=get` comme dans la réponse ; les servir aussi est un choix explicite, `lend_to_all=true`.
  Exception, qui vient du modèle : les
  PROPRIÉTAIRES de l'app (les membres de l'org ou de l'équipe qui la possède) n'ont pas de
  partage à marquer, le prêt les sert toujours. `people` et `people_outside` disent combien
  de personnes lisent par lui, prêteur non compté.
- **Approuver une demande d'accès ne prête rien** : une app ne se demande pas
  (`capabilities/demandes_acces.py`, `resource_type`). Le jour où elle s'y ajoute,
  l'approbation passe `lend_data=false` sauf geste de qui approuve.
- **Un jeton `oto_` ne prête par aucune voie** : `act_as enabled=true` et
  `lend_data=true` sont refusés (403 `api_token_forbidden`), un partage ordinaire ou une
  création partagée par défaut partage sans prêter (`session_required`).
- **Quand** (`_juger`) : l'app déclare des tableaux ; personne ne prête, ou la personne
  nommée ne peut plus prêter ; le prêt n'a pas été coupé exprès ; et les gardes d'`act_as`
  (`empechement`) : lire et gouverner l'app, être membre de son org, une org qui le permet
  et n'est pas suspendue, le standard de sécurité quand l'instance l'exige.
- **Sur une version connue** : l'appelant passe `expected_rev` (la rev qu'il a lue), ou il
  a ÉCRIT la version en ligne (`a_ecrit`) — il en est à la fois l'écrivain (`edited_by`)
  et l'auteur (`updated_by`), et il en a envoyé le MANIFESTE (`manifest_by`). Les deux
  premiers seuls peuvent désigner qui n'a changé que le titre, ou retouché le HTML, d'une
  app dont un autre venait d'élargir le manifeste.
- **Qui a écrit quoi** (`db/app_ecrivains.py`, posé par le seul point d'écriture de l'état
  vivant) : `manifest_by` = qui a envoyé le manifeste en ligne (le renvoyer tel quel ne le
  reprend pas) ; `html_by` = qui a envoyé le HTML entier (`op=update`) et l'a seul
  retouché depuis — retoucher celui d'un autre (`patch`, ses fichiers) le laisse sans nom. Une publication reprend ceux du
  brouillon, une restauration ceux de la version gardée. Un nom ne se lit que si
  `writers_at` répond à `updated_at` : un code qui ignore ces colonnes le périme en
  écrivant. Pas su = pas l'appelant, sauf une app que son créateur est À COUP SÛR seul à
  avoir jamais écrite (`seul` : aucune révision d'un autre, aucune purgée, jamais publiée).
- **Un prêt impossible n'annule ni ne fait échouer le partage** : la réponse dit pourquoi.
- **Un prêt SUSPENDU n'est jamais renouvelé par un partage** tant que sa personne peut
  prêter : partager n'approuve pas ce qu'un autre a changé (`not_approved`).
- **La coupure se retient** : `op=act_as enabled=false` pose `apps.acts_as_off`, même si
  personne ne prêtait ; les partages suivants ne rallument rien (`turned_off`), seul un
  `enabled=true` explicite la lève.
- **Une seule transaction** : ce qui vit sur la ligne de l'app (version, écrivain,
  prêteur, coupure, propriétaire) est relu sous `SELECT … FOR UPDATE` par l'écriture même
  (`db.apps.set_acts_as`, `juge`) ; s'il a bougé depuis le jugement, on rejuge.
  `apps_verrou` ne suffit pas : il ne tient rien quand le standard n'est pas exigé.
- **Un transfert ne prête rien** ; il peut faire tomber le prêt (l'ancien propriétaire
  devient éditeur) et sa réponse le dit. L'inscription d'une adresse en attente non plus :
  le prêt date du partage.

**`data`**, rendu par le partage, le transfert, la création partagée par défaut,
`op=act_as` et `op=get` — aux ÉDITEURS de l'app, jamais dans une liste :
`{status, reason, lender: {sub, email, at, current} | null, tables_lent: [alias],
tables_hidden: [{table, reason}], can_fix, people, people_outside,
people_outside_without, recipient_lent, recipient_reason, ask}` (`apps_pret_contract.py`). Les
trois derniers disent, au partage, si le destinataire voit ces données, sinon pourquoi et à
qui le demander. Qui gouverne l'app
sans la lire reçoit `status` et `reason`, sans tableaux ni prêteur.

| `status` | |
|---|---|
| `shared` / `partial` / `hidden` | tous les tableaux déclarés sont prêtés / une partie / aucun |
| `none` | l'app ne déclare aucun tableau : rien n'est prêté |

| Raison | Portée | Quand |
|---|---|---|
| `org_off` | app | l'org ne permet pas le prêt (ou est suspendue) |
| `not_manager`, `not_member` | app | l'appelant, ou la personne nommée, ne gère pas l'app (ou ne la lit pas) / n'est pas membre de son org |
| `turned_off` | app | coupé exprès |
| `version_not_seen` | app | l'appelant n'a ni lu ni écrit la version en ligne, ou elle a changé pendant le partage |
| `security_standard` | app | le standard exigé refuse le prêt |
| `not_approved` | app | prêt suspendu par l'écriture d'un autre, ou personne n'a encore prêté |
| `outside_org`, `not_asked` | app, destinataire | destinataire hors de l'organisation sans `lend_data=true` / `lend_data=false`, ou partage fait sans |
| `session_required` | app, destinataire | partagée par un jeton |
| `ask_lender` | destinataire | quelqu'un prête, et l'appelant ne peut pas étendre ce prêt : `ask` dit à qui demander |
| `no_field_list` | tableau | déclaré sans liste de champs, même si un rôle en donne une |
| `cannot_share_table`, `cannot_read_table` | tableau | la personne nommée ne peut pas le partager / le lire. `cannot_share_table` au destinataire : personne ne prête, et l'appelant ne peut pas partager chaque tableau |

Une raison d'app vaut pour chaque tableau de `tables_hidden`. `can_fix` est vrai quand
`op=act_as enabled=true` par l'appelant, sur la version en ligne, serait accepté ET
montrerait au moins un tableau de plus. Gardé par `tests/test_apps_partage_prete_db.py` et
`tests/test_apps_partage_pret_en_place_db.py` ; qui étend un prêt, par
`tests/test_apps_partage_etendre_db.py`.

**Déploiement** (`20270102_1400_app_share_lends`) : la révision d'abord — le CHECK
d'`app_reads.access` admet `lent`, `acts_as_off` est nullable. Personne ne gagne d'accès au
tag : une app déjà partagée sans prêt le reste jusqu'au prochain partage ; un partage
d'avant garde ce qu'il montrait (`app_sans_pret` NULL). Tant qu'un code
d'avant sert encore, couper le prêt par lui ne retient pas la coupure.

**Avant un retour au code d'avant** : il ignore `app_sans_pret` et montrerait les données
prêtées à tous ceux qui ont l'app. Compter d'abord les apps qui prêtent et ont un partage
marqué, fait ou en attente :

```sql
WITH sans AS (
  SELECT resource_id, 1 AS faits, 0 AS attentes FROM resource_grants
   WHERE resource_type = 'app' AND app_sans_pret
     AND (expires_at IS NULL OR expires_at > now())
  UNION ALL
  SELECT resource_id, 0, 1 FROM org_invitations
   WHERE resource_kind = 'app' AND resource_sans_pret
     AND accepted_at IS NULL AND declined_at IS NULL AND expires_at > now())
SELECT COUNT(DISTINCT a.id) AS apps, COALESCE(SUM(s.faits), 0) AS partages,
       COALESCE(SUM(s.attentes), 0) AS en_attente
  FROM apps a JOIN sans s ON s.resource_id = a.id::text
 WHERE a.acts_as IS NOT NULL;
```

Si `apps` n'est pas nul, couper le prêt de ces apps AVANT le retour (`op=act_as
enabled=false`, ou l'équivalent en base : `acts_as`, `acts_as_manifest` et `acts_as_at` à
NULL, `acts_as_off` vrai) : plus personne n'y lit par l'app, rien d'autre ne change. Ne pas
redescendre la révision, qui perdrait les marques. Au retour du code à jour, qui prêtait
prête à nouveau (`op=act_as enabled=true`) : les marques posées avant valent encore. Un
partage fait, ou une attente honorée, pendant le retour n'en a pas : les relire avant de
prêter. Tant que ce code sert, ne rallumer aucun prêt sur une app qui a un partage marqué,
prêteur ou non (la même requête sans sa dernière ligne les compte).

#### Déploiement du prêt lui-même

Colonnes nullables (`20261207_1505_app_act_as`, fragment `PRET`),
ordre indifférent avec le code. Personne ne gagne d'accès au tag : il faut une org qui
le permet ET une personne qui prête. Gardé par `tests/test_apps_pret_db.py` (de bout en
bout, lecteur d'une autre org, chaque garde retirée tour à tour) et
`tests/test_apps_pret.py`.

### Écrire, ajouter, lancer, déposer — l'accord du lecteur, donné hors de l'app (`me.app.consent`, #1386)

**Use d'abord** : un geste exige Use, Edit ou Manage (`peut_cliquer`), jugé à
l'émission du consentement, à l'appel et au dépôt — après le refus du brouillon, pour
ne rien dire de son existence. View reçoit 403 `app_view_only`.

**Le clic dans l'app VAUT accord, jugé par l'hôte** (décision du 31/10/2026, qui remplace
celle du 29/10). Le serveur ne distingue pas un clic du lecteur d'un appel que l'app fait
seule : c'est l'écran hôte qui en juge, sur l'activation navigateur. Un geste qui écrit ou
lance (`write_cell`, `update_row`, `add_row`, `upsert_row`, `remove_row`, `start_agent`,
`start_recipe`, `upload_file`, `delete_file`) exige toujours un **jeton de
consentement**, que seul l'écran hôte obtient :

1. l'app DEMANDE le geste à l'écran hôte (`postMessage`) ;
2. l'hôte appelle `POST /api/me/apps/{app_id}/consent` avec le MÊME corps que l'appel ;
   le serveur juge le geste exactement comme l'appel le jugera (manifeste, auteur ∩
   lecteur, valeur déclarée, révision présente, plafonds…), puis rend `consent`
   (`secrets.token_urlsafe(32)`, stocké en SHA-256 dans `app_consents`), `expires_in`,
   `gestures` (toujours 1) et **`summary`**, construit par le serveur à partir des
   arguments jugés : `action`, `app_id`, `app_title`, `target` (tableau et ligne,
   agent, ou l'app), `content` (ce qui est ÉCRIT ou remis : `{set: {champ: valeur}}`,
   `{row: {colonne: valeur…}}`, `{remove: {row_id}}`, `{input, files: [{id, name, media_type, size}]}`,
   `{file: {name, media_type, size}}`) et `text`, les mêmes faits en une phrase ;
3. sur un clic récent dans l'app, l'hôte utilise le jeton aussitôt ; sinon il AFFICHE ce
   résumé dans son propre chrome et attend un clic de confirmation. Puis il exécute
   l'appel (`POST …/call` avec `consent`, ou le dépôt `POST …/files`) ;
4. le serveur rejuge, BRÛLE le jeton en une écriture (`UPDATE … WHERE used_at IS NULL
   AND expires_at > now() RETURNING id` : deux appels concurrents ne le brûlent pas deux
   fois ; `consent_invalid` s'il est brûlé, expiré, d'un autre lecteur ou d'autres
   arguments ; `consent_required` sans jeton), puis agit.

**Un jeton = un geste** (`GESTES_PAR_ACCORD = 1`) : app, lecteur, action et empreinte
des arguments, calculée au serveur aux deux bouts. Valable **deux minutes, une fois** (15 minutes pour un dépôt, plus bas).

**L'émission n'est servie qu'à l'hôte** — 403 `consent_from_host_only` sinon :

- face REST seule (pas d'outil MCP), session interactive (JWT) : ni jeton `oto_` —
  porté, émetteur ou délégation d'agent hébergé —, ni secret de worker ;
- `Origin` présente et déclarée par l'instance (`OTO_MCP_CORS_ORIGINS`) : une requête
  sans origine, d'une origine tierce, ou d'origine **`null`** — celle d'une app dans
  son cadre isolé (`sandbox` sans `allow-same-origin`) — est refusée. Une app dont la
  CSP s'ouvrirait (`connect-src`) n'obtiendrait donc toujours pas de jeton elle-même ;
- pas une requête de cadre (`Sec-Fetch-Dest: iframe`, `frame`, `embed`, `object`).

### Contrat de l'écran hôte

L'écran hôte est le front qui embarque l'app (hors de l'iframe). Pour chaque geste
qu'une app demande :

1. **Recevoir** la demande par `postMessage` depuis l'iframe de CETTE app (vérifier
   `event.source`), sans rien exécuter.
2. **Demander le jeton** : `POST /api/me/apps/{app_id}/consent`, même corps que l'appel,
   depuis le chrome de l'hôte (son origine déclarée, sa session). Un refus (403, 400,
   413…) se montre au lecteur et se rend à l'app ; aucun jeton n'existe.
3. **Juger le clic** : si la réponse porte `confirm: true` (la version servie a été écrite
   par une autre personne que son auteur, § Modifier une app sans ses tableaux ; ou une
   recette qui touche autre chose que le tableau de l'app, § Lancer une recette), le clic
   ne vaut jamais accord : passer à 4. Sinon, le geste vaut accord si le navigateur montre une activation
   (`navigator.userActivation.isActive`), si le chrome de l'hôte n'a pas été touché
   depuis 5 secondes, et sous 20 gestes en 5 secondes. Sans activation (minuteur,
   ouverture de l'app), le geste est refusé.
4. **Sinon, demander** : afficher `summary` dans le chrome de l'hôte, jamais dans
   l'iframe, et attendre un clic de confirmation dans ce chrome. **Annuler** : n'utiliser
   aucun jeton (il expire en deux minutes), rendre un refus à l'app.
5. **Exécuter** l'appel (ou le dépôt) avec `consent`. Le jeton ne quitte pas l'hôte.
   Après une confirmation dans son chrome (4), l'hôte ajoute `confirmed: true` (champ
   `confirmed=true` du multipart pour un dépôt) — jamais recopié du message de l'app.
   Le serveur l'exige dans les cas du `confirm: true` (3),
   jugé au moment de l'appel (une app réécrite entre le jeton et son usage compte) :
   sans lui, 403 `confirmation_required`, AVANT de brûler le jeton — l'hôte peut alors
   afficher le résumé et renvoyer le même jeton après l'accord.
6. L'hôte n'affiche rien après un geste : l'app dessine son propre retour (`oto:done`,
   `oto.undo`, `oto:undone`).

**Un lien vers l'extérieur** (`open-link`, sans serveur ni jeton : rien n'est écrit ; seulement
sur un hôte qui le gère, et que l'instance déclare, cf. « Liens vers l'extérieur ») :
recevoir le message depuis l'iframe de CETTE app ; ne garder qu'une adresse `http(s)`
sans partie utilisateur, normalisée (`new URL(…).href`, 4 000 caractères au plus) ;
l'ignorer sans activation (`navigator.userActivation.isActive`) ou si une question est
déjà ouverte ; afficher l'adresse **entière** dans le chrome de l'hôte ; sur confirmation
seulement, l'ouvrir dans un nouvel onglet (`noopener,noreferrer`). Voir « Liens vers
l'extérieur » plus bas.

**Ce que le serveur garantit** : l'app seule, dans son cadre isolé, n'obtient pas de
jeton (origine `null`, pas de réseau) ; un agent ou un script porteur de clé non plus ;
un jeton ne sert qu'une fois, deux minutes, au geste résumé — mêmes app, lecteur,
action, arguments ; le résumé décrit les arguments que le serveur a jugés et que l'appel
exécutera ; chaque geste est journalisé (`app_consents`) ; sur une version écrite par un
autre que son auteur, aucun geste ne passe sans `confirmed: true`.

**Ce qu'il ne peut pas garantir** : que le lecteur a voulu ce geste. Un clic dans une app
déclenche ce que son manifeste permet, en son nom, sans résumé affiché, y compris une
entrée remise à un agent. Le manifeste, auteur ∩ lecteur et le journal restent les bornes.
`confirmed` n'est pas une preuve : le serveur ne voit pas l'écran ; il sait seulement que
l'app, sans réseau ni jeton, ne l'envoie pas elle-même, et qu'un hôte qui le pose
s'engage à avoir montré le résumé.

- `write_cell` : un champ déclaré (`set`), à une valeur déclarée, avec la `_revision`
  montrée (sinon 400 `revision_required`) ; l'auteur doit pouvoir ÉCRIRE le tableau.
  Un champ déclaré `"text"` prend toute chaîne d'au plus `MAX_TEXTE_LIBRE` (2 000)
  caractères (sinon 400 `value_too_long`), le vide efface ; le format déclaré du champ
  (email, url…) reste jugé par l'écriture. Même jeton, même résumé (la valeur entière).
  Un champ déclaré d'un TYPE (`"number"`, `"boolean"`, `"date"`) ne s'écrit pas par
  `write_cell` (400 `typed_field`) : par `update_row`.
- `update_row` : PLUSIEURS champs d'une ligne montrée en une écriture (`values`), chacun
  déclaré dans `set` et jugé comme `write_cell` le juge — une valeur de la liste, un
  texte libre, ou une valeur JSON du type déclaré (`number` : un nombre fini, jamais un
  booléen ni un texte ; `boolean` ; `date` : `AAAA`, `AAAA-MM`, `AAAA-MM-JJ` ou un instant
  ISO ; `null` efface un champ typé — 400 `invalid_value` sinon). Même `_revision`
  montrée, même chemin (`me.datastore.update_row`), un jeton pour toute la ligne.
- `upsert_row` : la ligne dont la CLÉ MÉTIER du tableau (`schema.key`, lue sur le
  schéma vivant ; 400 `no_unique_key` sans elle) porte la valeur de `values` est
  modifiée, sinon une ligne est ajoutée. La clé doit être dans `add` et lisible par
  l'app ; chaque autre champ dans `add` ET dans `set`, sa valeur jugée par `set`. Pas
  de révision montrée : la ligne se cherche au serveur (une lecture de l'app, sous les
  droits de l'écriture, dans le périmètre), modifiée à la révision lue là (409 si elle
  change entre-temps), ajoutée sinon (409 neutre si la clé est prise hors de vue). Le
  résumé dit lequel des deux à l'émission ; la réponse porte `created`.
- `add_row` : colonnes déclarées (`add`) seules.
- `remove_row` : un tableau déclaré `remove: true`, une ligne avec la `_revision`
  montrée (sinon 400 `revision_required` ; changée depuis, 409 `revision_conflict`,
  rien n'est supprimé) ; l'auteur doit pouvoir ÉCRIRE le tableau. Le chemin des routes
  de tableau (`me.datastore.delete_row` : verrou, bail, journal) — la suppression est
  définitive, l'hôte demande donc toujours la confirmation du lecteur dans son chrome,
  même sur un clic.
- `start_agent` : un agent déclaré `run: true`, dans l'org du PROJET de l'app, au nom
  du LECTEUR (`runner_triggers.lancer_pour_une_app`) : c'est lui qui y consent, qui lit
  le résultat et dont les fichiers sont joints — alors qu'un `run_now` à la main tourne
  sous le propriétaire de l'agent. Mêmes gardes que `run_now` (accès en écriture du lecteur, abonnement, modèle, clé) ;
  l'auteur doit pouvoir écrire l'agent. L'entrée (`input: true`, ≤ 300 caractères)
  arrive au run comme donnée venue de l'app, après sa consigne. **Dédupliqué même
  avec une entrée** (409 `run_already_queued`), comme un `run_now` à la main.
- `start_recipe` : une recette déclarée (§ Lancer une recette), à sa version épinglée,
  avec les seuls `params` que le manifeste liste ; le résumé les montre entiers, ainsi
  que le tableau écrit (`target.table`, `target.table_id`), le tableau parcouru d'un
  `for_each` (`target.parent_table_id`), qui a publié la version (`target.published_by` :
  « adresse (nom) », le nom borné à 80 caractères sur une ligne), les outils que
  le run pourra appeler avec les comptes du lecteur (`content.tools`), les écritures que
  la recette-code déclare (`content.writes`), ses envois (`content.sending_tools`) et qu'elle
  consomme les crédits de l'org. Le jeton est lié à CES paramètres, à la version épinglée,
  au tableau et aux outils montrés : une app réécrite entre-temps le rend caduc (403
  `consent_invalid`).
- **Journal** : la ligne de `app_consents` reste une fois brûlée — qui, quelle app,
  quelle action, quand, le `geste_id` des révisions écrites
  (`datastore_row_revisions.geste_id`), le travail lancé (`job_id`). C'est là, pas
  dans `tool_calls` (route réduite), que se lit « cette écriture vient de l'app N ».

### Des fichiers pour les agents (`files: true`)

Une équipe dépose un PDF, un tableur, un document Word dans une app, et un agent le traite.

- **Déposer est un geste** : l'écran hôte demande un consentement
  (`POST …/consent`, `action=upload_file`, `file={name, size, media_type}`), affiche le
  résumé (nom, type, taille) et, sur confirmation, envoie le fichier en multipart à
  **`POST /api/me/apps/{app_id}/files`** (`file` + `consent`, route de nature
  `api/apps_files.py`, session interactive seule). Ce qui arrive doit répondre à ce qui
  a été annoncé (même nom, même taille, même type déclaré). Le corps est **borné avant
  d'être lu** : un `Content-Length` au-delà de 20 Mo (plus l'enveloppe multipart) est
  refusé 413 `content_too_large` sans rien lire, et la lecture en flux s'arrête au même
  plafond (`uploads.lire_multipart_borne`).
- **Le type se juge sur les octets** (`media_store.type_servi`) : ce qu'un agent sait
  LIRE — PDF, Word, Excel, texte, CSV, Markdown, JSON ; ni images ni PowerPoint (pas
  d'OCR, pas d'extracteur : décidé le 28/10/2026). 20 Mo au plus par fichier, **1 Go par
  lecteur et par app** (413 `app_storage_full`) et **5 Go par lecteur toutes apps
  confondues** (413 `viewer_storage_full`). Les plafonds sont tenus à l'INSERTION :
  compte et insertion dans une transaction, sous un verrou consultatif propre au
  lecteur (`db.apps.file_add`) — deux dépôts concurrents ne passent pas tous deux ; un
  fichier refusé là voit son objet retiré du stockage. Un fichier qui n'est pas ce qu'il dit,
  ou que le stockage neutraliserait (HTML, SVG, exécutable…), est refusé 415 `file_type`.
- Le jeton d'un dépôt vaut **15 minutes** (deux pour les autres gestes) : il se brûle
  quand les octets sont arrivés, et 20 Mo sur un lien lent dépassent deux minutes.
- **Rangé à part** : `app_files` (app, déposant, clé, nom, type, taille), octets sous
  `app-files/<app_id>/…` (clé propre à chaque dépôt). **Seul celui qui l'a déposé le
  lit**, et les runs qu'il lance — ils tournent en son nom. `list_files` (appel d'app)
  rend les siens.
- **Remis à un run** : `start_agent` prend `files` (5 au plus, de CETTE app, déposés par
  CE lecteur). Le run reçoit, après l'entrée de l'app, chaque fichier — nom, type,
  taille — et son TEXTE quand on sait l'extraire (PDF, Word, tableur, texte :
  `file_extract`), borné pour que tout tienne dans le `handoff` (20 000 caractères).
  Une URL signée n'y figure pas : un run peut attendre une place au-delà de son heure.
- **Rendu par l'agent** : `oto_apps op=put_file` (`app_id`, `name`, `content` texte ou
  `content_base64`, `media_type`) range un fichier RÉSULTAT dans l'app pour le lecteur au
  nom duquel le run tourne (`origin='agent'`, mêmes types, taille et plafond, pas de
  consentement : personne devant l'écran, et lui seul le lira ; une écriture pour la
  garde de lecture seule). Un CSV ou TSV rendu est **neutralisé** : une cellule qui
  commence par `=`, `+`, `-`, `@` (ou une tabulation, un retour) est préfixée d'une
  apostrophe, sauf un nombre signé (`-12,5`, `+33 6…`) — l'agent écrit souvent ce qu'il a
  lu ailleurs, et le lecteur ouvre le fichier dans un tableur. L'app le liste
  (`list_files`, `origin`) et le fait télécharger : action `file_url` → lien signé de
  5 minutes, `Content-Disposition: attachment`. Hors de la porte bêta des écritures :
  elle borne qui écrit une app, pas ce qu'un de ses lecteurs y range.
- **Lu en entier par l'agent** : `oto_apps op=read_file` (`app_id`, `file_id`, une
  lecture pour la garde de lecture seule) rend le
  fichier comme les pièces jointes Gmail ou Drive (`file_content.render_for_agent`) :
  texte d'un PDF ou tableur en CSV inline, plus un lien signé vers l'original.
  ⚠️ `oto_apps` est un outil bêta : l'agent doit l'avoir dans ses `tools`, sinon il
  n'a que le texte remis (borné) — `missing_tools` le dit à la pose.
- **Rétention : 30 jours** (décidé le 28/10/2026, comme les pièces jointes du copilote,
  oto-backend#1420) — `oto-mcp maintenance app-files`, dans le timer quotidien : l'objet
  du stockage d'abord, puis la ligne, 5 000 au plus par passage. Un run déjà lancé a
  reçu le texte ; un `read_file` après la purge rend `unknown_file`. **Supprimer l'app
  ne laisse pas d'orphelin** : `app_files.app_id` est `ON DELETE SET NULL` (révisions
  `20261030_1300_app_files`, `20261030_1400_app_files_origin`) — la ligne reste, sans
  app, invisible, et la purge suivante retire son objet puis la ligne sans attendre les
  30 jours. Même famille que `copilot/pieces.py` : à converger.

### Des fichiers sur une ligne (`tables.<t>.files: true`)

La GED d'un dossier : un mandat, une lettre de mission, une pièce justificative JOINTS à
la ligne d'un tableau, gardés tant que la ligne existe, ouverts à quiconque voit cette
ligne. À côté des fichiers d'app ci-dessus (au lecteur, 30 jours), jamais à leur place.

- **Le manifeste les déclare par tableau** : `tables: {dossiers: {table, fields, files:
  true}}` (absent ou `false` : rien). Un rôle qui écrit dans le tableau (`set`, `add` ou
  `remove`) joint et retire ; un rôle qui n'y écrit rien les LIT seulement. Le rôle peut
  dire le contraire : `roles.<r>.tables.<t>.files: true` lui ouvre l'écriture des fichiers
  à elle seule, `files: false` les lui ferme, lecture comprise. Jamais il ne les ajoute à
  un tableau qui n'en garde pas. Sans rôles, ou pour un éditeur de l'app : `files: true`
  du manifeste ouvre tout. Le `files` d'un rôle (sans tableau) ne vaut que pour les fichiers d'app.
- **Une écriture pour le standard de sécurité** (`apps_garde_fous.gestes`) : sur une app
  exposée, un tableau `files: true` demande des `roles`, et le rôle par défaut les lit
  sans en joindre (il n'écrit rien dans le tableau), ou borne ses lignes (`rows`).
- **Ce que la page en sait** : le manifeste servi à un lecteur porte `attach: false` sur un
  tableau dont son rôle lit les fichiers sans les changer ; `list_files` d'une ligne rend
  `can_attach` et `can_delete`, jugés pour ce lecteur (rôle, partage Utiliser, droit
  d'écrire le tableau). Un geste tenté quand même : 403 `files_read_only`, dès la demande
  de consentement.
- **Ils appartiennent à la ligne** (`app_row_files` : tableau, ligne, app de provenance,
  déposant, clé, nom, type, taille ; octets sous `app-files/<app_id>/…`). Toute app qui
  déclare le tableau avec `files: true` montre les mêmes fichiers ; supprimer l'app de
  provenance ne les retire pas (`app_id ON DELETE SET NULL`). Le tableau ou l'app changent
  d'org et n'y sont plus ensemble : `app_id` se vide aussi, sans retour ; la clé garde son
  dossier d'origine. Aucun droit, aucun plafond, aucune purge ne lit `app_id`.
  L'org de rangement (`context_org_id`) d'un tableau ou d'une app passés à une autre org
  s'oublie de même : l'org qui reçoit s'exporte, sans rien qui désigne l'ancienne.
- **Lire = voir la ligne** : `list_files` et `file_url` avec `table` + `row_id`. Jugé
  comme une lecture de l'app (`_table` : auteur, lecteur, accès par l'app, prêt) puis la
  ligne cherchée par la MÊME requête qu'une lecture (périmètre de lignes du lecteur +
  `_id`), toujours — une ligne absente et une ligne hors du périmètre rendent le même 404
  `row_not_found`. View suffit, aucun consentement. La liste dit `mine` (déposé par ce
  lecteur), jamais qui l'a déposé. Le lien : 5 minutes, `attachment`.
- **Écrire = pouvoir écrire la ligne** : `upload_file` avec `table` + `row_id` (le
  consentement les porte ; la route `POST …/files` reçoit `table` et `row_id` en
  parties du multipart) et `delete_file` (`table`, `row_id`, `file_id` — un geste, son
  jeton ne vaut que pour CE fichier). Use + consentement, comme `write_cell` ; le tableau
  en écriture pour le lecteur (ou l'accès par l'app, qui ouvre l'écriture dès que le
  tableau déclare `set`, `add` ou `files`, ou le prêt) ; et un rôle qui y joint (ci-dessus). Qui peut écrire la ligne retire
  n'importe lequel de ses fichiers, pas seulement les siens.
- **Mêmes types et même taille** que les fichiers d'app (20 Mo, jugés sur les octets).
  **Plafonds à l'org, pas au lecteur** : 200 fichiers par ligne (413 `row_files_full`),
  10 Go par tableau (413 `table_storage_full`), tenus à l'insertion sous un verrou
  consultatif du tableau (`db.apps.row_file_reserve`), AVANT d'écrire l'objet : un refus
  là n'écrit aucun octet. Les
  fichiers d'une ligne supprimée comptent dans les 10 Go jusqu'à leur purge.
- **Retirer, c'est retirer du stockage.** `delete_file` retire l'objet, toutes ses
  versions, puis la ligne ; un stockage qui refuse rend 503 `file_not_deleted` et le
  fichier reste joint, lisible, sa clé en base. Un dépôt réserve sa ligne avant d'écrire
  l'objet et la confirme après (`erase_after`) : coupé en route, il n'est servi à personne
  et la purge le retire après une heure. La clé d'un objet encore là n'est jamais perdue.
- **Il faut le droit de retirer** : la clé de stockage de l'instance doit pouvoir lister et
  supprimer les versions sous `app-files/`. Sans lui, joindre et lire marchent ; chaque
  `delete_file` échoue comme ci-dessus, et la purge compte ses refus (`refused`), une
  ligne d'erreur au journal du serveur par passage. `OTO_APPS_ROW_FILES_DELETE=0` ferme
  alors le geste d'avance : 403 `file_delete_unavailable` dès la demande de consentement,
  `can_delete: false` dans `list_files`.
- **La trace des retraits.** Chaque `delete_file` abouti laisse une ligne
  (`app_row_file_deletions`) : numéro du fichier, tableau, ligne, qui l'avait joint, qui l'a
  retiré, quand ; ni nom de fichier ni contenu, mais le nom de ces deux personnes. Lue par les seuls administrateurs de l'org
  (`GET /api/orgs/{id}/file-deletions`), sans compteur ni filtre par personne. Gardée
  **12 mois** depuis le retrait (`db.apps.SUPPRESSIONS_MOIS`), purgée par `app-row-files`. Un
  compte effacé y devient « compte supprimé », sans identifiant ; quitter l'org laisse le nom.
  Elle part avec l'org effacée et ne s'exporte pas. Un tableau **personnel** laisse la sienne
  à l'org où il est rangé : ses administrateurs la lisent. À une personne sans aucune org,
  aucune trace n'est écrite. Le consentement l'annonce (`summary.text`), sauf dans ce
  dernier cas : « This deletion is recorded under your name for 12 months. The
  organization's administrators can view it. » **L'écran hôte doit montrer cette phrase**
  avant l'accord. La trace **n'est pas complète** : supprimer une ligne ou un tableau entier
  fait partir ses fichiers sans trace.
- **Aucune rétention.** La purge des fichiers d'app (`app-files`, 30 jours) ne lit pas
  cette table. `oto-mcp maintenance app-row-files` (timer quotidien) marque `orphaned_at`
  sur un fichier dont la ligne — ou le tableau — n'existe plus, le démarque si la ligne
  revient (restauration), et ne retire l'objet puis la ligne qu'après **30 jours de
  grâce** (`APP_ROW_FILES_GRACE_JOURS`). Supprimer une ligne ne retire donc rien sur le
  coup ; une fusion de doublons rattache à la ligne gardée les fichiers des autres.
  Un `_id` de ligne est un uuid7 tiré par le serveur (`datastore/outils._new_id`) :
  aucune ligne neuve n'hérite des fichiers d'une ligne supprimée.
- **Hors phase 1** : un agent ne lit ni ne joint encore ces fichiers (`read_file`,
  `put_file`, `start_agent.files` restent ceux du lecteur).
- **Export, effacement, départ.** L'export d'un périmètre, l'effacement d'une org et la
  purge d'un tenant les prennent avec leur tableau, clé par clé, que l'app par laquelle ils
  sont arrivés existe encore ou non ; ceux d'un tableau supprimé restent à l'org où il
  vivait à sa suppression (`app_row_files.org_id`, qui suit un changement de propriétaire)
  jusqu'à la purge. Cédé hors d'un tenant, un tableau garde ses fichiers quand ce tenant est
  purgé (`docs/purge-de-tenant.md`). Le départ de qui a joint un fichier ne le retire pas : il
  est à la ligne. Son compte effacé, `uploaded_by` se vide : le fichier n'est plus « le sien »
  (`mine`) pour personne ; une fusion de comptes, elle, le suit.

### Ce que le cadre isolé laisse sortir

Le cadre de l'app n'appelle rien (`connect-src 'none'`, formulaires et navigations
fermés par le document-garde). Fermé en plus, avant toute ligne de l'auteur, parce
qu'aucune directive CSP ne le fait dans les trois moteurs (mesuré le 28/10/2026) :
WebRTC (constructeurs retirés — `webrtc 'block'` est ignoré, une requête STUN sortait),
le prefetch DNS, et `<link rel=preconnect>` (WebKit ouvrait une connexion). Restent,
par construction : les chemins de requête vers les CDN permis et Google Fonts (une
requête peut y porter des données, mais vers le CDN seul), et ce qu'un LECTEUR tape
dans un faux formulaire d'une app. Et une adresse que le lecteur a vue en entier et
choisi d'ouvrir (ci-dessous).

Pour une app écrite par son auteur, ces restes ne portent que ce que l'auteur atteint
déjà. **Ce n'est plus vrai pour une version écrite par un éditeur sans les tableaux**
(§ Modifier une app sans ses tableaux) : son code lit avec les droits auteur ∩ lecteur,
qu'il n'a pas. Les gestes (écrire, ajouter, lancer, déposer) lui sont fermés sans
l'accord explicite du lecteur, exigé par le serveur (`confirmed`). Les chemins de
requête vers les CDN et Google Fonts restent ouverts : une donnée lue peut y partir,
vers ces seuls services, sans que l'éditeur ait de moyen ordinaire de l'y relire. Ce
n'est pas une garantie : qui ne veut pas courir ce risque ne donne Edit qu'à des
personnes qui ont déjà les tableaux de l'app, et l'auteur est prévenu à chaque série
d'écritures d'un autre.

#### Liens vers l'extérieur (`oto.open`, 9/11/2026)

**Un choix d'instance.** Tous les hôtes ne gèrent pas `open-link` : sur un hôte qui ne
le gère pas, `oto.open` n'existe pas dans l'app. L'instance déclare donc que son hôte
le gère, par `OTO_APPS_LIENS_EXTERIEURS` (`1`, `true`, `yes`, `on` ; absente, vide ou
un non = non ; toute autre valeur refuse le démarrage). La description servie
d'`oto_apps` ne nomme `open(url)` que sur une instance qui le déclare
(`capabilities/apps.py`, `liens_exterieurs`) : sinon, un agent qui la suivrait écrirait
un appel qui lève. Ce n'est pas un repli : c'est ce que sait faire l'hôte de cette
instance.

Sur un hôte qui le gère, le cadre ne quitte toujours pas l'app : `window.open` et
`location.href = …` y restent sans effet (un `target="_blank"` sur un lien `https://`
est ignoré, le lien passe par la question ci-dessous). Un site hors de l'hôte s'ouvre
par l'hôte, après l'accord du lecteur :

- **Un lien `<a href="https://…">`** (de préférence) : le pont intercepte le clic, le
  remet à l'hôte, qui demande s'il faut ouvrir ce site extérieur en montrant l'adresse
  entière, puis l'ouvre dans un nouvel onglet (`noopener,noreferrer`) si le lecteur
  confirme. Un `target` sur le lien est ignoré. Un lien ni `http(s)` ni `#` (`mailto:`…)
  n'est pas pris : il fait quitter la page, le document-garde l'arrête et l'app se ferme
  — n'en pas mettre.
- **`oto.open(url)`**, depuis le gestionnaire d'un clic (un bouton) : la même question.
- **Règles** : `http(s)` seul ; une adresse avec une partie utilisateur
  (`https://site@autre.site/`) est refusée — le site y est `autre.site`, que le lecteur
  lirait mal ; seulement juste après un clic ou une touche du lecteur, jamais au
  chargement, sur un minuteur ni par un `a.click()` du script (`isTrusted`) ; une
  question à la fois. Une demande refusée ne rend rien à l'app.
- **Pourquoi l'accord** : une adresse peut porter des données. Le lecteur voit tout ce
  qui part ; une app garde ses adresses lisibles — pas de données tassées dans la
  requête (`?q=`) : un lecteur qui ne comprend pas une adresse ne l'ouvre pas.
- **Pages de l'app** : inchangé — `<a href="#/route">` ou `oto.go("/route")`.

#### Images : celles que la plateforme connaissait AVANT la lecture (`images_connues`)

Une image est une requête : un cadre qui charge n'importe quelle image (`img-src
https:`) laisse le script composer `<img src="https://hôte-de-l-auteur/?d=<lignes>">`
pendant la lecture. **La règle : une app montre toute image dont l'adresse était connue
avant d'être lue, et rien de ce qui est composé pendant.** Le cadre ne charge que notre
stockage média ; l'image y est une COPIE.

- **Tout le lot dort tant que l'instance ne pose pas `OTO_IMAGES_CONNUES_ENABLED=1`** :
  ni apprentissage (aucune écriture ne remplit le registre), ni copie. Déployer ne change
  rien.
- **Connue** = écrite côté serveur, à un moment qui ne dépend d'aucun lecteur
  (`oto_mcp/images_connues.py`) :
  - dans le HTML ou le manifeste ENREGISTRÉ d'une app (création, mise à jour, patch,
    restauration, publication, brouillon — `db/apps.apprendre_les_images`, au plus
    `MAX_PAR_APP` par écriture) : là où le navigateur charge une image (`src`,
    `srcset`, `poster`, `href` d'une `<image>` SVG, `url(…)` du CSS), telle quelle ;
    ailleurs (chaîne de script, manifeste) seulement si elle a l'air d'une image —
    jamais un `<a href>`, jamais un script ni une police ;
  - dans une ligne d'un tableau QU'UNE APP LIT (le manifeste, vivant ou brouillon,
    d'une app non archivée le déclare), une valeur qui a l'air d'une image (nom de
    colonne, extension, hôte d'un service d'images ; une cellule en couches par sa seule
    valeur ; au plus `MAX_PAR_LIGNE`) écrite par une source qui APPREND : `agent`,
    `api`, `upload`, `import`, et `system` seulement s'il rejoue un outil nommé
    (`ecriture_apprend`) — jamais la file de travail, les formules, la maintenance.
- **Rattachée aux orgs qui l'ont apprise** (`images_connues_orgs`) : l'org de l'app,
  l'org du tableau ; sans org, rien n'est appris. L'effacement d'une org retire ses
  rattachements ; une adresse qui n'en a plus est retirée, sa copie avec (toutes
  versions), par la boucle (`db/images_connues.balayer`).
- **Plafonnée** : `MAX_PAR_ORG` adresses rattachées par org (2 000), `MAX_TOTAL` au
  registre (50 000). Au-delà, une écriture n'apprend plus rien de neuf (journalisé) : un
  import massif d'une org ne remplit ni le stockage ni la file des autres.
- **Jamais par la session d'un lecteur** : `console` n'apprend pas. L'écran hôte d'une
  page écrit par elle hors de `me.app.call` — une page dans un document écrit par les
  routes de tableau, l'annulation d'un geste d'app aussi ; une page n'agit que par la
  session de son lecteur. Le prix : une adresse tapée à la main dans un tableau n'est
  pas apprise. En plus, tout `me.app.call` tient `images_connues.geste_d_app`. Et une
  valeur DÉJÀ dans la ligne n'est pas apprise par l'écriture suivante
  (`urls_des_lignes` compare à la ligne d'avant) : une formule, ou un agent qui réécrit
  la ligne autour d'une autre colonne, ne la rend pas connue.
- **Le registre** (`images_connues`, empreinte SHA-256 de la chaîne EXACTE, sans
  normalisation) est posé dans la transaction de l'écriture, sous un point de
  sauvegarde : son échec est journalisé, l'écriture reste faite.
- **La copie** : la boucle `images_connues` (`images_connues_worker.py`, `tiers=True`,
  éteinte tant que l'instance ne pose pas `OTO_IMAGES_CONNUES_ENABLED=1`) télécharge chaque adresse UNE fois par
  `tools/web._fetch_http` — la garde d'egress à chaque redirection, 3 Mo au plus, format
  lu sur les octets (png, jpeg, gif, webp ; jamais SVG) — et la dépose publique sous
  `app-images/<empreinte>` (`media_store.upload_image_connue`). Panne passagère
  (réseau, délai, 5xx, 429) ou imprévue : trois essais espacés ; le reste est `refusee`, définitif.
- ⚠️ **Rien n'est téléchargé à cause d'une lecture** — ni copie à la demande, ni
  rafraîchissement : l'auteur enregistrerait mille adresses et la page choisirait, à la
  lecture, lesquelles demander. Une adresse signée qui expire (photo LinkedIn) est copiée
  tant qu'elle vit, et la copie lui survit.
- **Le front** réécrit chaque adresse d'image externe de la page (`src`, `srcset`,
  `url()` du CSS, celles que le script pose) vers `<stockage>/app-images/<sha256>`, qu'il
  calcule lui-même : pas de route, pas de liste à demander. Non copiée = 404, image
  absente, rien ne sort.
- **Ce qui n'est pas fermé ici** : un agent lancé par l'app avec `input: true` reçoit
  ce que la page compose (le lecteur l'a vu et accepté) et peut le recopier dans une
  ligne ou le lire sur le web — ce chemin sort déjà sans image. Les HTML d'app
  enregistrés avant ce lot se reprennent (`oto-mcp maintenance images-connues-reprise`,
  `docs/commands.md`) ; les LIGNES écrites avant lui ne sont pas reprises. La copie vit
  sous une clé que l'adresse d'origine permet de calculer (`app-images/<sha256(url)>`,
  c'est ce qui laisse le front réécrire sans route) : qui connaît l'adresse retrouve la
  copie, tant qu'une org la rattache.

### Suivre les runs

- `agent_runs` : les derniers runs d'un agent déclaré que l'auteur et le lecteur voient
  tous deux — statut, dates. L'erreur (`error`, le `last_error` du travail) et ce que
  l'agent a conclu (`outcome`, `note`) seulement pour les runs que le LECTEUR a lancés
  (`mine`) : l'erreur du run d'un autre peut citer ses données.
- `run_result` : un run que le lecteur a lancé, d'un agent ou d'une recette déclarés ;
  sinon 404 `unknown_run`. Pour un run de recette, une fois fini, `result` : le reçu
  BORNÉ (`_recu_servi`) — `outcome`, `ok`, `done`, `stopped`, `error` (1 000 caractères),
  ce que la recette a rendu (`result`, ≤ 4 000 caractères ; `result_truncated` s'il en manque une part) et
  ses comptes (`calls`, `units`, `pages`, `rows_built`, `writes` en NOMBRE…) ; jamais
  son journal. Dans la file des travaux de l'org (`runner.jobs`), les paramètres, le reçu
  et l'erreur d'un tel run ne se lisent que par qui l'a lancé et les admins de l'org.

### Lancer une recette (`recipes`, `start_recipe`)

Un bouton « générer les brouillons », « recalculer », « exporter » joue une recette
PUBLIÉE de l'org (`docs/recettes.md`) — sans modèle, donc sans le coût d'un agent.

**Un réglage d'instance, FERMÉ par défaut** : `OTO_APPS_RECIPES`
(`capabilities/apps_recettes_ouvertes.py`). À n'ouvrir que si l'écran hôte affiche ce que
l'accord montre (outils, publieur, envois, tableau parcouru : `start_recipe` plus bas).

| valeur | ouvert à |
| --- | --- |
| absente, vide, `0` (`off`, `no`, `false`) | personne |
| `all` | toute l'instance |
| `42,57` | les apps qui vivent dans ces organisations, et elles seules |
| illisible, même en partie ; `1` seul (un oui, ou l'organisation n° 1 ?) | personne, avec une erreur au journal du serveur |

Fermé : `start_recipe` répond 403 `app_recipes_closed` au consentement ET à l'appel, avant
de brûler le jeton — un accord obtenu avant la fermeture ne sert plus ; `recipes` manque
au manifeste servi à un lecteur (`op=get`, `oto.manifest()`), l'app cache donc son bouton ;
un éditeur, lui, le reçoit entier, pour ne pas perdre sa déclaration en le réécrivant.
L'app s'écrit, et son auteur en est averti (`warnings`). La description d'`oto_apps` tait
`runRecipe` sur une instance fermée à tous ; elle est lue au démarrage, le reste à chaque
appel. ⚠️ **Un travail déjà en file à la fermeture se termine** : fermer n'annule rien, et
son lanceur lit toujours son reçu (`run_result`).

Le manifeste déclare la recette :

```json
"recipes": {"brouillons": {"slug": "brouillons-factures", "version": 3,
                           "params": ["mois"], "table": "factures"}}
```

- **Jugé à l'écriture de l'app** (`apps_manifeste._recettes_de_l_auteur`) : une recette
  de l'org de l'app, publiée ; la version est **ÉPINGLÉE** (celle passée, sinon la
  publiée du moment) — tout membre peut publier une nouvelle version d'une recette-code,
  et elle ne tourne pas tant que l'app n'est pas réécrite. `params` : des paramètres que
  la recette déclare, dont chaque requis sans défaut ; les autres gardent leur défaut.
  `table` : le nom d'un tableau DU MANIFESTE, celui où le run écrit — exigé d'une recette
  déclarative, écrivable par l'auteur. L'auteur est membre de l'org. Une recette-code qui
  déclare `tables` (d'autres tableaux qu'elle écrit, `docs/recettes.md`) est refusée, à
  l'écriture de l'app comme à l'appel (409 `recipe_unavailable`) : l'app ne juge que le
  tableau qu'elle nomme.
  De même pour une recette qui déclare `data_create_datastore` : un travail d'app ne peut
  pas lier un tableau à un projet, elle est refusée avant le départ (409 `recipe_unavailable`).
  Une recette qui SUPPRIME des lignes (`data_delete_row`) exige `remove: true` sur son
  `table` — à l'écriture de l'app, puis pour le rôle de qui lance, sans périmètre de lignes
  (403 `recipe_not_open_to_role`) ; l'accord dit qu'elle en supprime, sans corbeille.
- **Les rôles** la resserrent : `roles.<r>.recipes: [noms]` (absent = celles qui
  n'écrivent rien que le rôle n'écrive, `[]` = aucune) ; `recipes` compte dans ce qui OUVRE (`apps._CE_QUI_OUVRE`). Une recette dont
  le `table` n'est pas ouvert au rôle ne lui est jamais servie ; la nommer dans
  `roles.<r>.recipes` est refusé à l'écriture. **Par défaut, une recette ne s'ouvre qu'au
  rôle qui écrit son `table`** (`set`, `add` ou `remove`, sous n'importe quel alias) sans
  périmètre de lignes (`rows`) dessus : elle écrit le tableau entier, hors de ce que
  l'app borne. Pour un rôle en lecture seule, la NOMMER dans `roles.<r>.recipes` l'ouvre
  — un tableau que seule la recette remplit se lit alors dans l'app et ne s'y modifie
  pas. Le partage du tableau reste jugé en plus : l'ouvrir au rôle ne donne aucun droit
  dessus. Non ouverte, la recette n'est pas dans le manifeste servi (`op=get`,
  `oto.manifest()`) : l'app cache son bouton en lisant `recipes`, et l'appel répond 400
  `undeclared_recipe`. Ce que le manifeste ne dit pas se juge à l'appel, 403
  `recipe_not_open_to_role` : le tableau parent d'un `for_each`, un périmètre posé sur un
  partage (`op=set_scope`). L'écriture de l'app avertit d'une recette qu'aucun rôle
  n'ouvre (`warnings`). **Une recette-code qui écrit chez un tiers (`writes`), même sans
  `table`, ne s'ouvre qu'au rôle qui la NOMME** : sinon elle n'est pas servie dans son
  manifeste (`op=get`), l'appel répond 403 `recipe_not_open_to_role`, et l'écriture de
  l'app avertit des rôles qui ne la reçoivent pas.
- **Le run est le LECTEUR** — le modèle d'identité de `start_agent` : un travail hébergé
  de la famille `recette` (la charge EXACTE de `_declencheur_recette.charge`, que la
  garde REST du jeton délégué compare), sans `trigger_id`, marqué `app_id` /
  `app_recipe` par le serveur. Ses droits sur le tableau, ses connexions ; rien de ce
  que l'app prête ou ouvre (`_par_l_app`, `act_as`) ne le suit, et le run n'hérite pas
  des lectures par l'app d'un run d'agent (`_droit_du_run` ne vaut que pour
  `start_agent`). D'où : lecteur et auteur **membres de l'org** (403
  `recipe_members_only` / `app_author_lost_access`) — un invité extérieur ne lance pas de
  recette —, le tableau écrivable par l'un ET l'autre **hors de l'app** (qui ne le tient
  que par elle, `grant_through_app`, est refusé avant de brûler son jeton), de même pour
  le tableau PARENT d'une recette à `for_each`, dont le run marque les lignes (jugé à
  l'écriture de l'app et à l'appel, nommé dans le résumé), un worker `recette` vivant (409
  `recipe_worker_unavailable`, jugé AVANT de brûler le jeton), un seul lancement de
  cette recette en vol par lecteur dans l'app (409 `run_already_queued`).
- **Ce que la recette touche** : ce que son exécutant peut toucher — ses lectures ne
  suivent ni la liste de champs ni le périmètre de lignes de l'app. ⚠️ Son rendu
  (`run_result`, `result`) peut donc montrer au lecteur des champs ou des lignes que
  l'app lui cache : n'y rendre que ce que chaque lecteur peut voir. Une recette-code
  n'écrit chez un tiers que ce qu'elle DÉCLARE (`writes`, `recipes/ecritures.py`), que le
  résumé montre. Une app ne déclare donc une recette que si tous ses lecteurs peuvent
  la jouer avec leurs propres droits.
- **Qui a publié la version** : celle qu'un administrateur ACTUEL de l'org a publiée se
  lance par tous ; celle d'un simple membre, par lui seul. Jugé pour le lecteur, au
  consentement et à l'appel : sinon 403 `recipe_version_not_approved`, qui nomme le
  publieur, et jamais une autre version à la place. L'écriture de l'app en avertit
  l'auteur (`warnings`). Pour ouvrir à tous la version d'un membre, un administrateur la
  publie lui-même (`oto_recipe op=publish slug=… version=…`) : le numéro ne change pas,
  l'app n'est pas à réécrire.
- **L'accord explicite** : `confirm: true` dès que la recette touche autre chose que le
  tableau de l'app (`content.reaches_beyond_app`) — un outil de connecteur, lecture
  comprise ; `data_rows`, dont le tableau ne se connaît qu'à l'exécution ; une écriture
  déclarée ; toute recette déclarative. Le run n'appelle que les outils montrés
  (`outils_du_travail`). Sans `confirmed: true`, 403 `confirmation_required`, le jeton
  reste bon. Qui a publié la version n'y change rien, le lecteur compris : l'app choisit
  les paramètres. Seule une recette-code qui ne fait qu'écrire le tableau de l'app part
  sur un clic, sauf app écrite par un autre que son auteur.
- **Crédits** : ceux de l'org, comme tout run de recette (les appels d'outils qu'elle
  fait).

## Révisions et conflits

`rev` est une ETag de contenu (titre, manifeste, HTML, vignette), comme celle des
pages. `update` et `patch` acceptent `expected_rev` et refusent en 409 `conflict` si l'app a changé.
Chaque mise à jour écrit d'abord l'état précédent dans `app_revisions` ; seules les
50 plus récentes révisions ORDINAIRES sont gardées (`db.apps.MAX_REVISIONS`, purge dans la
même transaction) — une version PUBLIÉE (`published_at`, voir plus bas) a sa propre borne,
`db.apps.MAX_PUBLISHED` (200), et la purge des ordinaires ne la touche jamais. **Puis un
budget en octets par app** (`db.apps.BUDGET_REVISIONS`, 100 Mo de HTML brut, versions
publiées COMPRISES) : au-delà, les plus anciennes tombent, de toute sorte, sauf les 10
ordinaires et les 20 publiées les plus récentes (`PLANCHER_ORDINAIRES`,
`PLANCHER_PUBLIEES`), gardées quel que soit leur poids. Compter ne bornait pas le poids
d'une app qui grandit (250 copies d'un million de caractères) ; une app à brouillon
n'écrit de révision qu'en publiant, d'où le plancher des publiées. La purge est
rétroactive : la première écriture d'une app au-delà du budget en retire l'excédent.
La taille se lit par `octet_length`, sans décompresser le HTML stocké. `restore`
remet une révision (en écrivant à son tour l'état courant), après avoir REJUGÉ son
manifeste : celui qui restaure en devient l'auteur (ou l'auteur reste, § Modifier une app
sans ses tableaux), et l'état restauré est une version
publiée (un retour en arrière délibéré, avec sa `note`). `restore to_draft=true` la met
au brouillon à la place, pour l'essayer avant de la publier (app à brouillon seulement). `op=revision` rend une
version ENTIÈRE (manifeste, HTML), aux éditeurs seuls — un HTML d'hier peut porter ce
qu'on en a retiré — pour la lire ou la comparer avant de la restaurer. Une révision dit
quand son état a été REMPLACÉ (`created_at`), pas quand il a été écrit.

## Rouvrir une app sans reprendre son HTML (`html_version`)

Le HTML d'une grosse app (plus d'un million de caractères) voyage dans le JSON d'`op=get`,
un POST que le navigateur ne met pas en cache : sans rien d'autre, il repart entier à
chaque ouverture. `op=get` rend donc `html_version`, l'empreinte (sha256) du HTML servi.
Un client qui garde ce HTML la renvoie à l'ouverture suivante (`html_version`, facultatif) :
si c'est encore ce qu'il recevrait, la réponse porte `html_unchanged: true` et un
**`html` vide** (le champ reste, pour un client qui le lit toujours). Tout le reste (manifeste, `access`, `can_edit`, `can_use`, `acts_as`, titre,
`rev`, brouillon) est relu et servi comme d'habitude. Sans le champ, la réponse porte le
HTML, comme avant ; une empreinte inconnue ou périmée aussi.

- **L'accès se juge à chaque ouverture, AVANT de comparer** : la comparaison est le
  dernier geste d'`op=get` (`apps_versions.sans_html_deja_tenu`), après l'accès à l'app,
  la suspension de l'org, le rôle, le refus du mode strict et le droit au brouillon. Un
  accès retiré rend le même 404 avec ou sans empreinte, jamais « inchangé ».
- **L'empreinte est celle du HTML SERVI, pas de la révision** : après le retrait des
  sections, et du brouillon quand c'est lui qu'on ouvre. Un changement de rôle qui change
  le HTML la change ; modifier une section qu'un lecteur ne voit pas ne la change PAS pour
  lui — n'y ajouter ni `rev`, ni rôle, ni rien qui vienne du HTML stocké : elle dirait
  alors qu'une section cachée existe. Découper une app en fichiers change son `rev`, pas
  son HTML : l'empreinte reste. Restaurer une version rend l'empreinte qu'elle avait.
- **Ce que ça n'épargne pas** : le HTML est encore lu en base, le `rev` se calcule dessus
  (`db.apps.app_rev`) et les sections s'y retirent. Mesuré en local, 1,2 million de
  caractères : lire et calculer le `rev`, 3,8 ms. S'en passer demande des empreintes
  stockées, donc une migration.
- **C'est au client de garder sa copie sûrement** : par compte, vidée à la déconnexion,
  montrée seulement une fois la réponse reçue.

## Brouillon et publication

Décidé le 12/11/2026 : une app peut passer par un **brouillon**, comme un dépôt passe par
une branche avant d'arriver sur sa branche principale (`db/app_versions.py`,
`capabilities/apps_versions.py`).

- **`drafts_enabled`** (`op=set_drafts enabled=…`, écriture sur l'app) : faux par défaut —
  une app d'avant reste publiée à chaque écriture. Vrai : `update` et `patch` écrivent
  le manifeste et le HTML au BROUILLON (`apps.draft_*`, sur la ligne de l'app : publier
  ne verrouille qu'une ligne), et la réponse le dit (`target: "draft"`). Le titre et la
  vignette — la carte, que la liste montre — restent écrits en direct. Couper le
  brouillon avec un brouillon en cours est refusé (409 `draft_pending`).
  Écrire un brouillon dans une app qui n'en a pas est refusé (409 `drafts_off`), jugé
  sous le verrou de la ligne : un brouillon posé à côté d'écritures vivantes vieillirait
  sous elles, et sa publication les déferait sans un mot.
- **Le brouillon a son ETag** (`draft_rev`, préfixé `d`) : `op=get draft=true` le sert
  (manifeste, HTML, `rev`) ; `update`/`patch` s'écrivent contre lui. Une écriture qui
  nomme la version PUBLIÉE alors qu'un brouillon existe est refusée (409
  `draft_exists`) : l'agent a lu une version et écrirait sur une autre. Un `patch` sans
  `expected_rev` s'applique au brouillon (ou, sans lui, à la version publiée dont il
  naît) et s'écrit contre le `rev` de ce qu'il a lu.
- **Qui le voit** : ses éditeurs seuls. `op=get` ne nomme le brouillon (`draft` :
  `rev`, auteur, date) qu'à qui peut modifier l'app ; `draft=true` refuse un lecteur
  du même 403 `draft_editors_only` qu'il y ait un brouillon ou non. Aucune carte de liste
  ne le porte.
- **L'auteur du brouillon** (`draft_by`) est, avec la règle d'une écriture de l'app, le
  dernier à l'avoir écrit s'il atteint ce que le manifeste du brouillon déclare ; sinon
  l'auteur d'avant reste (§ Modifier une app sans ses tableaux), `draft_edited_by` dit
  qui l'a écrit ; personne → 403 `would_break_app`.
- **L'aperçu** : `POST /api/me/apps/{id}/call` et `…/consent` avec `draft: true`, et le
  dépôt de fichier avec le champ `draft`, ouvrent le brouillon — jugé comme une app à
  part entière : SON manifeste, SON auteur ∩ le lecteur (éditeur). Un jeton émis pour
  l'aperçu ne se brûle pas sur l'app publiée (`draft` entre dans l'empreinte, absent
  quand il est faux : les jetons d'avant restent valides). L'aperçu n'est pas une
  préproduction : il lit et écrit les VRAIS tableaux et lance les vrais agents.
- **`op=publish`** (`expected_rev` = le `rev` du brouillon vu, obligatoire ; `note`
  facultative, 500 caractères) : le manifeste du brouillon est REJUGÉ contre qui publie,
  qui devient l'auteur de l'app (sinon l'auteur du brouillon le devient, s'il l'atteint
  encore) ; l'état remplacé part dans `app_revisions`, l'état
  publié porte `published_at` et `version_note`, le brouillon est vidé — une
  transaction, sous le verrou de la ligne. Un brouillon changé depuis l'aperçu est
  refusé (409 `draft_conflict`). `op=delete_draft` le jette.
- **L'agent intégré** demande l'accord de la personne avant `publish` et
  `delete_draft` (`copilot/classement._OP_DESTRUCTRICE`) ; `tools/effets.py` les classe
  `detruire`, `revision` `lire`.
- Une écriture DIRECTE du manifeste ou du HTML (app sans brouillon) fait perdre à l'état
  vivant sa marque de version publiée ; changer la carte la garde.

⚠️ **Base partagée** : tant que la prod tourne un code d'avant ce lot, elle écrit l'état
vivant en direct et purge les révisions sans voir les versions publiées — n'activer le
brouillon d'une app qu'une fois le tag en prod.

## Une app en plusieurs fichiers (`capabilities/apps_arbre.py`, `db/app_arbres.py`)

Décidé le 17/12/2026, phase 1. Une grosse app écrite par des agents bute sur le plafond
du HTML (`MAX_HTML`), et chaque écriture en gardait une copie ENTIÈRE dans
`app_revisions` : à un million de caractères, le budget de 100 Mo ne garde qu'une
centaine de versions, puis une vingtaine quand le plafond monte. Une app peut désormais
être un **arbre** : une liste ORDONNÉE de fichiers texte, stockés chez nous (pas de
dépôt), que le serveur assemble en UN HTML — celui que le cadre d'aujourd'hui sert. Rien
de neuf à l'ouverture : ni hébergement, ni module ES, ni chargement paresseux (phase 2).

- **Assemblage = concaténation, octet pour octet**, dans l'ordre de l'arbre. Aucun
  gabarit ni marqueur : un fichier est une TRANCHE du HTML (un `.js` peut porter le
  milieu d'un `<script>` ouvert par le fichier d'avant ; l'extension n'est qu'une
  indication). C'est ce qui rend `split` exact par construction — `split` puis
  assemblage rend le HTML de départ à l'octet près —, et ce qui permet de couper par
  onglet un script de plusieurs centaines de Ko. Les lignes se coupent sur `\n` seul
  (jamais `splitlines()`, qui coupe aussi sur `\r` et U+2028, présents dans du JS
  minifié).
- **Le HTML assemblé reste dans `apps.html` / `apps.draft_html`** : chaque crochet lit
  ce qu'il lisait — manifeste et avertissements, mode strict et retrait des sections
  par rôle, registre d'images, prêt (`act_as`), ouverture, aperçu du brouillon. Une app
  à sections découpée retire, rôle par rôle, exactement ce que retire sa jumelle d'un
  seul fichier (`tests/test_apps_arbre_db.py`). L'arbre dit seulement de quels fichiers
  ce HTML est fait (`apps.tree_id`, `apps.draft_tree_id`, `app_revisions.tree_id`).
  **Invariant tenu par la base** : un HTML écrit avec son arbre doit en être
  l'assemblage (sinon refus) ; un HTML écrit SANS arbre fait de l'app (ou du brouillon)
  une app d'un seul fichier.
- **Stockage dédupliqué** : un contenu de fichier est stocké une fois par app
  (`app_blobs`, clé = sha256), un arbre est la liste `(chemin, empreinte)`, immuable
  (`app_trees`, unique par empreinte). Une révision d'une app découpée garde son arbre
  et un `html` VIDE : une version qui ne change qu'un fichier ne coûte que ce fichier.
  `op=revision` la rend RÉASSEMBLÉE, avec la liste de ses fichiers. Ce que plus rien ne
  cite (vivant, brouillon, révision gardée) est ramassé sous le verrou de l'app, dans la
  transaction de l'écriture. `app_id` sans clé étrangère vers `apps` : lien logique,
  déclaré tel au classement de l'export (`Via("apps", fk=False)`).
- **Budget** : une révision découpée pèse les contenus qu'elle est la plus RÉCENTE à
  citer — ce que la base garde de plus pour elle —, pas sa taille assemblée : sinon une
  app découpée perdrait son historique aussi vite qu'avant pour des versions qui ne
  coûtent presque rien. Une révision d'un seul fichier pèse son HTML, comme avant.
- **`rev`** : pour une app découpée, l'empreinte de l'arbre entre dans le `rev` (et dans
  celui du brouillon) — renommer ou recouper ne change pas le HTML servi, mais change
  l'app. Sans arbre, le `rev` est celui d'avant, à l'octet près.
- **Gestes** (`oto_apps`, éditeurs seuls — un fichier porte ce que les sections
  retirent à un lecteur) : `files` (la liste, dans l'ordre, et la ligne de l'assemblé
  où chacun commence) ; `split` (`parts` = `[{path, from_line}]`, sinon une coupe
  avant et après chaque `<style>` / `<script>`) ; `join` (un seul fichier à nouveau) ;
  `put_source` (`path`, `content`, `after` / `before` pour un fichier neuf) ;
  `delete_source` ; `move_source` (`new_path` et/ou `after` / `before`) ; `source` et
  `patch` avec `path` (dans ce fichier seul). **Sans `path`, `source` et `patch` font ce
  qu'ils faisaient**, sur le HTML assemblé : le patch est jugé par les règles d'un HTML
  d'un seul tenant, puis chaque occurrence est rendue au fichier qui la porte ; un
  `find` à cheval sur deux fichiers est refusé (`invalid_edits`). `update html=` sur une
  app découpée est refusé (`multifile_app`). Chaque geste passe par le chemin d'un
  `patch` : brouillon s'il y en a un, `expected_rev` du texte LU, auteur, suspension du
  prêt, auteur prévenu. Les noms `put_file` / `read_file` / `files` du manifeste
  désignaient déjà les fichiers DÉPOSÉS par un lecteur : les fichiers source ont leurs
  propres ops (`*_source`).
- **Bornes** : `MAX_FICHIER` (500 000 caractères par fichier), `MAX_FICHIERS` (200), un
  chemin relatif simple (segments `[A-Za-z0-9_][A-Za-z0-9._-]*`, 6 au plus, 200
  caractères, une extension texte connue, unique sans tenir compte de la casse), et le
  HTML ASSEMBLÉ sous `MAX_HTML`.
- **Les apps d'un seul fichier ne changent pas** : `tree_id` NULL, même `rev`, mêmes
  révisions, mêmes réponses. `restore` d'une révision d'avant le découpage revient à un
  seul fichier (le chemin de retour arrière).

## Liste

`op=list` prend les `project_ids` dont lister les apps (au plus 200 — ceux que
l'écran tient déjà), juge l'accès à tous en une passe (`ownership.can_access_many`)
et rend des **cartes** : jamais le HTML, qui pèse des dizaines de Ko par app.
