import { apiClient } from "./client.js";


const CHANNELS = new Set(["voice", "sms", "wecom", "email"]);
const STATUSES = new Set([
  "pending",
  "retrying",
  "sent",
  "failed",
  "cancelled",
]);
const KINDS = new Set([
  "alarm",
  "remind",
  "recover",
  "storm_summary",
  "selfmon",
  "test",
]);
const PHONE = /^\+?[0-9]{6,32}$/u;
const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/u;
const WECOM = /^[A-Za-z0-9_.@-]{1,64}$/u;
const DETAIL = /^[a-z0-9_:;-]{1,128}$/u;
const LINK = /(?:https?:\/\/|www\.)/iu;


export function fetchNotifyMatrix() {
  return apiClient
    .get("/notify/matrix")
    .then(({ data }) => normalizeMatrix(data));
}


export function updateNotifyMatrix(rows) {
  const payload = normalizeMatrix(rows);
  return apiClient
    .put("/notify/matrix", payload)
    .then(({ data }) => normalizeMatrix(data));
}


export function fetchNotifyGroups() {
  return apiClient
    .get("/notify/groups")
    .then(({ data }) => normalizeGroups(data));
}


export function createNotifyGroup(draft) {
  const payload = groupDraft(draft);
  return apiClient
    .post("/notify/groups", payload)
    .then(({ data }) => normalizeGroup(data));
}


export function updateNotifyGroup(groupId, draft) {
  integer(groupId, "group id", 1, Number.MAX_SAFE_INTEGER);
  const payload = groupDraft(draft);
  return apiClient
    .put(`/notify/groups/${groupId}`, payload)
    .then(({ data }) => normalizeGroup(data));
}


export function deleteNotifyGroup(groupId) {
  integer(groupId, "group id", 1, Number.MAX_SAFE_INTEGER);
  return apiClient.delete(`/notify/groups/${groupId}`).then(({ data }) => {
    exactObject(data, ["ok"], "delete response");
    if (data.ok !== true) throw new TypeError("invalid delete response");
    return data;
  });
}


export function fetchNotificationTemplate(level = 1) {
  integer(level, "level", 1, 5);
  return apiClient
    .get("/notify/template-preview", { params: { level } })
    .then(({ data }) => normalizeTemplate(data));
}


export function sendNotificationTest({
  channel,
  memberId,
  text: message,
}) {
  const normalizedChannel = choice(channel, CHANNELS, "channel");
  integer(memberId, "member id", 1, Number.MAX_SAFE_INTEGER);
  const normalizedText = text(message, "text", 1, 500, true);
  if (LINK.test(normalizedText)) {
    // PRD D13：通知模板与文本均为纯文本，不得包含链接
    throw new TypeError("通知模板/文本不得包含链接");
  }
  return apiClient
    .post("/notify/test", {
      channel: normalizedChannel,
      member_id: memberId,
      text: normalizedText,
    })
    .then(({ data }) => normalizeNotification(data));
}


export function fetchNotificationLogs({
  channel = null,
  status = null,
  kind = null,
  q = "",
  page = 1,
  pageSize = 10,
} = {}) {
  const normalizedChannel = optionalChoice(
    channel,
    CHANNELS,
    "channel",
  );
  const normalizedStatus = optionalChoice(
    status,
    STATUSES,
    "status",
  );
  const normalizedKind = optionalChoice(kind, KINDS, "kind");
  const normalizedQuery = text(q, "query", 0, 128);
  integer(page, "page", 1, 1_000_000);
  integer(pageSize, "page size", 1, 200);
  return apiClient
    .get("/notify/logs", {
      params: {
        channel: normalizedChannel,
        status: normalizedStatus,
        kind: normalizedKind,
        q: normalizedQuery,
        page,
        page_size: pageSize,
      },
    })
    .then(({ data }) => normalizeNotificationPage(data));
}


export function normalizeMatrix(payload) {
  if (!Array.isArray(payload) || payload.length !== 5) {
    throw new TypeError("invalid notification matrix");
  }
  const rows = payload.map((item) => {
    exactObject(
      item,
      ["level", "voice", "sms", "wecom", "email", "group_id"],
      "matrix row",
    );
    integer(item.level, "level", 1, 5);
    integer(item.group_id, "group_id", 1, Number.MAX_SAFE_INTEGER);
    for (const channel of CHANNELS) bool(item[channel], channel);
    return {
      level: item.level,
      voice: item.voice,
      sms: item.sms,
      wecom: item.wecom,
      email: item.email,
      group_id: item.group_id,
    };
  }).sort((left, right) => left.level - right.level);
  if (rows.some((row, index) => row.level !== index + 1)) {
    throw new TypeError("invalid notification matrix levels");
  }
  return rows;
}


export function normalizeGroups(payload) {
  if (!Array.isArray(payload) || payload.length > 1_000) {
    throw new TypeError("invalid notification groups");
  }
  const groups = payload.map((item) => normalizeGroup(item));
  unique(groups.map((group) => group.id), "group id");
  unique(
    groups.map((group) => group.name.toLocaleLowerCase()),
    "group name",
  );
  return groups;
}


export function normalizeGroup(payload) {
  exactObject(payload, ["id", "name", "members"], "notification group");
  integer(payload.id, "group id", 1, Number.MAX_SAFE_INTEGER);
  const name = text(payload.name, "group name", 1, 128);
  if (!Array.isArray(payload.members) || payload.members.length > 100) {
    throw new TypeError("invalid notification members");
  }
  const members = payload.members.map((member) => normalizeMember(member));
  unique(members.map((member) => member.id), "member id");
  unique(
    members.map((member) => member.name.toLocaleLowerCase()),
    "member name",
  );
  return { id: payload.id, name, members };
}


export function groupDraft(payload) {
  object(payload, "notification group draft");
  const name = text(payload.name, "group name", 1, 128);
  if (!Array.isArray(payload.members) || payload.members.length > 100) {
    throw new TypeError("invalid notification members");
  }
  const members = payload.members.map((member) => memberDraft(member));
  unique(
    members.map((member) => member.name.toLocaleLowerCase()),
    "member name",
  );
  return { name, members };
}


export function normalizeNotificationPage(payload) {
  exactObject(
    payload,
    ["total", "page", "page_size", "items"],
    "notification page",
  );
  integer(payload.total, "total", 0, Number.MAX_SAFE_INTEGER);
  integer(payload.page, "page", 1, 1_000_000);
  integer(payload.page_size, "page size", 1, 200);
  if (
    !Array.isArray(payload.items)
    || payload.items.length > payload.page_size
  ) {
    throw new TypeError("invalid notification items");
  }
  const items = payload.items.map((item) => normalizeNotification(item));
  unique(items.map((item) => item.id), "notification id");
  return {
    total: payload.total,
    page: payload.page,
    page_size: payload.page_size,
    items,
  };
}


export function normalizeNotification(payload) {
  exactObject(
    payload,
    [
      "id",
      "alarm_guid",
      "alarm_content",
      "kind",
      "channel",
      "receiver",
      "status",
      "attempt",
      "next_attempt_at",
      "sent_at",
      "error",
      "detail",
      "cost_ms",
      "created_at",
    ],
    "notification log",
  );
  integer(payload.id, "notification id", 1, Number.MAX_SAFE_INTEGER);
  const alarmGuid = optionalText(payload.alarm_guid, "alarm guid", 256);
  const alarmContent = optionalText(
    payload.alarm_content,
    "alarm content",
    4_096,
    true,
  );
  const kind = choice(payload.kind, KINDS, "kind");
  const channel = choice(payload.channel, CHANNELS, "channel");
  const receiver = text(payload.receiver, "receiver", 1, 320);
  const status = choice(payload.status, STATUSES, "status");
  integer(payload.attempt, "attempt", 0, 32_767);
  const nextAttemptAt = optionalAwareDate(
    payload.next_attempt_at,
    "next_attempt_at",
  );
  const sentAt = optionalAwareDate(payload.sent_at, "sent_at");
  const error = optionalDetail(payload.error, "error");
  const detail = optionalDetail(payload.detail, "detail");
  const costMs = optionalInteger(
    payload.cost_ms,
    "cost_ms",
    0,
    2_147_483_647,
  );
  const createdAt = awareDate(payload.created_at, "created_at");
  return {
    id: payload.id,
    alarm_guid: alarmGuid,
    alarm_content: alarmContent,
    kind,
    channel,
    receiver,
    status,
    attempt: payload.attempt,
    next_attempt_at: nextAttemptAt === null
      ? null
      : payload.next_attempt_at,
    sent_at: sentAt === null ? null : payload.sent_at,
    error,
    detail,
    cost_ms: costMs,
    created_at: payload.created_at,
  };
}


function normalizeTemplate(payload) {
  exactObject(
    payload,
    ["level", "alarm", "remind", "recover", "storm_summary"],
    "notification template",
  );
  integer(payload.level, "level", 1, 5);
  const result = { level: payload.level };
  for (const kind of ["alarm", "remind", "recover", "storm_summary"]) {
    result[kind] = text(payload[kind], kind, 1, 4_096, true);
    if (LINK.test(result[kind])) {
      throw new TypeError("invalid notification template");
    }
  }
  return result;
}


function normalizeMember(payload) {
  exactObject(
    payload,
    ["id", "name", "phone", "email", "wecom", "enabled"],
    "notification member",
  );
  integer(payload.id, "member id", 1, Number.MAX_SAFE_INTEGER);
  const draft = memberDraft(payload);
  return { id: payload.id, ...draft };
}


function memberDraft(payload) {
  object(payload, "notification member");
  const name = text(payload.name, "member name", 1, 128);
  const phone = optionalText(payload.phone, "phone", 32);
  const email = optionalText(payload.email, "email", 320);
  const wecom = optionalText(payload.wecom, "wecom", 64);
  bool(payload.enabled, "enabled");
  if (
    (phone !== null && !PHONE.test(phone))
    || (email !== null && !EMAIL.test(email))
    || (wecom !== null && !WECOM.test(wecom))
    || (phone === null && email === null && wecom === null)
  ) {
    throw new TypeError("invalid notification member contact");
  }
  return {
    name,
    phone,
    email,
    wecom,
    enabled: payload.enabled,
  };
}


function optionalDetail(value, name) {
  if (value === null) return null;
  if (typeof value !== "string" || !DETAIL.test(value)) {
    throw new TypeError(`invalid ${name}`);
  }
  return value;
}


function optionalAwareDate(value, name) {
  if (value === null) return null;
  return awareDate(value, name);
}


function awareDate(value, name) {
  if (
    typeof value !== "string"
    || !/(?:[zZ]|[+-]\d{2}:\d{2})$/u.test(value)
  ) {
    throw new TypeError(`invalid ${name}`);
  }
  const parsed = new Date(value);
  if (!Number.isFinite(parsed.getTime())) {
    throw new TypeError(`invalid ${name}`);
  }
  return parsed;
}


function optionalInteger(value, name, minimum, maximum) {
  if (value === null) return null;
  integer(value, name, minimum, maximum);
  return value;
}


function optionalText(
  value,
  name,
  maximum,
  allowNewline = false,
) {
  if (value === null) return null;
  return text(value, name, 1, maximum, allowNewline);
}


function text(
  value,
  name,
  minimum,
  maximum,
  allowNewline = false,
) {
  if (typeof value !== "string") throw new TypeError(`invalid ${name}`);
  const normalized = value.trim();
  if (
    normalized.length < minimum
    || normalized.length > maximum
    || [...normalized].some((character) => {
      const code = character.codePointAt(0);
      return code < 32
        && !(allowNewline && ["\n", "\t"].includes(character));
    })
  ) {
    throw new TypeError(`invalid ${name}`);
  }
  return normalized;
}


function optionalChoice(value, values, name) {
  if (value === null || value === undefined || value === "") return null;
  return choice(value, values, name);
}


function choice(value, values, name) {
  if (typeof value !== "string" || !values.has(value)) {
    throw new TypeError(`invalid ${name}`);
  }
  return value;
}


function integer(value, name, minimum, maximum) {
  if (
    !Number.isSafeInteger(value)
    || value < minimum
    || value > maximum
  ) {
    throw new TypeError(`invalid ${name}`);
  }
}


function bool(value, name) {
  if (typeof value !== "boolean") throw new TypeError(`invalid ${name}`);
}


function object(value, name) {
  if (
    value === null
    || typeof value !== "object"
    || Array.isArray(value)
  ) {
    throw new TypeError(`invalid ${name}`);
  }
}


function exactObject(value, keys, name) {
  object(value, name);
  const actual = Object.keys(value).sort();
  const expected = [...keys].sort();
  if (
    actual.length !== expected.length
    || actual.some((key, index) => key !== expected[index])
  ) {
    throw new TypeError(`invalid ${name}`);
  }
}


function unique(values, name) {
  if (new Set(values).size !== values.length) {
    throw new TypeError(`duplicate ${name}`);
  }
}
