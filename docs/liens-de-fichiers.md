---
title: Liens de fichiers — servis sous le domaine de l'instance
type: reference
description: >-
  Les liens de fichiers signés qu'oto rend (téléchargements, exports, pièces jointes,
  fichiers d'app, de transit et de projet, parties d'un gros dépôt) : URL présignées du
  stockage objet par défaut, ou, avec `OTO_MCP_FILES_BASE_URL`, liens de l'instance
  (`/api/files/<jeton>`) relayés en flux. Pourquoi (liste de sortie d'un bac à sable),
  ce que le jeton scelle, ce qui ne change pas, et la mise en service.
---

# Liens de fichiers — servis sous le domaine de l'instance

## Le problème

Chaque lien de fichier qu'oto rend à une personne ou à un agent — un export ou un
téléchargement Drive, une pièce jointe Gmail ou Outlook, l'original d'un PDF extrait, un
fichier d'app (`me.app.call action=file_url`), un dépôt de transit écoutable, l'URL de
téléchargement d'un fichier de projet, la pièce qu'un modèle va lire pour l'agent intégré,
la partie d'un gros dépôt — était une **URL présignée du stockage objet** : l'hôte
RÉGIONAL du fournisseur (style chemin ou hôte virtuel du seau), partagé par tous ses
clients.

Un client qui fait tourner son agent dans un bac à sable à **liste de sortie** devait donc
y ouvrir ce domaine-là — et avec lui, depuis le bac à sable, les seaux de tous les autres
clients du fournisseur. Il veut n'ouvrir que le domaine de l'instance.

## Ce que fait `OTO_MCP_FILES_BASE_URL`

Variable de réglage (`env_inventory`), absente par défaut. Posée, chaque lien signé
devient un lien de l'instance (`liens_fichiers.py`) :

| lien | avant | avec la variable |
| --- | --- | --- |
| lecture (`presign_get`, `upload_private`, et tout ce qui passe par eux) | URL présignée `get_object` | `GET <base>/api/files/<jeton>` |
| partie d'un gros dépôt (`presign_partie`, `GET /api/upload/large/<jeton>/part/<n>`) | URL présignée `upload_part` | `PUT <base>/api/files/part/<jeton>` |

Le **jeton** a la forme de ceux des uploads signés (`upload_tokens.sign/verify`,
HMAC-SHA256), mais il est signé d'une **sous-clé** propre aux liens, dérivée de
`OTO_MCP_OAUTH_STATE_SECRET` (`HMAC(secret, "file-link/v1")`) : un state OAuth, un jeton
d'upload ou de relais, signés du secret lui-même, ne l'ouvrent pas. Il est d'une famille à
lui (`typ="file_get"` / `"file_part"` : il ne s'ouvre jamais sur la route de l'autre) et
**scelle l'origine qui le sert** (`aud`, l'origine de `OTO_MCP_FILES_BASE_URL`), vérifiée à
la lecture : deux instances qui partageraient le secret n'ouvrent pas les liens l'une de
l'autre.
Il **scelle exactement les paramètres de la présignature qu'il remplace** — la clé, le type
servi (`ResponseContentType`) et la disposition (`ResponseContentDisposition`) pour une
lecture ; la clé, le dépôt, le numéro et la longueur pour une partie — et **expire à la
même seconde** qu'elle aurait expiré — au plus sept jours, la borne d'une présignature
SigV4 : au-delà (`OTO_MCP_S3_PRESIGN_EXPIRY` réglé plus haut), le lien n'est pas fabriqué
et l'appel lève. Le seau n'est pas scellé : c'est toujours celui de l'instance.

La **route** (`api/fichiers.py`, route de NATURE : aucun JWT, le jeton fait foi) refait
CETTE présignature pour soixante secondes et relaie la requête **en flux** (`httpx`
asynchrone : ni fil ni boucle tenus, aucun fichier en mémoire) :

- une lecture relaie `Range`, `If-Range`, `If-None-Match`, `If-Modified-Since` et rend la
  réponse du stockage — statut (200, 206, 304), longueur, plages, `ETag` —, sous
  `Cache-Control: private, no-store`, `Referrer-Policy: no-referrer` et
  `X-Content-Type-Options: nosniff` ; `HEAD` rend les mêmes en-têtes sans corps ;
- le **type et la disposition servis sont décidés par la route**, pas repris du stockage :
  seuls les types de la table de service des fichiers (image, PDF, audio, vidéo :
  `media_store.servi_en_ligne`) et les textes passifs (`text/plain`, `text/csv`) passent
  sous leur nom ; tout le reste — HTML, SVG, script, un objet écrit avant la neutralisation
  par `type_servi`, une présignature faite sans `content_type` — part en
  `application/octet-stream`, `Content-Disposition: attachment`. Toute lecture hors PDF
  porte `Content-Security-Policy: sandbox`. Un contenu fourni par un utilisateur ne
  s'exécute donc jamais sur l'origine des liens, même quand c'est celle de l'instance ;
- une partie exige un `Content-Length` (411 `length_required`) ÉGAL à la longueur scellée
  (400 `bad_part_size`, avant tout relais) — c'est la longueur que la signature du stockage
  porte —, puis la compte pendant le relais (413 `content_too_large`).

Refus, tous à l'enveloppe ordinaire (`{error, detail}`) : `403 invalid_or_expired_token`
(jeton illisible, falsifié, expiré ou d'une autre famille — le statut qu'aurait rendu le
stockage pour une signature expirée), `404 not_found` (objet absent), `416
range_not_satisfiable`, `502 storage_unavailable` / `storage_unreachable` /
`storage_refused`.

### Ce qu'un lien ne donne pas de plus

Le même objet, la même opération, la même échéance — et,
comme l'URL présignée, **réutilisable** jusqu'à elle (une lecture par plages, une
reprise, un lecteur vidéo en ont besoin). Il ne rejuge pas l'identité de qui l'a reçu :
l'URL présignée ne le faisait pas, et `presign_get` ne connaît pas l'appelant. Le payload
est signé, pas chiffré : il montre la clé et le nom de fichier, ce que l'URL présignée
montrait déjà dans son chemin et sa query.

### Aucune révocation

Comme l'URL présignée qu'il remplace, un lien est **porteur** et ne se révoque pas : collé
dans un chat, un mail ou un ticket, il s'ouvre par quiconque jusqu'à son échéance — une
heure par défaut (`OTO_MCP_S3_PRESIGN_EXPIRY`), cinq minutes pour un fichier d'app, dix
pour la pièce lue par l'agent intégré, une heure pour une partie. Les seuls moyens de le
couper avant sont de supprimer l'objet, ou de changer `OTO_MCP_OAUTH_STATE_SECRET` — ce
qui coupe TOUS les liens en cours d'un coup (et les states OAuth, les uploads signés, le
relais), faute d'identifiant de clé et donc de rotation douce.

### Le jeton ne s'écrit pas dans les journaux du processus

Le segment `{token}` de la route est masqué au journal d'appels (`tool_calls`), au
journal d'accès d'uvicorn (`journal_secrets.declare_routes`, dérivé de la table servie)
et dans l'adresse de requête d'un événement Sentry (`sentry_setup._redact_secret_path`,
même dérivation). Une panne du stockage APRÈS les en-têtes ne remonte pas en exception :
le corps s'arrête court (le client le voit à la longueur annoncée) et la panne se
journalise sans jeton.
L'adresse d'un lien passée en ARGUMENT d'un outil aussi : une URL présignée y était
neutralisée par sa query (`X-Amz-Signature`), un lien de l'instance porte son accès dans
son chemin — `journal_secrets.masquer_chemins` masque tout segment lié à un paramètre de
route secret, dans toute URL d'un texte journalisé. L'écho d'une source d'import
(`capabilities/uploads._public_url`) le masque de même. Le relais ne journalise que des
statuts.

Le **journal d'accès du proxy inverse** n'est pas couvert par le processus : un proxy qui
écrit l'URI entière écrit le jeton, valable jusqu'à son échéance. Son masquage fait partie
de la mise en service (étape 3).

## Sous un jeton qui ne fait que lire une org

`media_store._duree_admise` borne le lien là où il se signe : une heure au plus, et jamais
au-delà de l'échéance du jeton (`docs/jeton-lecture-organisation.md`).

## Ce qui ne change pas

- **Variable absente ou vide** : rien, octet pour octet — `media_store` présigne au même
  appel du même client (`tests/test_liens_fichiers.py` le vérifie sur le client). Seule
  exception, voulue : le masquage des chemins (arguments journalisés, adresse d'un
  événement Sentry) vaut pour TOUTE route à jeton dans le chemin, variable posée ou non —
  un lien `/api/upload/<jeton>` cité en argument s'écrivait en clair. Il ne retire que des
  secrets, rien de ce qui est rendu à un utilisateur ou à un agent.
- **Les uploads signés** (`oto_upload_url`, `PUT|POST /api/upload/<jeton>`) et le pilotage
  d'un gros dépôt (`/api/upload/large/<jeton>…`) étaient déjà servis sous
  `OTO_MCP_PUBLIC_URL`, l'hôte de l'instance : seules les PARTIES d'un gros dépôt allaient
  au stockage.
- **Les URL publiques** (avatars, logos d'org, images d'en-tête d'e-mail, documents rendus
  publics) ne sont pas des liens signés ; leur hôte se règle déjà par
  `OTO_MCP_S3_PUBLIC_BASE_URL` (un CDN, un domaine propre).
- **La lecture côté serveur** (extraction, imports, transit relu) lit le stockage
  directement, comme avant.
- **Les liens déjà rendus** gardent leur forme jusqu'à leur échéance : poser ou retirer la
  variable ne casse aucun lien en circulation (la route reste montée, un lien de
  l'instance déjà rendu reste lisible tant qu'il n'a pas expiré).

## Mise en service

1. **Choisir l'hôte — un hôte DÉDIÉ de préférence** (`https://fichiers.exemple.tld`, une
   origine seule, en `https`, sans identifiants ni chemin : la variable refuse le reste ;
   `http` n'est admis que pour `localhost`). La route ne sert sous leur type que les
   images, PDF, audio, vidéo et textes passifs, sous `Content-Security-Policy: sandbox`
   hors PDF, et tout le reste en téléchargement neutre : même sur l'origine de l'API, un
   contenu fourni par un utilisateur ne s'y exécute pas. L'hôte dédié ajoute une
   séparation de plus (un PDF, servi sans `sandbox`, reste hors de l'origine de l'API) et
   sépare le trafic de fichiers du trafic MCP au proxy (limites, journaux, plus tard un
   cache). `OTO_MCP_FILES_BASE_URL` = `OTO_MCP_PUBLIC_URL` marche aussi (un seul domaine à
   ouvrir côté client), au prix de ce partage d'origine.
2. **DNS et TLS** : l'hôte pointe sur ce service, derrière le même proxy inverse que
   l'API, avec son certificat.
3. **Proxy inverse** : accepter un corps de requête au moins égal à
   `OTO_MCP_LARGE_UPLOAD_PART_BYTES` (100 Mio par défaut) sur `PUT /api/files/part/*`, et
   ne pas couper une réponse longue (un fichier de plusieurs Go se lit en flux) ; ne pas
   mettre en cache (`private, no-store`). Dans le processus, la partie est une route
   d'upload pour la borne de corps (`borne_corps`, reconnue à son contrat : 110 Mio) —
   une taille de partie réglée au-delà demanderait de relever
   `OTO_BORNE_CORPS_UPLOAD_OCTETS` aussi. Sans jeton porté, les liens sont de la classe
   `anonyme` de la limite de débit (par adresse), comme l'upload signé.
   **Masquer le jeton au journal d'accès du proxy**, comme pour `/api/upload/` : le
   segment qui suit `/api/files/` et `/api/files/part/` ne doit pas s'y écrire (ou ne
   pas journaliser l'URI de ces chemins).
4. **Poser la variable** dans l'environnement de chaque rôle, puis redémarrer.
5. **Vérifier** : la `download_url` d'un fichier de projet (la liste des fichiers d'un
   projet) est sous la nouvelle base, et `curl -sI` sur ce lien répond 200.
6. **Côté client** : la liste de sortie du bac à sable n'a plus besoin que de l'hôte MCP et
   de l'hôte des fichiers.

Un hôte distinct de `OTO_MCP_PUBLIC_URL` n'a rien d'autre à déclarer : la route répond
elle-même au préflight CORS de la page d'upload de l'instance (origine de
`OTO_MCP_PUBLIC_URL`) et des origines déclarées (`OTO_MCP_CORS_ORIGINS`), et la CSP de la
page ouvre cette origine (`media_store.origines_de_depot`). La règle CORS du seau n'est
alors plus utilisée par les parties.

## Ce que ça coûte

Chaque octet servi par un lien traverse l'instance (entrée depuis le stockage, sortie
vers le client), là où l'URL présignée l'envoyait directement : bande passante et
connexions du service, et un gros fichier de projet (jusqu'à 10 Gio) passe par le même
chemin. Le relais ne tient ni mémoire ni fil par octet, mais il tient une connexion par
téléchargement en cours. L'alternative sans relais — présigner contre un domaine propre
configuré chez le fournisseur du stockage (CNAME, signature SigV4 calculée sur cet hôte,
certificat TLS côté fournisseur) — n'est pas offerte par tous les fournisseurs et laisse
le trafic hors de l'instance ; elle n'est pas faite ici.
