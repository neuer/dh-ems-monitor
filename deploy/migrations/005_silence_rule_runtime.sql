-- T4-05: auditable rule updates and bounded enabled-scope matching.
ALTER TABLE silence_rules
  ADD COLUMN IF NOT EXISTS updated_by text;

UPDATE silence_rules
SET updated_by = created_by
WHERE updated_by IS NULL;

ALTER TABLE silence_rules
  ALTER COLUMN updated_by SET NOT NULL;

ALTER TABLE silence_rules
  ADD COLUMN IF NOT EXISTS updated_at timestamptz;

UPDATE silence_rules
SET updated_at = created_at
WHERE updated_at IS NULL;

ALTER TABLE silence_rules
  ALTER COLUMN updated_at SET DEFAULT now(),
  ALTER COLUMN updated_at SET NOT NULL;

UPDATE silence_rules
SET levels = '{}'
WHERE levels IS NULL;

ALTER TABLE silence_rules
  ALTER COLUMN levels SET DEFAULT '{}',
  ALTER COLUMN levels SET NOT NULL;

CREATE INDEX IF NOT EXISTS idx_silence_rules_scope
  ON silence_rules(scope_type, scope_id)
  WHERE enabled;
