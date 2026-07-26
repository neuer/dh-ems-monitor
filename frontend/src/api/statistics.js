import { apiClient } from "./client.js";


const LEVEL_KEYS = ["1", "2", "3", "4", "5"];
const DAY_MS = 24 * 60 * 60 * 1_000;
const MAX_RANGE_MS = 365 * DAY_MS;


export function fetchAlarmStatistics({
  begin,
  end,
  includeSilenced = false,
}) {
  const beginTime = awareDate(begin, "begin");
  const endTime = awareDate(end, "end");
  if (
    endTime <= beginTime
    || endTime - beginTime > MAX_RANGE_MS
    || typeof includeSilenced !== "boolean"
  ) {
    throw new TypeError("invalid statistics query");
  }
  return apiClient
    .get("/alarms/stats", {
      params: {
        from: begin,
        to: end,
        include_silenced: includeSilenced,
      },
    })
    .then(({ data }) => normalizeAlarmStatistics(data));
}


export function normalizeAlarmStatistics(payload) {
  exactObject(
    payload,
    [
      "total",
      "delta_pct",
      "mtta_avg_s",
      "mtta_median_s",
      "mttr_avg_s",
      "by_level",
      "by_type",
      "top_devices",
      "top_points",
      "daily",
      "silenced_blocked",
      "debounce_merged",
    ],
    "statistics",
  );
  count(payload.total, "total");
  const delta = optionalNumber(payload.delta_pct, "delta");
  if (delta !== null && delta < -100) {
    throw new TypeError("invalid statistics delta");
  }
  const mttaAverage = optionalDuration(payload.mtta_avg_s, "MTTA average");
  const mttaMedian = optionalDuration(payload.mtta_median_s, "MTTA median");
  const mttrAverage = optionalDuration(payload.mttr_avg_s, "MTTR average");
  const byLevel = normalizeLevels(payload.by_level, "by_level");
  if (sum(Object.values(byLevel)) !== payload.total) {
    throw new TypeError("invalid statistics by_level total");
  }
  const byType = normalizeTypes(payload.by_type);
  if (sum(Object.values(byType)) !== payload.total) {
    throw new TypeError("invalid statistics by_type total");
  }
  const topDevices = normalizeTop(
    payload.top_devices,
    payload.total,
    "top devices",
  );
  const topPoints = normalizeTop(
    payload.top_points,
    payload.total,
    "top points",
  );
  const daily = normalizeDaily(payload.daily);
  const dailyTotal = daily.reduce(
    (total, item) => total + sum(Object.values(item.by_level)),
    0,
  );
  if (dailyTotal !== payload.total) {
    throw new TypeError("invalid statistics daily total");
  }
  count(payload.silenced_blocked, "silenced_blocked");
  count(payload.debounce_merged, "debounce_merged");
  if (payload.debounce_merged > payload.total) {
    throw new TypeError("invalid statistics debounce_merged");
  }
  return {
    total: payload.total,
    delta_pct: delta,
    mtta_avg_s: mttaAverage,
    mtta_median_s: mttaMedian,
    mttr_avg_s: mttrAverage,
    by_level: byLevel,
    by_type: byType,
    top_devices: topDevices,
    top_points: topPoints,
    daily,
    silenced_blocked: payload.silenced_blocked,
    debounce_merged: payload.debounce_merged,
  };
}


function normalizeLevels(payload, field) {
  exactObject(payload, LEVEL_KEYS, field);
  const result = {};
  for (const key of LEVEL_KEYS) {
    count(payload[key], `${field}.${key}`);
    result[key] = payload[key];
  }
  return result;
}


function normalizeTypes(payload) {
  object(payload, "by_type");
  const keys = Object.keys(payload);
  if (keys.length > 65_537) {
    throw new TypeError("invalid statistics by_type");
  }
  const result = {};
  for (const key of keys) {
    if (
      key !== "unknown"
      && (
        !/^-?\d{1,5}$/u.test(key)
        || Number(key) < -32_768
        || Number(key) > 32_767
        || String(Number(key)) !== key
      )
    ) {
      throw new TypeError("invalid statistics event type");
    }
    count(payload[key], `by_type.${key}`);
    result[key] = payload[key];
  }
  return result;
}


function normalizeTop(payload, total, field) {
  if (!Array.isArray(payload) || payload.length > 10) {
    throw new TypeError(`invalid statistics ${field}`);
  }
  const seen = new Set();
  let previous = Number.POSITIVE_INFINITY;
  return payload.map((item) => {
    exactObject(
      item,
      ["resource_id", "name", "count", "percentage"],
      field,
    );
    const resourceId = text(item.resource_id, "resource id", 1, 256);
    const name = text(item.name, "resource name", 1, 512);
    count(item.count, "Top count");
    number(item.percentage, "Top percentage");
    if (
      seen.has(resourceId)
      || item.count > total
      || item.count > previous
      || item.percentage < 0
      || item.percentage > 100
    ) {
      throw new TypeError(`invalid statistics ${field}`);
    }
    const expected = total === 0
      ? 0
      : Math.round((item.count * 10_000) / total) / 100;
    if (Math.abs(item.percentage - expected) > 0.001) {
      throw new TypeError("invalid statistics Top percentage");
    }
    seen.add(resourceId);
    previous = item.count;
    return {
      resource_id: resourceId,
      name,
      count: item.count,
      percentage: item.percentage,
    };
  });
}


function normalizeDaily(payload) {
  if (!Array.isArray(payload) || payload.length < 1 || payload.length > 366) {
    throw new TypeError("invalid statistics daily");
  }
  let previous = null;
  return payload.map((item) => {
    exactObject(item, ["date", "by_level"], "daily item");
    if (!/^\d{4}-\d{2}-\d{2}$/u.test(item.date)) {
      throw new TypeError("invalid statistics daily date");
    }
    const timestamp = Date.parse(`${item.date}T00:00:00Z`);
    if (
      !Number.isFinite(timestamp)
      || new Date(timestamp).toISOString().slice(0, 10) !== item.date
      || (previous !== null && timestamp - previous !== DAY_MS)
    ) {
      throw new TypeError("invalid statistics daily continuity");
    }
    previous = timestamp;
    return {
      date: item.date,
      by_level: normalizeLevels(item.by_level, "daily.by_level"),
    };
  });
}


function exactObject(value, fields, label) {
  object(value, label);
  const keys = Object.keys(value).sort();
  const expected = [...fields].sort();
  if (
    keys.length !== expected.length
    || keys.some((key, index) => key !== expected[index])
  ) {
    throw new TypeError(`invalid statistics ${label}`);
  }
}


function object(value, label) {
  if (
    value === null
    || typeof value !== "object"
    || Array.isArray(value)
  ) {
    throw new TypeError(`invalid statistics ${label}`);
  }
}


function count(value, label) {
  if (
    !Number.isSafeInteger(value)
    || value < 0
  ) {
    throw new TypeError(`invalid statistics ${label}`);
  }
  return value;
}


function number(value, label) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new TypeError(`invalid statistics ${label}`);
  }
  return value;
}


function optionalNumber(value, label) {
  return value === null ? null : number(value, label);
}


function optionalDuration(value, label) {
  const result = optionalNumber(value, label);
  if (result !== null && result < 0) {
    throw new TypeError(`invalid statistics ${label}`);
  }
  return result;
}


function text(value, label, minimum, maximum) {
  if (
    typeof value !== "string"
    || value.length < minimum
    || value.length > maximum
    || /[\u0000-\u001f]/u.test(value)
  ) {
    throw new TypeError(`invalid statistics ${label}`);
  }
  return value;
}


function awareDate(value, label) {
  if (
    typeof value !== "string"
    || !/(?:Z|[+-]\d{2}:\d{2})$/u.test(value)
  ) {
    throw new TypeError(`invalid statistics ${label}`);
  }
  const timestamp = Date.parse(value);
  if (!Number.isFinite(timestamp)) {
    throw new TypeError(`invalid statistics ${label}`);
  }
  return timestamp;
}


function sum(values) {
  return values.reduce((total, value) => total + value, 0);
}
