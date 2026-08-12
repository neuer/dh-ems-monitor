/*
 * ECharts / canvas 专用色值单一事实源。ECharts option 读不到 CSS 变量,
 * 这里每个字面值与 styles/tokens.css 的同名 token 一一对应,改色时两侧同改。
 * DOM 侧一律用 var() 形态(双形态约定见 utils/alarmMeta.js 头部注释)。
 */
export const CHART_COLORS = {
  primary: "#0f9d8f", // --color-primary
  orange: "#f5701a", // --color-orange
  info: "#2f8fed", // --color-info
  danger: "#e5322f", // --color-danger
  diPurple: "#6b5bd0", // --point-type-di-color
  levelYellow: "#b79300", // --level-4
  muted: "#64708a", // --color-muted
  faint: "#9aa4b2", // --color-faint
  border: "#e4e8ee", // --color-border
  divider: "#f0f2f5", // --color-divider
  canvas: "#eef1f5", // --color-canvas
  valueWarning: "#e5701a", // --color-value-warning
  onPrimary: "#fff", // --color-on-primary
};

/*
 * 趋势多测点系列调色板:原型按选点顺序取色,chip 圆点、卡片大数值与
 * 曲线/面积三处同色联动。取值即上方 token 色,顺序按原型采样(青/橙/蓝/红…)。
 */
export const SERIES_PALETTE = [
  CHART_COLORS.primary,
  CHART_COLORS.orange,
  CHART_COLORS.info,
  CHART_COLORS.danger,
  CHART_COLORS.diPurple,
  CHART_COLORS.levelYellow,
];

export function seriesColor(index) {
  return SERIES_PALETTE[index % SERIES_PALETTE.length];
}

// 对象形式渐变需要 rgba 字符串;这里只做 hex → rgba,避免把 echarts
// 运行时引入本模块(graphic.LinearGradient 会打断懒加载分包)。
export function hexToRgba(hex, alpha) {
  const value = Number.parseInt(hex.slice(1), 16);
  const r = (value >> 16) & 0xff;
  const g = (value >> 8) & 0xff;
  const b = value & 0xff;
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}
