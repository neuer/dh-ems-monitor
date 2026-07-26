-- T6-02: bounded export queue, private task listing and retained files.

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'ck_export_jobs_kind'
      AND conrelid = 'export_jobs'::regclass
  ) THEN
    ALTER TABLE export_jobs
      ADD CONSTRAINT ck_export_jobs_kind
      CHECK (kind IN ('point_data','alarm_list'));
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'ck_export_jobs_params'
      AND conrelid = 'export_jobs'::regclass
  ) THEN
    ALTER TABLE export_jobs
      ADD CONSTRAINT ck_export_jobs_params
      CHECK (
        jsonb_typeof(params) = 'object'
        AND octet_length(params::text) <= 8192
      );
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'ck_export_jobs_status'
      AND conrelid = 'export_jobs'::regclass
  ) THEN
    ALTER TABLE export_jobs
      ADD CONSTRAINT ck_export_jobs_status
      CHECK (status IN ('queued','running','success','failed'));
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'ck_export_jobs_created_by'
      AND conrelid = 'export_jobs'::regclass
  ) THEN
    ALTER TABLE export_jobs
      ADD CONSTRAINT ck_export_jobs_created_by
      CHECK (length(btrim(created_by)) BETWEEN 1 AND 256);
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'ck_export_jobs_file_path'
      AND conrelid = 'export_jobs'::regclass
  ) THEN
    ALTER TABLE export_jobs
      ADD CONSTRAINT ck_export_jobs_file_path
      CHECK (
        file_path IS NULL
        OR (
          length(file_path) BETWEEN 1 AND 255
          AND file_path ~ '^export-[0-9]+-[0-9a-f]{32}[.]xlsx$'
        )
      );
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'ck_export_jobs_error'
      AND conrelid = 'export_jobs'::regclass
  ) THEN
    ALTER TABLE export_jobs
      ADD CONSTRAINT ck_export_jobs_error
      CHECK (error IS NULL OR length(error) BETWEEN 1 AND 128);
  END IF;
END $$;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname = 'ck_export_jobs_state'
      AND conrelid = 'export_jobs'::regclass
  ) THEN
    ALTER TABLE export_jobs
      ADD CONSTRAINT ck_export_jobs_state
      CHECK (
        (
          status IN ('queued','running')
          AND file_path IS NULL
          AND row_count IS NULL
          AND error IS NULL
          AND expires_at IS NULL
        )
        OR (
          status = 'success'
          AND row_count IS NOT NULL
          AND row_count >= 0
          AND error IS NULL
          AND expires_at IS NOT NULL
        )
        OR (
          status = 'failed'
          AND file_path IS NULL
          AND row_count IS NULL
          AND error IS NOT NULL
          AND expires_at IS NULL
        )
      );
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_export_jobs_pending
  ON export_jobs(status, created_at, id);

CREATE INDEX IF NOT EXISTS idx_export_jobs_user
  ON export_jobs(created_by, created_at DESC, id DESC);
