"""org_erasures : les demandes d'effacement déjà closes perdent ce qu'elles gardent d'une
personne.

Depuis la règle de clôture (`effacement/demandes.py`, docs/effacement-d-org.md « Ce que
garde une demande close »), une demande annulée, échue ou terminée ne garde ni nom d'org,
ni compte, ni adresse, ni motif, ni périmètre. Les lignes closes avant elle les portent
encore : cette révision leur applique le même retrait.

- `done`, `cancelled`, `expired` : toutes ;
- `failed` : seulement celles d'une org EFFACÉE (une autre demande de la même org est
  `done`), qui ne se reprendront plus. Celle d'une org qui ne l'est pas garde tout : sa
  remise en file en a besoin.

Restent l'id de l'org, l'état, l'origine, les dates, le plan et le reçu (des nombres).
Rejouée, elle ne touche plus rien : le filtre ne retient qu'une ligne qui porte encore
quelque chose à retirer.

**Coût et verrous.** Un `UPDATE` d'`org_erasures` (une ligne par demande jamais faite :
quelques lignes), par un parcours de la table ; `RowExclusiveLock`, aucun DDL.
`lock_timeout` 5 s : un échec net, qu'on rejoue.

**Ordre avec le code : APRÈS le tag** du code qui retire à la clôture. Jouée avant, une
demande close entre-temps par l'ancien code garderait tout, et rien ne la reprendrait.

**Retour arrière** : rien à défaire dans le schéma, et ce qui est retiré ne se restitue
pas. Il lève.

Révision : 20261222_2335_effac_closes
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

import logging

from alembic import context, op

revision = "20261222_2335_effac_closes"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"
logger = logging.getLogger("alembic.runtime.migration")

# Figé ici : une révision est de l'histoire, elle ne lit pas le code du jour
# (`demandes.SANS_PERSONNE` au jour de son écriture). `requested_by` est NON NUL au
# schéma : vide, il dit « compte retiré ».
RETRAIT = """
UPDATE org_erasures d
   SET org_name = NULL, reason = NULL, requested_by = '', confirm_sub = NULL,
       confirm_email = NULL, cancelled_by = NULL, snapshot = NULL, token_hash = NULL,
       last_error = NULL
 WHERE (d.state IN ('done', 'cancelled', 'expired')
        OR (d.state = 'failed' AND EXISTS (
              SELECT 1 FROM org_erasures f WHERE f.org_id = d.org_id AND f.state = 'done')))
   AND (d.requested_by <> ''
        OR num_nonnulls(d.org_name, d.reason, d.confirm_sub, d.confirm_email,
                        d.cancelled_by, d.snapshot, d.token_hash, d.last_error) > 0)
"""


class RetraitIrreversible(RuntimeError):
    """Un nom, un compte ou une adresse retirés ne se restituent pas."""


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    if context.is_offline_mode():       # l'essai à blanc (`--sql`) : le texte seul
        op.execute(RETRAIT)
        return
    n = op.get_bind().exec_driver_sql(RETRAIT).rowcount
    logger.info("org_erasures : %d demande(s) close(s) vidée(s)", n)


def downgrade() -> None:
    raise RetraitIrreversible(
        "20261222_2335_effac_closes a retiré des données de demandes d'effacement closes : "
        "elles ne se restituent pas, et le schéma n'a pas changé. L'ancien code lit ces "
        "lignes telles quelles.")
