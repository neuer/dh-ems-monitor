<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
} from "vue";
import { useRouter } from "vue-router";

import TrendChart from "../components/base/TrendChart.vue";
import { useStatisticsStore } from "../stores/statistics.js";
import { toShanghaiInput } from "../stores/trends.js";


defineOptions({ name: "StatisticsView" });

const LEVELS = [
  { value: "1", name: "紧急", color: "#e5322f" },
  { value: "2", name: "严重", color: "#f5701a" },
  { value: "3", name: "重要", color: "#e69a00" },
  { value: "4", name: "次要", color: "#b79300" },
  { value: "5", name: "提示", color: "#2f8fed" },
];
const EVENT_TYPES = {
  0: "通信中断",
  2: "过高报警",
  3: "不正常值",
  4: "过低报警",
  5: "错误数据",
  7: "事件",
  21: "故障",
  30: "停止采集",
  unknown: "类型未知",
};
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
      name: EVENT_TYPES[eventType] || `类型 ${eventType}`,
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
  color: LEVELS.map((level) => level.color),
  grid: { left: 42, right: 18, top: 34, bottom: 34 },
  legend: {
    top: 0,
    right: 0,
    itemWidth: 9,
    itemHeight: 9,
    textStyle: { color: "#64708a", fontSize: 11 },
  },
  tooltip: {
    trigger: "axis",
    axisPointer: { type: "shadow" },
  },
  xAxis: {
    type: "category",
    data: (store.stats?.daily || []).map((item) => item.date.slice(5)),
    axisLine: { lineStyle: { color: "#d9e0e9" } },
    axisTick: { show: false },
    axisLabel: { color: "#7d889a", fontSize: 10 },
  },
  yAxis: {
    type: "value",
    minInterval: 1,
    axisLabel: { color: "#7d889a", fontSize: 10 },
    splitLine: { lineStyle: { color: "#edf0f4" } },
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
        <p>每个告警 GUID 独立计数，所有卡片、排行和趋势随时间范围联动。</p>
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
        <label class="statistics-switch">
          <input
            type="checkbox"
            :checked="store.includeSilenced"
            @change="toggleIncluded"
          >
          <span aria-hidden="true" />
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
      <button type="submit" :disabled="store.loading">应用</button>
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
        <span>告警总量</span>
        <strong>{{ store.stats?.total ?? "—" }}</strong>
        <small>{{ deltaLabel(store.stats?.delta_pct ?? null) }}</small>
      </article>
      <article class="metric-card">
        <span>平均 MTTA</span>
        <strong>{{ formatDuration(store.stats?.mtta_avg_s) }}</strong>
        <small>产生 → 平台本地确认</small>
      </article>
      <article class="metric-card">
        <span>MTTA 中位数</span>
        <strong>{{ formatDuration(store.stats?.mtta_median_s) }}</strong>
        <small>降低极端时长干扰</small>
      </article>
      <article class="metric-card">
        <span>平均恢复时长 · MTTR</span>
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
  gap: 14px;
  padding: 18px 20px 32px;
  color: var(--color-ink);
}

.statistics-toolbar {
  display: flex;
  min-height: 82px;
  align-items: flex-start;
  justify-content: space-between;
  gap: 24px;
  padding: 4px 2px;
}

.statistics-toolbar h1 {
  margin: 3px 0 4px;
  font-family: var(--font-display);
  font-size: 25px;
  letter-spacing: 0.2px;
}

.statistics-toolbar p {
  margin: 0;
  color: #738095;
  font-size: 12px;
}

.statistics-toolbar__eyebrow {
  color: var(--color-primary) !important;
  font-family: var(--font-mono);
  font-size: 9px !important;
  font-weight: 700;
  letter-spacing: 1.2px;
}

.statistics-toolbar__controls {
  display: flex;
  align-items: center;
  gap: 12px;
  padding-top: 6px;
}

.statistics-segments {
  display: flex;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  background: #fff;
}

.statistics-segments button {
  min-height: 31px;
  padding: 0 13px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #6f7b8e;
  cursor: pointer;
  font-size: 11px;
  font-weight: 600;
}

.statistics-segments button.active {
  background: #e7f7f4;
  color: #087a70;
}

.statistics-switch {
  display: flex;
  min-height: 38px;
  align-items: center;
  gap: 7px;
  padding: 0 11px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  background: #fff;
  color: #5f6b7d;
  cursor: pointer;
  font-size: 11px;
  font-weight: 600;
}

.statistics-switch input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}

.statistics-switch > span {
  position: relative;
  width: 30px;
  height: 17px;
  border-radius: 9px;
  background: #cbd3de;
  transition: background 160ms ease;
}

.statistics-switch > span::after {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 13px;
  height: 13px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 3px rgba(20, 32, 50, 0.2);
  content: "";
  transition: transform 160ms ease;
}

.statistics-switch input:checked + span {
  background: var(--color-primary);
}

.statistics-switch input:checked + span::after {
  transform: translateX(13px);
}

.statistics-switch input:focus-visible + span {
  outline: 2px solid #2f8fed;
  outline-offset: 2px;
}

.statistics-custom {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  padding: 11px 14px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: #fff;
  box-shadow: var(--shadow-card);
}

.statistics-custom label {
  display: grid;
  gap: 5px;
}

.statistics-custom label span {
  color: #788498;
  font-size: 10px;
  font-weight: 600;
}

.statistics-custom input {
  height: 34px;
  padding: 0 10px;
  border: 1px solid #dfe4eb;
  border-radius: 7px;
  color: #263247;
  font: 11px var(--font-mono);
}

.statistics-custom button {
  height: 34px;
  padding: 0 15px;
  border: 0;
  border-radius: 7px;
  background: var(--color-primary);
  color: #fff;
  cursor: pointer;
  font-size: 11px;
  font-weight: 700;
}

.statistics-error {
  padding: 10px 13px;
  border: 1px solid #f2b9b7;
  border-radius: 8px;
  background: #fff2f1;
  color: #a52622;
  font-size: 12px;
}

.statistics-metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.metric-card {
  position: relative;
  display: grid;
  min-height: 116px;
  align-content: center;
  gap: 5px;
  padding: 17px 18px;
  overflow: hidden;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: #fff;
  box-shadow: var(--shadow-card);
}

.metric-card::after {
  position: absolute;
  top: 0;
  right: 0;
  width: 64px;
  height: 3px;
  background: #d7e0ea;
  content: "";
}

.metric-card--primary::after {
  background: var(--color-primary);
}

.metric-card > span {
  color: #6f7b8e;
  font-size: 11px;
  font-weight: 600;
}

.metric-card > strong {
  font-family: var(--font-display);
  font-size: 27px;
  font-weight: 700;
  letter-spacing: 0.2px;
}

.metric-card > small {
  color: #8a95a6;
  font-size: 9px;
}

.statistics-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.statistics-card {
  padding: 15px 17px 17px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: #fff;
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
  color: #b0bac8;
  font: 700 10px/20px var(--font-mono);
}

.statistics-card h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 15px;
}

.statistics-card header p {
  margin: 2px 0 0;
  color: #a0a9b7;
  font: 700 8px var(--font-mono);
  letter-spacing: 1px;
}

.statistics-card header > small {
  color: #8792a2;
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
  background: #edf0f4;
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
  color: #8894a5;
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
  color: #8c97a7;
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
  border-bottom: 1px solid #eff2f5;
  background: transparent;
  color: inherit;
  cursor: pointer;
  text-align: left;
}

.ranking-list button:hover,
.ranking-list button:focus-visible {
  border-radius: 7px;
  background: #f3faf8;
  outline: none;
}

.ranking-list button > span {
  color: #9ba5b4;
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
  color: #8b96a6;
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
  color: #9aa4b3;
  font-size: 11px;
}

@media (max-width: 1100px) {
  .statistics-toolbar {
    flex-direction: column;
  }

  .statistics-metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .statistics-grid {
    grid-template-columns: 1fr;
  }
}
</style>
