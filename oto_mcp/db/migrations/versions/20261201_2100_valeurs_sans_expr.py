"""datastore_rows : l'index des lignes vides remplace les deux GIN d'expression des valeurs.

La recherche `q_scope=values` lit le texte MATÉRIALISÉ de chaque ligne
(`valeurs_texte`/`valeurs_vec`, révision 0061, `db/valeurs_servies.py`) et leurs deux GIN.
Les deux GIN d'EXPRESSION sur `datastore_valeurs_texte_v1(data)` —
`idx_datastore_rows_valeurs_fts` et `idx_datastore_rows_valeurs_trgm`, posés avant la
référence du registre — ne servaient plus que la branche « ligne pas encore remplie »
du prédicat (`valeurs_texte IS NULL AND <ancien prédicat>`). Une fois le rattrapage fait,
elles ne trouvent plus rien, mais chaque écriture de `data` les maintient (deux GIN
d'expression, la fonction recalculée), et elles pèsent de l'ordre du demi-gigaoctet par
million de lignes.

Cette révision :

1. pose `idx_datastore_rows_valeurs_a_remplir (ns_id) WHERE valeurs_texte IS NULL`
   (`valeurs_servies.INDEX_A_REMPLIR`), CONCURRENTLY sous le verdict commun. C'est lui
   qui sert désormais la branche « ligne vide » : sans index sur cette branche, le
   planificateur ne peut plus réunir les trois branches du prédicat (`BitmapOr`) et
   filtre le tableau entier ligne à ligne. Il ne porte que les lignes vides — aucune
   sur une base rattrapée, celles d'un import de périmètre jusqu'à leur rattrapage ;
2. retire les deux GIN d'expression (`DROP INDEX CONCURRENTLY IF EXISTS`), seulement
   APRÈS que l'étape 1 a constaté l'index valide.

**Posé CONCURRENTLY**, seuil de 10 000 lignes : au-delà (la base servie), l'étape 1 lève
`ConstructionManuelleRequise` AVANT tout retrait, et le geste est manuel
(docs/migrations-versionnees.md §5.1) :
`oto-mcp maintenance index-concurrents 20261201_2100_valeurs_sans_expr`, puis
`oto-mcp migrer upgrade head`, qui constate l'index et retire les deux GIN. Un index
INVALIDE lève `IndexInvalide`, rien n'est retiré.

**Verrous.** `ShareUpdateExclusiveLock` sur `datastore_rows` seulement, pour la
construction comme pour chaque retrait : ni lectures ni écritures bloquées. Un `DROP
INDEX CONCURRENTLY` attend la fin des transactions qui utilisent l'index ;
`lock_timeout` 5 min.

**Ordre avec le code : APRÈS le tag, préproduction comprise** (elles partagent la base).
L'ancien code lit les colonnes dès que leurs deux GIN sont valides et cherche les lignes
vides par les GIN d'expression : sans eux, sa recherche `values` filtrerait chaque
tableau ligne à ligne (juste, mais lente). Le nouveau code ne lit les colonnes que si
l'index des lignes vides est valide aussi (`valeurs_servies.pretes`) ; d'ici là, il
garde l'ancien chemin, servi par les GIN d'expression encore présents. Le démarrage de
l'ancien code ne les recrée pas sur une base servie (au-delà de son seuil, il le dit en
erreur et continue).

**Retour arrière** : lève. Reconstruire deux GIN d'expression sur une table servie est
un geste manuel (leur `CREATE INDEX CONCURRENTLY` se lit dans le tag qui les déclarait,
`db/search.py::INDEX_VALEURS`), pas un retour arrière automatique.

Révision : 20261201_2100_valeurs_sans_expr
Précédente : 20261129_1200_lectures_sensibles
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db import index_concurrent, valeurs_servies

revision = valeurs_servies.REVISION_A_REMPLIR
down_revision = "20261129_1200_lectures_sensibles"
branch_labels = None
depends_on = None

#: Les deux GIN d'expression retirés. Des noms, pas des `IndexConcurrent` : plus aucun
#: code ne les déclare, plus aucun démarrage ne les pose.
RETIRES = ("idx_datastore_rows_valeurs_fts", "idx_datastore_rows_valeurs_trgm")


def upgrade() -> None:
    index_concurrent.poser_par_revision(op, valeurs_servies.INDEX_A_REMPLIR)
    with op.get_context().autocommit_block():
        op.execute(index_concurrent.ATTENTE_MAX)
        try:
            for nom in RETIRES:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {nom}")
        finally:
            op.execute(index_concurrent.ATTENTE_RENDUE)


def downgrade() -> None:
    raise RuntimeError(
        "20261201_2100_valeurs_sans_expr : irréversible. Les deux GIN d'expression "
        f"({', '.join(RETIRES)}) se reconstruisent à la main, CONCURRENTLY, depuis leur "
        "déclaration dans un tag antérieur (db/search.py::INDEX_VALEURS).")
