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
> texte brut (`txt`, `md`, `csv`, `json`…) se décode sur place.

## Les bornes

| borne | valeur | où |
|---|---|---|
| mémoire du processus | 512 Mo | `processus.MEMOIRE_MAX`, posée par le fils avant d'ouvrir le fichier |
| durée d'une lecture | 20 s | `processus.DUREE_MAX_S` |
| pages d'un PDF | plus de page neuve après 12 s : le texte déjà lu est rendu, « tronqué à la page N » | `lecteurs.DUREE_DES_PAGES_S` |
| fichier reçu | 150 Mo | `processus.ENTREE_MAX` |
| réponse | 16 Mo | `processus.SORTIE_MAX` |
| lectures à la fois | 2 pour le serveur, 1 par compte | `places.SIMULTANEES` |
| attente d'une place | 10 s, 12 demandes au plus, 1 par compte | `places.ATTENTE_S`, `places.FILE_MAX` |

Le **compte** est la personne pour qui on lit : `compte=` de la porte, `sub` de
`file_content`. La boucle de fond (`file_extract_worker.py`) lit au nom de qui a déposé le
fichier. Une troisième demande simultanée d'un même compte est refusée tout de suite
(`busy`), et la place suivante reste libre pour un autre.

L'environnement du processus est vide, le fichier lui arrive par un descripteur en mémoire
(rien n'est écrit sur disque), et sa réponse est du JSON.

## Ce que rend un échec

| cas | statut | suite |
|---|---|---|
| une borne dépassée, un fichier qui fait tomber son lecteur | `unreadable` | définitif : la boucle de fond ne le retente pas ; un agent reçoit le lien vers l'original et la raison (`text_unavailable`) |
| pas de place à temps | `busy` | rien n'a été lu : erreur qui dit de relancer ; la boucle de fond laisse le fichier en file sans lui compter d'essai, et passe aux suivants avant d'y revenir ; un dépôt dans une app est refusé en 503 sans consommer le consentement |
| processus arrêté du dehors, erreur sans nom | `failed` | reprenable, borné par `attempts` |

Il n'y a **aucun repli** vers une lecture dans le serveur.

## Ajouter un format

Un lecteur dans `lecteurs.py` (ses filets larges appellent `_laisser_passer_la_memoire`), son extension dans
`lecteurs.LECTEURS` et dans `file_extract._DOCUMENTS` : `tests/test_file_extract.py` tient
l'égalité, `tests/test_lecture_fichiers.py` refuse une bibliothèque de lecture importée
ailleurs.
