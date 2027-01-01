CREATE TABLE IF NOT EXISTS user_model_subscription_orgs (
sub TEXT NOT NULL,
famille TEXT NOT NULL,
org_id BIGINT NOT NULL REFERENCES orgs(id) ON DELETE CASCADE,
created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
subscription_id BIGINT NOT NULL,
CONSTRAINT user_model_subscription_orgs_compte_pkey PRIMARY KEY (subscription_id, org_id)
);
CREATE INDEX IF NOT EXISTS idx_user_model_subscription_orgs_sub
ON user_model_subscription_orgs(sub);
