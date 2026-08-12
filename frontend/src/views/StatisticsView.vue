<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
} from "vue";
import { useRouter } from "vue-router";

import { CHART_COLORS } from "../charts/chartTokens.js";
import TrendChart from "../components/base/TrendChart.vue";
import { useStatisticsStore } from "../stores/statistics.js";
import { toShanghaiInput } from "../stores/trends.js";
import {
  EVENT_TYPES,
  LEVEL_HEX,
  LEVEL_META,
} from "../utils/alarmMeta.js";


defineOptions({ name: "StatisticsView" });

const LEVELS = LEVEL_META.map((meta) => ({
  value: String(meta.value),
  name: meta.label,
  color: meta.colorVar,
}));
// 后端聚合空类型时 by_type 会带 unknown 兜底键，保留在本地，不并入公共映射
const EVENT_TYPE_NAMES = { ...EVENT_TYPES, unknown: "类型未知" };
const RANGE_OPTIONS = [
  { value: "7d", name: "近 7 天" },
  { value: "30d", name: "近 30 天" },
  { value: "custom", name: "自定义" },
];

const store = useStatisticsStore();
const router = useRouter();
// Custom range drafts: the store window only changes after 应用 succeeds,
// so polling and the Top10 history jump keep using the last applied window.
const customStartDraft = ref("");
const customEndDraft = ref("");
const customEditing = ref(false);
const showCustomForm = computed(
  () => customEditing.value || store.range === "custom",
);

const byTypes = computed(() =>
  Object.entries(store.stats?.by_type || {})
    .map(([eventType, count]) => ({
      eventType,
      name: EVENT_TYPE_NAMES[eventType] || `类型 ${eventType}`,
      count,
      percentage: store.stats?.total
        ? Math.round((count * 10_000) / store.stats.total) / 100
        : 0,
    }))
    .sort(
      (left, right) =>
        right.count - left.count
        || left.eventType.localeCompare(right.eventType),
    ),
);
const chartOption = computed(() => ({
  animationDuration: 260,
  color: LEVEL_HEX,
  grid: { left: 42, right: 18, top: 34, bottom: 34 },
  legend: {
    top: 0,
    right: 0,
    itemWidth: 9,
    itemHeight: 9,
    textStyle: { color: CHART_COLORS.muted, fontSize: 11 },
  },
  tooltip: {
    trigger: "axis",
    axisPointer: { type: "shadow" },
  },
  xAxis: {
    type: "category",
    data: (store.stats?.daily || []).map((item) => item.date.slice(5)),
    axisLine: { lineStyle: { color: CHART_COLORS.border } },
    axisTick: { show: false },
    axisLabel: { color: CHART_COLORS.muted, fontSize: 10 },
  },
  yAxis: {
    type: "value",
    minInterval: 1,
    axisLabel: { color: CHART_COLORS.muted, fontSize: 10 },
    splitLine: { lineStyle: { color: CHART_COLORS.divider } },
  },
  series: LEVELS.map((level) => ({
    name: `${level.value}级 ${level.name}`,
    type: "bar",
    stack: "alarms",
    barMaxWidth: 22,
    emphasis: { focus: "series" },
    data: (store.stats?.daily || []).map(
      (item) => item.by_level[level.value],
    ),
  })),
}));
const chartLabel = computed(() => {
  const total = store.stats?.total ?? 0;
  return `按上海自然日堆叠的五级告警趋势，共 ${total} 条`;
});

onMounted(() => {
  if (store.range === "custom") {
    seedCustomDrafts();
  }
  void store.start();
});
onBeforeUnmount(() => store.stop());

function rangeActive(value) {
  return value === "custom"
    ? showCustomForm.value
    : !customEditing.value && store.range === value;
}

function seedCustomDrafts(now = Date.now()) {
  customStartDraft.value =
    store.customStart || toShanghaiInput(now - 30 * 24 * 60 * 60 * 1_000);
  customEndDraft.value = store.customEnd || toShanghaiInput(now);
}

function selectRange(range) {
  if (range === "custom") {
    seedCustomDrafts();
    customEditing.value = true;
    return;
  }
  customEditing.value = false;
  void store.setPresetRange(range);
}

function applyCustomRange() {
  void store.applyCustomRange({
    start: customStartDraft.value,
    end: customEndDraft.value,
  });
}

function toggleIncluded(event) {
  void store.setIncludeSilenced(event.target.checked);
}

function goHistory(resourceId) {
  if (!store.begin || !store.end) return;
  void router.push({
    name: "history",
    query: {
      q: resourceId,
      begin: store.begin,
      end: store.end,
      include_silenced: String(store.includeSilenced),
    },
  });
}

function formatDuration(value) {
  if (value === null || value === undefined) return "—";
  if (value < 60) return `${value.toFixed(value < 10 ? 1 : 0)} 秒`;
  if (value < 3600) return `${(value / 60).toFixed(1)} 分钟`;
  return `${(value / 3600).toFixed(1)} 小时`;
}

function deltaLabel(value) {
  if (value === null) return "上一周期无可比数据";
  if (value === 0) return "较上一等长周期持平";
  return `较上一等长周期 ${value > 0 ? "+" : ""}${value}%`;
}

function levelPercentage(level) {
  const count = store.stats?.by_level[level] || 0;
  return store.stats?.total
    ? Math.round((count * 10_000) / store.stats.total) / 100
    : 0;
}
</script>

<template>
  <div class="statistics-view">
    <section class="statistics-toolbar">
      <div>
        <p class="statistics-toolbar__eyebrow">
          ALARM INTELLIGENCE · ASIA/SHANGHAI
        </p>
        <h1>告警统计分析</h1>
        <p class="statistics-toolbar__desc">
          每个告警 GUID 独立计数，所有卡片、排行和趋势随时间范围联动。
        </p>
      </div>
      <div class="statistics-toolbar__controls">
        <div class="statistics-segments" aria-label="统计时间范围">
          <button
            v-for="option in RANGE_OPTIONS"
            :key="option.value"
            type="button"
            :class="{ active: rangeActive(option.value) }"
            :aria-pressed="rangeActive(option.value)"
            @click="selectRange(option.value)"
          >
            {{ option.name }}
          </button>
        </div>
        <label class="statistics-silenced">
          <input
            type="checkbox"
            :checked="store.includeSilenced"
            @change="toggleIncluded"
          >
          包含静默 / 屏蔽
        </label>
      </div>
    </section>

    <form
      v-if="showCustomForm"
      class="statistics-custom"
      aria-label="自定义统计时间"
      @submit.prevent="applyCustomRange"
    >
      <label>
        <span>开始（上海时间）</span>
        <input
          v-model="customStartDraft"
          type="datetime-local"
          required
        >
      </label>
      <span>—</span>
      <label>
        <span>结束（上海时间）</span>
        <input
          v-model="customEndDraft"
          type="datetime-local"
          required
        >
      </label>
      <button type="submit" :disabled="store.loading">
        {{ store.loading ? "应用中…" : "应用" }}
      </button>
    </form>

    <div v-if="store.error" class="statistics-error" role="alert">
      {{ store.error }}
    </div>

    <section
      class="statistics-metrics"
      data-testid="stats-metrics"
      :aria-busy="store.loading"
    >
      <article class="metric-card metric-card--primary">
        <span class="metric-card__label">告警总量<i aria-hidden="true" /></span>
        <strong>{{ store.stats?.total ?? "—" }}</strong>
        <small>{{ deltaLabel(store.stats?.delta_pct ?? null) }}</small>
      </article>
      <article class="metric-card">
        <span class="metric-card__label">平均 MTTA<i aria-hidden="true" /></span>
        <strong>{{ formatDuration(store.stats?.mtta_avg_s) }}</strong>
        <small>产生 → 平台本地确认</small>
      </article>
      <article class="metric-card">
        <span class="metric-card__label">MTTA 中位数<i aria-hidden="true" /></span>
        <strong>{{ formatDuration(store.stats?.mtta_median_s) }}</strong>
        <small>降低极端时长干扰</small>
      </article>
      <article class="metric-card">
        <span class="metric-card__label">
          平均恢复时长 · MTTR<i aria-hidden="true" />
        </span>
        <strong>{{ formatDuration(store.stats?.mttr_avg_s) }}</strong>
        <small>产生 → EMS / 对账恢复</small>
      </article>
    </section>

    <section class="statistics-grid">
      <article class="statistics-card" data-testid="stats-levels">
        <header>
          <div>
            <span class="statistics-card__index">01</span>
            <div>
              <h2>告警级别分布</h2>
              <p>LEVEL DISTRIBUTION</p>
            </div>
          </div>
          <small>{{ store.stats?.debounce_merged ?? 0 }} 条防抖子告警</small>
        </header>
        <div class="level-distribution">
          <div v-for="level in LEVELS" :key="level.value">
            <span
              class="level-distribution__dot"
              :style="{ background: level.color }"
            />
            <strong>{{ level.value }}级 {{ level.name }}</strong>
            <div>
              <i
                :style="{
                  width: `${levelPercentage(level.value)}%`,
                  background: level.color,
                }"
              />
            </div>
            <b>{{ store.stats?.by_level[level.value] ?? 0 }}</b>
            <small>{{ levelPercentage(level.value) }}%</small>
          </div>
        </div>
      </article>

      <article class="statistics-card" data-testid="stats-types">
        <header>
          <div>
            <span class="statistics-card__index">02</span>
            <div>
              <h2>事件类型分布</h2>
              <p>EVENT TYPE</p>
            </div>
          </div>
          <small>
            {{ store.stats?.silenced_blocked ?? 0 }} 条静默 / 屏蔽
          </small>
        </header>
        <div v-if="byTypes.length" class="type-distribution">
          <div v-for="item in byTypes" :key="item.eventType">
            <span>{{ item.eventType === "unknown" ? "—" : item.eventType }}</span>
            <strong>{{ item.name }}</strong>
            <div><i :style="{ width: `${item.percentage}%` }" /></div>
            <b>{{ item.count }}</b>
            <small>{{ item.percentage }}%</small>
          </div>
        </div>
        <p v-else class="statistics-empty">当前范围暂无告警类型数据</p>
      </article>
    </section>

    <article class="statistics-card statistics-trend">
      <header>
        <div>
          <span class="statistics-card__index">03</span>
          <div>
            <h2>每日告警量趋势</h2>
            <p>DAILY STACK · LEVEL 1–5</p>
          </div>
        </div>
        <small>按 Asia/Shanghai 自然日</small>
      </header>
      <TrendChart
        :option="chartOption"
        :height="260"
        :loading="store.loading"
        :empty="!store.stats?.total"
        empty-text="当前范围暂无告警"
        :aria-label="chartLabel"
      />
    </article>

    <section class="statistics-grid statistics-grid--top">
      <article class="statistics-card" data-testid="stats-top-devices">
        <header>
          <div>
            <span class="statistics-card__index">04</span>
            <div>
              <h2>Top 10 告警设备</h2>
              <p>DEVICE RANKING</p>
            </div>
          </div>
          <small>点击进入历史筛选</small>
        </header>
        <ol v-if="store.stats?.top_devices.length" class="ranking-list">
          <li
            v-for="(item, index) in store.stats.top_devices"
            :key="item.resource_id"
          >
            <button type="button" @click="goHistory(item.resource_id)">
              <span>{{ String(index + 1).padStart(2, "0") }}</span>
              <div>
                <strong>{{ item.name }}</strong>
                <small>{{ item.resource_id }}</small>
              </div>
              <b>{{ item.count }}</b>
              <em>{{ item.percentage }}%</em>
            </button>
          </li>
        </ol>
        <p v-else class="statistics-empty">当前范围暂无设备排行</p>
      </article>

      <article class="statistics-card" data-testid="stats-top-points">
        <header>
          <div>
            <span class="statistics-card__index">05</span>
            <div>
              <h2>Top 10 告警测点</h2>
              <p>POINT RANKING</p>
            </div>
          </div>
          <small>点击进入历史筛选</small>
        </header>
        <ol v-if="store.stats?.top_points.length" class="ranking-list">
          <li
            v-for="(item, index) in store.stats.top_points"
            :key="item.resource_id"
          >
            <button type="button" @click="goHistory(item.resource_id)">
              <span>{{ String(index + 1).padStart(2, "0") }}</span>
              <div>
                <strong>{{ item.name }}</strong>
                <small>{{ item.resource_id }}</small>
              </div>
              <b>{{ item.count }}</b>
              <em>{{ item.percentage }}%</em>
            </button>
          </li>
        </ol>
        <p v-else class="statistics-empty">当前范围暂无测点排行</p>
      </article>
    </section>
  </div>
</template>

<style scoped>
.statistics-view {
  display: grid;
  min-width: 920px;
  gap: 16px;
  padding: 24px 26px 48px;
  color: var(--color-ink);
}

.statistics-toolbar {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 24px;
  padding: 20px 22px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-modal);
  background: var(--gradient-hero);
}

.statistics-toolbar h1 {
  margin: 4px 0 5px;
  font-size: 24px;
}

.statistics-toolbar__desc {
  margin: 0;
  color: var(--color-muted);
  font-size: 13px;
}

.statistics-toolbar__eyebrow {
  margin: 0;
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 1.2px;
}

.statistics-toolbar__controls {
  display: flex;
  align-items: center;
  gap: 12px;
}

.statistics-segments {
  display: flex;
  align-items: center;
  gap: 8px;
}

.statistics-segments button {
  min-height: 30px;
  padding: 0 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-pill);
  background: var(--color-surface);
  color: var(--color-muted);
  cursor: pointer;
  font-size: 13px;
  transition:
    background var(--transition-fast),
    border-color var(--transition-fast),
    color var(--transition-fast);
}

.statistics-segments button.active {
  border-color: var(--color-sidebar);
  background: var(--color-sidebar);
  color: var(--color-on-dark-accent);
}

.statistics-silenced {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--color-muted);
  cursor: pointer;
  font-size: 12px;
  white-space: nowrap;
}

.statistics-silenced input {
  width: 16px;
  height: 16px;
  margin: 0;
  accent-color: var(--color-primary);
}

.statistics-custom {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  padding: 11px 14px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.statistics-custom label {
  display: grid;
  gap: 5px;
}

.statistics-custom label span {
  color: var(--color-muted);
  font-size: 10px;
  font-weight: 600;
}

.statistics-custom input {
  height: 34px;
  padding: 0 10px;
  border: 1px solid var(--color-input-border);
  border-radius: var(--radius-control);
  color: var(--color-ink);
  font: 11px var(--font-mono);
}

.statistics-custom input:focus {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.statistics-custom button {
  height: 34px;
  padding: 0 15px;
  border: 0;
  border-radius: var(--radius-button);
  background: var(--color-primary);
  color: var(--color-on-primary);
  cursor: pointer;
  font-size: 11px;
  font-weight: 700;
}

.statistics-error {
  padding: 10px 13px;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-button);
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 13px;
}

.statistics-metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 16px;
}

.metric-card {
  display: grid;
  min-height: 116px;
  align-content: center;
  gap: 4px;
  padding: 18px 20px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.metric-card__label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: var(--color-muted);
  font-size: 13px;
}

.metric-card__label i {
  width: 8px;
  height: 8px;
  flex: none;
  border-radius: 50%;
  background: var(--color-faint);
}

.metric-card--primary .metric-card__label i {
  background: var(--color-primary);
}

.metric-card > strong {
  font-family: var(--font-display);
  font-size: 30px;
  font-weight: 700;
  line-height: 1.2;
  letter-spacing: 0.2px;
}

.metric-card > small {
  color: var(--color-faint);
  font-size: 12px;
}

.statistics-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}

.statistics-card {
  padding: 15px 17px 17px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.statistics-card > header {
  display: flex;
  min-height: 38px;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 13px;
}

.statistics-card > header > div {
  display: flex;
  align-items: flex-start;
  gap: 9px;
}

.statistics-card__index {
  color: var(--color-faint);
  font: 700 10px/20px var(--font-mono);
}

.statistics-card h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 15px;
}

.statistics-card header p {
  margin: 2px 0 0;
  color: var(--color-faint);
  font: 700 8px var(--font-mono);
  letter-spacing: 1px;
}

.statistics-card header > small {
  color: var(--color-faint);
  font-size: 9px;
}

.level-distribution,
.type-distribution {
  display: grid;
  gap: 9px;
}

.level-distribution > div,
.type-distribution > div {
  display: grid;
  grid-template-columns: 9px 100px minmax(80px, 1fr) 38px 42px;
  align-items: center;
  gap: 8px;
  min-height: 25px;
}

.level-distribution__dot {
  width: 7px;
  height: 7px;
  border-radius: 2px;
}

.level-distribution strong,
.type-distribution strong {
  overflow: hidden;
  font-size: 10px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.level-distribution > div > div,
.type-distribution > div > div {
  height: 5px;
  overflow: hidden;
  border-radius: 3px;
  background: var(--color-divider);
}

.level-distribution i,
.type-distribution i {
  display: block;
  min-width: 0;
  height: 100%;
  border-radius: inherit;
}

.type-distribution > div {
  grid-template-columns: 26px 100px minmax(80px, 1fr) 38px 42px;
}

.type-distribution > div > span {
  color: var(--color-faint);
  font: 9px var(--font-mono);
}

.type-distribution i {
  background: var(--color-primary);
}

.level-distribution b,
.type-distribution b {
  text-align: right;
  font: 700 12px var(--font-mono);
}

.level-distribution small,
.type-distribution small {
  color: var(--color-faint);
  text-align: right;
  font: 9px var(--font-mono);
}

.statistics-trend {
  min-height: 330px;
}

.statistics-grid--top {
  align-items: start;
}

.ranking-list {
  display: grid;
  gap: 2px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.ranking-list button {
  display: grid;
  width: 100%;
  grid-template-columns: 28px minmax(0, 1fr) 46px 48px;
  align-items: center;
  gap: 8px;
  min-height: 45px;
  padding: 5px 7px;
  border: 0;
  border-bottom: 1px solid var(--color-divider);
  background: transparent;
  color: inherit;
  cursor: pointer;
  text-align: left;
}

.ranking-list button:hover,
.ranking-list button:focus-visible {
  border-radius: 7px;
  background: var(--color-row-hover);
}

.ranking-list button > span {
  color: var(--color-faint);
  font: 700 10px var(--font-mono);
}

.ranking-list button > div {
  min-width: 0;
}

.ranking-list strong,
.ranking-list small {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ranking-list strong {
  font-size: 11px;
}

.ranking-list small {
  margin-top: 2px;
  color: var(--color-faint);
  font: 8px var(--font-mono);
}

.ranking-list b {
  text-align: right;
  font: 700 12px var(--font-mono);
}

.ranking-list em {
  color: var(--color-primary);
  font: normal 9px var(--font-mono);
  text-align: right;
}

.statistics-empty {
  display: grid;
  min-height: 100px;
  place-items: center;
  margin: 0;
  color: var(--color-faint);
  font-size: 11px;
}

@media (max-width: 1100px) {
  .statistics-toolbar {
    align-items: flex-start;
    flex-direction: column;
  }

  .statistics-silenced {
    min-height: 44px;
  }

  .statistics-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .statistics-grid {
    grid-template-columns: 1fr;
  }
}
</style>
