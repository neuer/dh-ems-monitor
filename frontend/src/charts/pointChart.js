import {
  formatShanghaiDateTime,
  formatShanghaiTick,
} from "../utils/time.js";
import { LEVEL_HEX } from "../utils/alarmMeta.js";
import { escapeHtml } from "../utils/html.js";

const SOURCE_LABELS = {
  realtime: "实时",
  backfill: "补数",
  init: "初始化",
  aggregate: "聚合",
};

// 阈值线用告警级别色。ECharts option 读不到 CSS 变量，统一取
// alarmMeta 的 LEVEL_HEX（字面值，与 tokens.css 的 --level-* 一致）。
export function buildPointChartOption(point, series) {
  if (!point || series?.point_id !== point.resource_id) {
    throw new TypeError("point chart resource mismatch");
  }
  const color = point.spot_type === 2 ? "#6b5bd0" : "#0f9d8f";
  const runs = sourceRuns(series.points, point.spot_type === 2);
  const thresholds = thresholdLines(point.event_rules);
  const timestamps = series.points.map((sample) => sample.timestamp);
  const spanMs = timestamps.length > 1
    ? Math.max(...timestamps) - Math.min(...timestamps)
    : 0;
  const formatValue = (value) =>
    point.spot_type === 2
      ? point.mapperValues?.[String(value)] ?? String(value)
      : `${value}${point.unit ? ` ${point.unit}` : ""}`;
  const markLine =
    thresholds.length === 0
      ? undefined
      : {
          silent: true,
          symbol: ["none", "none"],
          label: {
            show: true,
            position: "insideEndTop",
            color: "#64708a",
            fontSize: 10,
          },
          data: thresholds,
        };

  return {
    animationDuration: 260,
    color: [color],
    grid: {
      left: 10,
      right: 18,
      top: 24,
      bottom: 16,
      containLabel: true,
    },
    tooltip: {
      trigger: "axis",
      triggerOn: "mousemove|click",
      renderMode: "richText",
      axisPointer: {
        type: "line",
        snap: true,
        lineStyle: {
          color,
          width: 1.2,
          type: "dashed",
          opacity: 0.55,
        },
      },
      // ECharts defaults render time-axis tooltips in the browser timezone;
      // the platform contract is Asia/Shanghai everywhere.
      formatter(params) {
        const items = (Array.isArray(params) ? params : [params]).filter(
          (item) =>
            Array.isArray(item.value) &&
            item.value[1] !== null &&
            item.value[1] !== undefined,
        );
        if (items.length === 0) return "";
        const timestamp = Number(items[0].axisValue ?? items[0].value[0]);
        const title = Number.isFinite(timestamp)
          ? formatShanghaiDateTime(new Date(timestamp))
          : "";
        return [
          title,
          ...items.map(
            // The tooltip renders as raw HTML: escape everything except
            // `marker`, which is ECharts-generated chrome. Series names are
            // internal labels but mapper text and units come from EMS config.
            (item) =>
              `${item.marker}${escapeHtml(item.seriesName)}：${escapeHtml(
                formatValue(item.value[1]),
              )}`,
          ),
        ].join("<br/>");
      },
    },
    xAxis: {
      type: "time",
      boundaryGap: false,
      axisLine: { lineStyle: { color: "#e4e8ee" } },
      axisTick: { show: false },
      axisLabel: {
        color: "#9aa4b2",
        fontFamily: "JetBrains Mono",
        fontSize: 10,
        hideOverlap: true,
        // Explicit Asia/Shanghai ticks; the default would follow the
        // browser-local timezone.
        formatter: (value) => formatShanghaiTick(value, spanMs),
      },
      splitLine: { show: false },
    },
    yAxis: {
      type: "value",
      minInterval: point.spot_type === 2 ? 1 : undefined,
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: {
        color: "#9aa4b2",
        fontFamily: "JetBrains Mono",
        fontSize: 10,
        formatter:
          point.spot_type === 2
            ? (value) =>
                point.mapperValues?.[String(value)] ?? String(value)
            : undefined,
      },
      splitLine: {
        lineStyle: { color: "#eef1f5", type: "dashed" },
      },
    },
    series: runs.map((run, index) => ({
      name: SOURCE_LABELS[run.source],
      type: "line",
      data: run.data,
      showSymbol: false,
      symbol: "circle",
      symbolSize: 5,
      sampling: point.spot_type === 2 ? undefined : "lttb",
      step: point.spot_type === 2 ? "end" : false,
      connectNulls: false,
      lineStyle: {
        width: 2,
        color,
        opacity: run.source === "init" ? 0.62 : 1,
        type:
          run.source === "backfill" || run.source === "init"
            ? "dashed"
            : "solid",
      },
      itemStyle: { color },
      emphasis: {
        scale: 7,
        itemStyle: {
          color: "#fff",
          borderColor: color,
          borderWidth: 2.5,
        },
      },
      areaStyle:
        run.source === "realtime" || run.source === "aggregate"
          ? { color, opacity: 0.08 }
          : undefined,
      markLine: index === 0 ? markLine : undefined,
    })),
  };
}

function sourceRuns(samples, discrete) {
  if (!Array.isArray(samples) || samples.length === 0) return [];
  const dataPoint = (sample) => [
    sample.timestamp,
    discrete && sample.last !== null ? sample.last : sample.v,
  ];
  if (samples.length === 1) {
    return [
      {
        source: samples[0].src || "aggregate",
        data: [dataPoint(samples[0])],
      },
    ];
  }
  // The first sample opens a run with its own source; when the source
  // changes, the boundary sample is repeated into the new run so segments
  // stay visually connected without stealing the first point's origin.
  const runs = [];
  let current = {
    source: samples[0].src || "aggregate",
    data: [dataPoint(samples[0])],
  };
  for (let index = 1; index < samples.length; index += 1) {
    const sample = samples[index];
    const source = sample.src || "aggregate";
    if (current.source !== source) {
      runs.push(current);
      current = {
        source,
        data: [dataPoint(samples[index - 1]), dataPoint(sample)],
      };
      continue;
    }
    current.data.push(dataPoint(sample));
  }
  runs.push(current);
  return runs;
}

function thresholdLines(rules) {
  if (!Array.isArray(rules)) return [];
  const lines = [];
  const seen = new Set();
  for (const rule of rules) {
    if (rule.disabled === "true") continue;
    const color = LEVEL_HEX[Number(rule.level) - 1] || "#e5701a";
    addThreshold(
      lines,
      seen,
      rule.operator,
      rule.operand,
      rule.content || "告警阈值",
      color,
    );
    addThreshold(
      lines,
      seen,
      rule.restore_operator,
      rule.restore_operand,
      "恢复阈值",
      "#0f9d8f",
    );
  }
  return lines;
}

function addThreshold(
  lines,
  seen,
  operator,
  rawValue,
  label,
  color,
) {
  const value = Number(rawValue);
  if (!Number.isFinite(value)) return;
  const key = `${operator}:${value}:${label}`;
  if (seen.has(key)) return;
  seen.add(key);
  lines.push({
    name: `${label} ${operator || ""} ${rawValue}`.trim(),
    yAxis: value,
    lineStyle: { color, width: 1.2, type: "dashed" },
    label: {
      formatter: `${label} ${operator || ""} ${rawValue}`.trim(),
    },
  });
}
