-- Issue #43: claim-then-send for webhook deliveries.
ALTER TABLE webhook_deliveries
  DROP CONSTRAINT IF EXISTS ck_webhook_deliveries_status;
ALTER TABLE webhook_deliveries
  DROP CONSTRAINT IF EXISTS ck_webhook_deliveries_due;

ALTER TABLE webhook_deliveries
  ADD CONSTRAINT ck_webhook_deliveries_status
  CHECK (status IN ('pending','retrying','sending','sent','failed'));

ALTER TABLE webhook_deliveries
  ADD CONSTRAINT ck_webhook_deliveries_due
  CHECK (
    (status IN ('pending','retrying') AND next_attempt_at IS NOT NULL)
    OR (status IN ('sending','sent','failed') AND next_attempt_at IS NULL)
  );
