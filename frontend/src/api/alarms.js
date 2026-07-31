import { apiClient } from "./client.js";

const LEVELS = new Set([1, 2, 3, 4, 5]);
const SORTS = new Set(["level", "time", "status"]);
const HISTORY_SORTS = new Set(["level", "time"]);
const ORDERS = new Set(["asc", "desc"]);
const TIMELINE_KINDS = new Set([
  "occur",
  "dedup",
  "notify",
  "remind",
  "ems_accept",
  "ems_confirm",
  "ack",
  "recover",
  "close",
  "webhook",
]);
const DATE_FIELDS = [
  "event_time",
  "last_occur_at",
  "recover_time",
  "ack_time",
  "closed_time",
  "ems_accept_time",
  "ems_confirm_time",
];
const NULLABLE_TEXT_FIELDS = [
  "snapshot",
  "event_location",
  "event_source",
  "dedup_parent_guid",
  "recover_source",
  "ack_by",
  "ack_note",
  "closed_by",
  "closed_note",
];
const BOOLEAN_FIELDS = [
  "occurred",
  "masked",
  "silenced",
  "storm_merged",
  "recovered",
  "acked",
  "manual_closed",
];

export async function fetchActiveAlarms({
  levels = [],
  acked = null,
  q = "",
  page = 1,
  pageSize = 10,
  sort = "level",
  order = "asc",
} = {}) {
  const params = activeAlarmParams({
    levels,
    acked,
    q,
    page,
    pageSize,
    sort,
    order,
  });
  const response = await apiClient.get("/alarms/active", { params });
  return normalizeAlarmPage(response.data);
}

export async function fetchAlarmDetail(guid) {
  const normalized = identifier(guid, "guid");
  const response = await apiClient.get(
    `/alarms/${encodeURIComponent(normalized)}`,
  );
  return normalizeAlarmDetail(response.data);
}

export function fetchAlarmHistory({
  begin,
  end,
  levels = [],
  types = [],
  recovered = null,
  acked = null,
  includeSilenced = true,
  q = "",
  page = 1,
  pageSize = 10,
  sort = "time",
  order = "desc",
} = {}) {
  const beginTime = awareDate(begin, "begin");
  const endTime = awareDate(end, "end");
  if (endTime <= beginTime) throw new TypeError("invalid history window");
  requireInteger(page, "page", 1, 1_000_000);
  requireInteger(pageSize, "page_size", 1, 200);
  if (!HISTORY_SORTS.has(sort)) throw new TypeError("invalid sort");
  if (!ORDERS.has(order)) throw new TypeError("invalid order");
  if (recovered !== null && typeof recovered !== "boolean") {
    throw new TypeError("invalid recovered");
  }
  if (acked !== null && typeof acked !== "boolean") {
    throw new TypeError("invalid acked");
  }
  if (typeof includeSilenced !== "boolean") {
    throw new TypeError("invalid include_silenced");
  }
  const normalizedLevels = normalizeLevels(levels);
  const normalizedTypes = normalizeTypes(types);
  const normalizedQuery = optionalText(q, "query", 256);
  const params = {
    begin,
    end,
    ...(normalizedLevels.length
      ? { levels: normalizedLevels.join(",") }
      : {}),
    ...(normalizedTypes.length
      ? { types: normalizedTypes.join(",") }
      : {}),
    ...(recovered === null ? {} : { recovered }),
    ...(acked === null ? {} : { acked }),
    include_silenced: includeSilenced,
    ...(normalizedQuery === null ? {} : { q: normalizedQuery }),
    page,
    page_size: pageSize,
    sort,
    order,
  };
  return apiClient
    .get("/alarms", { params })
    .then(({ data }) => normalizeAlarmPage(data, { active: false }));
}

export function acknowledgeAlarms(guids, note = "") {
  const normalizedGuids = normalizeGuids(guids);
  const normalizedNote = optionalText(note, "note", 4_096);
  return apiClient
    .post("/alarms/ack", {
      guids: normalizedGuids,
      note: normalizedNote,
    })
    .then(({ data }) => {
      requireObject(data, "ack response");
      if (
        data.ok !== true ||
        !Number.isInteger(data.count) ||
        data.count < 0 ||
        data.count > normalizedGuids.length
      ) {
        throw new TypeError("invalid ack response");
      }
      return data;
    });
}

export function closeAlarm(guid, note) {
  const normalizedGuid = identifier(guid, "guid");
  const normalizedNote = optionalText(note, "note", 4_096);
  if (normalizedNote === null || normalizedNote.length < 2) {
    throw new TypeError("invalid note");
  }
  return apiClient
    .post(
      `/alarms/${encodeURIComponent(normalizedGuid)}/close`,
      { note: normalizedNote },
    )
    .then(({ data }) => {
      requireObject(data, "close response");
      if (
        data.ok !== true ||
        Object.keys(data).length !== 1
      ) {
        throw new TypeError("invalid close response");
      }
      return data;
    });
}

export function normalizeAlarmPage(payload, { active = true } = {}) {
  requireObject(payload, "alarm page");
  requireCount(payload.total, "total");
  requireInteger(payload.page, "page", 1, 1_000_000);
  requireInteger(payload.page_size, "page_size", 1, 200);
  if (
    !Array.isArray(payload.items) ||
    payload.items.length > payload.page_size ||
    payload.items.length > payload.total
  ) {
    throw new TypeError("invalid alarm page items");
  }
  const seen = new Set();
  const items = payload.items.map((item) => {
    const alarm = normalizeAlarm(item, { active });
    if (seen.has(alarm.guid)) throw new TypeError("duplicate alarm guid");
    seen.add(alarm.guid);
    return alarm;
  });
  return {
    total: payload.total,
    page: payload.page,
    page_size: payload.page_size,
    items,
  };
}

export function normalizeAlarmDetail(payload) {
  const alarm = normalizeAlarm(payload, { active: false });
  if (!Array.isArray(payload.timeline) || payload.timeline.length > 10_000) {
    throw new TypeError("invalid alarm timeline");
  }
  let previous = -Infinity;
  const timeline = payload.timeline.map((entry) => {
    requireObject(entry, "timeline entry");
    const time = requireDate(entry.ts, "timeline ts");
    if (
      !TIMELINE_KINDS.has(entry.kind) ||
      typeof entry.detail !== "string" ||
      entry.detail.length === 0 ||
      entry.detail.length > 4_096 ||
      time < previous
    ) {
      throw new TypeError("invalid alarm timeline");
    }
    previous = time;
    return {
      ts: entry.ts,
      kind: entry.kind,
      detail: entry.detail,
    };
  });
  return { ...alarm, timeline };
}

function activeAlarmParams({
  levels,
  acked,
  q,
  page,
  pageSize,
  sort,
  order,
}) {
  requireInteger(page, "page", 1, 1_000_000);
  requireInteger(pageSize, "page_size", 1, 200);
  if (!SORTS.has(sort)) throw new TypeError("invalid sort");
  if (!ORDERS.has(order)) throw new TypeError("invalid order");
  const normalizedLevels = normalizeLevels(levels);
  const normalizedQuery = optionalText(q, "query", 256);
  if (acked !== null && typeof acked !== "boolean") {
    throw new TypeError("invalid acked");
  }
  return {
    ...(normalizedLevels.length
      ? { levels: normalizedLevels.join(",") }
      : {}),
    ...(acked === null ? {} : { acked }),
    ...(normalizedQuery === null ? {} : { q: normalizedQuery }),
    page,
    page_size: pageSize,
    sort,
    order,
  };
}

function normalizeAlarm(payload, { active }) {
  requireObject(payload, "alarm");
  const guid = identifier(payload.guid, "guid");
  const resourceId = identifier(payload.resource_id, "resource_id");
  if (
    typeof payload.resource_kind !== "string" ||
    payload.resource_kind.length === 0 ||
    payload.resource_kind.length > 32
  ) {
    throw new TypeError("invalid resource_kind");
  }
  for (const field of BOOLEAN_FIELDS) {
    if (typeof payload[field] !== "boolean") {
      throw new TypeError(`invalid ${field}`);
    }
  }
  if (!payload.occurred) throw new TypeError("invalid occurred alarm");
  if (!LEVELS.has(payload.level)) throw new TypeError("invalid alarm level");
  if (payload.event_type !== null) {
    requireInteger(payload.event_type, "event_type", -32_768, 32_767);
  }
  if (
    payload.content !== null &&
    (typeof payload.content !== "string" ||
      payload.content.length === 0 ||
      payload.content.length > 4_096)
  ) {
    throw new TypeError("invalid alarm content");
  }
  for (const field of NULLABLE_TEXT_FIELDS) {
    const value = payload[field];
    if (
      value !== null &&
      (typeof value !== "string" || value.length > 4_096)
    ) {
      throw new TypeError(`invalid ${field}`);
    }
  }
  for (const field of DATE_FIELDS) {
    const value = payload[field];
    if (value !== null) requireDate(value, field);
  }
  requireCount(payload.dedup_count, "dedup_count");
  requireCount(payload.remind_count, "remind_count");
  if (
    active &&
    (payload.recovered ||
      payload.recover_time !== null ||
      payload.manual_closed ||
      payload.closed_time !== null)
  ) {
    throw new TypeError("invalid active alarm lifecycle");
  }
  if (
    payload.acked !== (payload.ack_time !== null) ||
    payload.acked !== (payload.ack_by !== null)
  ) {
    throw new TypeError("invalid alarm acknowledgement");
  }
  if (
    payload.recovered !== (payload.recover_time !== null) ||
    payload.manual_closed !== (payload.closed_time !== null)
  ) {
    throw new TypeError("invalid alarm lifecycle");
  }
  return {
    ...structuredClone(payload),
    guid,
    resource_id: resourceId,
  };
}

function normalizeLevels(levels) {
  if (!Array.isArray(levels)) throw new TypeError("invalid levels");
  const normalized = [...new Set(levels)];
  if (normalized.some((level) => !LEVELS.has(level))) {
    throw new TypeError("invalid levels");
  }
  return normalized.sort((left, right) => left - right);
}

function normalizeTypes(types) {
  if (!Array.isArray(types)) throw new TypeError("invalid types");
  const normalized = [...new Set(types)];
  if (
    normalized.some(
      (eventType) =>
        !Number.isInteger(eventType) ||
        eventType < -32_768 ||
        eventType > 32_767,
    )
  ) {
    throw new TypeError("invalid types");
  }
  return normalized.sort((left, right) => left - right);
}

function normalizeGuids(guids) {
  if (!Array.isArray(guids)) throw new TypeError("invalid guids");
  const normalized = [];
  const seen = new Set();
  for (const guid of guids) {
    const value = identifier(guid, "guid");
    if (!seen.has(value)) {
      normalized.push(value);
      seen.add(value);
    }
  }
  if (normalized.length === 0 || normalized.length > 100) {
    throw new TypeError("invalid guids");
  }
  return normalized;
}

function identifier(value, field) {
  if (
    typeof value !== "string" ||
    value.length === 0 ||
    value.length > 256 ||
    value.trim() !== value
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function optionalText(value, field, maximum) {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value !== "string") throw new TypeError(`invalid ${field}`);
  const normalized = value.trim();
  if (normalized.length === 0) return null;
  // eslint-disable-next-line no-control-regex -- intentional C0 control-character rejection
  if (normalized.length > maximum || /[\u0000-\u0008\u000b\u000c\u000e-\u001f]/u.test(normalized)) {
    throw new TypeError(`invalid ${field}`);
  }
  return normalized;
}

function requireObject(value, field) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function requireInteger(value, field, minimum, maximum) {
  if (
    !Number.isInteger(value) ||
    value < minimum ||
    value > maximum
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function requireCount(value, field) {
  return requireInteger(value, field, 0, Number.MAX_SAFE_INTEGER);
}

function requireDate(value, field) {
  const parsed = Date.parse(value);
  if (typeof value !== "string" || !Number.isFinite(parsed)) {
    throw new TypeError(`invalid ${field}`);
  }
  return parsed;
}

function awareDate(value, field) {
  if (
    typeof value !== "string" ||
    !/(?:[zZ]|[+-]\d{2}:\d{2})$/u.test(value)
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return requireDate(value, field);
}
