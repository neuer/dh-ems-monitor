import { fetchDevices, normalizeDevicePage } from "./assets.js";
import { apiClient } from "./client.js";

const MAX_CATALOG_PAGES = 50;
// total 在分页期间变化时整体重拉的次数上限：1 次首试 + 2 次重试。
const MAX_CATALOG_ATTEMPTS = 3;
const MAX_POINTS_PER_DEVICE = 10_000;
const MAX_RULES_PER_POINT = 100;
const MAX_SERIES_POINTS = 10_000;
const SERIES_GRANULARITIES = new Set(["raw", "5m", "1h"]);
const SERIES_SOURCES = new Set(["realtime", "backfill", "init"]);
// 取值引用 tokens.css 的 --point-type-* 变量；消费方只把 spotTypeStyle
// 放进 inline style（RealtimeView.vue :style 绑定），var() 引用安全。
const SPOT_TYPES = {
  1: {
    name: "模拟量 AI",
    background: "var(--point-type-ai-bg)",
    color: "var(--point-type-ai-color)",
  },
  2: {
    name: "状态量 DI",
    background: "var(--point-type-di-bg)",
    color: "var(--point-type-di-color)",
  },
  3: {
    name: "控制量 AO",
    background: "var(--point-type-ao-bg)",
    color: "var(--point-type-ao-color)",
  },
};

export async function fetchDeviceCatalog() {
  // 分页期间 total 变化说明目录被并发修改：本次结果不可信，从第 1 页
  // 重新拉取；重试 2 次后仍不稳定才抛错。
  for (let attempt = 1; attempt <= MAX_CATALOG_ATTEMPTS; attempt += 1) {
    const catalog = await fetchCatalogPages();
    if (catalog !== null) return catalog;
  }
  throw new TypeError("device catalog changed during pagination");
}

// 返回 null 表示分页期间 total 发生变化，调用方需要整体重试。
async function fetchCatalogPages() {
  const catalog = [];
  const ids = new Set();
  let expectedTotal = null;
  for (let page = 1; page <= MAX_CATALOG_PAGES; page += 1) {
    const payload = await fetchDevices({
      page,
      pageSize: 200,
      spaceId: null,
      q: "",
      deviceType: "",
      commStatus: null,
    });
    if (expectedTotal === null) expectedTotal = payload.total;
    if (payload.total !== expectedTotal) return null;
    for (const device of payload.items) {
      if (ids.has(device.resource_id)) {
        throw new TypeError("duplicate device catalog resource_id");
      }
      ids.add(device.resource_id);
      catalog.push(device);
    }
    if (catalog.length === expectedTotal) return catalog;
    if (
      payload.items.length === 0 ||
      catalog.length > expectedTotal
    ) {
      throw new TypeError("invalid device catalog pagination");
    }
  }
  throw new TypeError("device catalog exceeds safe bounds");
}

export async function fetchDeviceSnapshot(deviceId) {
  const encoded = encodeResourceId(deviceId);
  const [deviceResponse, pointsResponse] = await Promise.all([
    apiClient.get(`/devices/${encoded}`),
    apiClient.get(`/devices/${encoded}/points`),
  ]);
  const normalizedPoints = normalizeDevicePoints(pointsResponse.data, deviceId);
  return {
    device: normalizeDeviceDetail(deviceResponse.data),
    points: normalizedPoints.points,
    droppedInvalidPoints: normalizedPoints.dropped,
  };
}

export async function fetchPointSeries({
  pointId,
  start,
  end,
  granularity = "auto",
}) {
  const encoded = encodeResourceId(pointId);
  const response = await apiClient.get(`/points/${encoded}/values`, {
    params: {
      start: requireIsoDate(start, "series start"),
      end: requireIsoDate(end, "series end"),
      granularity,
    },
  });
  return normalizePointSeries(response.data, pointId);
}

export function normalizeDeviceDetail(payload) {
  requireObject(payload, "device");
  const status = payload.comm_status;
  if (status !== 0 && status !== 1) {
    throw new TypeError("invalid device comm_status");
  }
  const pointCount = requireCount(payload.point_count, "device point_count");
  const activeAlarms = requireCount(
    payload.active_alarms,
    "device active_alarms",
  );
  return normalizeDevicePage({
    total: 1,
    page: 1,
    page_size: 1,
    summary: {
      devices: 1,
      online: status === 1 ? 1 : 0,
      offline: status === 0 ? 1 : 0,
      point_count: pointCount,
      active_alarms: activeAlarms,
    },
    items: [payload],
  }).items[0];
}

export function normalizeDevicePoints(payload, deviceId) {
  const normalizedDeviceId = requireText(deviceId, "device resource_id");
  if (
    !Array.isArray(payload) ||
    payload.length > MAX_POINTS_PER_DEVICE
  ) {
    throw new TypeError("invalid device points bounds");
  }
  const ids = new Set();
  let dropped = 0;
  const points = payload.map((point) => {
    requireObject(point, "point");
    const resourceId = requireText(
      point.resource_id,
      "point resource_id",
    );
    if (ids.has(resourceId)) {
      throw new TypeError("duplicate point resource_id");
    }
    ids.add(resourceId);
    if (point.parent_id !== normalizedDeviceId) {
      throw new TypeError("invalid point parent_id");
    }
    const spotType = point.spot_type;
    if (
      spotType !== null &&
      (!Number.isInteger(spotType) || !SPOT_TYPES[spotType])
    ) {
      throw new TypeError("invalid point spot_type");
    }
    if (typeof point.access !== "string") {
      throw new TypeError("invalid point access");
    }
    const rules = normalizeRules(point.event_rules);
    const realtime = normalizeRealtime(point.realtime, () => {
      dropped += 1;
    });
    const definition = SPOT_TYPES[spotType] || {
      name: "未知类型",
      background: "#f2f4f7",
      color: "#64708a",
    };
    return {
      resource_id: resourceId,
      name: requireText(point.name, "point name"),
      spot_type: spotType,
      spotTypeName: definition.name,
      spotTypeStyle: {
        "--point-type-bg": definition.background,
        "--point-type-color": definition.color,
      },
      unit: optionalString(point.unit, "point unit"),
      mapper: optionalString(point.mapper, "point mapper"),
      mapperValues: parseMapper(point.mapper),
      access: point.access,
      event_rules: rules,
      filter: optionalString(point.filter, "point filter"),
      parent_id: normalizedDeviceId,
      realtime,
      readOnly: true,
    };
  });
  return { points, dropped };
}

export function normalizePointSeries(payload, expectedPointId) {
  requireObject(payload, "point series");
  const pointId = requireText(payload.point_id, "series point_id");
  if (
    expectedPointId !== undefined &&
    pointId !== requireText(expectedPointId, "expected point_id")
  ) {
    throw new TypeError("point series resource mismatch");
  }
  if (!SERIES_GRANULARITIES.has(payload.granularity)) {
    throw new TypeError("invalid point series granularity");
  }
  if (
    !Array.isArray(payload.points) ||
    payload.points.length > MAX_SERIES_POINTS
  ) {
    throw new TypeError("invalid point series bounds");
  }
  let previousTime = -1;
  const normalizedPoints = payload.points.map((sample) => {
    requireObject(sample, "series sample");
    const timestamp = parseDate(sample.t, "series sample time");
    if (timestamp <= previousTime) {
      throw new TypeError("invalid point series order");
    }
    previousTime = timestamp;
    const value = requireFiniteNumber(sample.v, "series value");
    const minimum = optionalFiniteNumber(sample.min, "series minimum");
    const maximum = optionalFiniteNumber(sample.max, "series maximum");
    const last = optionalFiniteNumber(sample.last, "series last");
    if (
      (minimum !== null && maximum !== null && minimum > maximum) ||
      (minimum !== null && value < minimum) ||
      (maximum !== null && value > maximum) ||
      (minimum !== null && last !== null && last < minimum) ||
      (maximum !== null && last !== null && last > maximum)
    ) {
      throw new TypeError("invalid point series aggregate");
    }
    if (
      sample.src !== null &&
      !SERIES_SOURCES.has(sample.src)
    ) {
      throw new TypeError("invalid point series source");
    }
    return {
      t: new Date(timestamp).toISOString(),
      timestamp,
      v: value,
      min: minimum,
      max: maximum,
      last,
      src: sample.src,
    };
  });
  return {
    point_id: pointId,
    unit: optionalString(payload.unit, "series unit"),
    granularity: payload.granularity,
    points: normalizedPoints,
  };
}

export function formatPointValue(point) {
  if (!point?.realtime) {
    return { display: "—", unit: point?.unit || "", tone: "muted" };
  }
  if (point.spot_type === 2) {
    const display =
      point.mapperValues?.[point.realtime.value] ??
      point.realtime.value;
    return {
      display,
      unit: "",
      tone: pointMatchesRule(point, point.realtime.value)
        ? "danger"
        : "success",
    };
  }
  const numeric = Number(point.realtime.value);
  return {
    display: formatNumericValue(numeric),
    unit: point.unit || "",
    tone: pointMatchesRule(point, numeric) ? "warning" : "default",
  };
}

export function mergeDeviceValues(points, event) {
  const normalized = normalizeDeviceValueEvent(event);
  // The WebSocket layer normalizes (and counts) invalid points before the
  // event reaches the store; this merge re-normalizes defensively, so the
  // total dropped count is the carry-over plus anything caught here.
  const carried =
    event !== null &&
    typeof event === "object" &&
    Number.isSafeInteger(event.dropped) &&
    event.dropped > 0
      ? event.dropped
      : 0;
  const updates = new Map(
    normalized.points.map((point) => [point.id, point]),
  );
  return {
    status: normalized.status,
    dropped: carried + normalized.dropped,
    points: points.map((point) => {
      const update = updates.get(point.resource_id);
      if (!update) return point;
      const currentTime = point.realtime
        ? Date.parse(point.realtime.save_time) / 1_000
        : -1;
      if (update.t < currentTime) return point;
      return {
        ...point,
        realtime: {
          value: update.v,
          save_time: unixSecondsToIso(update.t),
        },
      };
    }),
  };
}

export function createDeviceSocket({
  token,
  deviceId,
  onReady,
  onEvent,
  onClose = () => {},
  WebSocketImpl = window.WebSocket,
  location = window.location,
}) {
  if (typeof token !== "string" || token.length === 0) {
    throw new TypeError("missing WebSocket token");
  }
  const normalizedDeviceId = requireText(
    deviceId,
    "device WebSocket resource_id",
  );
  if (normalizedDeviceId.length > 256) {
    throw new TypeError("invalid device WebSocket resource_id");
  }
  const channel = `device:${normalizedDeviceId}`;
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocketImpl(
    `${protocol}//${location.host}/api/v1/ws`,
  );
  socket.onopen = () => {
    socket.send(JSON.stringify({ token }));
    socket.send(JSON.stringify({ sub: [channel] }));
  };
  socket.onmessage = ({ data }) => {
    let message;
    try {
      message = JSON.parse(data);
    } catch {
      return;
    }
    if (
      message?.type === "ready" &&
      Array.isArray(message.sub) &&
      message.sub.includes(channel)
    ) {
      onReady();
      return;
    }
    if (
      message?.ch !== channel ||
      message?.type !== "values"
    ) {
      return;
    }
    try {
      onEvent(normalizeDeviceValueEvent(message.data));
    } catch {
      // Invalid realtime frames are ignored; the next REST snapshot
      // remains the source of truth.
    }
  };
  socket.onclose = (event) => onClose(event);
  return socket;
}

export function seriesStatistics(series, point) {
  const values = series.points.map((sample) =>
    point.spot_type === 2 && sample.last !== null
      ? sample.last
      : sample.v,
  );
  if (values.length === 0) {
    return { min: "—", max: "—", average: "—" };
  }
  const minimum = Math.min(...values);
  const maximum = Math.max(...values);
  const average =
    values.reduce((sum, value) => sum + value, 0) / values.length;
  return {
    min: formatNumericValue(minimum),
    max: formatNumericValue(maximum),
    average: formatNumericValue(average),
  };
}

function normalizeDeviceValueEvent(event) {
  requireObject(event, "device realtime event");
  if (event.status !== 0 && event.status !== 1) {
    throw new TypeError("invalid device realtime status");
  }
  if (
    !Array.isArray(event.points) ||
    event.points.length > MAX_POINTS_PER_DEVICE
  ) {
    throw new TypeError("invalid device realtime points");
  }
  // EMS pushes real_value as a string; a single bad sample must not freeze
  // the whole device. Structural errors above still reject the frame, but
  // point-level problems (bad value, bad timestamp, duplicate id) drop only
  // that point and are counted for observability.
  const ids = new Set();
  let dropped = 0;
  const points = [];
  for (const point of event.points) {
    if (
      point === null ||
      typeof point !== "object" ||
      Array.isArray(point)
    ) {
      dropped += 1;
      continue;
    }
    const id =
      typeof point.id === "string" && point.id.trim().length > 0
        ? point.id
        : null;
    if (
      id === null ||
      ids.has(id) ||
      typeof point.v !== "string" ||
      point.v.length === 0 ||
      !Number.isFinite(Number(point.v)) ||
      !Number.isInteger(point.t) ||
      point.t < 0 ||
      !Number.isFinite(new Date(point.t * 1_000).getTime())
    ) {
      dropped += 1;
      continue;
    }
    ids.add(id);
    points.push({ id, v: point.v, t: point.t });
  }
  return {
    status: event.status,
    points,
    dropped,
  };
}

function normalizeRealtime(realtime, registerDrop = () => {}) {
  if (realtime === null) return null;
  requireObject(realtime, "point realtime");
  const saveTime = Date.parse(realtime.save_time);
  if (
    typeof realtime.value !== "string" ||
    realtime.value.length === 0 ||
    !Number.isFinite(Number(realtime.value)) ||
    !Number.isFinite(saveTime)
  ) {
    // Invalid snapshot values (NaN/Inf/empty string or a bad timestamp) are
    // discarded per point and counted, never allowed to reject the device.
    registerDrop();
    return null;
  }
  return {
    value: realtime.value,
    save_time: compactIso(new Date(saveTime).toISOString()),
  };
}

function normalizeRules(rules) {
  if (
    !Array.isArray(rules) ||
    rules.length > MAX_RULES_PER_POINT
  ) {
    throw new TypeError("invalid point event_rules");
  }
  return rules.map((rule) => {
    requireObject(rule, "point event_rule");
    const normalized = {};
    for (const [key, value] of Object.entries(rule)) {
      if (
        typeof key !== "string" ||
        key.length === 0 ||
        typeof value !== "string"
      ) {
        throw new TypeError("invalid point event_rule value");
      }
      normalized[key] = value;
    }
    return normalized;
  });
}

function parseMapper(mapper) {
  if (mapper === null || mapper === undefined || mapper === "") {
    return {};
  }
  if (typeof mapper !== "string") {
    throw new TypeError("invalid point mapper");
  }
  const values = {};
  for (const fragment of mapper.split(";")) {
    if (!fragment) continue;
    const [key, ...rest] = fragment.split("=");
    if (!key || rest.length === 0 || key in values) continue;
    values[key.trim()] = rest.join("=").trim();
  }
  return values;
}

function pointMatchesRule(point, value) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric)) return false;
  return point.event_rules.some((rule) => {
    if (rule.disabled === "true") return false;
    const operand = Number(rule.operand);
    return (
      Number.isFinite(operand) &&
      compare(numeric, rule.operator, operand)
    );
  });
}

function compare(value, operator, operand) {
  if (operator === ">") return value > operand;
  if (operator === "<") return value < operand;
  if (operator === "=") return value === operand;
  if (operator === "<>") return value !== operand;
  if (operator === "<=") return value <= operand;
  if (operator === ">=") return value >= operand;
  return false;
}

// 精度按值量级自适应：|v| ≥ 100 取整，≥ 10 保留 1 位，< 10 保留 2 位。
// 不再按单位硬编码，未覆盖的单位不再被强制截断。
function formatNumericValue(value) {
  const magnitude = Math.abs(value);
  const precision = magnitude >= 100 ? 0 : magnitude >= 10 ? 1 : 2;
  return value.toFixed(precision);
}

function encodeResourceId(value) {
  const resourceId = requireText(value, "resource_id");
  if (
    resourceId.length > 256 ||
    [...resourceId].some((character) => character.charCodeAt(0) < 32)
  ) {
    throw new TypeError("invalid resource_id");
  }
  return encodeURIComponent(resourceId);
}

function requireObject(value, field) {
  if (
    value === null ||
    typeof value !== "object" ||
    Array.isArray(value)
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function requireText(value, field) {
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function optionalString(value, field) {
  if (value === null) return null;
  if (typeof value !== "string") {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function requireCount(value, field) {
  if (!Number.isInteger(value) || value < 0) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function requireFiniteNumber(value, field) {
  if (
    typeof value !== "number" ||
    !Number.isFinite(value)
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}

function optionalFiniteNumber(value, field) {
  return value === null ? null : requireFiniteNumber(value, field);
}

function parseDate(value, field) {
  const timestamp =
    typeof value === "string" ? Date.parse(value) : Number.NaN;
  if (!Number.isFinite(timestamp)) {
    throw new TypeError(`invalid ${field}`);
  }
  return timestamp;
}

function requireIsoDate(value, field) {
  const timestamp = parseDate(value, field);
  return new Date(timestamp).toISOString();
}

function unixSecondsToIso(value) {
  const date = new Date(value * 1_000);
  if (!Number.isFinite(date.getTime())) {
    throw new TypeError("invalid Unix timestamp");
  }
  return compactIso(date.toISOString());
}

function compactIso(value) {
  return value.replace(".000Z", "Z");
}
