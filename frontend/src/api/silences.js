import { apiClient } from "./client.js";

const SCOPE_TYPES = new Set(["space", "device", "point"]);
const WINDOW_TYPES = new Set(["once", "daily", "weekly"]);
const LIST_STATES = new Set(["active", "expired", "all"]);
const QUICK_DURATIONS = new Set([30, 120, 480, 1_440]);
const TIME_PATTERN = /^(?:[01]\d|2[0-3]):[0-5]\d$/u;

export function fetchSilenceRules(state = "active") {
  if (!LIST_STATES.has(state)) throw new TypeError("invalid silence state");
  return apiClient
    .get("/silences", { params: { state } })
    .then(({ data }) => normalizeSilenceRules(data));
}

export function fetchSilenceScopeOptions({
  scopeType,
  q = "",
  limit = 20,
}) {
  const normalizedScope = scopeTypeValue(scopeType);
  const normalizedQuery = text(q, "query", 0, 128);
  integer(limit, "limit", 1, 50);
  return apiClient
    .get("/silences/scope-options", {
      params: {
        scope_type: normalizedScope,
        q: normalizedQuery,
        limit,
      },
    })
    .then(({ data }) => normalizeScopeOptions(data, limit));
}

export function createSilenceRule(draft) {
  const payload = silenceDraft(draft);
  return apiClient
    .post("/silences", payload)
    .then(({ data }) => normalizeSilenceRule(data));
}

export function updateSilenceRule(ruleId, draft) {
  integer(ruleId, "rule id", 1, Number.MAX_SAFE_INTEGER);
  const payload = silenceDraft(draft);
  return apiClient
    .put(`/silences/${ruleId}`, payload)
    .then(({ data }) => normalizeSilenceRule(data));
}

export function deleteSilenceRule(ruleId) {
  integer(ruleId, "rule id", 1, Number.MAX_SAFE_INTEGER);
  return apiClient.delete(`/silences/${ruleId}`).then(({ data }) => {
    object(data, "delete response");
    if (data.ok !== true || Object.keys(data).length !== 1) {
      throw new TypeError("invalid delete response");
    }
    return data;
  });
}

export function quickSilence({ pointId, durationMin, reason }) {
  const normalizedPoint = text(pointId, "point_id", 1, 256);
  if (!QUICK_DURATIONS.has(durationMin)) {
    throw new TypeError("invalid duration");
  }
  const normalizedReason = text(reason, "reason", 2, 512);
  return apiClient
    .post("/silences/quick", {
      point_id: normalizedPoint,
      duration_min: durationMin,
      reason: normalizedReason,
    })
    .then(({ data }) => {
      object(data, "quick silence response");
      integer(
        data.affected_alarm_count,
        "affected_alarm_count",
        0,
        1_000_000,
      );
      return {
        rule: normalizeSilenceRule(data.rule),
        affected_alarm_count: data.affected_alarm_count,
      };
    });
}

export function normalizeSilenceRules(payload) {
  if (!Array.isArray(payload) || payload.length > 1_000) {
    throw new TypeError("invalid silence rules");
  }
  const seen = new Set();
  return payload.map((item) => {
    const rule = normalizeSilenceRule(item);
    if (seen.has(rule.id)) throw new TypeError("duplicate silence rule");
    seen.add(rule.id);
    return rule;
  });
}

export function normalizeSilenceRule(payload) {
  object(payload, "silence rule");
  integer(payload.id, "id", 1, Number.MAX_SAFE_INTEGER);
  const scopeType = scopeTypeValue(payload.scope_type);
  const scopeId = text(payload.scope_id, "scope_id", 1, 256);
  const scopeName = text(payload.scope_name, "scope_name", 1, 512);
  bool(payload.include_children, "include_children");
  if (!WINDOW_TYPES.has(payload.window_type)) {
    throw new TypeError("invalid window_type");
  }
  const levels = integers(payload.levels, "levels", 1, 5, true);
  bool(payload.quick, "quick");
  bool(payload.enabled, "enabled");
  bool(payload.active_now, "active_now");
  const createdAt = awareDate(payload.created_at, "created_at");
  const updatedAt = awareDate(payload.updated_at, "updated_at");
  if (updatedAt < createdAt) throw new TypeError("invalid updated_at");

  let onceStart = null;
  let onceEnd = null;
  let dailyStart = null;
  let dailyEnd = null;
  let weekdays = null;
  if (payload.window_type === "once") {
    onceStart = awareDate(payload.once_start, "once_start");
    onceEnd = awareDate(payload.once_end, "once_end");
    if (
      onceEnd <= onceStart ||
      payload.daily_start !== null ||
      payload.daily_end !== null ||
      payload.weekdays !== null
    ) {
      throw new TypeError("invalid once window");
    }
  } else {
    if (
      payload.once_start !== null ||
      payload.once_end !== null ||
      !TIME_PATTERN.test(payload.daily_start) ||
      !TIME_PATTERN.test(payload.daily_end) ||
      payload.daily_start === payload.daily_end
    ) {
      throw new TypeError("invalid recurring window");
    }
    dailyStart = payload.daily_start;
    dailyEnd = payload.daily_end;
    if (payload.window_type === "weekly") {
      weekdays = integers(payload.weekdays, "weekdays", 1, 7, false);
    } else if (payload.weekdays !== null) {
      throw new TypeError("invalid daily weekdays");
    }
  }
  return {
    id: payload.id,
    scope_type: scopeType,
    scope_id: scopeId,
    scope_name: scopeName,
    include_children: payload.include_children,
    window_type: payload.window_type,
    once_start: onceStart === null ? null : payload.once_start,
    once_end: onceEnd === null ? null : payload.once_end,
    daily_start: dailyStart,
    daily_end: dailyEnd,
    weekdays,
    levels,
    reason: text(payload.reason, "reason", 2, 512),
    quick: payload.quick,
    enabled: payload.enabled,
    active_now: payload.active_now,
    created_by: text(payload.created_by, "created_by", 1, 128),
    created_at: payload.created_at,
    updated_by: text(payload.updated_by, "updated_by", 1, 128),
    updated_at: payload.updated_at,
  };
}

export function silenceRuleDraft(rule) {
  const normalized = normalizeSilenceRule(rule);
  return {
    scope_type: normalized.scope_type,
    scope_id: normalized.scope_id,
    include_children: normalized.include_children,
    window_type: normalized.window_type,
    once_start: normalized.once_start,
    once_end: normalized.once_end,
    daily_start: normalized.daily_start,
    daily_end: normalized.daily_end,
    weekdays: normalized.weekdays,
    levels: normalized.levels,
    reason: normalized.reason,
    enabled: normalized.enabled,
  };
}

function silenceDraft(payload) {
  object(payload, "silence draft");
  const scopeType = scopeTypeValue(payload.scope_type);
  const scopeId = text(payload.scope_id, "scope_id", 1, 256);
  bool(payload.include_children, "include_children");
  if (!WINDOW_TYPES.has(payload.window_type)) {
    throw new TypeError("invalid window_type");
  }
  bool(payload.enabled, "enabled");
  const levels = integers(payload.levels || [], "levels", 1, 5, true);
  const reason = text(payload.reason, "reason", 2, 512);
  const result = {
    scope_type: scopeType,
    scope_id: scopeId,
    include_children: payload.include_children,
    window_type: payload.window_type,
    once_start: null,
    once_end: null,
    daily_start: null,
    daily_end: null,
    weekdays: null,
    levels,
    reason,
    enabled: payload.enabled,
  };
  if (payload.window_type === "once") {
    const start = awareDate(payload.once_start, "once_start");
    const end = awareDate(payload.once_end, "once_end");
    if (end <= start) throw new TypeError("invalid once window");
    if (
      payload.daily_start !== null &&
      payload.daily_start !== undefined
    ) {
      throw new TypeError("invalid once fields");
    }
    if (
      payload.daily_end !== null &&
      payload.daily_end !== undefined
    ) {
      throw new TypeError("invalid once fields");
    }
    if (payload.weekdays?.length) throw new TypeError("invalid once fields");
    result.once_start = payload.once_start;
    result.once_end = payload.once_end;
    return result;
  }
  if (
    payload.once_start !== null &&
    payload.once_start !== undefined
  ) {
    throw new TypeError("invalid recurring fields");
  }
  if (
    payload.once_end !== null &&
    payload.once_end !== undefined
  ) {
    throw new TypeError("invalid recurring fields");
  }
  if (
    !TIME_PATTERN.test(payload.daily_start) ||
    !TIME_PATTERN.test(payload.daily_end) ||
    payload.daily_start === payload.daily_end
  ) {
    throw new TypeError("invalid recurring window");
  }
  result.daily_start = payload.daily_start;
  result.daily_end = payload.daily_end;
  if (payload.window_type === "weekly") {
    result.weekdays = integers(
      payload.weekdays,
      "weekdays",
      1,
      7,
      false,
    );
  } else if (payload.weekdays?.length) {
    throw new TypeError("invalid daily weekdays");
  }
  return result;
}

function normalizeScopeOptions(payload, limit) {
  if (!Array.isArray(payload) || payload.length > limit) {
    throw new TypeError("invalid scope options");
  }
  const seen = new Set();
  return payload.map((item) => {
    object(item, "scope option");
    const id = text(item.id, "scope option id", 1, 256);
    if (seen.has(id)) throw new TypeError("duplicate scope option");
    seen.add(id);
    return {
      id,
      name: text(item.name, "scope option name", 1, 512),
    };
  });
}

function scopeTypeValue(value) {
  if (!SCOPE_TYPES.has(value)) throw new TypeError("invalid scope_type");
  return value;
}

function object(value, field) {
  if (
    value === null ||
    typeof value !== "object" ||
    Array.isArray(value)
  ) {
    throw new TypeError(`invalid ${field}`);
  }
}

function bool(value, field) {
  if (typeof value !== "boolean") throw new TypeError(`invalid ${field}`);
}

function integer(value, field, minimum, maximum) {
  if (
    !Number.isInteger(value) ||
    value < minimum ||
    value > maximum
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function integers(value, field, minimum, maximum, allowEmpty) {
  if (!Array.isArray(value)) throw new TypeError(`invalid ${field}`);
  const normalized = [...new Set(value)].sort((left, right) => left - right);
  if (
    normalized.length !== value.length ||
    (!allowEmpty && normalized.length === 0) ||
    normalized.some(
      (item) =>
        !Number.isInteger(item) ||
        item < minimum ||
        item > maximum,
    )
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return normalized;
}

function text(value, field, minimum, maximum) {
  if (typeof value !== "string") throw new TypeError(`invalid ${field}`);
  const normalized = value.trim();
  if (
    normalized.length < minimum ||
    normalized.length > maximum ||
    [...normalized].some((character) => character.codePointAt(0) < 32)
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return normalized;
}

function awareDate(value, field) {
  if (
    typeof value !== "string" ||
    !/(?:[zZ]|[+-]\d{2}:\d{2})$/u.test(value)
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  const parsed = Date.parse(value);
  if (!Number.isFinite(parsed)) throw new TypeError(`invalid ${field}`);
  return parsed;
}
