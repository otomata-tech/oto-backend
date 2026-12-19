"""La clé métier DÉCLARÉE face à son index d'unicité : ce qui ne doit pas y entrer, et
ce qu'on dit quand l'index refuse malgré tout.

L'index unique `(ns_id, bkey)` est PARTIEL sur `bkey IS NOT NULL` (`db/cle_metier.py`) :
une clé ABSENTE n'y entre pas, mais une clé VIDE — `""`, et ce que `@empty` pose à la
création — y entre comme n'importe quelle valeur. Deux lignes « sans clé »
écrites ainsi portent donc la même valeur `""` pour l'index.

Mesuré par le signal feedback 994 : deux lignes `@empty` sur la clé déclarée, la seconde
tombait en `UniqueViolation` brute (500) — la recherche de convergence cherchait le mot
`"@empty"` là où la base porte `""`. Et le voisin, pire parce que muet : une clé `""` en
clair ne cherche rien, s'insère, heurte l'index, puis la convergence cherche `""`… et
TROUVE l'autre ligne sans clé — deux entités fusionnées en une, sans un mot.

La cause se ferme donc à l'ENTRÉE (`refuser_cle_metier_vide`) : une clé vide ne désigne
aucune entité, elle ne s'écrit pas. Le filet (`ligne_de_la_course_perdue`) reste pour la
seule violation qui subsiste — une vraie course — et vit ICI, une fois, pour l'écriture
unitaire comme pour le lot.
"""
from __future__ import annotations

from typing import Any, Optional

from .. import db
from . import schema as dsv2
from .columns import mots_resolus_a_la_creation


def refuser_cle_metier_vide(schema: Optional[dict], user_data: dict) -> None:
    """Refuse le geste qui écrit la clé métier DÉCLARÉE à vide — `""` ou `@empty`, nus
    ou en couche `valeur`. Une clé absente (ou `null`) passe : elle
    n'entre pas dans l'index, et la ligne naît non rapprochable, ce qui est DIT
    ailleurs (`off_non_rapprochables`).

    Jugée sur la valeur telle que la création la poserait (`mots_resolus_a_la_creation`,
    la MÊME résolution que l'écriture) : pas de seconde liste des mots qui vident."""
    key = (schema or {}).get("key")
    if not isinstance(key, str) or not key or user_data.get(key) is None:
        return
    posee = mots_resolus_a_la_creation(schema, {key: user_data[key]}).get(key)
    if posee is None or dsv2.unwrap(posee) != "":
        return
    raise ValueError(
        f"`{key}` is the business key of this table and this write sets it empty "
        f"({user_data[key]!r}): an empty business key designates no entity — all "
        f"\"keyless\" rows would carry the same one, and be confused. Nothing was "
        f"written. Write the real value of `{key}`; if it is unknown, leave the "
        f"column out (the row is created without a key, not matchable).")


def cle_reecrite(schema: Optional[dict], avant: dict, pose: dict) -> Optional[tuple[str, Any, Any]]:
    """`(clé, ancienne, nouvelle)` si un patch par identifiant RÉÉCRIT la clé métier
    déclarée d'une ligne qui en portait une, sinon None (#527).

    Ce qu'une réécriture n'est PAS : poser la clé d'une ligne qui n'en avait pas (la
    ligne « non rapprochable » qu'on répare), redire la même valeur, ou l'enrichir d'une
    provenance — une clé annotée est la MÊME identité qu'une clé nue (cf. `lots.py`).
    Comparé en texte : `551` et `"551"` désignent la même ligne pour l'index.

    ⚠️ Le geste est légitime quand il corrige un SIREN mal saisi à l'import, et
    silencieusement dévastateur quand il propage une faute de frappe : la ligne existe
    toujours, le compte ne bouge pas, mais plus rien ne la rapproche du fichier client.
    Celui qui décide (signaler ou refuser) est l'appelant, selon le cran du tableau."""
    key = (schema or {}).get("key")
    if not isinstance(key, str) or not key or key not in pose:
        return None
    ancienne = dsv2.unwrap(avant.get(key))
    nouvelle = dsv2.unwrap(pose[key])
    if ancienne in (None, "") or nouvelle is None or str(ancienne) == str(nouvelle):
        return None
    return key, ancienne, nouvelle


def ligne_de_la_course_perdue(ns_id: int, key: Optional[str], kv: Any,
                              violation: Exception) -> str:
    """La ligne qui a gagné la course sous l'index de clé métier (#109 ch.3), vers
    laquelle l'écriture perdante converge en fusion.

    Sans clé déclarée à chercher, la violation est inexpliquée : elle repart telle
    quelle, erreur franche. Avec une clé que la recherche ne retrouve pas, l'index a
    vu une ligne qui n'est plus là — refus NOMMÉ, jamais l'exception driver brute."""
    if not key or kv is None:
        raise violation
    gagnante = db.datastore_find_row_id_by_key(ns_id, key, kv)
    if gagnante is not None:
        return gagnante
    raise ValueError(
        f"another row took the business key `{key}`={kv!r} during this write, "
        f"then could no longer be found (deleted or modified in the meantime). Nothing was "
        f"written for this row: read the table again (data_rows) and replay it.") from None
