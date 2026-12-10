ALTER TABLE spend_blocks ADD COLUMN IF NOT EXISTS cause TEXT NOT NULL DEFAULT 'daily_limit'
CHECK (cause IN ('daily_limit', 'credits_exhausted'));
