"""DDL du domaine « lectures sensibles » — fragment du schéma assemblé par `db/_schema.py`.

Le journal des lectures sensibles d'un connecteur (oto-backend#2029,
`docs/lectures-sensibles.md`) et la durée de conservation fixée par chaque org. Ce module
ne porte QUE du DDL ; la révision `20261129_1200_lectures_sensibles` l'exécute tel quel.
"""
from __future__ import annotations

# Une ligne par PATIENT servi par un appel d'outil marqué. AUCUN contenu : qui, quand,
# quel outil, quelle référence opaque. En AJOUT SEUL, tenu par la BASE : un déclencheur
# refuse tout UPDATE et tout DELETE, sauf le DELETE de la purge datée, qui pose le drapeau
# de transaction `oto.purge_lectures_sensibles` (`db/lectures_sensibles.purger`). Ce
# déclencheur vit avec son module (`db/lectures_sensibles.FONCTION_AJOUT_SEUL`) : un bloc
# `DO $$ … $$` n'a pas sa place dans l'assemblage.
#
# `utilisateur_id` est le sub CANONIQUE au moment de la lecture, `courriel` l'adresse du
# compte à ce moment : figés, jamais réécrits (pas dans `_SUB_COLUMNS` de `migrate_sub`,
# qui ferait un UPDATE). Pas de clé étrangère : la ligne est une preuve, elle ne dépend
# d'aucune autre table pour rester lisible.
#
# `xact_id` : la transaction qui a écrit la ligne, ce qui sert le curseur sans perte de la
# route de service. NULL seulement pour une ligne importée d'une autre instance (l'export
# de périmètre la vide : un xid n'a de sens que dans son cluster).
LECTURES_SENSIBLES = """
CREATE TABLE IF NOT EXISTS lectures_sensibles (
    id BIGSERIAL PRIMARY KEY,
    lu_le TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    org_id BIGINT NOT NULL,
    utilisateur_id TEXT NOT NULL,
    courriel TEXT,
    token_kind TEXT,
    outil TEXT NOT NULL,
    connecteur TEXT NOT NULL,
    nature TEXT NOT NULL,
    dossier TEXT,
    patient TEXT NOT NULL,
    call_uid TEXT NOT NULL,
    xact_id XID8 DEFAULT pg_current_xact_id()
);
CREATE INDEX IF NOT EXISTS idx_lectures_sensibles_curseur
    ON lectures_sensibles (org_id, xact_id, id);
CREATE INDEX IF NOT EXISTS idx_lectures_sensibles_age
    ON lectures_sensibles (org_id, lu_le);
-- La durée de conservation de chaque org, posée par la PLATEFORME (180 jours au moins) :
-- l'org ne règle pas seule la durée de sa propre trace. Sans ligne, rien n'est purgé.
CREATE TABLE IF NOT EXISTS lectures_sensibles_conservation (
    org_id BIGINT PRIMARY KEY,
    jours INTEGER NOT NULL CHECK (jours BETWEEN 180 AND 3650),
    pose_le TIMESTAMPTZ NOT NULL DEFAULT now(),
    pose_par TEXT NOT NULL
);
"""

