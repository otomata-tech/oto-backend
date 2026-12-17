CREATE TABLE IF NOT EXISTS datastore_forms (
id BIGSERIAL PRIMARY KEY,
org_id BIGINT NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
ns_id BIGINT NOT NULL REFERENCES user_datastores(id) ON DELETE CASCADE,
title TEXT NOT NULL,
page TEXT,
page_rev INTEGER NOT NULL DEFAULT 0,
published_at TIMESTAMPTZ,
version_note TEXT,
draft_page TEXT,
draft_rev INTEGER NOT NULL DEFAULT 0,
fields JSONB NOT NULL,
hidden JSONB NOT NULL DEFAULT '{}'::jsonb,
prefill BOOLEAN NOT NULL DEFAULT FALSE,
trigger_id BIGINT,
daily_cap INTEGER NOT NULL DEFAULT 200,
day_start DATE,
day_count INTEGER NOT NULL DEFAULT 0,
expires_at TIMESTAMPTZ,
closed_at TIMESTAMPTZ,
created_by TEXT NOT NULL,
created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_datastore_forms_org ON datastore_forms (org_id);
CREATE INDEX IF NOT EXISTS idx_datastore_forms_ns ON datastore_forms (ns_id);
CREATE INDEX IF NOT EXISTS idx_datastore_forms_created_by ON datastore_forms (created_by);
CREATE TABLE IF NOT EXISTS datastore_form_links (
id BIGSERIAL PRIMARY KEY,
form_id BIGINT NOT NULL REFERENCES datastore_forms(id) ON DELETE CASCADE,
row_id TEXT,
token_hash TEXT NOT NULL UNIQUE,
token_enc TEXT,
single_use BOOLEAN NOT NULL DEFAULT FALSE,
expires_at TIMESTAMPTZ,
used_at TIMESTAMPTZ,
submissions INTEGER NOT NULL DEFAULT 0,
revoked_at TIMESTAMPTZ,
created_by TEXT NOT NULL,
created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_datastore_form_links_public
ON datastore_form_links (form_id) WHERE row_id IS NULL AND revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_datastore_form_links_form ON datastore_form_links (form_id);
CREATE INDEX IF NOT EXISTS idx_datastore_form_links_created_by
ON datastore_form_links (created_by);
