"""Les lectures SENSIBLES d'un connecteur (oto-backend#2029, `docs/lectures-sensibles.md`).

Un outil qui rend le contenu d'un dossier sensible (un dossier patient) est MARQUÉ
(`marque`) ; son appel est gardé et journalisé (`garde`) : réservé à un membre de
l'org de l'appel, appelé directement par une personne, et une ligne par patient servi est
écrite et validée AVANT que le contenu ne soit rendu. Le journal se lit par une route de
service (`capabilities/lectures_sensibles.py`) et se purge à la durée fixée par l'org.
"""
