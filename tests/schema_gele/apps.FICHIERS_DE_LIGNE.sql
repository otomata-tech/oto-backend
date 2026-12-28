CREATE TABLE IF NOT EXISTS app_row_files (
id BIGSERIAL PRIMARY KEY,
ns_id BIGINT REFERENCES user_datastores(id) ON DELETE SET NULL,
row_id TEXT NOT NULL,
app_id BIGINT REFERENCES apps(id) ON DELETE SET NULL,
uploaded_by TEXT,
s3_key TEXT NOT NULL,
name TEXT NOT NULL,
media_type TEXT NOT NULL,
size BIGINT NOT NULL,
origin TEXT NOT NULL DEFAULT 'upload',
orphaned_at TIMESTAMPTZ,
created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS app_row_files_row_idx ON app_row_files (ns_id, row_id, id DESC);
CREATE INDEX IF NOT EXISTS app_row_files_app_idx ON app_row_files (app_id);
CREATE INDEX IF NOT EXISTS app_row_files_uploaded_by_idx ON app_row_files (uploaded_by);
