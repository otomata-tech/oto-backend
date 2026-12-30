"""DDL de ce qui reste à retirer du stockage objet (`db/objets_a_retirer.py`)."""

OBJETS_A_RETIRER = """
-- Un objet du stockage que plus rien ne sert et qui n'est pas encore effacé. La ligne est
-- écrite dans la transaction qui retire la dernière référence, et ne part qu'une fois le
-- stockage d'accord : une clé ne se perd jamais, quel que soit le refus. Aucune clé
-- étrangère : la ligne survit à ce qui la portait.
CREATE TABLE IF NOT EXISTS objets_a_retirer (
    id BIGSERIAL PRIMARY KEY,
    s3_key TEXT NOT NULL UNIQUE,
    -- Effacer chaque version (un gros fichier), au lieu d'un simple marqueur.
    toutes_versions BOOLEAN NOT NULL DEFAULT FALSE,
    -- À qui était l'objet : ce que lit l'effacement d'une org.
    sub TEXT,
    org_id BIGINT,
    project_id BIGINT,
    demande_le TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    essais INT NOT NULL DEFAULT 0,
    prochain_essai TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    -- Le dernier refus : son code, et si une version est restée lisible sans connexion
    -- (NULL : pas vérifiable).
    refus TEXT,
    encore_public BOOLEAN
);
-- Depuis quand cette base a la file : une ligne, posée au premier passage. Ce qui était échu
-- bien avant est compté et n'est pas purgé (`db/objets_a_retirer.pas_avant`).
CREATE TABLE IF NOT EXISTS objets_a_retirer_debut (
    seul BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (seul),
    depuis TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS objets_a_retirer_prochain_idx ON objets_a_retirer (prochain_essai);
CREATE INDEX IF NOT EXISTS objets_a_retirer_sub_idx ON objets_a_retirer (sub);
"""
