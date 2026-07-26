-- T5-02: persist safe adapter outcome details, including voice fallback.
ALTER TABLE notifications
  ADD COLUMN IF NOT EXISTS detail text;
