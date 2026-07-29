const shortTimeFormatter = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

const longTimeFormatter = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

const dateFormatter = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  weekday: "short",
});

const fullPartsFormatter = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

const DAY_MS = 24 * 60 * 60 * 1_000;

const INVALID_PLACEHOLDER = "—";

function shanghaiParts(value) {
  return Object.fromEntries(
    fullPartsFormatter
      .formatToParts(value)
      .filter(({ type }) => type !== "literal")
      .map(({ type, value: partValue }) => [type, partValue]),
  );
}

// Intl formatters 对非法日期抛 RangeError；入口统一归一化，非法输入降级为占位符。
function validTime(value) {
  const time = value instanceof Date ? value.getTime() : new Date(value).getTime();
  return Number.isNaN(time) ? null : time;
}

export function formatShanghaiTime(value, includeSeconds = false) {
  const time = validTime(value);
  if (time === null) return INVALID_PLACEHOLDER;
  return (includeSeconds ? longTimeFormatter : shortTimeFormatter).format(time);
}

export function formatShanghaiDate(value) {
  const time = validTime(value);
  if (time === null) return INVALID_PLACEHOLDER;
  const parts = Object.fromEntries(
    dateFormatter
      .formatToParts(time)
      .filter(({ type }) => type !== "literal")
      .map(({ type, value: partValue }) => [type, partValue]),
  );
  return `${parts.year}-${parts.month}-${parts.day} ${parts.weekday}`;
}

export function formatShanghaiDateTime(value) {
  const time = validTime(value);
  if (time === null) return INVALID_PLACEHOLDER;
  const parts = shanghaiParts(time);
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
}

export function formatShanghaiTick(value, spanMs) {
  const time = validTime(value);
  if (time === null) return INVALID_PLACEHOLDER;
  const parts = shanghaiParts(time);
  return Number.isFinite(spanMs) && spanMs >= DAY_MS
    ? `${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`
    : `${parts.hour}:${parts.minute}`;
}

// datetime-local 输入值（Asia/Shanghai 墙钟）⇄ UTC 时间戳/ISO 的换算。
// 单一事实源：stores 与 views 一律从这里引，不要再拷贝实现。
export function toShanghaiInput(value) {
  const timestamp =
    value instanceof Date ? value.getTime() : Number(value);
  if (!Number.isFinite(timestamp)) {
    throw new TypeError("invalid timestamp");
  }
  return new Date(timestamp + 8 * 60 * 60 * 1_000)
    .toISOString()
    .slice(0, 16);
}

export function shanghaiInputToIso(value) {
  if (typeof value !== "string") {
    throw new TypeError("invalid Shanghai datetime");
  }
  const match =
    /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(value);
  if (!match) throw new TypeError("invalid Shanghai datetime");
  const [, year, month, day, hour, minute] = match;
  const timestamp =
    Date.UTC(
      Number(year),
      Number(month) - 1,
      Number(day),
      Number(hour),
      Number(minute),
    ) -
    8 * 60 * 60 * 1_000;
  if (!Number.isFinite(timestamp) || toShanghaiInput(timestamp) !== value) {
    throw new TypeError("invalid Shanghai datetime");
  }
  return new Date(timestamp).toISOString();
}
