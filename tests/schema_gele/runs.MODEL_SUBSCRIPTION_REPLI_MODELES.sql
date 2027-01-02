ALTER TABLE org_model_subscription_modes ADD COLUMN IF NOT EXISTS repli_modeles JSONB CHECK (jsonb_typeof(repli_modeles) = 'object');
ALTER TABLE org_model_subscription_modes ADD COLUMN IF NOT EXISTS repli_modeles_by TEXT;
ALTER TABLE org_model_subscription_modes ADD COLUMN IF NOT EXISTS repli_modeles_at TIMESTAMPTZ;
