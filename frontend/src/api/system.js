import { apiClient } from "./client.js";


const JOB_KINDS = new Set(["sync", "backfill", "all"]);
const SYNC_TRIGGERS = new Set(["startup", "schedule", "manual"]);
const BACKFILL_KINDS = new Set([
  "data",
  "alarm",
  "init_data",
  "init_alarm",
]);
const BACKFILL_TRIGGERS = new Set(["reconnect", "manual", "deploy"]);
const JOB_STATUSES = new Set(["queued", "running", "success", "failed"]);
const RECONCILE_STATUSES = new Set(["never", "running", "success", "failed"]);
const RECONCILE_TRIGGERS = new Set([
  "schedule",
  "backfill",
  "manual",
  "reconnect",
]);
const SETTING_KEYS = [
  "ems",
  "heartbeat",
  "debounce",
  "storm",
  "remind",
  "recover_notice",
  "freshness",
  "backfill",
  "reconcile",
  "voice",
  "webhook",
  "wecom",
  "smtp",
  "sms",
];
const PATCH_FIELDS = {
  ems: new Set([
    "base_url",
    "username",
    "password",
    "version",
    "recv_host",
    "recv_port",
    "allowed_sources",
    "trusted_proxies",
  ]),
  heartbeat: new Set(["interval_s", "fail_threshold"]),
  debounce: new Set(["window_min"]),
  storm: new Set([
    "global_per_min",
    "device_per_min",
    "summary_interval_min",
  ]),
  remind: new Set(["levels", "interval_min"]),
  recover_notice: new Set(["enabled", "levels", "channels"]),
  freshness: new Set(["data_stall_alarm_s"]),
  backfill: new Set([
    "batch_points",
    "batch_gap_s",
    "init_data_days",
    "init_alarm_days",
  ]),
  reconcile: new Set(["daily_at"]),
  voice: new Set(["provider", "fallback"]),
  webhook: new Set(["allowed_cidrs", "allowed_ports"]),
  wecom: new Set(["mode", "webhook_url"]),
  smtp: new Set(["host", "port", "user", "password", "from"]),
  sms: new Set(["base_url", "app_key", "app_secret"]),
};
// openapi.yaml SystemSettingsPatch：ems 字符串上限逐字段对齐
// （username/version 契约 maxLength 128，与 GET 校验一致）。
const EMS_PATCH_STRING_LIMITS = {
  base_url: 2_048,
  username: 128,
  version: 128,
  recv_host: 253,
};
// 契约中的枚举字段逐一对齐，保证前端放行的 PATCH 值必被服务端接受。
const PATCH_ENUMS = {
  "heartbeat.interval_s": [15],
  "heartbeat.fail_threshold": [2],
  "backfill.batch_points": [100],
  "voice.provider": ["none"],
  "voice.fallback": ["sms"],
  "wecom.mode": ["group_robot"],
};
const PATCH_INTEGER_RANGES = {
  "storm.global_per_min": [1, 100_000],
  "storm.device_per_min": [1, 100_000],
  "freshness.data_stall_alarm_s": [60, 3_600],
  "backfill.init_data_days": [0, 7],
  "backfill.init_alarm_days": [1, 30],
  "smtp.port": [1, 65_535],
};
const PATCH_NUMBER_RANGES = {
  "debounce.window_min": [0.01, 1_440],
  "storm.summary_interval_min": [0.01, 1_440],
  "remind.interval_min": [0.01, 1_440],
  "backfill.batch_gap_s": [2, 60],
};
// 契约中的定长枚举数组：长度与元素枚举双重约束。
const PATCH_ARRAY_ENUMS = {
  "remind.levels": { length: 2, items: [1, 2] },
  "recover_notice.levels": { length: 3, items: [1, 2, 3] },
  "recover_notice.channels": { length: 1, items: ["wecom"] },
};
// openapi.yaml SystemSettingsPatch：密钥/地址类字符串的 [min, max]，
// 未列出的字符串字段保持 [1, 256]。
const PATCH_STRING_LIMITS = {
  "wecom.webhook_url": [1, 2_048],
  "smtp.host": [1, 253],
  "smtp.user": [1, 256],
  "smtp.password": [1, 4_096],
  "smtp.from": [3, 320],
  "sms.base_url": [1, 2_048],
  "sms.app_key": [1, 256],
  "sms.app_secret": [1, 4_096],
};


export function fetchSystemHealth() {
  return apiClient
    .get("/system/health")
    .then(({ data }) => normalizeSystemHealth(data));
}


export function fetchSystemJobs(kind = "all") {
  selected(kind, JOB_KINDS, "job kind");
  return apiClient
    .get("/system/jobs", { params: { kind } })
    .then(({ data }) => normalizeSystemJobs(data));
}


export function runSystemSync() {
  return apiClient
    .post("/system/sync")
    .then(({ data }) => normalizeSyncJob(data));
}


export function runSystemInitialization({
  alarmDays = 30,
  dataDays = 7,
} = {}) {
  integer(alarmDays, "alarm days", 1, 30);
  integer(dataDays, "data days", 0, 7);
  return apiClient
    .post("/system/initialize", {
      alarm_days: alarmDays,
      data_days: dataDays,
    })
    .then(({ data }) => normalizeBackfillJobs(data));
}


export function runSystemBackfill({
  kind,
  windowStart,
  windowEnd,
  pointIds = null,
}) {
  selected(kind, new Set(["data", "alarm", "both"]), "backfill kind");
  const start = awareDate(windowStart, "window start");
  const end = awareDate(windowEnd, "window end");
  if (Date.parse(end) <= Date.parse(start)) {
    throw new TypeError("invalid backfill window");
  }
  let ids = null;
  if (pointIds !== null) {
    if (!Array.isArray(pointIds) || pointIds.length > 100) {
      throw new TypeError("invalid point ids");
    }
    ids = pointIds.map((item) => string(item, "point id", 1, 256));
    if (new Set(ids).size !== ids.length) {
      throw new TypeError("invalid point ids");
    }
  }
  return apiClient
    .post("/system/backfill", {
      kind,
      window_start: start,
      window_end: end,
      point_ids: ids,
    })
    .then(({ data }) => normalizeBackfillJobs(data));
}


export function fetchSystemSettings() {
  return apiClient
    .get("/settings")
    .then(({ data }) => normalizeSystemSettings(data));
}


export function updateSystemSettings(patch) {
  const payload = settingsPatch(patch);
  return apiClient
    .put("/settings", payload)
    .then(({ data }) => normalizeSystemSettings(data));
}


export function fetchAuditLogs({
  username = "",
  action = "",
  begin = null,
  end = null,
  page = 1,
  pageSize = 20,
} = {}) {
  const normalizedUsername = string(username, "username", 0, 256);
  const normalizedAction = string(action, "action", 0, 64);
  integer(page, "page", 1, 1_000_000);
  integer(pageSize, "page size", 1, 100);
  const normalizedBegin = begin === null
    ? null
    : new Date(awareDate(begin, "audit begin")).toISOString();
  const normalizedEnd = end === null
    ? null
    : new Date(awareDate(end, "audit end")).toISOString();
  if (
    normalizedBegin !== null
    && normalizedEnd !== null
    && Date.parse(normalizedEnd) <= Date.parse(normalizedBegin)
  ) {
    throw new TypeError("invalid audit window");
  }
  return apiClient
    .get("/audit", {
      params: {
        username: normalizedUsername || null,
        action: normalizedAction || null,
        begin: normalizedBegin,
        end: normalizedEnd,
        page,
        page_size: pageSize,
      },
    })
    .then(({ data }) => normalizeAuditPage(data));
}


export function normalizeSystemHealth(payload) {
  exactObject(
    payload,
    [
      "ems_session",
      "data_push",
      "alarm_push",
      "reconcile",
      "queue",
      "storm_active",
      "selfmon",
    ],
    "system health",
  );
  const session = payload.ems_session;
  exactObject(
    session,
    [
      "online",
      "connected_since",
      "last_heartbeat_at",
      "heartbeat_streak",
      "token_refreshed_at",
    ],
    "EMS health",
  );
  bool(session.online, "online");
  optionalDate(session.connected_since, "connected since");
  optionalDate(session.last_heartbeat_at, "last heartbeat");
  integer(session.heartbeat_streak, "heartbeat streak", 0, Number.MAX_SAFE_INTEGER);
  optionalDate(session.token_refreshed_at, "token refreshed");
  if (
    !session.online
    && (session.connected_since !== null || session.token_refreshed_at !== null)
  ) {
    throw new TypeError("invalid system health");
  }

  const data = payload.data_push;
  exactObject(
    data,
    [
      "last_at",
      "period",
      "pages",
      "latency_ms",
      "rows_today",
      "stalled",
    ],
    "data push health",
  );
  optionalDate(data.last_at, "data last");
  optionalInteger(data.period, "data period", 0, Number.MAX_SAFE_INTEGER);
  optionalInteger(data.pages, "data pages", 0, Number.MAX_SAFE_INTEGER);
  optionalInteger(data.latency_ms, "data latency", 0, Number.MAX_SAFE_INTEGER);
  integer(data.rows_today, "rows today", 0, Number.MAX_SAFE_INTEGER);
  bool(data.stalled, "data stalled");

  const alarm = payload.alarm_push;
  exactObject(
    alarm,
    ["last_at", "today_occur", "today_recover"],
    "alarm push health",
  );
  optionalDate(alarm.last_at, "alarm last");
  integer(alarm.today_occur, "alarm occur", 0, Number.MAX_SAFE_INTEGER);
  integer(alarm.today_recover, "alarm recover", 0, Number.MAX_SAFE_INTEGER);

  const reconcile = payload.reconcile;
  exactObject(
    reconcile,
    ["status", "last_at", "fixed", "trigger"],
    "reconcile health",
  );
  selected(reconcile.status, RECONCILE_STATUSES, "reconcile status");
  optionalDate(reconcile.last_at, "reconcile time");
  integer(reconcile.fixed, "reconcile fixed", 0, Number.MAX_SAFE_INTEGER);
  if (reconcile.trigger !== null) {
    selected(reconcile.trigger, RECONCILE_TRIGGERS, "reconcile trigger");
  }
  if (reconcile.status === "never" && (
    reconcile.last_at !== null
    || reconcile.trigger !== null
    || reconcile.fixed !== 0
  )) {
    throw new TypeError("invalid system health");
  }

  const queue = payload.queue;
  exactObject(queue, ["backlog", "peak_today", "rate_per_s"], "queue health");
  integer(queue.backlog, "queue backlog", 0, Number.MAX_SAFE_INTEGER);
  integer(queue.peak_today, "queue peak", 0, Number.MAX_SAFE_INTEGER);
  number(queue.rate_per_s, "queue rate", 0, 1_000_000);
  if (queue.peak_today < queue.backlog) {
    throw new TypeError("invalid system health");
  }

  bool(payload.storm_active, "storm active");
  const selfmon = payload.selfmon;
  exactObject(
    selfmon,
    [
      "credentials_ok",
      "channels_ok",
      "webhooks_ok",
      "disk_used_pct",
      "last_backup_at",
    ],
    "self monitoring",
  );
  bool(selfmon.credentials_ok, "credential health");
  bool(selfmon.channels_ok, "channel health");
  bool(selfmon.webhooks_ok, "webhook health");
  number(selfmon.disk_used_pct, "disk usage", 0, 100);
  optionalDate(selfmon.last_backup_at, "last backup");
  return structuredClone(payload);
}


export function normalizeSystemJobs(payload) {
  exactObject(payload, ["sync", "backfill"], "system jobs");
  if (
    !Array.isArray(payload.sync)
    || !Array.isArray(payload.backfill)
    || payload.sync.length > 100
    || payload.backfill.length > 100
  ) {
    throw new TypeError("invalid system jobs");
  }
  return {
    sync: payload.sync.map(normalizeSyncJob),
    backfill: normalizeBackfillJobs(payload.backfill),
  };
}


export function normalizeSyncJob(item) {
  exactObject(
    item,
    [
      "id",
      "trigger",
      "started_at",
      "ended_at",
      "status",
      "stats",
      "error",
    ],
    "sync job",
  );
  integer(item.id, "sync id", 1, Number.MAX_SAFE_INTEGER);
  selected(item.trigger, SYNC_TRIGGERS, "sync trigger");
  selected(item.status, new Set(["running", "success", "failed"]), "sync status");
  awareDate(item.started_at, "sync start");
  optionalDate(item.ended_at, "sync end");
  optionalObject(item.stats, "sync stats");
  optionalString(item.error, "sync error", 1, 256);
  return structuredClone(item);
}


export function normalizeBackfillJobs(payload) {
  if (!Array.isArray(payload) || payload.length > 100) {
    throw new TypeError("invalid backfill jobs");
  }
  return payload.map((item) => {
    exactObject(
      item,
      [
        "id",
        "kind",
        "window_start",
        "window_end",
        "status",
        "batches_total",
        "batches_done",
        "trigger",
        "error",
        "created_at",
        "ended_at",
      ],
      "backfill job",
    );
    integer(item.id, "backfill id", 1, Number.MAX_SAFE_INTEGER);
    selected(item.kind, BACKFILL_KINDS, "backfill kind");
    selected(item.status, JOB_STATUSES, "backfill status");
    selected(item.trigger, BACKFILL_TRIGGERS, "backfill trigger");
    awareDate(item.window_start, "backfill start");
    awareDate(item.window_end, "backfill end");
    awareDate(item.created_at, "backfill created");
    optionalDate(item.ended_at, "backfill ended");
    optionalInteger(item.batches_total, "batches total", 0, Number.MAX_SAFE_INTEGER);
    integer(item.batches_done, "batches done", 0, Number.MAX_SAFE_INTEGER);
    if (
      item.batches_total !== null
      && item.batches_done > item.batches_total
    ) {
      throw new TypeError("invalid backfill job");
    }
    optionalString(item.error, "backfill error", 1, 256);
    return structuredClone(item);
  });
}


export function normalizeSystemSettings(payload) {
  exactObject(payload, SETTING_KEYS, "system settings");
  const ems = payload.ems;
  exactObject(
    ems,
    [
      "base_url",
      "username",
      "version",
      "recv_host",
      "recv_port",
      "allowed_sources",
      "trusted_proxies",
      "password_configured",
    ],
    "EMS settings",
  );
  string(ems.base_url, "EMS URL", 0, 2_048);
  if (ems.base_url && !/^https?:\/\//u.test(ems.base_url)) {
    throw new TypeError("invalid system settings");
  }
  string(ems.username, "EMS username", 0, 128);
  string(ems.version, "EMS version", 1, 128);
  string(ems.recv_host, "receiver host", 0, 253);
  integer(ems.recv_port, "receiver port", 1, 65_535);
  stringArray(ems.allowed_sources, "allowed sources", 0, 64, 64);
  stringArray(ems.trusted_proxies, "trusted proxies", 0, 64, 64);
  bool(ems.password_configured, "password configured");

  settingObject(payload.heartbeat, ["interval_s", "fail_threshold"], "heartbeat");
  integer(payload.heartbeat.interval_s, "heartbeat interval", 15, 15);
  integer(payload.heartbeat.fail_threshold, "heartbeat threshold", 2, 2);
  settingObject(payload.debounce, ["window_min"], "debounce");
  number(payload.debounce.window_min, "debounce window", 0.01, 1_440);
  settingObject(
    payload.storm,
    ["global_per_min", "device_per_min", "summary_interval_min"],
    "storm",
  );
  integer(payload.storm.global_per_min, "global storm threshold", 1, 100_000);
  integer(payload.storm.device_per_min, "device storm threshold", 1, 100_000);
  number(payload.storm.summary_interval_min, "storm summary", 0.01, 1_440);
  settingObject(payload.remind, ["levels", "interval_min"], "remind");
  integerArray(payload.remind.levels, "remind levels", [1, 2]);
  number(payload.remind.interval_min, "remind interval", 0.01, 1_440);
  settingObject(
    payload.recover_notice,
    ["enabled", "levels", "channels"],
    "recover notice",
  );
  bool(payload.recover_notice.enabled, "recover enabled");
  integerArray(payload.recover_notice.levels, "recover levels", [1, 2, 3]);
  if (
    !Array.isArray(payload.recover_notice.channels)
    || payload.recover_notice.channels.length !== 1
    || payload.recover_notice.channels[0] !== "wecom"
  ) {
    throw new TypeError("invalid system settings");
  }
  settingObject(payload.freshness, ["data_stall_alarm_s"], "freshness");
  integer(payload.freshness.data_stall_alarm_s, "freshness threshold", 60, 3_600);
  settingObject(
    payload.backfill,
    ["batch_points", "batch_gap_s", "init_data_days", "init_alarm_days"],
    "backfill",
  );
  integer(payload.backfill.batch_points, "batch points", 100, 100);
  number(payload.backfill.batch_gap_s, "batch gap", 2, 60);
  integer(payload.backfill.init_data_days, "init data days", 0, 7);
  integer(payload.backfill.init_alarm_days, "init alarm days", 1, 30);
  settingObject(payload.reconcile, ["daily_at"], "reconcile");
  if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/u.test(payload.reconcile.daily_at)) {
    throw new TypeError("invalid system settings");
  }
  settingObject(payload.voice, ["provider", "fallback"], "voice");
  if (payload.voice.provider !== "none" || payload.voice.fallback !== "sms") {
    throw new TypeError("invalid system settings");
  }
  settingObject(payload.webhook, ["allowed_cidrs", "allowed_ports"], "webhook");
  stringArray(payload.webhook.allowed_cidrs, "allowed CIDRs", 1, 64, 64);
  if (
    !Array.isArray(payload.webhook.allowed_ports)
    || payload.webhook.allowed_ports.length < 1
    || payload.webhook.allowed_ports.length > 64
  ) {
    throw new TypeError("invalid system settings");
  }
  payload.webhook.allowed_ports.forEach((port) =>
    integer(port, "allowed port", 1, 65_535));
  settingObject(payload.wecom, ["mode", "webhook_configured"], "wecom");
  if (payload.wecom.mode !== "group_robot") {
    throw new TypeError("invalid system settings");
  }
  bool(payload.wecom.webhook_configured, "wecom webhook configured");
  settingObject(
    payload.smtp,
    ["host", "port", "user", "password_configured", "from"],
    "smtp",
  );
  string(payload.smtp.host, "SMTP host", 0, 253);
  integer(payload.smtp.port, "SMTP port", 1, 65_535);
  string(payload.smtp.user, "SMTP user", 0, 256);
  bool(payload.smtp.password_configured, "SMTP password configured");
  string(payload.smtp.from, "SMTP from", 0, 320);
  settingObject(
    payload.sms,
    ["base_url", "app_key", "app_secret_configured"],
    "sms",
  );
  string(payload.sms.base_url, "SMS URL", 0, 2_048);
  string(payload.sms.app_key, "SMS app key", 0, 256);
  bool(payload.sms.app_secret_configured, "SMS secret configured");
  return structuredClone(payload);
}


export function normalizeAuditPage(payload) {
  exactObject(payload, ["page", "page_size", "total", "items"], "audit page");
  integer(payload.page, "audit page", 1, 1_000_000);
  integer(payload.page_size, "audit page size", 1, 100);
  integer(payload.total, "audit total", 0, Number.MAX_SAFE_INTEGER);
  if (!Array.isArray(payload.items) || payload.items.length > payload.page_size) {
    throw new TypeError("invalid audit page");
  }
  return {
    page: payload.page,
    page_size: payload.page_size,
    total: payload.total,
    items: payload.items.map((item) => {
      exactObject(
        item,
        [
          "id",
          "created_at",
          "username",
          "action",
          "object_type",
          "object_id",
          "before",
          "after",
          "client_ip",
        ],
        "audit row",
      );
      integer(item.id, "audit id", 1, Number.MAX_SAFE_INTEGER);
      awareDate(item.created_at, "audit created");
      string(item.username, "audit username", 1, 256);
      string(item.action, "audit action", 1, 64);
      optionalString(item.object_type, "object type", 1, 128);
      optionalString(item.object_id, "object id", 1, 512);
      optionalObject(item.before, "audit before");
      optionalObject(item.after, "audit after");
      optionalString(item.client_ip, "client IP", 0, 256);
      const serialized = JSON.stringify([item.before, item.after]);
      if (serialized.length > 131_072) {
        throw new TypeError("invalid audit page");
      }
      return structuredClone(item);
    }),
  };
}


function settingsPatch(raw) {
  if (!isObject(raw)) throw new TypeError("invalid system settings");
  const keys = Object.keys(raw);
  if (
    keys.length < 1
    || keys.some((key) => !SETTING_KEYS.includes(key))
  ) {
    throw new TypeError("invalid system settings");
  }
  const result = {};
  for (const key of keys) {
    const value = raw[key];
    if (
      !isObject(value)
      || Object.keys(value).length < 1
      || Object.keys(value).some((field) => !PATCH_FIELDS[key].has(field))
    ) {
      throw new TypeError("invalid system settings");
    }
    result[key] = structuredClone(value);
  }
  if (result.ems) {
    for (const [key, maximum] of Object.entries(EMS_PATCH_STRING_LIMITS)) {
      if (key in result.ems) string(result.ems[key], key, 1, maximum);
    }
    if ("password" in result.ems) {
      string(result.ems.password, "password", 1, 1_024);
    }
    if ("recv_port" in result.ems) {
      integer(result.ems.recv_port, "receiver port", 1, 65_535);
    }
    for (const key of ["allowed_sources", "trusted_proxies"]) {
      if (key in result.ems) stringArray(result.ems[key], key, 0, 64, 64);
    }
  }
  for (const [key, fields] of Object.entries(result)) {
    if (key === "ems") continue;
    for (const [field, value] of Object.entries(fields)) {
      settingsPatchField(`${key}.${field}`, field, value);
    }
  }
  return result;
}


// 非 ems 段逐字段按 openapi.yaml SystemSettingsPatch 校验：枚举、整数/
// 数值域、定长枚举数组与字符串长度缺一即拒，杜绝"已保存却提示失败"。
function settingsPatchField(path, field, value) {
  const enums = PATCH_ENUMS[path];
  if (enums) {
    if (!enums.includes(value)) throw new TypeError(`invalid ${field}`);
    return;
  }
  const integerRange = PATCH_INTEGER_RANGES[path];
  if (integerRange) {
    integer(value, field, integerRange[0], integerRange[1]);
    return;
  }
  const numberRange = PATCH_NUMBER_RANGES[path];
  if (numberRange) {
    number(value, field, numberRange[0], numberRange[1]);
    return;
  }
  const arrayEnums = PATCH_ARRAY_ENUMS[path];
  if (arrayEnums) {
    if (
      !Array.isArray(value)
      || value.length !== arrayEnums.length
      || value.some((item) => !arrayEnums.items.includes(item))
    ) {
      throw new TypeError(`invalid ${field}`);
    }
    return;
  }
  if (path === "webhook.allowed_cidrs") {
    stringArray(value, field, 1, 64, 64);
    return;
  }
  if (path === "webhook.allowed_ports") {
    if (
      !Array.isArray(value)
      || value.length < 1
      || value.length > 64
      || new Set(value).size !== value.length
    ) {
      throw new TypeError(`invalid ${field}`);
    }
    value.forEach((port) => integer(port, field, 1, 65_535));
    return;
  }
  if (path === "reconcile.daily_at") {
    string(value, field, 1, 256);
    if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/u.test(value)) {
      throw new TypeError(`invalid ${field}`);
    }
    return;
  }
  if (path === "recover_notice.enabled") {
    bool(value, field);
    return;
  }
  const [minimum, maximum] = PATCH_STRING_LIMITS[path] ?? [1, 256];
  string(value, field, minimum, maximum);
}


function settingObject(value, keys, field) {
  exactObject(value, keys, `${field} settings`);
}


function exactObject(value, keys, field) {
  if (!isObject(value)) throw new TypeError(`invalid ${field}`);
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  if (
    actual.length !== expected.length
    || actual.some((key, index) => key !== expected[index])
  ) {
    throw new TypeError(`invalid ${field}`);
  }
}


function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}


function selected(value, options, field) {
  if (typeof value !== "string" || !options.has(value)) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}


function string(value, field, minimum, maximum) {
  if (
    typeof value !== "string"
    || value.length < minimum
    || value.length > maximum
    // eslint-disable-next-line no-control-regex -- intentional C0 control-character rejection
    || /[\u0000-\u001f\u007f]/u.test(value)
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}


function optionalString(value, field, minimum, maximum) {
  if (value === null) return null;
  return string(value, field, minimum, maximum);
}


function integer(value, field, minimum, maximum) {
  if (
    !Number.isSafeInteger(value)
    || value < minimum
    || value > maximum
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}


function optionalInteger(value, field, minimum, maximum) {
  if (value === null) return null;
  return integer(value, field, minimum, maximum);
}


function number(value, field, minimum, maximum) {
  if (
    typeof value !== "number"
    || !Number.isFinite(value)
    || value < minimum
    || value > maximum
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}


function bool(value, field) {
  if (typeof value !== "boolean") {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}


function awareDate(value, field) {
  string(value, field, 1, 64);
  if (
    !/(?:Z|[+-]\d{2}:\d{2})$/u.test(value)
    || !Number.isFinite(Date.parse(value))
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}


function optionalDate(value, field) {
  if (value === null) return null;
  return awareDate(value, field);
}


function optionalObject(value, field) {
  if (value === null) return null;
  if (!isObject(value)) throw new TypeError(`invalid ${field}`);
  return value;
}


function stringArray(value, field, minimum, maximum, itemMaximum) {
  if (
    !Array.isArray(value)
    || value.length < minimum
    || value.length > maximum
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  value.forEach((item) => string(item, field, 1, itemMaximum));
  if (new Set(value).size !== value.length) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}


function integerArray(value, field, expected) {
  if (
    !Array.isArray(value)
    || value.length !== expected.length
    || value.some((item, index) => item !== expected[index])
  ) {
    throw new TypeError(`invalid ${field}`);
  }
}
