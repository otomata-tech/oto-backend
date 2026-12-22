ALTER TABLE lectures_sensibles_conservation ADD COLUMN IF NOT EXISTS jours_avant INTEGER;
ALTER TABLE lectures_sensibles_conservation
ADD COLUMN IF NOT EXISTS baisse_effective_le TIMESTAMPTZ;
