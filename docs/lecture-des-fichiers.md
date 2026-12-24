---
title: Lecture des fichiers reçus — un processus séparé
type: reference
description: >-
  Comment oto lit un PDF, un Word ou un Excel (pièces jointes, Drive, dépôts) : un
  processus jetable par lecture, ses bornes, les places, et ce que rend chaque échec.
---

# Lecture des fichiers reçus — un processus séparé

> **La règle** : un PDF, un `.docx` ou un `.xlsx` ne s'ouvre jamais dans le serveur. La
> porte est `oto_mcp/file_extract.py` (`extract`, `render_xlsx_csv`, `page_images`) ; elle
> lance un processus (`oto_mcp/lecture_fichiers/`) qui lit UN fichier et disparaît. Un
> texte brut (`txt`, `md`, `csv`, `json`…) se décode sur place, dans la limite du texte retenu.

## Les bornes

| borne | valeur | où |
|---|---|---|
| mémoire du processus | 512 Mo | `processus.MEMOIRE_MAX`, posée par le fils avant d'ouvrir le fichier |
| durée d'une lecture | 20 s | `processus.DUREE_MAX_S` |
| pages d'un PDF | plus de page neuve après 12 s : le texte déjà lu est rendu, « tronqué à la page N » | `lecteurs.DUREE_DES_PAGES_S` |
| fichier reçu | 150 Mo | `processus.ENTREE_MAX` |
| réponse | 16 Mo | `processus.SORTIE_MAX` |
| texte brut décodé | 8 Mo, soit 2 M de caractères ; au-delà, « tronqué » | `file_extract._TEXTE_LU` |
| feuilles nommées d'un classeur | 200, avec le total (`sheet_count`) | `file_extract.SHEET_NAMES_MAX` |
| lectures à la fois | 2 pour le serveur, 1 par compte | `places.SIMULTANEES` |
| attente d'une place | 10 s, 12 demandes au plus | `places.ATTENTE_S`, `places.FILE_MAX` |
| attente d'un compte | 4 demandes, la lecture en cours non comprise | `places.ATTENTES_PAR_COMPTE` |
| fichiers en mémoire | 256 Mo pour l'instance, 150 Mo par compte ; un fichier compte au moins 16 Mo | `memoire.TOTAL`, `memoire.PART_D_UN_COMPTE`, `memoire.PLANCHER` |
| attente de la mémoire | 10 s ; 12 fichiers au plus, 8 par compte | `memoire.ATTENTE_S`, `memoire.FILE_MAX`, `memoire.ATTENTES_PAR_COMPTE` |

Le **compte** est la personne pour qui on lit : `compte=` de la porte, `sub` de
`file_content`. La boucle de fond (`file_extract_worker.py`) lit au nom de qui a déposé le
fichier. Au-delà de sa limite, une demande est refusée tout de suite
(`busy`). Les comptes sont servis à tour de rôle : celui qui vient d'être servi repasse
derrière ceux qui attendent.

**Les fils.** L'attente occupe le fil de l'appelant. Du code asynchrone passe par
`lecture_fichiers/pool.dans_un_fil` (28 fils réservés, contexte de l'appel recopié), jamais
par `asyncio.to_thread`, dont le pool sert beaucoup d'autres outils. Le fichier y passe en
entier, du téléchargement au rendu : un appel annulé ne rend sa mémoire que quand son
téléchargement s'arrête. Un outil synchrone, une
route ou la boucle de fond s'exécutent dans le pool d'anyio (40 fils) : les fichiers tenus et
ceux qui attendent en prennent 28 au plus.

## La mémoire des fichiers en cours

> **La règle** : qui télécharge un fichier pour le rendre ouvre d'abord un bloc
> (`file_content.fichier_tenu`, ou `memoire.fichier` hors d'un outil). Le poids est retenu
> avant le téléchargement et rendu à la fin du bloc, dépôt de l'original compris, quoi
> qu'il arrive. Il n'est compté que là : une place (`places.py`) ne compte que des lectures.

| source | poids retenu avant de télécharger |
|---|---|
| Drive, SharePoint, app, boucle de fond, Outlook par nom | la taille annoncée, sinon le plafond de la source ; 25 Mo au moins pour un document SharePoint converti en PDF |
| export Drive, Zeendoc, CV, Outlook par identifiant | le plafond de la source |
| Slack | 150 Mo : son plafond de 100 Mo et sa copie en fin de téléchargement ; un seul se télécharge à la fois |
| Gmail | quatre fois la plus grosse pièce du message : elle arrive en base64 dans du JSON |
| Teams (images), Zoho Sign, PayFit, Silae | 25 Mo (`file_content.FICHIER_SANS_TAILLE`) : leur bibliothèque n'annonce pas la taille |

Le plafond de chaque source est dans `fichier_borne.py`, et la bibliothèque s'y arrête en
lisant ; au-delà, le refus dit la taille, la limite et quoi faire à la place.

Une fois le fichier là, le rendu ramène ce poids au poids réel. Pas assez de mémoire à temps :
même réponse qu'une place (« relance »), rien n'a été téléchargé.

Un fichier **déposé** dans une app est déjà en mémoire quand sa lecture commence. Il est
compté à ce moment-là (`memoire.fichier_present`), sans attendre : s'il ne tient pas, le dépôt
est refusé aussitôt, et son consentement reste valable. Tout appel à la lecture hors d'un bloc
suit cette règle ; la boucle de fond et les outils ouvrent un bloc avant de télécharger, et
attendent donc les mains vides.

Ne sont **pas** comptés : les fichiers qu'un outil ENVOIE (`file_source.resolve`), bornés un
par un (25 Mo par défaut) ; un dépôt dans une app, pendant sa réception et son rangement
(20 Mo au plus chacun).

**Le pire cas d'une instance**, au-delà de ce qu'elle occupe au repos : 256 Mo de fichiers,
deux processus de 512 Mo, deux réponses de 16 Mo, soit 1 312 Mo. S'y ajoute un instant la
copie que fait une bibliothèque en fin de téléchargement, une seule à la fois : 150 Mo au plus
(une pièce Outlook de cette taille), soit 1 462 Mo. La copie remise au processus
n'y ajoute rien : il la vide dès qu'il l'a lue, avant de commencer.

L'occupation est ainsi bornée dans les cas courants.

L'environnement du processus est vide, le fichier lui arrive par un descripteur en mémoire
(rien n'est écrit sur disque), et sa réponse est du JSON.

## Pendant une mise en ligne

L'ancienne instance finit ses requêtes à côté de la nouvelle, jusqu'à huit minutes, boucle de
fond comprise. Le déploiement écrit dans son arbre un témoin (`.oto-relevee`) dès que la
nouvelle est confirmée ; `releve.py` le regarde avant chaque téléchargement et chaque lecture.
L'instance relevée finit ce qui est commencé, puis répond « relance » : l'appel suivant va à
la nouvelle. Sa boucle de fond laisse ses fichiers en file, sans essai compté.

Le témoin est écrit APRÈS la vérification du trafic public : une bascule qui échoue ne le pose
que sur la couleur abandonnée. Il est retiré quand la couleur redémarre par le déploiement, et
sans effet s'il est plus ancien que le processus. Absent ou illisible, il ne bloque rien.

## Ce que rend un échec

| cas | statut | suite |
|---|---|---|
| une borne dépassée, un fichier qui fait tomber son lecteur | `unreadable` | définitif : la boucle de fond ne le retente pas ; un agent reçoit le lien vers l'original et la raison (`text_unavailable`) |
| pas de place à temps | `busy` | rien n'a été lu : erreur qui dit de relancer ; la boucle de fond laisse le fichier en file sans lui compter d'essai, et passe aux suivants avant d'y revenir ; un dépôt dans une app est refusé en 503 sans consommer le consentement |
| processus arrêté du dehors (mémoire de la machine ou du service), erreur sans nom | `failed` | reprenable, borné par `attempts` |

L'unité du service porte `OOMPolicy=continue`, avec ou sans plafond de mémoire
(`MemoryMax=`). Quand la mémoire manque, dans le service ou sur la machine entière, le noyau arrête alors le seul processus de lecture (il se désigne
lui-même, `oom_score_adj`), et le serveur continue. Avec le réglage par défaut de systemd
(`stop`), le service entier s'arrêterait.

Il n'y a **aucun repli** vers une lecture dans le serveur.

**Ce que ce processus protège** : le serveur, d'une panne (mémoire, durée, arrêt brutal du
lecteur). Il n'isole pas d'un code malveillant ; ce n'est pas son rôle.

## Ajouter un format

Un lecteur dans `lecteurs.py` (ses filets larges appellent `_laisser_passer_la_memoire`), son extension dans
`lecteurs.LECTEURS` et dans `file_extract._DOCUMENTS` : `tests/test_file_extract.py` tient
l'égalité, `tests/test_lecture_fichiers.py` refuse une bibliothèque de lecture importée
ailleurs.
