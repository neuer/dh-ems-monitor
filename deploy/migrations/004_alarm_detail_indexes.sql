-- T4-01: bound detail timeline lookups by dedup parent and audit object.
CREATE INDEX IF NOT EXISTS idx_alarms_dedup_parent
  ON alarms(dedup_parent_guid, event_time)
  WHERE occurred AND dedup_parent_guid IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_audit_object
  ON audit_logs(object_type, object_id, created_at DESC)
  WHERE object_id IS NOT NULL;
