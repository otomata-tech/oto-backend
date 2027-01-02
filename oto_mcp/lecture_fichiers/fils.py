"""Le programme du processus jetable : lit UN fichier, répond en JSON, sort.

Lancé par `processus.py`, jamais importé par le serveur. L'entrée standard porte la
demande (JSON, `argv[3]` octets) puis le fichier ; la sortie porte la réponse :
`{"valeur": …}`, `{"erreur": "<type>"}` ou `{"memoire": true}`. Jamais le message d'une
exception : il peut recracher des octets du document."""
from __future__ import annotations

import json
import os
import resource
import sys

_MEMOIRE = b'{"memoire": true}'


def _borner(memoire: int, duree_s: int) -> None:
    """Les limites du processus, posées avant d'ouvrir quoi que ce soit. Le temps de
    calcul double l'échéance du serveur : il vaut encore si le serveur disparaît. Sa limite
    dure vient une seconde après la souple, dont le signal (`SIGXCPU`) nomme la cause."""
    for borne, souple, dure in ((resource.RLIMIT_AS, memoire, memoire),
                                (resource.RLIMIT_CPU, duree_s + 1, duree_s + 2),
                                (resource.RLIMIT_CORE, 0, 0)):
        heritee = resource.getrlimit(borne)[1]
        if heritee != resource.RLIM_INFINITY:
            souple, dure = min(souple, heritee), min(dure, heritee)
        resource.setrlimit(borne, (souple, dure))
    # Si la MACHINE manque de mémoire, c'est ce processus que le noyau arrête, pas le
    # serveur.
    with open("/proc/self/oom_score_adj", "w") as f:
        f.write("1000")


def _texte(data: bytes, *, extension: str) -> dict:
    from dataclasses import asdict

    from oto_mcp.lecture_fichiers import lecteurs
    return asdict(lecteurs.LECTEURS[extension](data))


def _tableur(data: bytes, **options) -> dict:
    from dataclasses import asdict

    from oto_mcp.file_extract import SpreadsheetError
    from oto_mcp.lecture_fichiers import lecteurs
    try:
        return {"rendu": asdict(lecteurs.rendre_en_csv(data, **options))}
    except SpreadsheetError as e:
        return {"refus": [e.status, e.detail]}


def _images(data: bytes, **options) -> dict:
    from base64 import b64encode

    from oto_mcp.lecture_fichiers import images_de_page
    images, raison = images_de_page.jpeg_des_pages(data, **options)
    return {"images": images and [b64encode(i).decode() for i in images],
            "raison": raison}


OPERATIONS = {"texte": _texte, "tableur": _tableur, "images": _images}


def _repondre(taille_demande: int) -> bytes:
    demande = json.loads(os.read(0, taille_demande))
    with open(0, "rb", buffering=0, closefd=False) as f:
        data = f.readall()
    os.ftruncate(0, 0)      # la copie reçue est rendue avant que la lecture ne commence
    valeur = OPERATIONS[demande["operation"]](data, **demande["arguments"])
    return json.dumps({"valeur": valeur}, ensure_ascii=False).encode(
        "utf-8", "surrogatepass")


def main(memoire: int, duree_s: int, taille_demande: int) -> None:
    # Seule la réponse passe par la sortie : ce qu'une bibliothèque imprimerait part
    # avec les erreurs.
    sortie = os.dup(1)
    os.dup2(2, 1)
    _borner(memoire, duree_s)
    try:
        reponse = _repondre(taille_demande)
    except MemoryError:
        reponse = _MEMOIRE
    # noqa: SILENT — l'échec EST la réponse, nommé par son type
    except Exception as e:  # noqa: BLE001
        reponse = json.dumps({"erreur": type(e).__name__}).encode()
    with open(sortie, "wb", buffering=0) as f:
        reste = memoryview(reponse)
        while reste:
            reste = reste[f.write(reste):]
    os._exit(0)         # sans démonter les objets lus : le processus disparaît


if __name__ == "__main__":
    # `-I` n'ajoute aucun dossier au chemin : celui du paquet, et lui seul.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))
    main(*map(int, sys.argv[1:4]))
