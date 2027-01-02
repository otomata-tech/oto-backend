"""Apps : QUI a écrit le manifeste en ligne, et de qui vient son HTML (`docs/apps.md`
§ Partager prête les données).

`apps.edited_by` dit la DERNIÈRE écriture, sans dire laquelle : retoucher le HTML d'une app
nomme aussi celle dont un autre venait d'élargir le manifeste. Deux noms à part :

- `manifest_by` : qui a envoyé le manifeste en ligne, ENTIER (une écriture qui le renvoie
  tel quel ne le reprend pas) — donc qui le connaît ;
- `html_by` : qui a envoyé le HTML en ligne, ENTIER, et l'a seul retouché depuis. Une
  RETOUCHE du code d'un autre (un `patch`, un geste sur ses fichiers) le laisse sans nom : il
  en reste de cet autre. L'appelant dit qu'il l'envoie entier (`html_entier`) ; sans rien
  dire, c'est une retouche.

NULL = pas su, et pas su ne vaut jamais le nom de l'appelant. **Un nom ne vaut que pour la
ligne qu'il a nommée** : `writers_at` est l'`updated_at` de cette écriture (`draft_at` pour
le brouillon). Un code qui ignore ces colonnes les laisse en place en écrivant l'app, à côté
d'une date qui ne répond plus : le nom ne se lit alors pas (`lus`).

Posés à la création et par `apps.ecrire_sous_verrou`, le seul point d'écriture de l'état
vivant ; par `app_versions.write_draft` pour le brouillon, que la publication reprend ; gardés
par chaque révision, que la restauration reprend.

NON aplati dans `db.*` : `db.app_ecrivains.<fn>`.
"""
from __future__ import annotations

from typing import Any, NamedTuple, Optional

from ._conn import _connect


class Noms(NamedTuple):
    manifest_by: Optional[str] = None
    html_by: Optional[str] = None


INCONNUS = Noms()


def lus(prefixe: str = "", quand: str = "updated_at") -> str:
    """Les deux noms, NULL s'ils ne répondent plus à la ligne. `prefixe` = `draft_`."""
    p = prefixe
    return ", ".join(f"CASE WHEN {p}writers_at = {quand} THEN {p}{c} END AS {p}{c}"
                     for c in Noms._fields)


LUS = lus()
LUS_DU_BROUILLON = lus("draft_", "draft_at")
POSES = "manifest_by = %s, html_by = %s, writers_at = NOW()"
POSES_AU_BROUILLON = "draft_manifest_by = %s, draft_html_by = %s, draft_writers_at = NOW()"


def de(row: dict, prefixe: str = "") -> Noms:
    return Noms(row.get(prefixe + "manifest_by"), row.get(prefixe + "html_by"))


# Rien n'a été purgé, et tout est d'une seule personne ? La purge retire les plus ANCIENNES
# révisions ordinaires : celle de l'état de naissance (son `saved_at` = la création, gardé à
# la seconde) encore là dit qu'aucune n'est partie. Elle laisse toujours des versions
# PUBLIÉES : aucune en base dit qu'il n'y en a jamais eu — publier met en ligne, au nom de
# qui publie, un brouillon qu'un autre a pu écrire.
_SEUL = """
SELECT a.created_by AS sub FROM apps a
WHERE a.id = %s AND a.updated_by = a.created_by
  AND COALESCE(a.edited_by, a.updated_by) = a.created_by AND a.published_at IS NULL
  AND (a.updated_at = a.created_at OR (
    EXISTS (SELECT 1 FROM app_revisions r WHERE r.app_id = a.id
            AND date_trunc('second', r.saved_at) = date_trunc('second', a.created_at))
    AND NOT EXISTS (SELECT 1 FROM app_revisions r WHERE r.app_id = a.id
                    AND (r.edited_by IS DISTINCT FROM a.created_by
                         OR r.author IS DISTINCT FROM a.created_by
                         OR r.published_at IS NOT NULL))))
"""


def seul(app_id: int, conn: Any = None) -> Optional[str]:
    """La personne qui a créé l'app, si elle est À COUP SÛR la seule à l'avoir jamais
    écrite ; None dès qu'un doute reste. Pour une ligne d'avant ces noms."""
    if conn is None:
        with _connect() as conn:
            return seul(app_id, conn)
    row = conn.execute(_SEUL, (int(app_id),)).fetchone()
    return row["sub"] if row else None


def _completer(n: Noms, row: dict, conn: Any = None) -> Noms:
    """Un nom absent est celui de `seul`, s'il y en a un. Lu une fois par `row`."""
    if n.manifest_by is not None and n.html_by is not None:
        return n
    if "_seul" not in row:
        row["_seul"] = seul(row["id"], conn)
    s = row["_seul"]
    return n if s is None else Noms(n.manifest_by or s, n.html_by or s)


def connus(row: dict, conn: Any = None) -> Noms:
    """Les noms de l'état vivant `row`."""
    return _completer(de(row), row, conn)


def d_une_revision(row: dict, revision: dict) -> Noms:
    """Ceux d'une version gardée de l'app `row`, qu'une restauration remet. Si une seule
    personne a jamais écrit l'app, une révision d'avant les colonnes est d'elle aussi."""
    return _completer(de(revision), row)


def apres(avant: Noms, base: dict, ecrivain: str, manifest: Optional[dict],
          html: Optional[str], html_entier: bool = False) -> Noms:
    """Les noms après une écriture d'`ecrivain` sur `base` (`{manifest, html}`). Renvoyer
    tel quel ce qui y est ne le reprend pas à son nom."""
    m, h = avant
    if manifest is not None and manifest != base["manifest"]:
        m = ecrivain
    if html is not None and html != base["html"] and h != ecrivain:
        h = ecrivain if html_entier else None
    return Noms(m, h)
