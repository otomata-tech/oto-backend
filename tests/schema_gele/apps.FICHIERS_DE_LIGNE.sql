CREATE TABLE IF NOT EXISTS app_row_files (
id BIGSERIAL PRIMARY KEY,
ns_id BIGINT REFERENCES user_datastores(id) ON DELETE SET NULL,
row_id TEXT NOT NULL,
org_id BIGINT,
app_id BIGINT REFERENCES apps(id) ON DELETE SET NULL,
uploaded_by TEXT REFERENCES users(sub) ON DELETE SET NULL,
s3_key TEXT NOT NULL,
name TEXT NOT NULL,
media_type TEXT NOT NULL,
size BIGINT NOT NULL,
origin TEXT NOT NULL DEFAULT 'upload',
orphaned_at TIMESTAMPTZ,
erase_after TIMESTAMPTZ,
created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS app_row_files_row_idx ON app_row_files (ns_id, row_id, id DESC);
CREATE INDEX IF NOT EXISTS app_row_files_app_idx ON app_row_files (app_id);
CREATE INDEX IF NOT EXISTS app_row_files_uploaded_by_idx ON app_row_files (uploaded_by);
CREATE TABLE IF NOT EXISTS app_row_file_deletions (
id BIGSERIAL PRIMARY KEY,
org_id BIGINT NOT NULL,
file_id BIGINT NOT NULL,
ns_id BIGINT NOT NULL,
row_id TEXT NOT NULL,
uploaded_by TEXT REFERENCES users(sub) ON DELETE SET NULL,
deleted_by TEXT REFERENCES users(sub) ON DELETE SET NULL,
deleted_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS app_row_file_deletions_org_idx ON app_row_file_deletions (org_id, id DESC);
CREATE INDEX IF NOT EXISTS app_row_file_deletions_at_idx ON app_row_file_deletions (deleted_at);
CREATE INDEX IF NOT EXISTS app_row_file_deletions_up_idx ON app_row_file_deletions (uploaded_by);
CREATE INDEX IF NOT EXISTS app_row_file_deletions_by_idx ON app_row_file_deletions (deleted_by);
