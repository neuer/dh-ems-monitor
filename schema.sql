-- =====================================================================
-- 动环监控平台 · 数据库结构 v1.0
-- 对应 PRD v1.5 §6 / §7.1 · TimescaleDB 2.x on PostgreSQL 16
-- 用法：挂载至 postgres 容器 /docker-entrypoint-initdb.d/ 作为初始化脚本
-- 约定：时间一律 timestamptz（存 UTC）；EMS 对象 ID 原样存 text
-- =====================================================================
CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE schema_migrations (
  version      text PRIMARY KEY,
  checksum     char(64) NOT NULL,
  applied_at   timestamptz NOT NULL DEFAULT now(),
  applied_by   text NOT NULL DEFAULT current_user,
  CONSTRAINT ck_schema_migrations_version
    CHECK (version ~ '^[0-9]{3}_[a-z0-9_]+$'),
  CONSTRAINT ck_schema_migrations_checksum
    CHECK (checksum ~ '^[0-9a-f]{64}$')
);

-- =====================================================================
-- 1. 配置对象（EMS 同步而来，只软删除，绝不硬删除）
-- =====================================================================
CREATE TABLE spaces (
  resource_id  text PRIMARY KEY,
  name         text NOT NULL,
  space_type   smallint NOT NULL DEFAULT -1,   -- 1区域 2园区 3楼宇 4楼层 5房间 6机柜列 7机柜位 -1未知
  parent_id    text,
  location     text,
  is_deleted   boolean NOT NULL DEFAULT false,
  synced_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_spaces_parent ON spaces(parent_id) WHERE NOT is_deleted;

CREATE TABLE devices (
  resource_id  text PRIMARY KEY,
  name         text NOT NULL,
  device_type  text,
  parent_id    text,                            -- 所属空间 resource_id
  location     text,
  comm_status  smallint NOT NULL DEFAULT 1,     -- 0 通信中断 / 1 正常（来自推送 status 字段）
  last_seen    timestamptz,
  is_deleted   boolean NOT NULL DEFAULT false,
  synced_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_devices_parent ON devices(parent_id) WHERE NOT is_deleted;
CREATE INDEX idx_devices_comm   ON devices(comm_status) WHERE NOT is_deleted;

CREATE TABLE points (
  resource_id     text PRIMARY KEY,
  name            text NOT NULL,
  spot_type       smallint,                     -- 1 模拟量 2 状态量 3 控制量
  unit            text,
  mapper          text,                         -- DI/DO 取值含义 "1=开;0=关"
  access          text,                         -- r/w/rw/unkown（EMS 原文拼写）
  event_rules_raw text[],                       -- EMS 规则原串，只读展示用
  filter_raw      text,
  parent_id       text NOT NULL REFERENCES devices(resource_id),
  is_deleted      boolean NOT NULL DEFAULT false,
  synced_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_points_parent ON points(parent_id) WHERE NOT is_deleted;

-- =====================================================================
-- 2. 时序数据（原始 90 天 / 聚合 1 年，D11）
-- =====================================================================
CREATE TABLE point_values (
  time     timestamptz NOT NULL,
  point_id text        NOT NULL,
  value    double precision NOT NULL,
  source   text NOT NULL DEFAULT 'realtime'     -- realtime | backfill | init
);
SELECT create_hypertable('point_values', 'time', chunk_time_interval => INTERVAL '1 day');
-- 唯一索引必须包含分区键 time；同时用于 upsert 幂等
CREATE UNIQUE INDEX ux_point_values ON point_values(point_id, time);
ALTER TABLE point_values SET (
  timescaledb.compress,
  timescaledb.compress_segmentby = 'point_id',
  timescaledb.compress_orderby   = 'time'
);
SELECT add_compression_policy('point_values', INTERVAL '7 days');
SELECT add_retention_policy  ('point_values', INTERVAL '90 days');

-- 5 分钟连续聚合
CREATE MATERIALIZED VIEW cagg_5m WITH (timescaledb.continuous) AS
SELECT time_bucket('5 minutes', time) AS bucket, point_id,
       avg(value) AS avg_v, min(value) AS min_v, max(value) AS max_v,
       last(value, time) AS last_v, count(*) AS n
FROM point_values GROUP BY bucket, point_id
WITH NO DATA;
SELECT add_continuous_aggregate_policy('cagg_5m',
  start_offset => INTERVAL '3 hours', end_offset => INTERVAL '5 minutes',
  schedule_interval => INTERVAL '5 minutes');
SELECT add_retention_policy('cagg_5m', INTERVAL '365 days');

-- 1 小时连续聚合
CREATE MATERIALIZED VIEW cagg_1h WITH (timescaledb.continuous) AS
SELECT time_bucket('1 hour', time) AS bucket, point_id,
       avg(value) AS avg_v, min(value) AS min_v, max(value) AS max_v,
       last(value, time) AS last_v, count(*) AS n
FROM point_values GROUP BY bucket, point_id
WITH NO DATA;
SELECT add_continuous_aggregate_policy('cagg_1h',
  start_offset => INTERVAL '6 hours', end_offset => INTERVAL '1 hour',
  schedule_interval => INTERVAL '30 minutes');
SELECT add_retention_policy('cagg_1h', INTERVAL '365 days');

-- 设备通信状态变迁史
CREATE TABLE device_status_log (
  time      timestamptz NOT NULL,
  device_id text NOT NULL,
  status    smallint NOT NULL                   -- 0 中断 / 1 正常
);
SELECT create_hypertable('device_status_log', 'time', chunk_time_interval => INTERVAL '7 days');
CREATE INDEX idx_dsl_dev ON device_status_log(device_id, time DESC);
SELECT add_retention_policy('device_status_log', INTERVAL '365 days');

-- DB 已提交、Redis 尚未原子提交时的短生命周期重放结果。
-- source_ms/source_seq 用数值比较清理，禁止按 Redis ID 文本排序。
CREATE TABLE realtime_ingest_outbox (
  source_id   text PRIMARY KEY,
  source_ms   bigint NOT NULL,
  source_seq  bigint NOT NULL,
  result      jsonb NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_realtime_ingest_outbox_cursor
  ON realtime_ingest_outbox(source_ms, source_seq);

-- =====================================================================
-- 3. 告警（本地生命周期为准，EMS 侧状态仅参考，PRD §4.5）
-- =====================================================================
CREATE TABLE alarms (
  guid            text PRIMARY KEY,
  resource_id     text NOT NULL,
  resource_kind   text NOT NULL DEFAULT 'point',   -- point | device | space | platform(自监控)
  occurred        boolean NOT NULL DEFAULT false,  -- 产生报文已到达；false 为乱序生命周期骨架行
  level           smallint CHECK (level BETWEEN 1 AND 5),
  event_type      smallint,                        -- V2.23 event_type 枚举
  content         text,
  snapshot        text,                            -- 触发快照值（原文 string）
  event_time      timestamptz,
  event_location  text,
  event_source    text,
  masked          boolean NOT NULL DEFAULT false,  -- EMS 侧屏蔽
  silenced        boolean NOT NULL DEFAULT false,  -- 平台静默命中
  silence_rule_id bigint,
  storm_merged    boolean NOT NULL DEFAULT false,  -- 风暴期仅入库
  storm_summary_id bigint,                         -- 已归入的持久化风暴汇总
  dedup_count     integer NOT NULL DEFAULT 1,      -- 防抖窗口内重复次数（记于首条）
  dedup_parent_guid text,                          -- 子告警指向首条；防抖=通知层抑制，存储不合并
  last_occur_at   timestamptz,
  -- 恢复维度（EMS 驱动 / 对账纠偏 / 平台自监控）
  recovered       boolean NOT NULL DEFAULT false,
  recover_time    timestamptz,
  recover_des     text,
  recover_by      text,
  recover_source  text,                            -- ems | reconcile | platform
  -- EMS 侧受理 / 确认（仅参考展示）
  ems_accept_time  timestamptz, ems_accept_des  text, ems_accept_by  text,
  ems_confirm_time timestamptz, ems_confirm_des text, ems_confirm_by text,
  -- 处理维度（平台本地，闭环以此为准）
  acked           boolean NOT NULL DEFAULT false,
  ack_by          text,
  ack_time        timestamptz,
  ack_note        text,
  -- 人工关闭（FR-307）
  manual_closed   boolean NOT NULL DEFAULT false,
  closed_by       text,
  closed_time     timestamptz,
  closed_note     text,
  -- 重复提醒（FR-508）
  remind_count    integer NOT NULL DEFAULT 0,
  last_remind_at  timestamptz,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_alarms_active ON alarms(level, event_time DESC)
  WHERE occurred AND NOT recovered AND NOT manual_closed;
CREATE INDEX idx_alarms_time   ON alarms(event_time DESC) WHERE occurred;
CREATE INDEX idx_alarms_res    ON alarms(resource_id, event_time DESC) WHERE occurred;
CREATE INDEX idx_alarms_dedup_parent
  ON alarms(dedup_parent_guid, event_time)
  WHERE occurred AND dedup_parent_guid IS NOT NULL;
-- 降噪热路径索引（issue #67）：防抖父查询与风暴速率窗口各自命中一条部分索引，
-- 避免风暴期扫描并丢弃大量行。
CREATE INDEX idx_alarms_debounce_parent
  ON alarms(resource_kind, resource_id, event_type, event_time)
  WHERE occurred
    AND NOT manual_closed
    AND NOT silenced
    AND NOT masked
    AND dedup_parent_guid IS NULL;
CREATE INDEX idx_alarms_storm_window
  ON alarms(event_time)
  WHERE occurred
    AND NOT recovered
    AND NOT manual_closed
    AND NOT silenced
    AND NOT masked
    AND dedup_parent_guid IS NULL;
CREATE INDEX idx_alarms_remind ON alarms(last_remind_at)
  WHERE occurred AND NOT recovered AND NOT acked AND NOT manual_closed AND level <= 2;
CREATE INDEX idx_alarms_storm_pending ON alarms(created_at)
  WHERE occurred AND storm_merged AND storm_summary_id IS NULL;

-- 风暴汇总发送意图：降噪 worker 生成，T5-03 路由后标记 routed_at。
CREATE TABLE storm_summary_outbox (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  window_start   timestamptz NOT NULL,
  window_end     timestamptz NOT NULL,
  first_event_at timestamptz NOT NULL,
  last_event_at  timestamptz NOT NULL,
  alarm_count    integer NOT NULL CHECK (alarm_count > 0),
  level_counts   jsonb NOT NULL,
  device_counts  jsonb NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  routed_at      timestamptz,
  CHECK (window_end > window_start),
  CHECK (last_event_at >= first_event_at)
);
ALTER TABLE alarms
  ADD CONSTRAINT fk_alarms_storm_summary
  FOREIGN KEY (storm_summary_id) REFERENCES storm_summary_outbox(id);
CREATE INDEX idx_storm_summary_pending
  ON storm_summary_outbox(created_at, id)
  WHERE routed_at IS NULL;

-- 告警原始报文留存 90 天（排障用，PRD §6）
CREATE TABLE alarm_msg_log (
  received_at timestamptz NOT NULL DEFAULT now(),
  guid        text NOT NULL,
  msg_type    smallint,                          -- 0产生 1恢复 2受理 3确认
  payload     jsonb
);
SELECT create_hypertable('alarm_msg_log', 'received_at', chunk_time_interval => INTERVAL '7 days');
CREATE INDEX idx_aml_guid ON alarm_msg_log(guid, received_at DESC);
SELECT add_retention_policy('alarm_msg_log', INTERVAL '90 days');

-- 告警业务事务已提交、Redis 生命周期事件尚未原子提交时的重放结果。
CREATE TABLE alarm_ingest_outbox (
  source_id   text PRIMARY KEY,
  source_ms   bigint NOT NULL,
  source_seq  bigint NOT NULL,
  result      jsonb NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_alarm_ingest_outbox_cursor
  ON alarm_ingest_outbox(source_ms, source_seq);

-- =====================================================================
-- 4. 通知与降噪配置
-- =====================================================================
CREATE TABLE notify_groups (
  id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name text NOT NULL UNIQUE,
  CONSTRAINT ck_notify_groups_name
    CHECK (char_length(btrim(name)) BETWEEN 1 AND 128 AND name !~ '[[:cntrl:]]')
);

CREATE TABLE notify_members (
  id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  group_id bigint NOT NULL REFERENCES notify_groups(id) ON DELETE CASCADE,
  name     text NOT NULL,
  phone    text,                                 -- 语音 / 短信
  email    text,
  wecom    text,                                 -- 企微账号
  enabled  boolean NOT NULL DEFAULT true,
  CONSTRAINT ck_notify_members_name
    CHECK (char_length(btrim(name)) BETWEEN 1 AND 128 AND name !~ '[[:cntrl:]]'),
  CONSTRAINT ck_notify_members_phone
    CHECK (phone IS NULL OR phone ~ '^\+?[0-9]{6,32}$'),
  CONSTRAINT ck_notify_members_email
    CHECK (
      email IS NULL OR (
        char_length(email) BETWEEN 3 AND 320
        AND email ~ '^[^[:space:]@]+@[^[:space:]@]+\.[^[:space:]@]+$'
      )
    ),
  CONSTRAINT ck_notify_members_wecom
    CHECK (
      wecom IS NULL
      OR (
        char_length(wecom) BETWEEN 1 AND 64
        AND wecom ~ '^[A-Za-z0-9_.@-]+$'
      )
    ),
  CONSTRAINT ck_notify_members_contact
    CHECK (phone IS NOT NULL OR email IS NOT NULL OR wecom IS NOT NULL)
);
CREATE UNIQUE INDEX ux_notify_members_group_name
  ON notify_members(group_id, lower(name));

CREATE TABLE notify_matrix (
  level    smallint PRIMARY KEY CHECK (level BETWEEN 1 AND 5),
  voice    boolean NOT NULL DEFAULT false,
  sms      boolean NOT NULL DEFAULT false,
  wecom    boolean NOT NULL DEFAULT false,
  email    boolean NOT NULL DEFAULT false,
  group_id bigint NOT NULL REFERENCES notify_groups(id)
);

CREATE TABLE notifications (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  dedupe_key text NOT NULL,
  -- 稳定外部流水号；重试复用，供应商支持幂等键时原样透传（issue #57）
  delivery_id uuid NOT NULL DEFAULT gen_random_uuid(),
  alarm_guid text,
  kind       text NOT NULL DEFAULT 'alarm',      -- alarm|remind|recover|storm_summary|selfmon|test
  channel    text NOT NULL,                      -- voice|sms|wecom|email
  receiver   text NOT NULL,
  text       text NOT NULL,                      -- 纯文本发送快照，供重试；不经 API 回显
  status     text NOT NULL DEFAULT 'pending',    -- pending|retrying|sending|sent|failed|cancelled|unknown
  attempt    smallint NOT NULL DEFAULT 0,        -- 已执行次数：初次 + 1/5/15min 三次重试
  next_attempt_at timestamptz DEFAULT now(),
  sent_at    timestamptz,
  error      text,
  detail     text,                               -- 适配器结果分类；含 voice→sms 降级标记
  cost_ms    integer,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_notifications_kind
    CHECK (kind IN ('alarm', 'remind', 'recover', 'storm_summary', 'selfmon', 'test')),
  CONSTRAINT ck_notifications_channel
    CHECK (channel IN ('voice', 'sms', 'wecom', 'email')),
  CONSTRAINT ck_notifications_status
    CHECK (status IN (
      'pending', 'retrying', 'sending', 'sent', 'failed',
      'cancelled', 'unknown'
    )),
  -- unknown 在人工处置前是终态，不得带 due 时间被调度器再次捡起
  CONSTRAINT ck_notifications_unknown_not_due
    CHECK (status <> 'unknown' OR next_attempt_at IS NULL),
  CONSTRAINT ck_notifications_attempt CHECK (attempt >= 0),
  CONSTRAINT ck_notifications_text CHECK (char_length(text) <= 4096)
);
CREATE UNIQUE INDEX ux_notifications_dedupe ON notifications(dedupe_key);
CREATE UNIQUE INDEX ux_notifications_delivery_id ON notifications(delivery_id);
CREATE INDEX idx_notif_unknown ON notifications(updated_at DESC)
  WHERE status = 'unknown';
CREATE INDEX idx_notif_alarm ON notifications(alarm_guid);
CREATE INDEX idx_notif_time  ON notifications(created_at DESC);
CREATE INDEX idx_notif_filter
  ON notifications(channel, status, kind, created_at DESC, id DESC);
CREATE INDEX idx_notif_due   ON notifications(next_attempt_at, id)
  WHERE status IN ('pending', 'retrying');

CREATE TABLE notification_channel_state (
  channel              text PRIMARY KEY,
  consecutive_failures integer NOT NULL DEFAULT 0
    CHECK (consecutive_failures >= 0),
  circuit_open_until   timestamptz,
  updated_at           timestamptz NOT NULL DEFAULT now(),
  CHECK (channel IN ('voice', 'sms', 'wecom', 'email'))
);

CREATE TABLE silence_rules (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  scope_type       text NOT NULL,                -- space | device | point
  scope_id         text NOT NULL,
  include_children boolean NOT NULL DEFAULT true,
  window_type      text NOT NULL,                -- once | daily | weekly
  once_start       timestamptz,
  once_end         timestamptz,
  daily_start      time,                         -- daily/weekly 用；允许跨零点(start>end)
  daily_end        time,
  weekdays         smallint[],                   -- weekly：1-7（周一=1）
  levels           smallint[] NOT NULL DEFAULT '{}', -- 空数组 = 全部级别
  reason           text NOT NULL,
  quick            boolean NOT NULL DEFAULT false, -- 快速静默创建（FR-405）
  enabled          boolean NOT NULL DEFAULT true,
  created_by       text NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_by       text NOT NULL,
  updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX idx_silence_rules_scope
  ON silence_rules(scope_type, scope_id)
  WHERE enabled;

-- =====================================================================
-- 5. Webhook（FR-1001~1005）
-- =====================================================================
CREATE TABLE webhook_endpoints (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name          text NOT NULL,
  url           text NOT NULL,
  secret_enc    text NOT NULL,                   -- 加密存储
  enabled       boolean NOT NULL DEFAULT true,
  level_filter  smallint[] NOT NULL DEFAULT '{1,2,3,4,5}',
  event_filter  text[] NOT NULL DEFAULT '{occur,recover,ack}',
  fail_count    integer NOT NULL DEFAULT 0,      -- 连续失败 20 次自动停用
  disabled_note text,
  created_by    text NOT NULL,
  updated_by    text NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  deleted_at    timestamptz,
  CONSTRAINT ck_webhook_endpoint_name CHECK (
    char_length(name) BETWEEN 1 AND 128
  ),
  CONSTRAINT ck_webhook_endpoint_url CHECK (
    char_length(url) BETWEEN 1 AND 2048
  ),
  CONSTRAINT ck_webhook_endpoint_fail_count CHECK (
    fail_count >= 0
  ),
  CONSTRAINT ck_webhook_endpoint_filters CHECK (
    cardinality(level_filter) BETWEEN 1 AND 5
    AND level_filter <@ ARRAY[1,2,3,4,5]::smallint[]
    AND cardinality(event_filter) BETWEEN 1 AND 3
    AND event_filter <@ ARRAY['occur','recover','ack']::text[]
  )
);

CREATE TABLE webhook_deliveries (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  dedupe_key     text NOT NULL,
  -- Immutable external id; every retry of this row reuses it so receivers can
  -- deduplicate without guessing from business fields (issue #58).
  delivery_id    uuid NOT NULL DEFAULT gen_random_uuid(),
  endpoint_id    bigint NOT NULL REFERENCES webhook_endpoints(id),
  alarm_guid     text,
  event          text NOT NULL,                  -- occur|recover|ack|test
  body           text NOT NULL,                  -- canonical raw JSON, retries reuse exact bytes
  status         text NOT NULL DEFAULT 'pending',-- pending|retrying|sent|failed
  attempt        smallint NOT NULL DEFAULT 0,
  next_attempt_at timestamptz DEFAULT now(),
  http_code      integer,
  cost_ms        integer,
  error          text,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_webhook_deliveries_event CHECK (
    event IN ('occur','recover','ack','test')
  ),
  CONSTRAINT ck_webhook_deliveries_status CHECK (
    status IN ('pending','retrying','sending','sent','failed')
  ),
  CONSTRAINT ck_webhook_deliveries_attempt CHECK (
    attempt BETWEEN 0 AND 4
  ),
  CONSTRAINT ck_webhook_deliveries_body CHECK (
    octet_length(body) BETWEEN 2 AND 65536
  ),
  CONSTRAINT ck_webhook_deliveries_due CHECK (
    (status IN ('pending','retrying') AND next_attempt_at IS NOT NULL)
    OR (status IN ('sending','sent','failed') AND next_attempt_at IS NULL)
  ),
  CONSTRAINT ck_webhook_deliveries_alarm CHECK (
    (event = 'test' AND alarm_guid IS NULL)
    OR (event <> 'test' AND alarm_guid IS NOT NULL)
  )
);
CREATE UNIQUE INDEX ux_webhook_deliveries_dedupe
  ON webhook_deliveries(dedupe_key);
CREATE INDEX idx_whd_time ON webhook_deliveries(created_at DESC);
CREATE INDEX idx_whd_due ON webhook_deliveries(next_attempt_at, id)
  WHERE status IN ('pending', 'retrying');
-- 留存 90 天：由后台清理任务执行（非 hypertable）

-- =====================================================================
-- 6. 任务表
-- =====================================================================
CREATE TABLE sync_jobs (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  trigger    text NOT NULL,                      -- startup | schedule | manual
  started_at timestamptz NOT NULL DEFAULT now(),
  ended_at   timestamptz,
  status     text NOT NULL DEFAULT 'running',    -- running|success|failed
  stats      jsonb,                              -- {added, changed, deleted, spaces, devices, points}
  error      text
);

CREATE TABLE backfill_jobs (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind          text NOT NULL,                   -- data|alarm|init_data|init_alarm
  window_start  timestamptz NOT NULL,
  window_end    timestamptz NOT NULL,
  status        text NOT NULL DEFAULT 'queued',  -- queued|running|success|failed
  batches_total integer,
  batches_done  integer NOT NULL DEFAULT 0,
  trigger       text NOT NULL,                   -- reconnect|manual|deploy
  request_key   text,                            -- reconnect Stream idempotency key
  error         text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  ended_at      timestamptz
);
CREATE UNIQUE INDEX ux_backfill_request_slice
  ON backfill_jobs(request_key, kind, window_start, window_end)
  WHERE request_key IS NOT NULL;

CREATE TABLE export_jobs (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind       text NOT NULL
             CONSTRAINT ck_export_jobs_kind
             CHECK (kind IN ('point_data','alarm_list')),
  params     jsonb NOT NULL
             CONSTRAINT ck_export_jobs_params
             CHECK (
               jsonb_typeof(params) = 'object'
               AND octet_length(params::text) <= 8192
             ),
  status     text NOT NULL DEFAULT 'queued'
             CONSTRAINT ck_export_jobs_status
             CHECK (status IN ('queued','running','success','failed')),
  file_path  text,
  row_count  integer,
  error      text,
  created_by text NOT NULL
             CONSTRAINT ck_export_jobs_created_by
             CHECK (
               length(btrim(created_by)) BETWEEN 1 AND 256
             ),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz,
  CONSTRAINT ck_export_jobs_file_path CHECK (
    file_path IS NULL
    OR (
      length(file_path) BETWEEN 1 AND 255
      AND file_path ~ '^export-[0-9]+-[0-9a-f]{32}[.]xlsx$'
    )
  ),
  CONSTRAINT ck_export_jobs_error CHECK (
    error IS NULL OR length(error) BETWEEN 1 AND 128
  ),
  CONSTRAINT ck_export_jobs_state CHECK (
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
  )
);
CREATE INDEX idx_export_jobs_pending
  ON export_jobs(status, created_at, id);
CREATE INDEX idx_export_jobs_user
  ON export_jobs(created_by, created_at DESC, id DESC);

-- =====================================================================
-- 7. 用户 / 审计 / 配置
-- =====================================================================
CREATE TABLE users (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  username     text NOT NULL UNIQUE,             -- AD sAMAccountName
  display_name text,
  role         text NOT NULL CHECK (role IN ('admin','viewer')),
  last_login   timestamptz,
  enabled      boolean NOT NULL DEFAULT true,
  -- Bumped on disable / role change / admin revoke so already-issued JWTs and
  -- established WebSocket sessions stop being accepted (issue #53).
  auth_version integer NOT NULL DEFAULT 1 CHECK (auth_version >= 1)
);

-- API 侧 mutation（确认 / 关闭 / 静默）的 WebSocket 事件出箱：与业务状态同事务
-- 写入，独立 publisher 投递 Redis；提交成功而 Redis 不可用时事件留在这里重放。
CREATE TABLE ws_event_outbox (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  event_id    uuid NOT NULL DEFAULT gen_random_uuid(),
  channel     text NOT NULL,
  payload     text NOT NULL,
  attempt     smallint NOT NULL DEFAULT 0,
  next_attempt_at timestamptz NOT NULL DEFAULT now(),
  last_error  text,
  created_at  timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_ws_event_outbox_channel CHECK (
    channel IN ('overview', 'alarms', 'system')
    OR channel LIKE 'device:%'
  ),
  CONSTRAINT ck_ws_event_outbox_payload CHECK (
    octet_length(payload) BETWEEN 2 AND 1048576
  ),
  CONSTRAINT ck_ws_event_outbox_attempt CHECK (attempt >= 0)
);
CREATE UNIQUE INDEX ux_ws_event_outbox_event_id ON ws_event_outbox(event_id);
CREATE INDEX idx_ws_event_outbox_due ON ws_event_outbox(next_attempt_at, id);

CREATE TABLE audit_logs (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  created_at  timestamptz NOT NULL DEFAULT now(),
  username    text NOT NULL,
  action      text NOT NULL,                     -- login|ack|close|silence_create|config_change|sync|export|...
  object_type text,
  object_id   text,
  before      jsonb,
  after       jsonb,
  client_ip   text
);
CREATE INDEX idx_audit_time ON audit_logs(created_at DESC);
CREATE INDEX idx_audit_username_time
  ON audit_logs(lower(username), created_at DESC, id DESC);
CREATE INDEX idx_audit_action_time
  ON audit_logs(action, created_at DESC, id DESC);
CREATE INDEX idx_audit_object
  ON audit_logs(object_type, object_id, created_at DESC)
  WHERE object_id IS NOT NULL;
-- 保留 ≥180 天（等保对齐）：默认不自动删除

CREATE TABLE app_settings (
  key        text PRIMARY KEY,
  value      jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  updated_by text
);

-- =====================================================================
-- 8. 种子数据（默认矩阵 = PRD §5.5；参数 = PRD 各默认值）
-- =====================================================================
INSERT INTO notify_groups(name) VALUES ('动环运维组');

INSERT INTO notify_matrix(level, voice, sms, wecom, email, group_id) VALUES
  (1, true,  true,  true,  true,  1),
  (2, true,  true,  true,  true,  1),
  (3, false, true,  true,  true,  1),
  (4, false, false, true,  true,  1),
  (5, false, false, true,  false, 1);

INSERT INTO app_settings(key, value) VALUES
  ('ems',            '{"base_url":"","username":"","password_enc":"","version":"20170714124155","recv_host":"","recv_port":8800,"allowed_sources":[],"trusted_proxies":[]}'),
  ('heartbeat',      '{"interval_s":15,"fail_threshold":2}'),
  ('debounce',       '{"window_min":5}'),
  ('storm',          '{"global_per_min":50,"device_per_min":10,"summary_interval_min":5}'),
  ('remind',         '{"levels":[1,2],"interval_min":30}'),
  ('recover_notice', '{"enabled":true,"levels":[1,2,3],"channels":["wecom"]}'),
  ('freshness',      '{"data_stall_alarm_s":60}'),
  ('backfill',       '{"batch_points":100,"batch_gap_s":2,"init_data_days":7,"init_alarm_days":30}'),
  ('reconcile',      '{"daily_at":"02:30"}'),
  ('voice',          '{"provider":"none","fallback":"sms"}'),
  ('webhook',        '{"allowed_cidrs":["10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"],"allowed_ports":[80,443]}'),
  ('wecom',          '{"mode":"group_robot","webhook_url":""}'),
  ('smtp',           '{"host":"","port":465,"user":"","password_enc":"","from":""}'),
  ('sms',            '{"base_url":"","app_key":"","app_secret_enc":""}');

-- alarms is created before silence_rules; attach FK after both exist (issue #31).
ALTER TABLE alarms
  DROP CONSTRAINT IF EXISTS alarms_silence_rule_id_fkey;
ALTER TABLE alarms
  ADD CONSTRAINT alarms_silence_rule_id_fkey
  FOREIGN KEY (silence_rule_id)
  REFERENCES silence_rules (id)
  ON DELETE SET NULL;
