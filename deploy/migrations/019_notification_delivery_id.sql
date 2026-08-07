-- Issue #57: a stable delivery id per notification, and an explicit state for
-- an outcome the platform genuinely does not know.
ALTER TABLE notifications
  ADD COLUMN IF NOT EXISTS delivery_id uuid NOT NULL DEFAULT gen_random_uuid();

CREATE UNIQUE INDEX IF NOT EXISTS ux_notifications_delivery_id
  ON notifications(delivery_id);

ALTER TABLE notifications
  DROP CONSTRAINT IF EXISTS ck_notifications_status;
ALTER TABLE notifications
  ADD CONSTRAINT ck_notifications_status CHECK (
    status IN (
      'pending', 'retrying', 'sending', 'sent', 'failed',
      'cancelled', 'unknown'
    )
  );

-- 'unknown' is terminal until an operator acts, so it must not carry a due
-- time that would make a scheduler pick it up again.
ALTER TABLE notifications
  DROP CONSTRAINT IF EXISTS ck_notifications_unknown_not_due;
ALTER TABLE notifications
  ADD CONSTRAINT ck_notifications_unknown_not_due CHECK (
    status <> 'unknown' OR next_attempt_at IS NULL
  );

CREATE INDEX IF NOT EXISTS idx_notif_unknown
  ON notifications(updated_at DESC)
  WHERE status = 'unknown';
