"""La lecture des fichiers reçus dans un processus séparé et jetable.

- `processus.py` : lance le fils, tient ses bornes, rend sa réponse ou nomme son échec ;
- `places.py` : combien de lectures à la fois, et combien de temps on attend la sienne ;
- `pool.py` : les fils des rendus appelés depuis du code asynchrone ;
- `fils.py` : le programme du fils — poser ses limites, lire, répondre, sortir ;
- `lecteurs.py`, `images_de_page.py` : les lecteurs, joués dans le fils seulement.

La porte est `oto_mcp/file_extract.py` : rien d'autre n'appelle un lecteur
(`docs/lecture-des-fichiers.md`)."""
