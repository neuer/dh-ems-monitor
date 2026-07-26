-- T5-05: notification configuration validation and log query support.
-- Idempotent and additive; existing invalid rows intentionally block validation.

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notify_groups_name'
      AND conrelid = 'notify_groups'::regclass
  ) THEN
    ALTER TABLE notify_groups
      ADD CONSTRAINT ck_notify_groups_name
      CHECK (
        char_length(btrim(name)) BETWEEN 1 AND 128
        AND name !~ '[[:cntrl:]]'
      )
      NOT VALID;
  END IF;
END
$$;

ALTER TABLE notify_groups
  VALIDATE CONSTRAINT ck_notify_groups_name;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notify_members_name'
      AND conrelid = 'notify_members'::regclass
  ) THEN
    ALTER TABLE notify_members
      ADD CONSTRAINT ck_notify_members_name
      CHECK (
        char_length(btrim(name)) BETWEEN 1 AND 128
        AND name !~ '[[:cntrl:]]'
      )
      NOT VALID;
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notify_members_phone'
      AND conrelid = 'notify_members'::regclass
  ) THEN
    ALTER TABLE notify_members
      ADD CONSTRAINT ck_notify_members_phone
      CHECK (phone IS NULL OR phone ~ '^\+?[0-9]{6,32}$')
      NOT VALID;
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notify_members_email'
      AND conrelid = 'notify_members'::regclass
  ) THEN
    ALTER TABLE notify_members
      ADD CONSTRAINT ck_notify_members_email
      CHECK (
        email IS NULL OR (
          char_length(email) BETWEEN 3 AND 320
          AND email ~ '^[^[:space:]@]+@[^[:space:]@]+\.[^[:space:]@]+$'
        )
      )
      NOT VALID;
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notify_members_wecom'
      AND conrelid = 'notify_members'::regclass
  ) THEN
    ALTER TABLE notify_members
      ADD CONSTRAINT ck_notify_members_wecom
      CHECK (
        wecom IS NULL OR (
          char_length(wecom) BETWEEN 1 AND 64
          AND wecom ~ '^[A-Za-z0-9_.@-]+$'
        )
      )
      NOT VALID;
  END IF;

  IF NOT EXISTS (
    SELECT 1
    FROM pg_constraint
    WHERE conname = 'ck_notify_members_contact'
      AND conrelid = 'notify_members'::regclass
  ) THEN
    ALTER TABLE notify_members
      ADD CONSTRAINT ck_notify_members_contact
      CHECK (phone IS NOT NULL OR email IS NOT NULL OR wecom IS NOT NULL)
      NOT VALID;
  END IF;
END
$$;

ALTER TABLE notify_members
  VALIDATE CONSTRAINT ck_notify_members_name;
ALTER TABLE notify_members
  VALIDATE CONSTRAINT ck_notify_members_phone;
ALTER TABLE notify_members
  VALIDATE CONSTRAINT ck_notify_members_email;
ALTER TABLE notify_members
  VALIDATE CONSTRAINT ck_notify_members_wecom;
ALTER TABLE notify_members
  VALIDATE CONSTRAINT ck_notify_members_contact;

CREATE UNIQUE INDEX IF NOT EXISTS ux_notify_members_group_name
  ON notify_members(group_id, lower(name));

CREATE INDEX IF NOT EXISTS idx_notif_filter
  ON notifications(channel, status, kind, created_at DESC, id DESC);
