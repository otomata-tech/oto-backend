CREATE TABLE IF NOT EXISTS objets_a_retirer (
id BIGSERIAL PRIMARY KEY,
s3_key TEXT NOT NULL UNIQUE,
toutes_versions BOOLEAN NOT NULL DEFAULT FALSE,
sub TEXT,
org_id BIGINT,
project_id BIGINT,
demande_le TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
essais INT NOT NULL DEFAULT 0,
prochain_essai TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
refus TEXT,
encore_public BOOLEAN
);
CREATE TABLE IF NOT EXISTS objets_a_retirer_debut (
seul BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (seul),
depuis TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS objets_a_retirer_prochain_idx ON objets_a_retirer (prochain_essai);
CREATE INDEX IF NOT EXISTS objets_a_retirer_sub_idx ON objets_a_retirer (sub);
