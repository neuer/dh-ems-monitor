-- Issue #38: claim-then-send status for at-most-once external delivery.
ALTER TABLE notifications
  DROP CONSTRAINT IF EXISTS ck_notifications_status;

ALTER TABLE notifications
  ADD CONSTRAINT ck_notifications_status
  CHECK (
    status IN (
      'pending',
      'retrying',
      'sending',
      'sent',
      'failed',
      'cancelled'
    )
  );

CREATE INDEX IF NOT EXISTS ix_notifications_sending
  ON notifications (updated_at, id)
  WHERE status = 'sending';
