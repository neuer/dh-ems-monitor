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

function shanghaiParts(value) {
  return Object.fromEntries(
    fullPartsFormatter
      .formatToParts(value)
      .filter(({ type }) => type !== "literal")
      .map(({ type, value: partValue }) => [type, partValue]),
  );
}

export function formatShanghaiTime(value, includeSeconds = false) {
  return (includeSeconds ? longTimeFormatter : shortTimeFormatter).format(value);
}

export function formatShanghaiDate(value) {
  const parts = Object.fromEntries(
    dateFormatter
      .formatToParts(value)
      .filter(({ type }) => type !== "literal")
      .map(({ type, value: partValue }) => [type, partValue]),
  );
  return `${parts.year}-${parts.month}-${parts.day} ${parts.weekday}`;
}

export function formatShanghaiDateTime(value) {
  const parts = shanghaiParts(value);
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
}

export function formatShanghaiTick(value, spanMs) {
  const parts = shanghaiParts(value);
  return Number.isFinite(spanMs) && spanMs >= DAY_MS
    ? `${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`
    : `${parts.hour}:${parts.minute}`;
}
