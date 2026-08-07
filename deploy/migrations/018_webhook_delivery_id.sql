-- Issue #58: an immutable delivery id so receivers can deduplicate retries.
ALTER TABLE webhook_deliveries
  ADD COLUMN IF NOT EXISTS delivery_id uuid NOT NULL DEFAULT gen_random_uuid();

CREATE UNIQUE INDEX IF NOT EXISTS ux_webhook_deliveries_delivery_id
  ON webhook_deliveries(delivery_id);

-- Rows queued before this migration have no delivery_id inside their stored
-- body, so a retry would advertise one id in the header and none in the
-- payload. Only undelivered rows are rewritten: a body that already went out
-- must keep the exact bytes that were signed.
UPDATE webhook_deliveries
SET body = (
      jsonb_build_object('delivery_id', delivery_id::text)
      || CAST(body AS jsonb)
    ) #>> '{}',
    updated_at = now()
WHERE status IN ('pending', 'retrying')
  AND attempt = 0
  AND (CAST(body AS jsonb) ? 'delivery_id') IS NOT TRUE;
