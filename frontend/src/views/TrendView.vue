<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

import {
  formatPointValue,
  seriesStatistics,
} from "../api/device.js";
import { seriesColor } from "../charts/chartTokens.js";
import { buildPointChartOption } from "../charts/pointChart.js";
import StatusDot from "../components/base/StatusDot.vue";
import TrendChart from "../components/base/TrendChart.vue";
import { useExportStore } from "../stores/exports.js";
import {
  MAX_SELECTED_POINTS,
  toShanghaiInput,
  useTrendStore,
} from "../stores/trends.js";
import { useMobileRefresh } from "../utils/mobileGestures.js";

defineOptions({ name: "TrendView" });

const route = useRoute();
const router = useRouter();
const store = useTrendStore();
const exportStore = useExportStore();
const rangeOptions = [
  { value: "24h", label: "近 24 小时" },
  { value: "7d", label: "近 7 天" },
  { value: "30d", label: "近 30 天" },
  { value: "custom", label: "自定义" },
];

// Custom range drafts: the store window only changes after 应用 succeeds,
// so polling and exports never see a half-edited datetime.
const customStartDraft = ref("");
const customEndDraft = ref("");
const customEditing = ref(false);
const showCustomForm = computed(
  () => customEditing.value || store.range === "custom",
);
const selectionLimitReached = computed(
  () => store.selectedPointIds.length >= MAX_SELECTED_POINTS,
);

const selectedPoints = computed(() =>
  store.selectedPointIds
    .map((pointId) =>
      store.points.find((point) => point.resource_id === pointId),
    )
    .filter(Boolean),
);

function queryValue(value) {
  const candidate = Array.isArray(value) ? value[0] : value;
  return typeof candidate === "string" && candidate.length <= 256
    ? candidate
    : null;
}

async function selectDevice(event) {
  const deviceId = event.target.value;
  // 先改 store 再写 URL：route.query watcher 触发时 store 已是新值，
  // 比较守卫会跳过这次视图内主动变更，避免重复加载
  await store.selectDevice(deviceId);
  await router.replace({
    name: "trends",
    query: { device: deviceId },
  });
}

async function togglePoint(pointId) {
  await store.togglePoint(pointId);
  await router.replace({
    name: "trends",
    query: {
      device: store.selectedDeviceId,
      ...(store.selectedPointIds.length === 1
        ? { point: store.selectedPointIds[0] }
        : {}),
    },
  });
}

function rangeActive(value) {
  return value === "custom"
    ? showCustomForm.value
    : !customEditing.value && store.range === value;
}

function seedCustomDrafts(now = Date.now()) {
  customStartDraft.value =
    store.customStart || toShanghaiInput(now - 24 * 60 * 60 * 1_000);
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

async function applyCustomRange() {
  await store.applyCustomRange({
    start: customStartDraft.value,
    end: customEndDraft.value,
  });
}

function pointValue(point) {
  return formatPointValue(point);
}

function statistics(point) {
  const series = store.seriesByPoint[point.resource_id];
  return series
    ? seriesStatistics(series, point)
    : { min: "—", max: "—", average: "—" };
}

// 系列调色板按 selectedPointIds 索引取色:chip 圆点、卡片大值、
// 曲线/面积三处同色联动(原型 trend 屏形态)。ECharts 用 seriesColor
// hex;DOM 用同序 var() 形态,跟随 tokens 主题(双形态约定同 alarmMeta)。
const SERIES_VARS = [
  "var(--color-primary)",
  "var(--color-orange)",
  "var(--color-info)",
  "var(--color-danger)",
  "var(--point-type-di-color)",
  "var(--level-4)",
];

function seriesVar(index) {
  return SERIES_VARS[index % SERIES_VARS.length];
}

function chartOption(point, index) {
  const series = store.seriesByPoint[point.resource_id];
  return series
    ? buildPointChartOption(point, series, { color: seriesColor(index) })
    : {
        xAxis: { type: "time", show: false },
        yAxis: { type: "value", show: false },
        series: [],
      };
}

// 未选中的 chip 没有系列序号,圆点用中性色;选中后即得调色板色。
function chipDotColor(point) {
  const index = store.selectedPointIds.indexOf(point.resource_id);
  return index === -1 ? "var(--color-faint)" : seriesVar(index);
}

async function queueExport() {
  let window;
  try {
    window = store.rangeWindow();
  } catch {
    exportStore.actionError = "请先应用有效的自定义时间范围";
    return;
  }
  const job = await exportStore.create("point_data", {
    point_ids: [...store.selectedPointIds],
    start: window.start,
    end: window.end,
    granularity: "auto",
  });
  if (job) await router.push({ name: "downloads" });
}

useMobileRefresh(() => store.refresh());

// 外部导航（返回/前进/深链改动）同步回 store；视图内 selectDevice/
// togglePoint 总是先落 store 再写 URL，这里用当前值比较守卫跳过，
// 避免 router.replace 回路造成重复加载。
watch(
  () => route.query,
  (query) => {
    const deviceId = queryValue(query.device);
    if (deviceId && deviceId !== store.selectedDeviceId) {
      void store.selectDevice(deviceId);
      return;
    }
    const pointId = queryValue(query.point);
    if (pointId && !store.selectedPointIds.includes(pointId)) {
      void selectRoutePoint(pointId);
    }
  },
);

// URL 只能表达单测点选择；外部导航携带 point 时收敛为该测点单选
async function selectRoutePoint(pointId) {
  if (!store.points.some((point) => point.resource_id === pointId)) {
    return;
  }
  for (const selected of [...store.selectedPointIds]) {
    await store.togglePoint(selected);
  }
  await store.togglePoint(pointId);
}

onMounted(() => {
  if (store.range === "custom") {
    seedCustomDrafts();
  }
  void store.start({
    deviceId: queryValue(route.query.device),
    pointId: queryValue(route.query.point),
  });
});

onBeforeUnmount(() => {
  exportStore.clearError();
  store.stop();
});
</script>

<template>
  <div class="trend-view">
    <section class="trend-toolbar" aria-label="历史趋势筛选">
      <div class="trend-toolbar__row">
        <label class="trend-device">
          <span>设备</span>
          <select
            :value="store.selectedDeviceId || ''"
            aria-label="选择趋势设备"
            @change="selectDevice"
          >
            <option
              v-for="device in store.catalog"
              :key="device.resource_id"
              :value="device.resource_id"
            >
              {{ device.name }}
            </option>
          </select>
        </label>
        <span class="trend-label">时间范围</span>
        <div
          class="trend-segments"
          data-hide-scrollbar
          aria-label="趋势时间范围"
        >
          <button
            v-for="option in rangeOptions"
            :key="option.value"
            type="button"
            :class="{ active: rangeActive(option.value) }"
            :aria-pressed="rangeActive(option.value)"
            @click="selectRange(option.value)"
          >
            {{ option.label }}
          </button>
        </div>
        <span class="trend-toolbar__hint">
          自动粒度 · Asia/Shanghai
        </span>
        <button
          type="button"
          class="trend-export"
          data-testid="trend-export"
          :disabled="
            store.loading
            || exportStore.creating
            || !store.selectedPointIds.length
          "
          @click="queueExport"
        >
          {{ exportStore.creating ? "正在创建" : "导出 Excel" }}
        </button>
      </div>

      <form
        v-if="showCustomForm"
        class="trend-custom"
        aria-label="自定义趋势时间"
        @submit.prevent="applyCustomRange"
      >
        <label>
          <span>开始（上海时间）</span>
          <input
            v-model="customStartDraft"
            type="datetime-local"
            required
          />
        </label>
        <span aria-hidden="true">至</span>
        <label>
          <span>结束（上海时间）</span>
          <input
            v-model="customEndDraft"
            type="datetime-local"
            required
          />
        </label>
        <button type="submit" :disabled="store.loading">应用</button>
        <small>最大 365 天，查询粒度自动切换</small>
      </form>

      <div class="trend-toolbar__row trend-toolbar__points">
        <span class="trend-label">测点</span>
        <div
          class="trend-chips"
          data-hide-scrollbar
          aria-label="同设备测点快速切换"
        >
          <button
            v-for="point in store.points"
            :key="point.resource_id"
            type="button"
            :class="{
              active: store.selectedPointIds.includes(
                point.resource_id,
              ),
            }"
            :aria-pressed="
              store.selectedPointIds.includes(point.resource_id)
            "
            :disabled="
              selectionLimitReached
              && !store.selectedPointIds.includes(point.resource_id)
            "
            @click="togglePoint(point.resource_id)"
          >
            <i :style="{ background: chipDotColor(point) }" />
            {{ point.name }}
          </button>
        </div>
        <small
          v-if="selectionLimitReached"
          class="trend-chips__hint"
        >最多同时选择 {{ MAX_SELECTED_POINTS }} 个测点</small>
      </div>
    </section>

    <main class="trend-workspace">
      <div v-if="store.error" class="trend-error" role="alert">
        <StatusDot tone="danger" />
        {{ store.error }}
      </div>
      <div
        v-if="exportStore.actionError"
        class="trend-error"
        role="alert"
      >
        <StatusDot tone="danger" />
        {{ exportStore.actionError }}
      </div>
      <div
        v-if="store.loading && !store.initialized"
        class="trend-empty"
      >
        正在载入历史趋势
      </div>
      <div v-else-if="selectedPoints.length === 0" class="trend-empty">
        请选择至少一个测点以查看趋势曲线
      </div>
      <div v-else class="trend-grid">
        <article
          v-for="(point, index) in selectedPoints"
          :key="point.resource_id"
          class="trend-card"
        >
          <div class="trend-card__heading">
            <div>
              <h2>{{ point.name }}</h2>
              <span>{{ store.device?.name || "设备未知" }}</span>
            </div>
            <div
              class="trend-card__value"
              :style="{ color: seriesVar(index) }"
            >
              {{ pointValue(point).display }}
              <small>{{ pointValue(point).unit }}</small>
            </div>
          </div>
          <TrendChart
            :option="chartOption(point, index)"
            :loading="store.loading"
            :empty="
              !store.seriesByPoint[point.resource_id]?.points.length
            "
            :aria-label="`${point.name}历史趋势`"
            :height="150"
          />
          <div class="trend-card__legend">
            <span><i :style="{ borderColor: seriesVar(index) }" />实时 / 聚合</span>
            <span><i class="dashed" :style="{ borderColor: seriesVar(index) }" />补数 / 初始化</span>
          </div>
          <div class="trend-card__stats">
            <span>最高 <b>{{ statistics(point).max }}</b></span>
            <span>最低 <b>{{ statistics(point).min }}</b></span>
            <span>均值 <b>{{ statistics(point).average }}</b></span>
          </div>
        </article>
      </div>
    </main>
  </div>
</template>

<style scoped>
.trend-view {
  display: flex;
  min-width: 520px;
  height: 100%;
  min-height: 0;
  flex-direction: column;
  animation: dv-fade 0.3s ease;
}

.trend-toolbar {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 12px;
  border-bottom: 1px solid var(--color-border);
  padding: 16px 24px;
  background: var(--color-surface);
}

.trend-toolbar__row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.trend-label,
.trend-device > span {
  flex: none;
  margin-right: 2px;
  color: var(--color-muted);
  font-size: 13px;
  font-weight: 600;
}

.trend-device {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-right: 8px;
}

.trend-device select,
.trend-custom input {
  min-height: 34px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  padding: 0 32px 0 10px;
  background: var(--color-surface);
  color: var(--color-ink-secondary);
  font-size: 13px;
}

.trend-segments,
.trend-chips {
  display: flex;
  min-width: 0;
  gap: 8px;
  overflow-x: auto;
}

.trend-segments button,
.trend-chips button {
  min-height: 34px;
  flex: none;
  border: 1px solid var(--color-border);
  background: var(--color-surface);
  color: var(--color-ink-secondary);
  cursor: pointer;
  font-size: 13px;
  transition:
    color var(--transition-fast),
    border-color var(--transition-fast),
    background var(--transition-fast);
}

.trend-segments button {
  border-radius: var(--radius-control);
  padding: 0 13px;
}

.trend-segments button.active {
  border-color: var(--color-sidebar);
  background: var(--color-sidebar);
  color: var(--color-on-dark-accent);
}

.trend-toolbar__hint {
  margin-left: auto;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 11px;
  white-space: nowrap;
}

.trend-export {
  min-height: 34px;
  flex: none;
  border: 1px solid var(--color-primary);
  border-radius: var(--radius-control);
  padding: 0 12px;
  background: var(--color-surface);
  color: var(--color-primary);
  cursor: pointer;
  font-size: 12px;
  font-weight: 600;
}

.trend-export:disabled {
  border-color: var(--color-border);
  color: var(--color-disabled);
  cursor: not-allowed;
}

.trend-chips button {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border-radius: var(--radius-pill);
  padding: 0 12px;
}

.trend-chips button.active {
  border-color: var(--color-primary);
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
}

.trend-chips button:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.trend-chips__hint {
  flex: none;
  align-self: center;
  color: var(--color-faint);
  font-size: 11px;
  white-space: nowrap;
}

.trend-chips i {
  width: 9px;
  height: 9px;
  flex: none;
  border-radius: 50%;
}

.trend-custom {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  border: 1px solid var(--color-divider);
  border-radius: var(--radius-control);
  padding: 10px 12px;
  background: var(--color-surface-muted);
}

.trend-custom label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  color: var(--color-faint);
  font-size: 11px;
}

.trend-custom > span {
  padding-bottom: 8px;
  color: var(--color-faint);
}

.trend-custom button {
  min-height: 34px;
  border: 0;
  border-radius: var(--radius-control);
  padding: 0 16px;
  background: var(--color-primary);
  color: var(--color-on-primary);
  cursor: pointer;
  font-size: 13px;
  font-weight: 600;
}

.trend-custom button:disabled {
  cursor: wait;
  opacity: 0.5;
}

.trend-custom small {
  align-self: center;
  color: var(--color-faint);
  font-size: 11px;
}

.trend-workspace {
  min-height: 0;
  flex: 1;
  overflow-y: auto;
  padding: 20px 24px;
}

.trend-error {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 14px;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-button);
  padding: 10px 12px;
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 13px;
}

.trend-empty {
  display: grid;
  min-height: 300px;
  place-items: center;
  color: var(--color-disabled);
  font-size: 14px;
}

.trend-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(440px, 1fr));
  gap: 18px;
}

.trend-card {
  min-width: 0;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  padding: 18px 20px;
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.trend-card__heading {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 8px;
}

.trend-card__heading > div:first-child {
  min-width: 0;
}

.trend-card h2 {
  overflow: hidden;
  margin: 0;
  font-size: 15px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.trend-card__heading span {
  color: var(--color-faint);
  font-size: 11px;
}

.trend-card__value {
  flex: none;
  font-family: var(--font-display);
  font-size: 30px;
  font-weight: 700;
  text-align: right;
}

.trend-card__value small {
  margin-left: 2px;
  color: var(--color-faint);
  font-size: 12px;
  font-weight: 400;
}

.trend-card__legend,
.trend-card__stats {
  display: flex;
  gap: 20px;
}

.trend-card__legend {
  margin-top: 4px;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 10px;
}

.trend-card__legend i {
  display: inline-block;
  width: 18px;
  margin-right: 5px;
  border-top: 2px solid;
  vertical-align: middle;
}

.trend-card__legend i.dashed {
  border-top-style: dashed;
}

.trend-card__stats {
  margin-top: 8px;
  color: var(--color-muted);
  font-size: 13px;
}

.trend-card__stats b {
  color: var(--color-ink);
  font-weight: 600;
}

@media (max-width: 920px) {
  .trend-toolbar__hint {
    display: none;
  }

  .trend-device {
    max-width: 230px;
  }

  .trend-device select {
    min-width: 0;
    max-width: 170px;
  }
}

@media (max-width: 639px) {
  .trend-view {
    min-width: 0;
    height: 100%;
  }

  .trend-toolbar {
    gap: 9px;
    padding: 12px 0 11px;
  }

  .trend-toolbar__row {
    min-width: 0;
  }

  .trend-toolbar__row:first-child {
    flex-wrap: wrap;
  }

  .trend-label,
  .trend-device > span,
  .trend-toolbar__hint,
  .trend-export {
    display: none;
  }

  .trend-device {
    display: none;
  }

  .trend-segments,
  .trend-chips {
    width: 100%;
    gap: 7px;
    padding: 0 14px;
  }

  .trend-segments button,
  .trend-chips button {
    min-height: 44px;
    white-space: nowrap;
  }

  .trend-toolbar__points {
    width: 100%;
  }

  .trend-custom {
    margin: 0 14px;
    flex-wrap: wrap;
    align-items: center;
  }

  .trend-custom label {
    width: calc(50% - 12px);
  }

  .trend-custom input {
    width: 100%;
    min-height: 44px;
    padding-right: 4px;
    font-size: 11px;
  }

  .trend-custom > span {
    padding: 18px 0 0;
  }

  .trend-custom button {
    min-height: 44px;
  }

  .trend-custom small {
    flex: 1;
  }

  .trend-workspace {
    padding: 14px;
  }

  .trend-grid {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }

  .trend-card {
    padding: 16px;
  }

  .trend-card__heading {
    align-items: flex-start;
  }

  .trend-card :deep(.trend-chart) {
    height: 120px !important;
    touch-action: pan-y;
  }

  .trend-card__stats {
    gap: 18px;
  }
}
</style>
