-- Issue #31: keep silence attribution referential integrity.
ALTER TABLE alarms
  DROP CONSTRAINT IF EXISTS alarms_silence_rule_id_fkey;

ALTER TABLE alarms
  ADD CONSTRAINT alarms_silence_rule_id_fkey
  FOREIGN KEY (silence_rule_id)
  REFERENCES silence_rules (id)
  ON DELETE SET NULL;
