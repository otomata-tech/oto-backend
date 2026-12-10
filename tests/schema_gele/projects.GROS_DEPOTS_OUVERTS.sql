CREATE TABLE IF NOT EXISTS large_upload_slots (
id BIGSERIAL PRIMARY KEY,
project_id BIGINT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
perimetre TEXT NOT NULL,
s3_key TEXT NOT NULL UNIQUE,
opened_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS idx_large_upload_slots_perimetre
ON large_upload_slots (perimetre, opened_at);
