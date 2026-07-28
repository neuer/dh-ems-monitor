import { apiClient } from "./client.js";

const EVENT_FILTERS = new Set(["occur", "recover", "ack"]);
const DELIVERY_STATUSES = new Set(["pending", "retrying", "sent", "failed"]);

export function fetchWebhooks() {
  return apiClient
    .get("/webhooks")
    .then(({ data }) => normalizeWebhookEndpoints(data));
}

export function createWebhook(draft) {
  const payload = webhookDraft(draft, { requireSecret: true });
  return apiClient
    .post("/webhooks", payload)
    .then(({ data }) => normalizeWebhookEndpoint(data));
}

export function updateWebhook(endpointId, draft) {
  integer(endpointId, "endpoint id", 1, Number.MAX_SAFE_INTEGER);
  const payload = webhookDraft(draft, { requireSecret: false });
  return apiClient
    .put(`/webhooks/${endpointId}`, payload)
    .then(({ data }) => normalizeWebhookEndpoint(data));
}

export function deleteWebhook(endpointId) {
  integer(endpointId, "endpoint id", 1, Number.MAX_SAFE_INTEGER);
  return apiClient.delete(`/webhooks/${endpointId}`).then(({ data }) => {
    object(data, "delete response");
    if (data.ok !== true || Object.keys(data).length !== 1) {
      throw new TypeError("invalid delete response");
    }
    return data;
  });
}

export function testWebhook(endpointId) {
  integer(endpointId, "endpoint id", 1, Number.MAX_SAFE_INTEGER);
  return apiClient
    .post(`/webhooks/${endpointId}/test`)
    .then(({ data }) => normalizeWebhookDelivery(data));
}

export function fetchWebhookDeliveries({
  endpointId,
  page = 1,
  pageSize = 10,
} = {}) {
  integer(endpointId, "endpoint id", 1, Number.MAX_SAFE_INTEGER);
  integer(page, "page", 1, 1_000_000);
  integer(pageSize, "page size", 1, 200);
  return apiClient
    .get(`/webhooks/${endpointId}/deliveries`, {
      params: { page, page_size: pageSize },
    })
    .then(({ data }) => normalizeDeliveryPage(data));
}

export function normalizeWebhookEndpoints(payload) {
  if (!Array.isArray(payload) || payload.length > 1_000) {
    throw new TypeError("invalid webhook endpoints");
  }
  const seen = new Set();
  return payload.map((item) => {
    const endpoint = normalizeWebhookEndpoint(item);
    if (seen.has(endpoint.id)) {
      throw new TypeError("duplicate webhook endpoint");
    }
    seen.add(endpoint.id);
    return endpoint;
  });
}

export function normalizeWebhookEndpoint(payload) {
  exactObject(
    payload,
    [
      "id",
      "name",
      "url",
      "secret_configured",
      "enabled",
      "level_filter",
      "event_filter",
      "fail_count",
      "disabled_note",
      "created_at",
      "updated_at",
    ],
    "webhook endpoint",
  );
  integer(payload.id, "endpoint id", 1, Number.MAX_SAFE_INTEGER);
  if (payload.secret_configured !== true) {
    throw new TypeError("invalid secret_configured");
  }
  const createdAt = awareDate(payload.created_at, "created_at");
  const updatedAt = awareDate(payload.updated_at, "updated_at");
  if (updatedAt < createdAt) throw new TypeError("invalid updated_at");
  return {
    id: payload.id,
    name: text(payload.name, "name", 1, 128),
    url: text(payload.url, "url", 1, 2_048),
    enabled: bool(payload.enabled, "enabled"),
    level_filter: levelFilter(payload.level_filter),
    event_filter: eventFilter(payload.event_filter),
    fail_count: integer(payload.fail_count, "fail_count", 0, 1_000_000),
    disabled_note: optionalText(payload.disabled_note, "disabled_note", 512),
    created_at: payload.created_at,
    updated_at: payload.updated_at,
  };
}

export function normalizeWebhookDelivery(payload) {
  exactObject(
    payload,
    [
      "id",
      "endpoint_id",
      "alarm_guid",
      "event",
      "status",
      "attempt",
      "next_attempt_at",
      "http_code",
      "cost_ms",
      "error",
      "created_at",
      "updated_at",
    ],
    "webhook delivery",
  );
  integer(payload.id, "delivery id", 1, Number.MAX_SAFE_INTEGER);
  integer(payload.endpoint_id, "endpoint id", 1, Number.MAX_SAFE_INTEGER);
  if (!DELIVERY_STATUSES.has(payload.status)) {
    throw new TypeError("invalid delivery status");
  }
  if (
    payload.alarm_guid !== null &&
    typeof payload.alarm_guid !== "string"
  ) {
    throw new TypeError("invalid alarm_guid");
  }
  if (
    payload.next_attempt_at !== null &&
    !awareDate(payload.next_attempt_at, "next_attempt_at")
  ) {
    throw new TypeError("invalid next_attempt_at");
  }
  if (
    payload.http_code !== null &&
    !Number.isInteger(payload.http_code)
  ) {
    throw new TypeError("invalid http_code");
  }
  if (payload.cost_ms !== null && !Number.isInteger(payload.cost_ms)) {
    throw new TypeError("invalid cost_ms");
  }
  awareDate(payload.created_at, "created_at");
  awareDate(payload.updated_at, "updated_at");
  return {
    id: payload.id,
    endpoint_id: payload.endpoint_id,
    alarm_guid: payload.alarm_guid,
    event: text(payload.event, "event", 1, 32),
    status: payload.status,
    attempt: integer(payload.attempt, "attempt", 0, 100),
    next_attempt_at: payload.next_attempt_at,
    http_code: payload.http_code,
    cost_ms: payload.cost_ms,
    error: optionalText(payload.error, "error", 512),
    created_at: payload.created_at,
    updated_at: payload.updated_at,
  };
}

function normalizeDeliveryPage(payload) {
  exactObject(payload, ["total", "page", "page_size", "items"], "delivery page");
  integer(payload.total, "total", 0, Number.MAX_SAFE_INTEGER);
  integer(payload.page, "page", 1, 1_000_000);
  integer(payload.page_size, "page size", 1, 200);
  if (
    !Array.isArray(payload.items) ||
    payload.items.length > payload.page_size
  ) {
    throw new TypeError("invalid delivery items");
  }
  const items = payload.items.map((item) => normalizeWebhookDelivery(item));
  const seen = new Set(items.map((item) => item.id));
  if (seen.size !== items.length) throw new TypeError("duplicate delivery");
  return {
    total: payload.total,
    page: payload.page,
    page_size: payload.page_size,
    items,
  };
}

function webhookDraft(payload, { requireSecret }) {
  object(payload, "webhook draft");
  const draft = {
    name: text(payload.name, "name", 1, 128),
    url: urlText(payload.url),
    enabled: bool(payload.enabled, "enabled"),
    level_filter: levelFilter(payload.level_filter),
    event_filter: eventFilter(payload.event_filter),
  };
  if (requireSecret) {
    draft.secret = text(payload.secret, "secret", 16, 1_024);
  } else if (payload.secret !== null && payload.secret !== "") {
    draft.secret = text(payload.secret, "secret", 16, 1_024);
  } else {
    draft.secret = null;
  }
  return draft;
}

function urlText(value) {
  const normalized = text(value, "url", 1, 2_048);
  if (!/^https?:\/\//u.test(normalized)) {
    throw new TypeError("invalid url");
  }
  return normalized;
}

function levelFilter(value) {
  if (!Array.isArray(value)) throw new TypeError("invalid level_filter");
  const normalized = [...new Set(value)].sort((left, right) => left - right);
  if (
    normalized.length !== value.length ||
    normalized.length < 1 ||
    normalized.length > 5 ||
    normalized.some(
      (item) => !Number.isInteger(item) || item < 1 || item > 5,
    )
  ) {
    throw new TypeError("invalid level_filter");
  }
  return normalized;
}

function eventFilter(value) {
  if (!Array.isArray(value)) throw new TypeError("invalid event_filter");
  const normalized = [...new Set(value)];
  if (
    normalized.length !== value.length ||
    normalized.length < 1 ||
    normalized.length > 3 ||
    normalized.some((item) => !EVENT_FILTERS.has(item))
  ) {
    throw new TypeError("invalid event_filter");
  }
  return normalized;
}

function exactObject(value, keys, field) {
  object(value, field);
  const actual = Object.keys(value);
  if (
    actual.length !== keys.length ||
    actual.some((key) => !keys.includes(key))
  ) {
    throw new TypeError(`invalid ${field}`);
  }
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
  return value;
}

function integer(value, field, minimum, maximum) {
  if (!Number.isInteger(value) || value < minimum || value > maximum) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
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

function optionalText(value, field, maximum) {
  if (value === null) return null;
  return text(value, field, 0, maximum);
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
