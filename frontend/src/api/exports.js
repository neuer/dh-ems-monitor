import { apiClient } from "./client.js";


const DAY_MS = 24 * 60 * 60 * 1_000;
const MAX_WINDOW_MS = 365 * DAY_MS;
const KINDS = new Set(["point_data", "alarm_list"]);
const STATUSES = new Set(["queued", "running", "success", "failed"]);


export function createExportJob({ kind, params }) {
  if (!KINDS.has(kind) || params === null || typeof params !== "object") {
    throw new TypeError("invalid export request");
  }
  return apiClient
    .post("/exports", { kind, params })
    .then(({ data }) => normalizeExportJob(data));
}


export function fetchExportJobs() {
  return apiClient.get("/exports").then(({ data }) => {
    if (!Array.isArray(data) || data.length > 100) {
      throw new TypeError("invalid export list");
    }
    return data.map((item) => normalizeExportJob(item));
  });
}


export async function downloadExportJob(job) {
  const normalized = normalizeExportJob(job);
  if (normalized.status !== "success" || isExportExpired(normalized)) {
    throw new TypeError("export file is not available");
  }
  let response;
  try {
    response = await apiClient.get(
      `/exports/${normalized.id}/download`,
      {
        responseType: "blob",
        timeout: 120_000,
      },
    );
  } catch (error) {
    throw await downloadFailure(error);
  }
  const disposition = response.headers?.["content-disposition"];
  const filename = downloadFilename(
    disposition,
    `export-${normalized.id}.xlsx`,
  );
  const blob = response.data instanceof Blob
    ? response.data
    : new Blob([response.data], {
        type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      });
  const url = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = filename;
    anchor.rel = "noopener";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    // Revoking synchronously can cancel the download before it starts;
    // Firefox may also abort it when the grace period is just a macrotask,
    // so keep the object URL alive for a full second.
    setTimeout(() => URL.revokeObjectURL(url), 1_000);
  }
}


async function downloadFailure(error) {
  const status = error?.response?.status;
  let detail = null;
  const body = error?.response?.data;
  if (typeof Blob !== "undefined" && body instanceof Blob) {
    try {
      const parsed = JSON.parse(await blobText(body));
      if (
        typeof parsed?.detail === "string"
        && parsed.detail.length > 0
        && parsed.detail.length <= 512
      ) {
        detail = parsed.detail;
      }
    } catch {
      // Non-JSON error body; fall through to the status-based reason.
    }
  }
  const failure = new Error(detail || "export download failed");
  failure.exportReason = status === 404
    ? "expired"
    : status === 409
      ? "pending"
      : "failed";
  return failure;
}


function blobText(body) {
  if (typeof body.text === "function") {
    return body.text();
  }
  // jsdom's Blob predates Blob#text; FileReader is the compatible path.
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(body);
  });
}


export function normalizeExportJob(payload) {
  exactObject(
    payload,
    [
      "id",
      "kind",
      "params",
      "status",
      "row_count",
      "error",
      "created_at",
      "expires_at",
    ],
    "job",
  );
  positiveInteger(payload.id, "id");
  if (!KINDS.has(payload.kind) || !STATUSES.has(payload.status)) {
    throw new TypeError("invalid export job");
  }
  const params = payload.kind === "point_data"
    ? pointParams(payload.params)
    : alarmParams(payload.params);
  const created = awareTime(payload.created_at, "created_at");
  const expires = payload.expires_at === null
    ? null
    : awareTime(payload.expires_at, "expires_at");
  if (payload.status === "success") {
    count(payload.row_count, "row_count");
    if (
      payload.error !== null
      || expires === null
      || expires <= created
    ) {
      throw new TypeError("invalid successful export");
    }
  } else if (payload.status === "failed") {
    if (
      payload.row_count !== null
      || expires !== null
      || !/^[a-z][a-z0-9_]{0,127}$/u.test(payload.error || "")
    ) {
      throw new TypeError("invalid failed export");
    }
  } else if (
    payload.row_count !== null
    || payload.error !== null
    || expires !== null
  ) {
    throw new TypeError("invalid pending export");
  }
  return {
    id: payload.id,
    kind: payload.kind,
    params,
    status: payload.status,
    row_count: payload.row_count,
    error: payload.error,
    created_at: payload.created_at,
    expires_at: payload.expires_at,
  };
}


export function isExportExpired(job, now = Date.now()) {
  return job.expires_at !== null
    && Date.parse(job.expires_at) <= now;
}


function pointParams(payload) {
  exactObject(
    payload,
    ["point_ids", "start", "end", "granularity"],
    "point params",
  );
  if (
    !Array.isArray(payload.point_ids)
    || !payload.point_ids.length
    || payload.point_ids.length > 100
    || new Set(payload.point_ids).size !== payload.point_ids.length
    || payload.point_ids.some(
      (pointId) => !boundedText(pointId, 256),
    )
    || !["raw", "5m", "1h"].includes(payload.granularity)
  ) {
    throw new TypeError("invalid export point params");
  }
  boundedWindow(payload.start, payload.end);
  return {
    point_ids: [...payload.point_ids],
    start: payload.start,
    end: payload.end,
    granularity: payload.granularity,
  };
}


function alarmParams(payload) {
  exactObject(
    payload,
    [
      "from",
      "to",
      "levels",
      "types",
      "recovered",
      "acked",
      "include_silenced",
      "q",
      "sort",
      "order",
    ],
    "alarm params",
  );
  boundedWindow(payload.from, payload.to);
  const levels = integerList(payload.levels, 1, 5, 5, "levels");
  const types = integerList(
    payload.types,
    -32_768,
    32_767,
    128,
    "types",
  );
  if (
    ![null, true, false].includes(payload.recovered)
    || ![null, true, false].includes(payload.acked)
    || typeof payload.include_silenced !== "boolean"
    || payload.q !== null
      && !boundedText(payload.q, 256)
    || !["level", "time"].includes(payload.sort)
    || !["asc", "desc"].includes(payload.order)
  ) {
    throw new TypeError("invalid export alarm params");
  }
  return {
    from: payload.from,
    to: payload.to,
    levels,
    types,
    recovered: payload.recovered,
    acked: payload.acked,
    include_silenced: payload.include_silenced,
    q: payload.q,
    sort: payload.sort,
    order: payload.order,
  };
}


function boundedWindow(start, end) {
  const begin = awareTime(start, "start");
  const finish = awareTime(end, "end");
  if (finish <= begin || finish - begin > MAX_WINDOW_MS) {
    throw new TypeError("invalid export window");
  }
}


function integerList(value, minimum, maximum, maximumItems, field) {
  if (
    !Array.isArray(value)
    || value.length > maximumItems
    || new Set(value).size !== value.length
    || value.some(
      (item) =>
        !Number.isInteger(item)
        || item < minimum
        || item > maximum,
    )
    || [...value].sort((left, right) => left - right)
      .some((item, index) => item !== value[index])
  ) {
    throw new TypeError(`invalid export ${field}`);
  }
  return [...value];
}


function downloadFilename(disposition, fallback) {
  if (typeof disposition !== "string") return fallback;
  const match = /filename\*=UTF-8''([^;]+)/iu.exec(disposition);
  if (!match) return fallback;
  let decoded;
  try {
    decoded = decodeURIComponent(match[1]);
  } catch {
    return fallback;
  }
  return (
    boundedText(decoded, 255)
    && decoded.endsWith(".xlsx")
    && !/[\\/]/u.test(decoded)
  )
    ? decoded
    : fallback;
}


function awareTime(value, field) {
  if (
    typeof value !== "string"
    || !/(?:[zZ]|[+-]\d{2}:\d{2})$/u.test(value)
  ) {
    throw new TypeError(`invalid export ${field}`);
  }
  const timestamp = Date.parse(value);
  if (!Number.isFinite(timestamp)) {
    throw new TypeError(`invalid export ${field}`);
  }
  return timestamp;
}


function exactObject(value, fields, label) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new TypeError(`invalid export ${label}`);
  }
  const keys = Object.keys(value).sort();
  const expected = [...fields].sort();
  if (
    keys.length !== expected.length
    || keys.some((key, index) => key !== expected[index])
  ) {
    throw new TypeError(`invalid export ${label}`);
  }
}


function boundedText(value, maximum) {
  return typeof value === "string"
    && value.length >= 1
    && value.length <= maximum
    // eslint-disable-next-line no-control-regex -- intentional C0 control-character rejection
    && !/[\u0000-\u001f]/u.test(value);
}


function positiveInteger(value, field) {
  if (!Number.isSafeInteger(value) || value < 1) {
    throw new TypeError(`invalid export ${field}`);
  }
}


function count(value, field) {
  if (!Number.isSafeInteger(value) || value < 0) {
    throw new TypeError(`invalid export ${field}`);
  }
}
