CREATE TABLE IF NOT EXISTS orgs (
id BIGSERIAL PRIMARY KEY,
name TEXT NOT NULL,
description TEXT NOT NULL DEFAULT '',
logo_url TEXT,
domain TEXT,
industry TEXT NOT NULL DEFAULT '',
location TEXT NOT NULL DEFAULT '',
created_by TEXT,
created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
suspended_at TIMESTAMPTZ,
suspended_by TEXT,
suspended_reason TEXT,
suspended_tenant_id BIGINT,
trial_ends_at TIMESTAMPTZ,
time_saved_minutes JSONB,
default_sharing JSONB,
auto_created BOOLEAN NOT NULL DEFAULT FALSE,
slack_mention_only BOOLEAN NOT NULL DEFAULT TRUE,
allow_cn_models BOOLEAN NOT NULL DEFAULT TRUE,
openrouter_regions TEXT[] NOT NULL DEFAULT '{global}'
CHECK (openrouter_regions <@ ARRAY['global', 'eu', 'us']::TEXT[]),
disabled_models TEXT[] NOT NULL DEFAULT '{}'
);
