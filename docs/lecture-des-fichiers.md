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
| attente d'un compte | 4 demandes, 50 Mo de fichiers ensemble (la lecture en cours ne compte pas) | `places.ATTENTES_PAR_COMPTE`, `places.OCTETS_EN_ATTENTE_PAR_COMPTE` |

Le **compte** est la personne pour qui on lit : `compte=` de la porte, `sub` de
`file_content`. La boucle de fond (`file_extract_worker.py`) lit au nom de qui a déposé le
fichier. Au-delà de l'une de ses deux limites, une demande est refusée tout de suite
(`busy`). Les comptes sont servis à tour de rôle : celui qui vient d'être servi repasse
derrière ceux qui attendent. Un fichier de plus de 50 Mo se lit s'il n'a pas à attendre.

**Les fils.** L'attente occupe le fil de l'appelant. Du code asynchrone passe par
`lecture_fichiers/pool.dans_un_fil` (20 fils réservés, contexte de l'appel recopié), jamais
par `asyncio.to_thread`, dont le pool sert beaucoup d'autres outils. Un outil synchrone, une
route ou la boucle de fond s'exécutent dans le pool d'anyio (40 fils) : attentes et lectures
en prennent 14 au plus.

L'environnement du processus est vide, le fichier lui arrive par un descripteur en mémoire
(rien n'est écrit sur disque), et sa réponse est du JSON.

## Ce que rend un échec

| cas | statut | suite |
|---|---|---|
| une borne dépassée, un fichier qui fait tomber son lecteur | `unreadable` | définitif : la boucle de fond ne le retente pas ; un agent reçoit le lien vers l'original et la raison (`text_unavailable`) |
| pas de place à temps | `busy` | rien n'a été lu : erreur qui dit de relancer ; la boucle de fond laisse le fichier en file sans lui compter d'essai, et passe aux suivants avant d'y revenir ; un dépôt dans une app est refusé en 503 sans consommer le consentement |
| processus arrêté du dehors, erreur sans nom | `failed` | reprenable, borné par `attempts` |

Il n'y a **aucun repli** vers une lecture dans le serveur.

**Ce que ce processus protège** : le serveur, d'une panne (mémoire, durée, arrêt brutal du
lecteur). Il n'isole pas d'un code malveillant ; ce n'est pas son rôle.

## Ajouter un format

Un lecteur dans `lecteurs.py` (ses filets larges appellent `_laisser_passer_la_memoire`), son extension dans
`lecteurs.LECTEURS` et dans `file_extract._DOCUMENTS` : `tests/test_file_extract.py` tient
l'égalité, `tests/test_lecture_fichiers.py` refuse une bibliothèque de lecture importée
ailleurs.
