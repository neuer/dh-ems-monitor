import { apiClient } from "./client.js";

const SUBSCRIPTIONS = ["overview", "alarms"];
const LEVELS = ["1", "2", "3", "4", "5"];
const SUBSYSTEMS = ["供配电", "制冷暖通", "环境动力", "消防", "安防"];
const ALARM_TIMES = [
  "event_time",
  "last_occur_at",
  "recover_time",
  "ack_time",
  "closed_time",
  "ems_accept_time",
  "ems_confirm_time",
];

export async function fetchOverview() {
  const response = await apiClient.get("/overview");
  return normalizeOverview(response.data);
}

export function normalizeOverview(payload) {
  requireObject(payload, "overview");
  requireDate(payload.generated_at, "generated_at");
  const alarmByLevel = requireObject(payload.alarm_by_level, "alarm_by_level");
  for (const level of LEVELS) {
    requireCount(alarmByLevel[level], `alarm_by_level.${level}`);
  }
  const devices = requireObject(payload.devices, "devices");
  for (const field of ["total", "online", "offline"]) {
    requireCount(devices[field], `devices.${field}`);
  }
  if (
    devices.online + devices.offline !== devices.total ||
    !Array.isArray(devices.offline_list) ||
    devices.offline_list.some((name) => typeof name !== "string")
  ) {
    throw new TypeError("invalid devices");
  }
  if (
    !Array.isArray(payload.subsystems) ||
    payload.subsystems.length !== 5 ||
    payload.subsystems.some((item, index) => {
      if (
        !item ||
        item.name !== SUBSYSTEMS[index] ||
        typeof item.en !== "string" ||
        typeof item.abbr !== "string"
      ) {
        return true;
      }
      const invalidCount = [
        "health",
        "devices",
        "online",
        "active_alarms",
      ].some((field) => {
        try {
          requireCount(item[field], `subsystems.${field}`);
          return field === "health" && item[field] > 100;
        } catch {
          return true;
        }
      });
      return invalidCount || item.online > item.devices;
    })
  ) {
    throw new TypeError("invalid subsystems");
  }
  const link = requireObject(payload.link, "link");
  if (typeof link.online !== "boolean") throw new TypeError("invalid link");
  for (const field of [
    "connected_since",
    "last_data_push_at",
    "last_alarm_push_at",
  ]) {
    if (link[field] !== null) requireDate(link[field], `link.${field}`);
  }
  requireCount(link.queue_backlog, "link.queue_backlog");
  if (!Array.isArray(payload.recent_alarms) || payload.recent_alarms.length > 20) {
    throw new TypeError("invalid recent_alarms");
  }
  for (const alarm of payload.recent_alarms) normalizeAlarm(alarm);
  if (!Array.isArray(payload.trend_24h) || payload.trend_24h.length !== 24) {
    throw new TypeError("invalid trend_24h");
  }
  for (const item of payload.trend_24h) {
    requireObject(item, "trend_24h item");
    requireCount(item.ts, "trend_24h.ts");
    requireCount(item.total, "trend_24h.total");
    for (const level of LEVELS) requireCount(item[level], `trend_24h.${level}`);
    if (
      LEVELS.reduce((total, level) => total + item[level], 0) !== item.total
    ) {
      throw new TypeError("invalid trend_24h total");
    }
  }
  return structuredClone(payload);
}

export function createOverviewSocket({
  token,
  onReady,
  onEvent,
  onClose = () => {},
  WebSocketImpl = window.WebSocket,
  location = window.location,
}) {
  if (typeof token !== "string" || token.length === 0) {
    throw new TypeError("missing WebSocket token");
  }
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocketImpl(
    `${protocol}//${location.host}/api/v1/ws`,
  );
  socket.onopen = () => {
    socket.send(JSON.stringify({ token }));
    socket.send(JSON.stringify({ sub: SUBSCRIPTIONS }));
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
      SUBSCRIPTIONS.every((channel) => message.sub.includes(channel))
    ) {
      onReady();
      return;
    }
    if (
      ["overview", "alarms"].includes(message?.ch) &&
      typeof message?.type === "string" &&
      isObject(message?.data)
    ) {
      onEvent(message);
    }
  };
  socket.onclose = (event) => onClose(event);
  return socket;
}

export function mergeOverviewEvents(snapshot, events) {
  const merged = {
    ...snapshot,
    alarm_by_level: { ...snapshot.alarm_by_level },
    devices: {
      ...snapshot.devices,
      offline_list: [...snapshot.devices.offline_list],
    },
    subsystems: snapshot.subsystems.map((item) => ({ ...item })),
    link: { ...snapshot.link },
    recent_alarms: snapshot.recent_alarms.map((alarm) => ({ ...alarm })),
    trend_24h: snapshot.trend_24h.map((item) => ({ ...item })),
  };
  const alarms = new Map(
    merged.recent_alarms.map((alarm) => [alarm.guid, alarm]),
  );
  for (const event of events) {
    if (
      event?.ch !== "alarms" ||
      !["alarm", "update"].includes(event.type)
    ) {
      continue;
    }
    try {
      normalizeAlarm(event.data);
    } catch {
      continue;
    }
    const current = alarms.get(event.data.guid);
    // An update for an unknown guid would spread `undefined` into a
    // skeleton alarm row; only brand-new "alarm" events may create rows.
    if (!current && event.type === "update") {
      continue;
    }
    if (
      !current ||
      alarmBusinessTime(event.data) >= alarmBusinessTime(current)
    ) {
      alarms.set(event.data.guid, { ...current, ...event.data });
    }
  }
  merged.recent_alarms = [...alarms.values()]
    .sort((left, right) => alarmBusinessTime(right) - alarmBusinessTime(left))
    .slice(0, 20);
  return merged;
}

function normalizeAlarm(alarm) {
  requireObject(alarm, "alarm");
  if (typeof alarm.guid !== "string" || alarm.guid.length === 0) {
    throw new TypeError("invalid alarm guid");
  }
  if (alarm.level != null && !LEVELS.includes(String(alarm.level))) {
    throw new TypeError("invalid alarm level");
  }
  if (alarm.event_time != null) requireDate(alarm.event_time, "alarm event_time");
  return alarm;
}

function alarmBusinessTime(alarm) {
  return Math.max(
    0,
    ...ALARM_TIMES.map((field) => {
      const parsed = Date.parse(alarm[field]);
      return Number.isFinite(parsed) ? parsed : 0;
    }),
  );
}

function requireObject(value, field) {
  if (!isObject(value)) throw new TypeError(`invalid ${field}`);
  return value;
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function requireDate(value, field) {
  if (typeof value !== "string" || !Number.isFinite(Date.parse(value))) {
    throw new TypeError(`invalid ${field}`);
  }
}

function requireCount(value, field) {
  if (!Number.isInteger(value) || value < 0) {
    throw new TypeError(`invalid ${field}`);
  }
}
