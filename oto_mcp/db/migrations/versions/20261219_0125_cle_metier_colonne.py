"""datastore_rows : la clé métier matérialisée (`bkey`) et UN index unique.

La clé métier déclarée d'un tableau (`schema.key`) était tenue par un index unique
partiel PAR TABLEAU (`ds_bkey_<ns>`), que le service créait et supprimait en cours de
requête. Cette révision pose le modèle qui ne demande plus aucun DDL au service
(`db/cle_metier.py`) :

- la colonne `bkey text`, nullable, sans défaut — catalogue seul, aucune réécriture ;
- la fonction de la règle `datastore_cle_metier_v1(data, cle)` (immuable, versionnée) ;
- le déclencheur de ligne `datastore_rows_15_cle_metier` (`BEFORE INSERT OR UPDATE OF
  data, ns_id`), qui calcule `bkey` à chaque écriture, quel que soit le code qui écrit ;
- le déclencheur de tableau `user_datastores_cle_metier` (`AFTER UPDATE OF schema`, quand
  la clé change), qui recalcule les lignes du tableau en DML ;
- le REMPLISSAGE des lignes nées avant, tableau par tableau, par lots de 5 000 lignes
  (`cle_metier.remplir`), un lot par transaction ;
- le REFUS si deux lignes d'un tableau portent la même clé (`DoublonsDeCle`, avec la
  commande de fusion à jouer : `oto-mcp maintenance cles-en-doublon`) — rien n'est
  fusionné en douce ;
- l'index `uq_datastore_rows_bkey (ns_id, bkey) WHERE bkey IS NOT NULL`, CONCURRENTLY,
  sous le verdict commun (`db/index_concurrent.py`, seuil de 100 000 lignes) : au-delà,
  `ConstructionManuelleRequise`, et le geste est
  `oto-mcp maintenance index-concurrents 20261219_0125_cle_metier_colonne`, puis
  `oto-mcp migrer upgrade 20261219_0125_cle_metier_colonne`. Rejouée, la révision
  constate ce qui est fait (colonne, fonctions, déclencheurs, lignes justes, index
  valide) et ne refait rien.

Les anciens `ds_bkey_<ns>` restent : ils imposent la même unicité sur la même valeur, et
l'ancien code s'en sert encore. Leur retrait est la révision suivante
(`20261219_0130_retrait_ds_bkey`), jouée après le tag.

**Coût attendu.** Le remplissage lit chaque ligne des tableaux à clé une fois et
réécrit celles qui servent une clé (une version de ligne chacune ; tant que l'index n'est
pas construit, `bkey` n'est indexée nulle part, la réécriture peut rester HOT). Les
tableaux sans clé ne sont pas lus. Le contrôle des doublons, puis la construction de
l'index, parcourent chacun la table une fois (deux fois pour CONCURRENTLY). L'ordre de
grandeur est celui d'un `CREATE INDEX` sur `datastore_rows` plus la réécriture des lignes
à clé ; la volumétrie de la production n'est pas connue d'ici : la révision journalise le
nombre de lignes remplies, par tableau.

**Verrous.**
- colonne : `AccessExclusiveLock` bref (catalogue seul), seulement si elle manque ;
- déclencheurs (×2) : `SHARE ROW EXCLUSIVE` bref sur `datastore_rows` et
  `user_datastores`, seulement s'ils manquent ;
- ces trois ordres en une transaction, attente bornée à 5 s ;
- fonctions : aucun verrou de table ;
- remplissage : verrous de LIGNE seulement, lot par lot (`lock_timeout` 5 s par lot) ;
  la ligne du tableau est lue `FOR KEY SHARE` (comme une clé étrangère) : un changement
  de clé concurrent attend la fin du lot ;
- index : `ShareUpdateExclusiveLock`, ni lectures ni écritures bloquées, attente bornée
  à 5 min (`index_concurrent.poser_par_revision`).

**Ordre avec le code : AVANT le tag.** Le code de ce lot ne pose plus d'index et cherche
une ligne par sa clé dans `bkey` : servi avant le remplissage, il ne retrouverait pas les
lignes nées avant, et l'ancien `ds_bkey_<ns>` refuserait l'insertion. L'ancien code, lui,
ignore la colonne, et ses écritures la remplissent par le déclencheur : la jouer avant le
déploiement est sûr. Prod et préprod partagent la base : jouée une fois, elle sert les deux.
Une instance cible la joue à sa montée, avant de démarrer.

**Retour arrière** : retire l'index (CONCURRENTLY), les déclencheurs, les fonctions et la
colonne. Les `ds_bkey_<ns>` sont encore là tant que la révision suivante n'a pas tourné.

Révision : 20261219_0125_cle_metier_colonne
Précédente : 20261217_1500_apps_arbres
"""
from __future__ import annotations

import logging

from alembic import op

from oto_mcp.db import cle_metier, index_concurrent

logger = logging.getLogger(__name__)

revision = cle_metier.REVISION
down_revision = "20261217_1500_apps_arbres"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def _scalaire(sql: str):
    return op.get_bind().exec_driver_sql(sql).scalar()


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    for ordre in cle_metier.ordres_a_jouer(_scalaire):
        op.execute(ordre)
    with op.get_context().autocommit_block():
        bind = op.get_bind()

        def executer(sql: str, params: tuple) -> int:
            return bind.exec_driver_sql(sql, params).rowcount

        def lire(sql: str, params: tuple) -> list:
            return bind.exec_driver_sql(sql, params).fetchall()

        bind.exec_driver_sql("SET lock_timeout = '5s'")
        try:
            fait = cle_metier.remplir(executer, lire)
            cle_metier.refuser_les_doublons(lire)
        finally:
            bind.exec_driver_sql("RESET lock_timeout")
    logger.info("clé métier : %d ligne(s) remplie(s) dans %d tableau(x) à clé",
                fait["lignes"], fait["tableaux"])
    index_concurrent.poser_par_revision(op, cle_metier.INDEX)


def downgrade() -> None:
    index_concurrent.retirer_par_revision(op, cle_metier.INDEX)
    op.execute(_ATTENTE_MAX)
    for ordre in cle_metier.DDL_RETRAIT:
        op.execute(ordre)
