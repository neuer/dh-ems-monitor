<script setup>
import { computed, onBeforeUnmount, onMounted } from "vue";

import { useBigscreenStore } from "../stores/bigscreen.js";
import { useOverviewStore } from "../stores/overview.js";
import {
  EVENT_TYPES,
  HEAT_STOPS,
  LEVEL_META,
  healthColor as subsystemHealthColor,
} from "../utils/alarmMeta.js";
import { formatShanghaiTime } from "../utils/time.js";


defineOptions({ name: "BigscreenView" });

const overviewStore = useOverviewStore();
const bigscreenStore = useBigscreenStore();
const subsystemFallbacks = [
  { name: "供配电", en: "POWER", abbr: "PWR" },
  { name: "制冷暖通", en: "HVAC", abbr: "HVAC" },
  { name: "环境动力", en: "ENVIRONMENT", abbr: "ENV" },
  { name: "消防", en: "FIRE", abbr: "FIRE" },
  { name: "安防", en: "SECURITY", abbr: "SEC" },
];
// 事件类型以 alarmMeta 为单一事实源；701 平台自监控是大屏本地扩展码。
const eventTypes = { ...EVENT_TYPES, 701: "平台自监控" };
// 热力图例渐变与 heatColor 共用同一份 HEAT_STOPS，避免两处手写漂移。
const heatScaleGradient = `linear-gradient(90deg, ${
  HEAT_STOPS.map(([, rgb]) => `rgb(${rgb.join(",")})`).join(", ")
})`;

const overview = computed(() => overviewStore.snapshot);
const snapshot = computed(() => bigscreenStore.snapshot);
const subsystems = computed(() =>
  overview.value?.subsystems
  ?? subsystemFallbacks.map((item) => ({
    ...item,
    health: null,
    devices: null,
    online: null,
    active_alarms: null,
  })),
);
const heat = computed(() => {
  const points = snapshot.value?.heatmap ?? [];
  return Array.from({ length: 60 }, (_, index) => {
    const point = points[index];
    if (!point) {
      return {
        id: `empty-${index}`,
        point_id: null,
        value: null,
        stale: true,
        color: "rgba(32, 86, 104, .22)",
        label: `热力图空槽 ${index + 1}`,
      };
    }
    return {
      ...point,
      id: point.point_id,
      color: point.value === null
        ? "rgba(32, 86, 104, .22)"
        : heatColor(point.value),
      label: `${point.device_name} ${point.name}：${
        point.value === null ? "暂无数据" : `${point.value.toFixed(1)}℃`
      }${point.stale ? "，数据陈旧" : ""}`,
    };
  });
});
const kpis = computed(() => {
  const values = snapshot.value?.kpis;
  return [
    kpi("pue", "PUE", "", values?.pue, "目标 ≤ 1.40"),
    kpi(
      "it_load",
      "IT 负载率",
      "%",
      values?.it_load,
      metricSub(values?.it_load, "IT 负载测点"),
    ),
    kpi(
      "cold_aisle_temp",
      "冷通道均温",
      "℃",
      values?.cold_aisle_temp,
      metricSub(values?.cold_aisle_temp, "温度测点"),
    ),
    kpi(
      "ups_load",
      "UPS 负载",
      "%",
      values?.ups_load,
      metricSub(values?.ups_load, "UPS 负载测点"),
    ),
  ];
});
const alarms = computed(() =>
  (overview.value?.recent_alarms ?? [])
    .filter((alarm) =>
      alarm.occurred
      && !alarm.recovered
      && !alarm.manual_closed
    )
    .slice(0, 7),
);
const activeAlarmCount = computed(() =>
  overview.value
    ? Object.values(overview.value.alarm_by_level).reduce(
      (total, count) => total + count,
      0,
    )
    : null,
);
const warning = computed(() => {
  if (!overview.value || !snapshot.value) {
    if (overviewStore.error || bigscreenStore.error) {
      return "大屏数据暂时不可用，平台不会用模拟数字替代";
    }
    return "正在建立只读实时通道并载入大屏快照";
  }
  if (["stale", "disconnected"].includes(overviewStore.realtime)) {
    return "实时通道已断开，当前展示最近一次快照";
  }
  if (overviewStore.realtime !== "live") {
    return "正在恢复实时订阅并校准快照";
  }
  if (bigscreenStore.error) {
    return "热力与 KPI 更新失败，当前展示最近一次快照";
  }
  const populated = snapshot.value.heatmap.filter(
    (point) => point.value !== null,
  );
  if (populated.length === 0) {
    return "所选房间温度测点暂无实时数据";
  }
  if (populated.some((point) => point.stale)) {
    return "部分温度数据已陈旧，热力图保留最近一次值";
  }
  return "";
});

function healthColor(value) {
  // 无数据档位为大屏本地色；有值时与 alarmMeta / OverviewView 的阈值一致。
  return value === null ? "#4f6a82" : subsystemHealthColor(value);
}

function kpi(key, name, unit, metric, sub) {
  return {
    key,
    name,
    unit,
    value: formatMetric(key, metric?.value),
    stale: metric?.stale ?? true,
    sub: metric?.value === null || metric?.value === undefined
      ? "暂无匹配测点"
      : `${sub}${metric.stale ? " · 数据陈旧" : ""}`,
  };
}

function metricSub(metric, label) {
  return metric?.samples ? `${metric.samples} 个${label}` : "";
}

function formatMetric(key, value) {
  if (value === null || value === undefined) return "—";
  if (key === "pue") return value.toFixed(2);
  if (key === "cold_aisle_temp") return value.toFixed(1);
  return Number.isInteger(value) ? String(value) : value.toFixed(1);
}

function heatColor(temperature) {
  const stops = HEAT_STOPS;
  if (temperature <= stops[0][0]) {
    return `rgb(${stops[0][1].join(",")})`;
  }
  if (temperature >= stops.at(-1)[0]) {
    return `rgb(${stops.at(-1)[1].join(",")})`;
  }
  const index = stops.findIndex(
    (stop, stopIndex) =>
      stopIndex < stops.length - 1
      && temperature >= stop[0]
      && temperature <= stops[stopIndex + 1][0],
  );
  const [lowValue, lowColor] = stops[index];
  const [highValue, highColor] = stops[index + 1];
  const ratio = (temperature - lowValue) / (highValue - lowValue);
  const color = lowColor.map((channel, channelIndex) =>
    Math.round(
      channel
      + (highColor[channelIndex] - channel) * ratio,
    ),
  );
  return `rgb(${color.join(",")})`;
}

function alarmLevel(alarm) {
  // DOM 内联样式使用 colorVar（var(--level-N)），与 AlarmView 的 var() 用法一致。
  const meta = LEVEL_META.find((item) => item.value === Number(alarm.level));
  return meta
    ? { name: meta.label, color: meta.colorVar }
    : {
      name: alarm.level === null ? "未知" : `级别 ${alarm.level}`,
      color: "#7d97ae",
    };
}

function eventType(alarm) {
  return eventTypes[alarm.event_type]
    ?? (alarm.event_type === null
      ? "类型未知"
      : `类型 ${alarm.event_type}`);
}

function alarmTime(alarm) {
  return alarm.event_time
    ? formatShanghaiTime(new Date(alarm.event_time), true)
    : "—";
}

// 平台一期只有 acked/silenced 两个处置字段（无 EMS 受理语义），
// 状态字典取 未确认 / 已确认 / 已静默 三态，与 AlarmView 口径一致。
function alarmStatus(alarm) {
  if (alarm.silenced) return "已静默";
  if (alarm.acked) return "已确认";
  return "未确认";
}

function alarmStatusStyle(alarm) {
  if (alarm.silenced) {
    return {
      color: "var(--color-on-dark-text)",
      background: "rgba(138, 166, 189, .12)",
    };
  }
  if (alarm.acked) {
    // 已确认 = 原型 ST 表的青绿态。
    return {
      color: "var(--color-success)",
      background: "rgba(15, 157, 143, .12)",
    };
  }
  return {
    color: "var(--color-danger)",
    background: "rgba(229, 50, 47, .12)",
  };
}

onMounted(() => {
  void bigscreenStore.start();
});

onBeforeUnmount(() => {
  bigscreenStore.stop();
});
</script>

<template>
  <div class="bigscreen-foundation">
    <div
      v-if="warning"
      class="bigscreen-view__warning"
      role="status"
    >
      <span aria-hidden="true" />
      {{ warning }}
    </div>
    <section class="bigscreen-foundation__subsystems">
      <header>子系统健康度 <span>SUBSYSTEM</span></header>
      <article
        v-for="item in subsystems"
        :key="item.abbr"
        data-subsystem
      >
        <div class="bigscreen-foundation__subsystem-head">
          <span>{{ item.abbr }}</span>
          <div>
            <strong>{{ item.name }}</strong>
            <small>{{ item.en }}</small>
          </div>
          <b :style="{ color: healthColor(item.health) }">
            {{ item.health ?? "—" }}<i v-if="item.health !== null">%</i>
          </b>
        </div>
        <div class="bigscreen-foundation__bar">
          <span
            :style="{
              width: `${item.health ?? 0}%`,
              background: healthColor(item.health),
            }"
          />
        </div>
        <footer>
          <span>
            设备 <b>{{ item.online ?? "—" }}/{{ item.devices ?? "—" }}</b>
          </span>
          <span>
            告警
            <b :style="{ color: item.active_alarms ? '#ff5a4d' : '#4f6a56' }">
              {{ item.active_alarms ?? "—" }}
            </b>
          </span>
        </footer>
      </article>
    </section>

    <section class="bigscreen-foundation__center">
      <article class="bigscreen-foundation__heat">
        <header>
          <strong>
            机房热力总览 · 冷通道温度分布
            <small>{{ snapshot?.room?.name ?? "暂无可用房间" }}</small>
          </strong>
          <span>20℃ <i :style="{ background: heatScaleGradient }" /> 33℃</span>
        </header>
        <div>
          <span
            v-for="cell in heat"
            :key="cell.id"
            data-testid="heat-cell"
            :data-point-id="cell.point_id ?? undefined"
            :aria-label="cell.label"
            :class="{
              'bigscreen-view__heat-cell--stale': cell.point_id && cell.stale,
              'bigscreen-view__heat-cell--empty': !cell.point_id,
            }"
            :style="{ background: cell.color }"
          >
            {{ cell.value === null ? "—" : cell.value.toFixed(1) }}
          </span>
        </div>
      </article>
      <div class="bigscreen-foundation__kpis">
        <article
          v-for="item in kpis"
          :key="item.key"
          data-kpi
          :class="{ 'bigscreen-view__kpi--stale': item.stale }"
        >
          <span>{{ item.name }}</span>
          <strong>{{ item.value }}<i>{{ item.unit }}</i></strong>
          <small>{{ item.sub }}</small>
        </article>
      </div>
    </section>

    <section class="bigscreen-foundation__alarms">
      <header>
        <strong>活动告警 <span>ACTIVE</span></strong>
        <span>未恢复 <b>{{ activeAlarmCount ?? "—" }}</b></span>
      </header>
      <div>
        <article
          v-for="alarm in alarms"
          :key="alarm.guid"
          data-alarm
        >
          <header>
            <span :style="{ background: alarmLevel(alarm).color }">
              {{ alarmLevel(alarm).name }}
            </span>
            <small>{{ eventType(alarm) }}</small>
            <time>{{ alarmTime(alarm) }}</time>
          </header>
          <strong>{{ alarm.event_source || alarm.resource_id }}</strong>
          <footer>
            <span>{{ alarm.event_location || "位置未提供" }}</span>
            <em>{{ alarm.snapshot || "—" }}</em>
            <b :style="alarmStatusStyle(alarm)">
              {{ alarmStatus(alarm) }}
            </b>
          </footer>
        </article>
        <p v-if="alarms.length === 0" class="bigscreen-view__empty">
          当前没有未恢复告警
        </p>
      </div>
    </section>
  </div>
</template>

<style scoped>
.bigscreen-foundation {
  position: relative;
  display: flex;
  height: 100%;
  min-height: 0;
  gap: 16px;
  padding: 18px 24px;
}

.bigscreen-view__warning {
  position: absolute;
  z-index: 4;
  top: 8px;
  left: 50%;
  display: flex;
  align-items: center;
  gap: 9px;
  border: 1px solid rgba(240, 165, 40, 0.42);
  border-radius: var(--radius-pill);
  padding: 6px 15px;
  background: rgba(18, 25, 38, 0.94);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.28);
  color: #f0c877;
  font-size: 12px;
  transform: translateX(-50%);
}

.bigscreen-view__warning span {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #f0a528;
  box-shadow: 0 0 8px #f0a528;
  animation: dv-blink 1.8s infinite;
}

.bigscreen-foundation__subsystems {
  display: flex;
  width: 322px;
  flex: none;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
}

.bigscreen-foundation__subsystems > header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  color: #7fa0bb;
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 2px;
}

.bigscreen-foundation__subsystems > header span {
  color: #4f6a82;
  font-family: var(--font-mono);
  font-size: 10px;
}

.bigscreen-foundation__subsystems > article,
.bigscreen-foundation__heat,
.bigscreen-foundation__kpis article {
  border: 1px solid rgba(120, 180, 220, 0.14);
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.05), rgba(255, 255, 255, 0.015));
}

.bigscreen-foundation__subsystems > article {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: center;
  gap: 9px;
  border-radius: var(--radius-panel);
  padding: 0 16px;
}

.bigscreen-foundation__subsystem-head {
  display: flex;
  align-items: center;
  gap: 12px;
}

.bigscreen-foundation__subsystem-head > span {
  display: grid;
  width: 36px;
  height: 36px;
  place-items: center;
  border: 1px solid rgba(40, 224, 200, 0.28);
  border-radius: var(--radius-control);
  background: rgba(40, 224, 200, 0.1);
  color: var(--color-primary-bright);
  font-family: var(--font-display);
  font-size: 11px;
  font-weight: 700;
}

.bigscreen-foundation__subsystem-head > div {
  flex: 1;
  min-width: 0;
}

.bigscreen-foundation__subsystem-head strong {
  display: block;
  color: var(--color-sidebar-strong);
  font-size: 16px;
}

.bigscreen-foundation__subsystem-head small {
  display: block;
  margin-top: 2px;
  color: #6a86a0;
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 0.5px;
}

.bigscreen-foundation__subsystem-head > b {
  font-family: var(--font-display);
  font-size: 27px;
  line-height: 1;
}

.bigscreen-foundation__subsystem-head i {
  font-size: 13px;
  font-style: normal;
}

/* 原型 KPI 大数字单位：18px 灰蓝，明显小于数字又可辨（子系统 % 保持 13px）。 */
.bigscreen-foundation__kpis i {
  margin-left: 2px;
  color: #7d97ae;
  font-size: 18px;
  font-style: normal;
}

.bigscreen-foundation__bar {
  height: 6px;
  overflow: hidden;
  border-radius: 3px;
  background: rgba(255, 255, 255, 0.08);
}

.bigscreen-foundation__bar span {
  display: block;
  height: 100%;
  border-radius: 3px;
}

.bigscreen-foundation__subsystems article > footer {
  display: flex;
  justify-content: space-between;
  color: var(--color-on-dark-text);
  font-size: 12px;
}

.bigscreen-foundation__subsystems footer b {
  color: var(--color-on-dark-bright);
  font-family: var(--font-mono);
}

.bigscreen-foundation__center {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: 14px;
}

.bigscreen-foundation__heat {
  display: flex;
  min-height: 0;
  flex: 1;
  flex-direction: column;
  gap: 14px;
  border-radius: var(--radius-card);
  padding: 18px 20px;
}

.bigscreen-foundation__heat > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.bigscreen-foundation__heat > header strong {
  color: var(--color-sidebar-strong);
  font-size: 17px;
  font-weight: 600;
}

.bigscreen-foundation__heat > header strong small {
  margin-left: 6px;
  color: #7d97ae;
  font-family: var(--font-mono);
  font-size: 12px;
}

.bigscreen-foundation__heat > header span {
  display: flex;
  align-items: center;
  gap: 9px;
  color: var(--color-on-dark-text);
  font-family: var(--font-mono);
  font-size: 11px;
}

.bigscreen-foundation__heat > header i {
  width: 150px;
  height: 8px;
  border-radius: 4px;
}

.bigscreen-foundation__heat > div {
  display: grid;
  min-height: 0;
  flex: 1;
  grid-template-columns: repeat(12, 1fr);
  gap: 5px;
}

.bigscreen-foundation__heat > div span {
  display: grid;
  place-items: center;
  border-radius: 5px;
  color: rgba(255, 255, 255, 0.85);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 500;
  transition: opacity var(--transition-fast);
}

.bigscreen-view__heat-cell--stale {
  opacity: 0.48;
  outline: 1px dashed rgba(240, 165, 40, 0.7);
  outline-offset: -2px;
}

.bigscreen-view__heat-cell--empty {
  color: rgba(138, 166, 189, 0.45) !important;
}

.bigscreen-foundation__kpis {
  display: grid;
  flex: none;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
}

.bigscreen-foundation__kpis article {
  border-radius: var(--radius-panel);
  padding: 14px 18px;
}

.bigscreen-foundation__kpis article > span {
  color: var(--color-on-dark-text);
  font-size: 13px;
}

.bigscreen-foundation__kpis strong {
  display: block;
  color: var(--color-sidebar-strong);
  font-family: var(--font-display);
  font-size: 42px;
  line-height: 1.1;
}

.bigscreen-foundation__kpis small {
  color: #6a86a0;
  font-size: 11px;
}

.bigscreen-view__kpi--stale strong {
  color: var(--color-on-dark-text);
}

.bigscreen-foundation__alarms {
  display: flex;
  width: 466px;
  flex: none;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
}

.bigscreen-foundation__alarms > header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
}

.bigscreen-foundation__alarms > header strong {
  color: var(--color-sidebar-strong);
  font-size: 15px;
  font-weight: 600;
}

.bigscreen-foundation__alarms > header strong span {
  color: #7d97ae;
  font-family: var(--font-mono);
  font-size: 11px;
}

.bigscreen-foundation__alarms > header > span {
  color: var(--color-on-dark-text);
  font-size: 13px;
}

.bigscreen-foundation__alarms > header b {
  color: #ff3b5c;
  font-family: var(--font-mono);
  font-size: 16px;
}

.bigscreen-foundation__alarms > div {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: space-between;
  gap: 12px;
}

.bigscreen-foundation__alarms article {
  display: flex;
  flex-direction: column;
  gap: 6px;
  border: 1px solid rgba(120, 180, 220, 0.12);
  border-radius: 10px;
  padding: 11px 14px;
  background: linear-gradient(90deg, rgba(255, 255, 255, 0.055), rgba(255, 255, 255, 0.02));
}

.bigscreen-foundation__alarms article header,
.bigscreen-foundation__alarms article footer {
  display: flex;
  align-items: center;
  gap: 10px;
}

.bigscreen-foundation__alarms article header span {
  border-radius: 5px;
  padding: 2px 8px;
  background: var(--color-warning);
  color: #0a0e17;
  font-size: 11px;
  font-weight: 700;
}

.bigscreen-foundation__alarms article header small {
  color: #9fb8cc;
  font-size: 12px;
}

.bigscreen-foundation__alarms article time {
  margin-left: auto;
  color: var(--color-on-dark-text);
  font-family: var(--font-mono);
  font-size: 12px;
}

.bigscreen-foundation__alarms article > strong {
  color: var(--color-sidebar-strong);
  font-size: 15px;
}

.bigscreen-foundation__alarms article footer {
  color: var(--color-on-dark-text);
  font-size: 12px;
}

.bigscreen-foundation__alarms article footer span {
  overflow: hidden;
  max-width: 190px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.bigscreen-foundation__alarms article footer em {
  color: var(--color-on-dark-bright);
  font-family: var(--font-mono);
  font-size: 11px;
  font-style: normal;
}

.bigscreen-foundation__alarms article footer b {
  margin-left: auto;
  border-radius: var(--radius-pill);
  padding: 2px 9px;
  font-size: 11px;
}

.bigscreen-view__empty {
  display: grid;
  flex: 1;
  margin: 0;
  place-items: center;
  border: 1px dashed rgba(120, 180, 220, 0.16);
  border-radius: var(--radius-panel);
  color: #6a86a0;
  font-size: 14px;
}
</style>
