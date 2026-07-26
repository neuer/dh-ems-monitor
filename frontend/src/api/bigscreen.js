import { apiClient } from "./client.js";


const KPI_KEYS = [
  "pue",
  "it_load",
  "cold_aisle_temp",
  "ups_load",
];


export async function fetchBigscreen() {
  const response = await apiClient.get("/bigscreen");
  return normalizeBigscreen(response.data);
}


export function normalizeBigscreen(payload) {
  requireExactObject(
    payload,
    ["generated_at", "room", "heatmap", "kpis"],
    "bigscreen",
  );
  requireDate(payload.generated_at, "generated_at");
  const room = payload.room === null
    ? null
    : normalizeRoom(payload.room);
  if (!Array.isArray(payload.heatmap) || payload.heatmap.length > 60) {
    throw new TypeError("invalid heatmap");
  }
  const pointIds = new Set();
  const heatmap = payload.heatmap.map((item) => {
    const point = normalizeHeatPoint(item);
    if (pointIds.has(point.point_id)) {
      throw new TypeError("duplicate heatmap point");
    }
    pointIds.add(point.point_id);
    return point;
  });
  if (room === null && heatmap.length > 0) {
    throw new TypeError("heatmap requires room");
  }
  requireExactObject(payload.kpis, KPI_KEYS, "kpis");
  const kpis = Object.fromEntries(
    KPI_KEYS.map((key) => [
      key,
      normalizeMetric(payload.kpis[key], key),
    ]),
  );
  return structuredClone({
    generated_at: payload.generated_at,
    room,
    heatmap,
    kpis,
  });
}


function normalizeRoom(room) {
  requireExactObject(room, ["resource_id", "name"], "room");
  return {
    resource_id: requireText(room.resource_id, "room resource_id"),
    name: requireText(room.name, "room name"),
  };
}


function normalizeHeatPoint(point) {
  requireExactObject(
    point,
    [
      "point_id",
      "name",
      "device_name",
      "value",
      "save_time",
      "stale",
    ],
    "heat point",
  );
  const value = nullableNumber(point.value, "heat value");
  const saveTime = nullableDate(point.save_time, "heat save_time");
  if (typeof point.stale !== "boolean") {
    throw new TypeError("invalid heat stale");
  }
  if (
    (value === null || saveTime === null)
    && (value !== null || saveTime !== null || point.stale !== true)
  ) {
    throw new TypeError("invalid heat availability");
  }
  return {
    point_id: requireText(point.point_id, "point_id"),
    name: requireText(point.name, "point name"),
    device_name: requireText(point.device_name, "device name"),
    value,
    save_time: saveTime,
    stale: point.stale,
  };
}


function normalizeMetric(metric, key) {
  requireExactObject(
    metric,
    ["value", "save_time", "stale", "samples"],
    `kpi ${key}`,
  );
  const value = nullableNumber(metric.value, `kpi ${key} value`);
  const saveTime = nullableDate(
    metric.save_time,
    `kpi ${key} save_time`,
  );
  if (
    typeof metric.stale !== "boolean"
    || !Number.isInteger(metric.samples)
    || metric.samples < 0
    || metric.samples > 1000
  ) {
    throw new TypeError(`invalid kpi ${key}`);
  }
  if (
    metric.samples === 0
      ? value !== null || saveTime !== null || metric.stale !== true
      : value === null || saveTime === null
  ) {
    throw new TypeError(`invalid kpi ${key} availability`);
  }
  return {
    value,
    save_time: saveTime,
    stale: metric.stale,
    samples: metric.samples,
  };
}


function requireExactObject(value, keys, field) {
  if (
    value === null
    || typeof value !== "object"
    || Array.isArray(value)
    || Object.keys(value).length !== keys.length
    || keys.some((key) => !Object.hasOwn(value, key))
  ) {
    throw new TypeError(`invalid ${field}`);
  }
}


function requireText(value, field) {
  if (
    typeof value !== "string"
    || value.length === 0
    || value.length > 256
    || [...value].some((character) => character.codePointAt(0) < 32)
  ) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}


function nullableNumber(value, field) {
  if (value === null) return null;
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new TypeError(`invalid ${field}`);
  }
  return value;
}


function nullableDate(value, field) {
  if (value === null) return null;
  requireDate(value, field);
  return value;
}


function requireDate(value, field) {
  if (typeof value !== "string" || !Number.isFinite(Date.parse(value))) {
    throw new TypeError(`invalid ${field}`);
  }
}
