const SOURCE_LABELS = {
  realtime: "实时",
  backfill: "补数",
  init: "初始化",
  aggregate: "聚合",
};

const LEVEL_COLORS = {
  1: "#e5322f",
  2: "#f5701a",
  3: "#e69a00",
  4: "#b79300",
  5: "#2f8fed",
};

export function buildPointChartOption(point, series) {
  if (!point || series?.point_id !== point.resource_id) {
    throw new TypeError("point chart resource mismatch");
  }
  const color = point.spot_type === 2 ? "#6b5bd0" : "#0f9d8f";
  const runs = sourceRuns(series.points, point.spot_type === 2);
  const thresholds = thresholdLines(point.event_rules);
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
      valueFormatter: (value) =>
        point.spot_type === 2
          ? point.mapperValues?.[String(value)] ?? String(value)
          : `${value}${point.unit ? ` ${point.unit}` : ""}`,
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
  const runs = [];
  let current = null;
  for (let index = 1; index < samples.length; index += 1) {
    const previous = samples[index - 1];
    const sample = samples[index];
    const source = sample.src || "aggregate";
    if (!current || current.source !== source) {
      current = {
        source,
        data: [dataPoint(previous), dataPoint(sample)],
      };
      runs.push(current);
      continue;
    }
    current.data.push(dataPoint(sample));
  }
  return runs;
}

function thresholdLines(rules) {
  if (!Array.isArray(rules)) return [];
  const lines = [];
  const seen = new Set();
  for (const rule of rules) {
    if (rule.disabled === "true") continue;
    const color = LEVEL_COLORS[Number(rule.level)] || "#e5701a";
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
