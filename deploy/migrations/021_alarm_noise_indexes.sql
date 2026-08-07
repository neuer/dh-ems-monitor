-- Issue #67: cover the two queries the storm path runs per alarm so they use
-- an index rather than scanning and discarding.

-- Debounce parent lookup: same resource, same event type, inside the window.
CREATE INDEX IF NOT EXISTS idx_alarms_debounce_parent
  ON alarms(resource_kind, resource_id, event_type, event_time)
  WHERE occurred
    AND NOT manual_closed
    AND NOT silenced
    AND NOT masked
    AND dedup_parent_guid IS NULL;

-- Storm rate window: every still-active display alarm in the last minute.
CREATE INDEX IF NOT EXISTS idx_alarms_storm_window
  ON alarms(event_time)
  WHERE occurred
    AND NOT recovered
    AND NOT manual_closed
    AND NOT silenced
    AND NOT masked
    AND dedup_parent_guid IS NULL;
