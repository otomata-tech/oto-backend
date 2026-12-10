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
CREATE TABLE IF NOT EXISTS lectures_sensibles_conservation (
org_id BIGINT PRIMARY KEY,
jours INTEGER NOT NULL CHECK (jours BETWEEN 180 AND 3650),
pose_le TIMESTAMPTZ NOT NULL DEFAULT now(),
pose_par TEXT NOT NULL
);
