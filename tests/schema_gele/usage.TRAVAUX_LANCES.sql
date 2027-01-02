CREATE TABLE IF NOT EXISTS travaux_lances (
genre TEXT NOT NULL,
travail_id TEXT NOT NULL,
org_id BIGINT,
sub TEXT,
lance_le TIMESTAMPTZ NOT NULL DEFAULT NOW(),
PRIMARY KEY (genre, travail_id)
);
CREATE INDEX IF NOT EXISTS idx_travaux_lances_org ON travaux_lances(org_id);
CREATE INDEX IF NOT EXISTS idx_travaux_lances_sub ON travaux_lances(sub);
