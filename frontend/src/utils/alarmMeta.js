/*
 * 告警元数据单一事实源：级别、事件类型、健康度与大屏热力色标。
 *
 * 用色约定（LEVEL_META 每项提供双形态）：
 * - DOM 内联样式 / CSS：用 colorVar / softVar（var(--level-N) 引用，
 *   跟随 styles/tokens.css 主题）。
 * - canvas / ECharts：用 color / soft（字面值；ECharts option 无法读取
 *   CSS 变量）。字面值与 tokens.css 的 --level-* 完全一致，改色时两侧同改。
 */

export const LEVEL_META = [
  {
    value: 1,
    label: "紧急",
    color: "#e5322f",
    soft: "rgba(229, 50, 47, 0.12)",
    colorVar: "var(--level-1)",
    softVar: "var(--level-1-soft)",
  },
  {
    value: 2,
    label: "严重",
    color: "#f5701a",
    soft: "rgba(245, 112, 26, 0.12)",
    colorVar: "var(--level-2)",
    softVar: "var(--level-2-soft)",
  },
  {
    value: 3,
    label: "重要",
    color: "#e69a00",
    soft: "rgba(230, 154, 0, 0.14)",
    colorVar: "var(--level-3)",
    softVar: "var(--level-3-soft)",
  },
  {
    value: 4,
    label: "次要",
    color: "#b79300",
    soft: "rgba(183, 147, 0, 0.15)",
    colorVar: "var(--level-4)",
    softVar: "var(--level-4-soft)",
  },
  {
    value: 5,
    label: "提示",
    color: "#2f8fed",
    soft: "rgba(47, 143, 237, 0.12)",
    colorVar: "var(--level-5)",
    softVar: "var(--level-5-soft)",
  },
];

// 任意输入兜底：无法匹配 1-5 时按 5 级（提示）处理，与原 AlarmView levelMeta 一致。
export function levelMeta(level) {
  return LEVEL_META.find((item) => item.value === Number(level)) || LEVEL_META[4];
}

// V2.23 事件类型码 → 中文名（以 AlarmView 的拷贝为准）。
export const EVENT_TYPES = {
  0: "通信中断",
  2: "过高报警",
  3: "不正常值",
  4: "过低报警",
  5: "错误数据",
  7: "事件",
  21: "故障",
  30: "停止采集",
};

// ECharts 级别色 hex 数组，下标 0 对应 1 级；与 charts/pointChart.js 的
// LEVEL_COLORS 一致。
export const LEVEL_HEX = LEVEL_META.map((item) => item.color);

// 子系统健康度着色，与 OverviewView 一致：>=95 绿，>=85 黄，其余红。
export function healthColor(status) {
  if (status >= 95) return "#37c98f";
  if (status >= 85) return "#e69a00";
  return "#e5322f";
}

// 大屏热力图色标 [温度℃, [r, g, b]]，与 BigscreenView heatColor 的 stops
// 一致；低于首档 / 高于末档由消费方钳制到端点色。
export const HEAT_STOPS = [
  [20, [24, 86, 104]],
  [23, [32, 150, 142]],
  [26, [214, 182, 74]],
  [29, [224, 124, 58]],
  [32, [226, 58, 74]],
];
