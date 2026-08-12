<script setup>
import { computed } from "vue";
import { useRouter } from "vue-router";

import { CHART_COLORS } from "../charts/chartTokens.js";
import StatusDot from "../components/base/StatusDot.vue";
import TrendChart from "../components/base/TrendChart.vue";
import UiButton from "../components/base/UiButton.vue";
import UiCard from "../components/base/UiCard.vue";
import UiTag from "../components/base/UiTag.vue";
import { useOverviewStore } from "../stores/overview.js";
import { LEVEL_META } from "../utils/alarmMeta.js";
import { useMobileRefresh } from "../utils/mobileGestures.js";
import { formatShanghaiTime } from "../utils/time.js";

defineOptions({ name: "OverviewView" });

const router = useRouter();
const store = useOverviewStore();
// color 供 DOM 内联样式（跟随 tokens 主题），hex 供 ECharts（读不到 CSS 变量）
const levelDefinitions = LEVEL_META.map((meta) => ({
  level: String(meta.value),
  name: meta.label,
  color: meta.colorVar,
  hex: meta.color,
  tone: `level-${meta.value}`,
}));

const snapshot = computed(() => store.snapshot);
const activeAlarms = computed(() => store.activeAlarmCount);
const levelRows = computed(() => {
  const values = levelDefinitions.map((item) => ({
    ...item,
    count: snapshot.value?.alarm_by_level[item.level] ?? 0,
  }));
  const maximum = Math.max(1, ...values.map(({ count }) => count));
  return values.map((item) => ({
    ...item,
    width: `${(item.count / maximum) * 100}%`,
  }));
});
const desktopKpis = computed(() => {
  const data = snapshot.value;
  if (!data) return [];
  return [
    {
      label: "活动告警",
      value: activeAlarms.value,
      unit: "",
      sub: `紧急 ${data.alarm_by_level["1"]} · 严重 ${data.alarm_by_level["2"]}`,
      color: "var(--color-danger)",
      dot: "var(--color-danger)",
      action: () => router.push({ name: "alarms" }),
    },
    {
      label: "在线设备",
      value: data.devices.online,
      unit: `/${data.devices.total}`,
      sub: `${data.devices.offline} 台通信中断`,
      color: "var(--color-ink)",
      dot: "var(--color-info)",
      action: () =>
        router.push({ name: "topology", query: { comm_status: "0" } }),
    },
    {
      label: "EMS 会话",
      value: data.link.online ? "在线" : "断开",
      unit: "",
      sub: data.link.online ? "北向只读会话正常" : "正在等待自动重连",
      color: data.link.online
        ? "var(--color-primary-hover)"
        : "var(--color-danger)",
      dot: data.link.online
        ? "var(--color-success)"
        : "var(--color-danger)",
    },
    {
      label: "队列积压",
      value: data.link.queue_backlog,
      unit: "",
      sub: "数据与告警待处理",
      color: data.link.queue_backlog
        ? "var(--color-warning)"
        : "var(--color-ink)",
      dot: data.link.queue_backlog
        ? "var(--color-warning)"
        : "var(--color-success)",
    },
    {
      label: "设备在线率",
      value: deviceOnlineRate.value,
      unit: "%",
      sub: `正常 ${data.devices.online} · 中断 ${data.devices.offline}`,
      color: "var(--color-ink)",
      dot: healthTone(deviceOnlineRate.value),
    },
  ];
});
// 移动端与桌面同 5 卡(2-2-1 网格):首卡"活动告警"红卡是移动端唯一的
// 告警入口卡,对齐原型密度(desktopKpis[0] 自带跳转告警中心)。
const mobileKpis = computed(() => desktopKpis.value);
const deviceOnlineRate = computed(() => {
  const devices = snapshot.value?.devices;
  return devices?.total
    ? Math.round((devices.online / devices.total) * 100)
    : 100;
});
const trendOption = computed(() => {
  const rows = snapshot.value?.trend_24h ?? [];
  return {
    animationDuration: 300,
    grid: { left: 8, right: 8, top: 22, bottom: 8, containLabel: true },
    tooltip: { trigger: "axis" },
    legend: {
      right: 0,
      top: 0,
      textStyle: { color: CHART_COLORS.muted, fontSize: 10 },
    },
    xAxis: {
      type: "category",
      boundaryGap: false,
      data: rows.map(({ ts }) => formatShanghaiTime(new Date(ts * 1_000))),
      axisLine: { lineStyle: { color: CHART_COLORS.border } },
      axisLabel: {
        color: CHART_COLORS.faint,
        fontFamily: "JetBrains Mono",
        fontSize: 10,
        interval: 5,
      },
    },
    yAxis: {
      type: "value",
      minInterval: 1,
      axisLabel: {
        color: CHART_COLORS.faint,
        fontFamily: "JetBrains Mono",
        fontSize: 10,
      },
      splitLine: { lineStyle: { color: CHART_COLORS.divider } },
    },
    series: levelDefinitions.map((item) => ({
      name: item.name,
      type: "line",
      // Integer alarm counts: smoothing would invent fractional curvature.
      smooth: false,
      symbol: "none",
      lineStyle: { width: item.level === "1" ? 2.2 : 1.5, color: item.hex },
      data: rows.map((row) => row[item.level]),
    })),
  };
});
const trendLabel = computed(() => {
  const total = snapshot.value?.trend_24h.reduce(
    (sum, item) => sum + item.total,
    0,
  );
  return `近 24 小时告警趋势，共 ${total ?? 0} 条`;
});

// healthColor 的 DOM var() 形态(alarmMeta 双形态约定;阈值与 hex 版一致:
// >=95 绿 / >=85 黄 / 其余红)。本视图全部消费方都是 DOM 内联样式。
function healthTone(status) {
  if (status >= 95) return "var(--color-success)";
  if (status >= 85) return "var(--color-warning)";
  return "var(--color-danger)";
}

function subsystemStyle(subsystem) {
  return {
    "--health": `${subsystem.health * 3.6}deg`,
    "--health-color": healthTone(subsystem.health),
  };
}

function alarmStatus(alarm) {
  if (alarm.manual_closed) return "已关闭";
  if (alarm.recovered) return "已恢复";
  if (alarm.acked) return "已确认";
  return "未确认";
}

function alarmStatusTone(alarm) {
  if (alarm.recovered || alarm.manual_closed) return "success";
  if (alarm.acked) return "primary";
  return "danger";
}

function alarmTime(alarm) {
  return alarm.event_time
    ? formatShanghaiTime(new Date(alarm.event_time), true)
    : "—";
}

function openAlarm(alarm) {
  void router.push({ name: "alarms", query: { guid: alarm.guid } });
}

function openAlarmLevel(level) {
  void router.push({ name: "alarms", query: { level } });
}

function retry() {
  void store.start();
}

useMobileRefresh(() => store.manualRefresh());
</script>

<template>
  <div v-if="store.loading && !snapshot" class="overview-state" aria-live="polite">
    <span class="overview-state__spinner" />
    <strong>正在建立实时订阅</strong>
    <small>订阅就绪后载入概览快照</small>
  </div>
  <div v-else-if="store.error && !snapshot" class="overview-state" role="alert">
    <strong>{{ store.error }}</strong>
    <small>平台不会用模拟数字替代不可用数据</small>
    <UiButton variant="primary" @click="retry">重新连接</UiButton>
  </div>
  <template v-else-if="snapshot">
    <div
      v-if="store.realtime !== 'live' || store.error"
      class="overview-realtime-warning"
      role="status"
    >
      <StatusDot
        :tone="store.realtime === 'stale' || store.error ? 'danger' : 'warning'"
        pulse
      />
      <span>
        {{
          store.error ||
          (store.realtime === "stale" || store.realtime === "disconnected"
            ? "实时通道已断开，当前展示最近一次快照"
            : "正在恢复实时订阅并校准快照")
        }}
      </span>
    </div>
    <div class="overview-desktop">
      <section class="overview-kpis" aria-label="概览指标">
        <component
          v-for="kpi in desktopKpis"
          :key="kpi.label"
          :is="kpi.action ? 'button' : 'article'"
          :type="kpi.action ? 'button' : undefined"
          class="overview-kpi"
          :class="{ 'overview-kpi--passive': !kpi.action }"
          @click="kpi.action?.()"
        >
          <span class="overview-kpi__label">
            {{ kpi.label }}
            <i :style="{ background: kpi.dot }" />
          </span>
          <strong :style="{ color: kpi.color }">
            {{ kpi.value }}<small>{{ kpi.unit }}</small>
          </strong>
          <span class="overview-kpi__sub">{{ kpi.sub }}</span>
        </component>
      </section>

      <UiCard title="子系统健康度" :subtitle="`5 个子系统 · ${snapshot.devices.online}/${snapshot.devices.total} 设备在线`">
        <div class="overview-subsystems">
          <article
            v-for="subsystem in snapshot.subsystems"
            :key="subsystem.name"
            data-subsystem
            class="overview-subsystem"
          >
            <div class="overview-subsystem__ring" :style="subsystemStyle(subsystem)">
              <span>{{ subsystem.health }}</span>
            </div>
            <strong>{{ subsystem.name }}</strong>
            <small>告警 {{ subsystem.active_alarms }} · {{ subsystem.abbr }}</small>
          </article>
        </div>
      </UiCard>

      <div class="overview-grid">
        <UiCard title="活动告警分布" subtitle="按级别">
          <button
            v-for="item in levelRows"
            :key="item.level"
            type="button"
            class="overview-level"
            @click="openAlarmLevel(item.level)"
          >
            <span>{{ item.name }}</span>
            <i><b :style="{ width: item.width, background: item.color }">{{ item.count }}</b></i>
          </button>
          <template #footer>
            <div class="overview-card-footer">
              <span>未恢复 <b>{{ activeAlarms }}</b></span>
              <RouterLink :to="{ name: 'alarms' }">全部告警 →</RouterLink>
            </div>
          </template>
        </UiCard>

        <UiCard title="采集链路" subtitle="EMS 只读会话">
          <dl class="overview-link">
            <div>
              <dt>会话状态</dt>
              <dd>
                <StatusDot :tone="snapshot.link.online ? 'success' : 'danger'" pulse />
                {{ snapshot.link.online ? "在线" : "断开" }}
              </dd>
            </div>
            <div>
              <dt>最近数据推送</dt>
              <dd class="mono">{{ snapshot.link.last_data_push_at ? alarmTime({ event_time: snapshot.link.last_data_push_at }) : "—" }}</dd>
            </div>
            <div>
              <dt>最近告警推送</dt>
              <dd class="mono">{{ snapshot.link.last_alarm_push_at ? alarmTime({ event_time: snapshot.link.last_alarm_push_at }) : "—" }}</dd>
            </div>
            <div>
              <dt>队列积压</dt>
              <dd class="mono">{{ snapshot.link.queue_backlog }}</dd>
            </div>
          </dl>
        </UiCard>
      </div>

      <div class="overview-grid">
        <UiCard title="最新告警">
          <template #actions>
            <RouterLink :to="{ name: 'alarms' }">进入告警中心 →</RouterLink>
          </template>
          <div v-if="!snapshot.recent_alarms.length" class="overview-empty">暂无告警</div>
          <button
            v-for="alarm in snapshot.recent_alarms.slice(0, 5)"
            :key="alarm.guid"
            type="button"
            class="overview-alarm"
            @click="openAlarm(alarm)"
          >
            <UiTag :tone="`level-${alarm.level ?? 5}`">
              {{ levelDefinitions[(alarm.level ?? 5) - 1].name }}
            </UiTag>
            <span class="overview-alarm__copy">
              <strong>{{ alarm.content || alarm.event_source || "平台告警" }}</strong>
              <small>{{ alarm.event_source || "平台" }} · {{ alarm.event_location || "系统" }}</small>
            </span>
            <span class="mono overview-alarm__snapshot">{{ alarm.snapshot || "—" }}</span>
            <time class="mono">{{ alarmTime(alarm) }}</time>
            <UiTag :tone="alarmStatusTone(alarm)" pill>{{ alarmStatus(alarm) }}</UiTag>
          </button>
        </UiCard>

        <UiCard title="关键趋势 · 近 24h">
          <template #actions>
            <RouterLink :to="{ name: 'trends' }">趋势分析 →</RouterLink>
          </template>
          <TrendChart
            :option="trendOption"
            :height="255"
            :empty="snapshot.trend_24h.every((item) => item.total === 0)"
            :aria-label="trendLabel"
          />
        </UiCard>
      </div>
    </div>

    <div class="overview-mobile">
      <section class="overview-mobile__hero">
        <div>
          <span>待处理告警</span>
          <strong>{{ activeAlarms }}</strong>
        </div>
        <div class="overview-mobile__running">
          <StatusDot :tone="snapshot.link.online ? 'success' : 'danger'" pulse />
          {{ snapshot.link.online ? "系统运行中" : "链路重连中" }}
        </div>
        <dl>
          <div>
            <dt>在线设备</dt>
            <dd>{{ snapshot.devices.online }}<small>/{{ snapshot.devices.total }}</small></dd>
          </div>
          <div>
            <dt>队列积压</dt>
            <dd>{{ snapshot.link.queue_backlog }}</dd>
          </div>
          <div>
            <dt>在线率</dt>
            <dd>{{ deviceOnlineRate }}<small>%</small></dd>
          </div>
        </dl>
      </section>

      <section class="overview-mobile__kpis">
        <component
          v-for="kpi in mobileKpis"
          :key="kpi.label"
          :is="kpi.action ? 'button' : 'article'"
          :type="kpi.action ? 'button' : undefined"
          class="overview-mobile__kpi"
          :class="{ 'overview-mobile__kpi--passive': !kpi.action }"
          @click="kpi.action?.()"
        >
          <span>{{ kpi.label }}<i :style="{ background: kpi.dot }" /></span>
          <strong :style="{ color: kpi.color }">{{ kpi.value }}<small>{{ kpi.unit }}</small></strong>
          <p>{{ kpi.sub }}</p>
        </component>
      </section>

      <UiCard title="子系统健康度">
        <div class="overview-mobile__subsystems">
          <article
            v-for="subsystem in snapshot.subsystems"
            :key="subsystem.name"
            data-subsystem
          >
            <p>
              <strong>{{ subsystem.name }}</strong>
              <span>告警 {{ subsystem.active_alarms }}</span>
              <b :style="{ color: healthTone(subsystem.health) }">{{ subsystem.health }}%</b>
            </p>
            <i><b :style="{ width: `${subsystem.health}%`, background: healthTone(subsystem.health) }" /></i>
          </article>
        </div>
      </UiCard>

      <UiCard title="最新告警">
        <template #actions>
          <RouterLink :to="{ name: 'alarms' }">查看全部 →</RouterLink>
        </template>
        <div v-if="!snapshot.recent_alarms.length" class="overview-empty">
          暂无告警
        </div>
        <button
          v-for="alarm in snapshot.recent_alarms.slice(0, 5)"
          :key="alarm.guid"
          type="button"
          class="overview-mobile__alarm"
          @click="openAlarm(alarm)"
        >
          <UiTag :tone="`level-${alarm.level ?? 5}`">
            {{ levelDefinitions[(alarm.level ?? 5) - 1].name }}
          </UiTag>
          <span>
            <strong>{{ alarm.content || alarm.event_source || "平台告警" }}</strong>
            <small>{{ alarm.event_location || "系统" }}</small>
          </span>
          <time>{{ alarmTime(alarm) }}</time>
        </button>
      </UiCard>
    </div>
  </template>
</template>

<style scoped>
.overview-desktop {
  display: flex;
  min-width: 920px;
  flex-direction: column;
  gap: 20px;
  padding: 24px 26px;
  animation: dv-fade 300ms ease;
}

.overview-kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 16px;
}

.overview-kpi {
  min-width: 0;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  padding: 18px 20px;
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
  cursor: pointer;
  text-align: left;
}

.overview-kpi--passive {
  cursor: default;
}

/* 可点击 KPI 卡(活动告警/在线设备):交互反馈与 UiCard--interactive 一致;
   键盘焦点由 base.css 全局 :focus-visible outline 承载 */
.overview-kpi:not(.overview-kpi--passive) {
  transition:
    border-color var(--transition-fast),
    box-shadow var(--transition-fast);
}

.overview-kpi:not(.overview-kpi--passive):hover {
  border-color: var(--color-primary-border);
  box-shadow: var(--shadow-hover);
}

.overview-kpi__label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  color: var(--color-muted);
  font-size: 13px;
  white-space: nowrap;
}

.overview-kpi__label i {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.overview-kpi strong {
  display: block;
  margin-top: 2px;
  font-family: var(--font-display);
  font-size: 40px;
  line-height: 1.2;
}

.overview-kpi strong small,
.overview-mobile__kpis strong small {
  margin-left: 3px;
  color: var(--color-faint);
  font-size: 16px;
}

.overview-kpi__sub {
  color: var(--color-faint);
  font-size: 12px;
}

.overview-subsystems {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 14px;
}

.overview-subsystem {
  border: 1px solid var(--color-border-light);
  border-radius: var(--radius-panel);
  padding: 16px;
  text-align: center;
}

.overview-subsystem__ring {
  position: relative;
  display: grid;
  width: 90px;
  height: 90px;
  place-items: center;
  margin: 0 auto;
  border-radius: 50%;
  background: conic-gradient(var(--health-color) var(--health), var(--color-border-light) 0);
}

.overview-subsystem__ring::after {
  position: absolute;
  width: 68px;
  height: 68px;
  border-radius: 50%;
  background: var(--color-surface);
  content: "";
}

.overview-subsystem__ring span {
  position: relative;
  z-index: 1;
  color: var(--health-color);
  font-family: var(--font-display);
  font-size: 22px;
  font-weight: 700;
}

.overview-subsystem > strong {
  display: block;
  margin-top: 8px;
  font-size: 14px;
}

.overview-subsystem > small {
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 11px;
}

.overview-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(400px, 1fr));
  gap: 20px;
  align-items: start;
}

.overview-level {
  display: flex;
  width: 100%;
  min-height: 35px;
  align-items: center;
  gap: 12px;
  border: 0;
  border-radius: var(--radius-control);
  padding: 0;
  background: transparent;
  cursor: pointer;
}

.overview-level:hover {
  background: var(--color-row-hover);
}

.overview-level > span {
  width: 52px;
  color: var(--color-ink-secondary);
  font-size: 13px;
  text-align: left;
}

.overview-level > i {
  height: 22px;
  flex: 1;
  overflow: hidden;
  border-radius: 6px;
  background: var(--color-surface-subtle);
}

.overview-level b {
  display: flex;
  min-width: 24px;
  height: 100%;
  align-items: center;
  justify-content: flex-end;
  border-radius: 6px;
  padding-right: 8px;
  color: var(--color-on-primary);
  font-family: var(--font-mono);
  font-size: 12px;
  font-style: normal;
}

.overview-card-footer {
  display: flex;
  justify-content: space-between;
  color: var(--color-muted);
  font-size: 13px;
}

.overview-card-footer b {
  color: var(--color-primary);
  font-family: var(--font-mono);
}

.overview-link {
  margin: 0;
}

.overview-link > div {
  display: flex;
  min-height: 45px;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--color-divider);
}

.overview-link > div:last-child {
  border: 0;
}

.overview-link dt {
  color: var(--color-muted);
}

.overview-link dd {
  display: flex;
  align-items: center;
  gap: 7px;
  margin: 0;
  font-weight: 600;
}

.overview-alarm {
  display: flex;
  width: 100%;
  min-height: 54px;
  align-items: center;
  gap: 14px;
  border: 0;
  border-bottom: 1px solid var(--color-divider);
  padding: 8px 6px;
  background: transparent;
  cursor: pointer;
  text-align: left;
}

.overview-alarm:hover {
  background: var(--color-row-hover);
}

.overview-alarm__copy {
  min-width: 0;
  flex: 1;
}

.overview-alarm__copy strong,
.overview-alarm__copy small {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.overview-alarm__copy strong {
  font-size: 14px;
}

.overview-alarm__copy small,
.overview-alarm time {
  color: var(--color-faint);
  font-size: 12px;
}

.overview-alarm__snapshot {
  flex: none;
}

.overview-empty {
  padding: 44px 20px;
  color: var(--color-disabled);
  text-align: center;
}

.overview-mobile {
  display: none;
}

.overview-state {
  display: grid;
  min-height: 100%;
  place-content: center;
  justify-items: center;
  gap: 8px;
  color: var(--color-muted);
  text-align: center;
}

.overview-realtime-warning {
  display: flex;
  min-height: 36px;
  align-items: center;
  justify-content: center;
  gap: 8px;
  border-bottom: 1px solid var(--color-warning-soft-border);
  padding: 8px 16px;
  background: var(--color-warning-soft);
  color: var(--color-warning-soft-text);
  font-size: 12px;
}

.overview-state small {
  margin-bottom: 8px;
  color: var(--color-faint);
}

.overview-state__spinner {
  width: 24px;
  height: 24px;
  border: 3px solid var(--color-border);
  border-top-color: var(--color-primary);
  border-radius: 50%;
  animation: overview-spin 800ms linear infinite;
}

@keyframes overview-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (max-width: 639px) {
  .overview-desktop {
    display: none;
  }

  .overview-mobile {
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 16px;
    animation: dv-fade 300ms ease;
  }

  .overview-mobile__hero {
    border-radius: 18px;
    padding: 18px 20px;
    background: linear-gradient(135deg, var(--color-sidebar), var(--color-sidebar-raised));
    color: var(--color-sidebar-strong);
  }

  .overview-mobile__hero > div:first-child {
    display: inline-flex;
    flex-direction: column;
  }

  .overview-mobile__hero > div:first-child span {
    color: var(--color-on-dark-text);
    font-size: 13px;
  }

  .overview-mobile__hero > div:first-child strong {
    margin-top: 4px;
    font-family: var(--font-display);
    font-size: 52px;
    line-height: 1;
  }

  .overview-mobile__running {
    float: right;
    display: flex;
    align-items: center;
    gap: 6px;
    border: 1px solid rgba(55, 201, 143, 0.4);
    border-radius: var(--radius-pill);
    padding: 5px 11px;
    background: rgba(55, 201, 143, 0.16);
    color: var(--color-on-dark-accent);
    font-size: 12px;
  }

  .overview-mobile__hero dl {
    display: flex;
    gap: 20px;
    margin: 14px 0 0;
    border-top: 1px solid rgba(255, 255, 255, 0.1);
    padding-top: 14px;
  }

  .overview-mobile__hero dt {
    color: var(--color-on-dark-text);
    font-size: 11px;
  }

  .overview-mobile__hero dd {
    margin: 2px 0 0;
    font-family: var(--font-mono);
    font-size: 17px;
    font-weight: 700;
  }

  .overview-mobile__hero dd small {
    color: var(--color-on-dark-faint);
    font-size: 12px;
  }

  .overview-mobile__kpis {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
  }

  .overview-mobile__kpi {
    border: 1px solid var(--color-border);
    border-radius: var(--radius-card);
    padding: 13px 15px;
    background: var(--color-surface);
    text-align: left;
  }

  .overview-mobile__kpi:not(.overview-mobile__kpi--passive) {
    cursor: pointer;
  }

  .overview-mobile__kpi > span {
    display: flex;
    align-items: center;
    justify-content: space-between;
    color: var(--color-muted);
    font-size: 12px;
  }

  .overview-mobile__kpis i {
    width: 7px;
    height: 7px;
    border-radius: 50%;
  }

  .overview-mobile__kpis strong {
    display: block;
    margin-top: 2px;
    font-family: var(--font-display);
    font-size: 28px;
    line-height: 1.2;
  }

  .overview-mobile__kpis p {
    margin: 0;
    color: var(--color-faint);
    font-size: 11px;
  }

  .overview-mobile__subsystems {
    display: flex;
    flex-direction: column;
    gap: 13px;
  }

  .overview-mobile__subsystems article > p {
    display: flex;
    align-items: center;
    gap: 10px;
    margin: 0 0 6px;
  }

  .overview-mobile__subsystems article strong {
    flex: 1;
    font-size: 14px;
  }

  .overview-mobile__subsystems article span {
    color: var(--color-faint);
    font-size: 12px;
  }

  .overview-mobile__subsystems article b {
    font-family: var(--font-display);
    font-size: 16px;
  }

  .overview-mobile__subsystems article > i {
    display: block;
    height: 6px;
    overflow: hidden;
    border-radius: 3px;
    background: var(--color-border-light);
  }

  .overview-mobile__subsystems article > i b {
    display: block;
    height: 100%;
    border-radius: 3px;
  }

  .overview-mobile__alarm {
    display: flex;
    width: 100%;
    min-height: 54px;
    align-items: center;
    gap: 11px;
    border: 0;
    border-bottom: 1px solid var(--color-divider);
    padding: 7px 0;
    background: transparent;
    text-align: left;
  }

  .overview-mobile__alarm > span:nth-child(2) {
    min-width: 0;
    flex: 1;
  }

  .overview-mobile__alarm strong,
  .overview-mobile__alarm small {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .overview-mobile__alarm strong {
    font-size: 14px;
  }

  .overview-mobile__alarm small,
  .overview-mobile__alarm time {
    color: var(--color-faint);
    font-size: 12px;
  }
}
</style>
