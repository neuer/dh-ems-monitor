<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from "vue";
import { useRoute, useRouter } from "vue-router";

import {
  formatPointValue,
  seriesStatistics,
} from "../api/device.js";
import { buildPointChartOption } from "../charts/pointChart.js";
import StatusDot from "../components/base/StatusDot.vue";
import TrendChart from "../components/base/TrendChart.vue";
import { useDeviceStore } from "../stores/device.js";
import {
  edgeSwipeOffset,
  shouldCloseEdgeSwipe,
  useMobileRefresh,
} from "../utils/mobileGestures.js";
import {
  formatShanghaiDate,
  formatShanghaiTime,
} from "../utils/time.js";

defineOptions({ name: "RealtimeView" });

const route = useRoute();
const router = useRouter();
const store = useDeviceStore();
const sheetOffset = ref(0);
const sheetDragging = ref(false);
let sheetGesture = null;
const rangeOptions = [
  { value: "1h", label: "近 1 小时" },
  { value: "6h", label: "近 6 小时" },
  { value: "24h", label: "近 24 小时" },
];

const selectedPointValue = computed(() =>
  store.selectedPoint ? formatPointValue(store.selectedPoint) : null,
);
// location 是 EMS 原始斜杠路径（可能极长），头部只展示末两级空间名，
// 完整路径放 title 提示。
const deviceLocation = computed(() => {
  const parts = (store.device?.location || "")
    .split("/")
    .filter((segment) => segment.trim().length > 0);
  return parts.length ? parts.slice(-2).join(" · ") : "位置未知";
});
const chartOption = computed(() => {
  if (
    !store.selectedPoint ||
    store.series?.point_id !== store.selectedPoint.resource_id
  ) {
    return emptyChartOption();
  }
  return buildPointChartOption(store.selectedPoint, store.series);
});
const statistics = computed(() => {
  if (
    !store.selectedPoint ||
    store.series?.point_id !== store.selectedPoint.resource_id
  ) {
    return { min: "—", max: "—", average: "—" };
  }
  return seriesStatistics(store.series, store.selectedPoint);
});
const pointSheetStyle = computed(() => ({
  transform: `translateX(${sheetOffset.value}px)`,
  transition: sheetDragging.value
    ? "none"
    : "transform var(--transition-sheet)",
  boxShadow: sheetOffset.value ? "var(--shadow-sheet)" : undefined,
}));

function queryValue(value) {
  const candidate = Array.isArray(value) ? value[0] : value;
  return typeof candidate === "string" && candidate.length <= 256
    ? candidate
    : null;
}

async function selectDevice(deviceId) {
  // 先改 store 再写 URL：route.query watcher 触发时 store 已是新值，
  // 比较守卫会跳过这次视图内主动变更，避免重复加载
  await store.switchDevice(deviceId);
  await router.replace({
    name: "realtime",
    query: { device: deviceId },
  });
}

async function selectPoint(pointId) {
  await store.selectPoint(pointId);
  await router.replace({
    name: "realtime",
    query: {
      device: store.selectedDeviceId,
      ...(pointId ? { point: pointId } : {}),
    },
  });
}

function pointValue(point) {
  return formatPointValue(point);
}

function collectionTime(value) {
  if (!value) return "暂无数据";
  const date = new Date(value);
  return `${formatShanghaiDate(date).split(" ")[0]} ${formatShanghaiTime(
    date,
    true,
  )}`;
}

function ruleCondition(rule, prefix = "") {
  const operator = rule[`${prefix}operator`] || "—";
  const operand = rule[`${prefix}operand`] || "—";
  return `${operator} ${operand}`;
}

function ruleLevel(rule) {
  const names = {
    1: "1 · 紧急",
    2: "2 · 严重",
    3: "3 · 重要",
    4: "4 · 次要",
    5: "5 · 提示",
  };
  return names[rule.level] || "级别未知";
}

function statusText() {
  if (store.realtime === "live") return "实时刷新";
  if (store.realtime === "syncing") return "同步中";
  if (store.realtime === "connecting") return "连接中";
  return "实时断流";
}

function statusTone() {
  if (store.realtime === "live") return "success";
  if (["syncing", "connecting"].includes(store.realtime)) return "warning";
  return "danger";
}

function emptyChartOption() {
  return {
    xAxis: { type: "time", show: false },
    yAxis: { type: "value", show: false },
    series: [],
  };
}

async function refreshMobile() {
  if (!store.selectedDeviceId) {
    await store.start({
      deviceId: queryValue(route.query.device),
      pointId: queryValue(route.query.point),
    });
    if (store.error) throw new Error("device refresh failed");
    return;
  }
  const ok = await store.refreshSnapshot(store.generation);
  if (!ok) throw new Error("device refresh failed");
}

function sheetTouch(event) {
  const touch = event.touches?.[0];
  if (
    !touch ||
    !Number.isFinite(touch.clientX) ||
    !Number.isFinite(touch.clientY)
  ) {
    return null;
  }
  return { x: touch.clientX, y: touch.clientY };
}

function startSheetSwipe(event) {
  const touch = sheetTouch(event);
  if (!touch) return;
  const left = event.currentTarget.getBoundingClientRect().left;
  const initial = edgeSwipeOffset({
    startX: touch.x,
    startY: touch.y,
    currentX: touch.x,
    currentY: touch.y,
    left,
  });
  if (initial === null) return;
  sheetGesture = {
    startX: touch.x,
    startY: touch.y,
    left,
  };
  sheetDragging.value = true;
}

function moveSheetSwipe(event) {
  if (!sheetGesture) return;
  const touch = sheetTouch(event);
  if (!touch) return;
  const offset = edgeSwipeOffset({
    ...sheetGesture,
    currentX: touch.x,
    currentY: touch.y,
  });
  if (offset === null) {
    sheetGesture = null;
    sheetDragging.value = false;
    sheetOffset.value = 0;
    return;
  }
  if (offset > 0 && event.cancelable) event.preventDefault();
  sheetOffset.value = offset;
}

function endSheetSwipe() {
  const close = shouldCloseEdgeSwipe(sheetOffset.value);
  sheetGesture = null;
  sheetDragging.value = false;
  sheetOffset.value = 0;
  if (close) void selectPoint(null);
}

useMobileRefresh(refreshMobile);

// 外部导航（返回/前进/深链改动）同步回 store；视图内 selectDevice/
// selectPoint 总是先落 store 再写 URL，这里用当前值比较守卫跳过，
// 避免 router.replace 回路造成重复加载。
// 设备与测点同时变化时测点 hint 无法穿过 switchDevice，仅切换设备。
watch(
  () => route.query,
  (query) => {
    const deviceId = queryValue(query.device);
    if (deviceId && deviceId !== store.selectedDeviceId) {
      void store.switchDevice(deviceId);
      return;
    }
    const pointId = queryValue(query.point);
    if (pointId !== store.selectedPointId) {
      void store.selectPoint(pointId);
    }
  },
);

onMounted(() => {
  void store.start({
    deviceId: queryValue(route.query.device),
    pointId: queryValue(route.query.point),
  });
});

onBeforeUnmount(() => store.stop());
</script>

<template>
  <div class="realtime-view">
    <aside class="device-rail" aria-label="设备列表">
      <div class="device-rail__heading">
        <span>设备</span>
        <b>{{ store.catalog.length }}</b>
      </div>
      <div class="device-rail__items" data-hide-scrollbar>
        <button
          v-for="device in store.catalog"
          :key="device.resource_id"
          type="button"
          class="device-row"
          :class="{
            'device-row--active':
              device.resource_id === store.selectedDeviceId,
          }"
          :aria-pressed="
            device.resource_id === store.selectedDeviceId
          "
          @click="selectDevice(device.resource_id)"
        >
          <StatusDot
            :tone="device.comm_status === 1 ? 'success' : 'danger'"
          />
          <span>
            <strong>{{ device.name }}</strong>
            <small>{{ device.device_type || "未分类设备" }}</small>
          </span>
          <b v-if="device.active_alarms" class="device-row__alarm">
            {{ device.active_alarms }}
          </b>
        </button>
      </div>
    </aside>

    <main class="point-workspace">
      <div v-if="store.error" class="realtime-error" role="alert">
        <StatusDot tone="danger" />
        {{ store.error }}
      </div>

      <div v-if="store.device" class="device-heading">
        <div class="device-heading__identity">
          <h1>{{ store.device.name }}</h1>
          <span>{{ store.device.device_type || "未分类设备" }}</span>
          <small :title="store.device.location || null">
            {{ deviceLocation }}
          </small>
        </div>
        <span
          class="device-heading__status"
          :class="{
            'device-heading__status--offline':
              store.device.comm_status === 0,
          }"
        >
          {{
            store.device.comm_status === 1
              ? "通信正常"
              : store.device.data_stale
                ? "数据过期"
                : "通信中断"
          }}
        </span>
        <span class="device-heading__count">
          共 {{ store.points.length }} 个测点
        </span>
      </div>

      <div v-if="store.loading && !store.device" class="point-empty">
        正在载入设备与测点
      </div>
      <div v-else-if="!store.device" class="point-empty">
        暂无可用设备
      </div>
      <section v-else class="point-table" aria-label="设备测点实时值">
        <div class="point-table__head">
          <span>点位名称</span>
          <span>类型</span>
          <span>实时值</span>
          <span>采集时间</span>
          <span>读写</span>
        </div>
        <button
          v-for="point in store.points"
          :key="point.resource_id"
          type="button"
          class="point-row"
          :class="{
            'point-row--active':
              point.resource_id === store.selectedPointId,
          }"
          @click="selectPoint(point.resource_id)"
        >
          <span class="point-row__identity">
            <strong>{{ point.name }}</strong>
            <small class="point-row__desktop-id">
              {{ point.resource_id }}
            </small>
            <span class="point-row__mobile-meta">
              <span class="point-type" :style="point.spotTypeStyle">
                {{ point.spotTypeName }}
              </span>
              <small>{{ point.resource_id }}</small>
            </span>
          </span>
          <span class="point-type" :style="point.spotTypeStyle">
            {{ point.spotTypeName }}
          </span>
          <span
            class="point-value"
            :class="`point-value--${pointValue(point).tone}`"
          >
            {{ pointValue(point).display }}
            <small>{{ pointValue(point).unit }}</small>
          </span>
          <span class="point-time">
            {{ collectionTime(point.realtime?.save_time) }}
          </span>
          <span class="point-access">{{ point.access || "—" }}</span>
        </button>
        <div v-if="store.points.length === 0" class="point-empty">
          当前设备暂无测点
        </div>
      </section>
    </main>

    <aside
      class="point-detail"
      :class="{ 'point-detail--open': store.selectedPoint }"
      :style="pointSheetStyle"
      aria-label="测点详情"
      @touchstart="startSheetSwipe"
      @touchmove="moveSheetSwipe"
      @touchend="endSheetSwipe"
      @touchcancel="endSheetSwipe"
    >
      <template v-if="store.selectedPoint">
        <div class="point-detail__mobile-heading">
          <button
            type="button"
            aria-label="关闭测点详情"
            @click="selectPoint(null)"
          >
            ‹
          </button>
          <span>
            <strong>测点详情</strong>
            <small>REALTIME POINT</small>
          </span>
        </div>
        <div class="point-detail__body">
          <div class="point-detail__tags">
            <span
              class="point-type"
              :style="store.selectedPoint.spotTypeStyle"
            >
              {{ store.selectedPoint.spotTypeName }}
            </span>
            <span>access {{ store.selectedPoint.access || "—" }}</span>
            <StatusDot
              :tone="statusTone()"
              :label="statusText()"
              :pulse="store.realtime === 'live'"
            />
          </div>
          <h2>{{ store.selectedPoint.name }}</h2>
          <div
            class="point-detail__value"
            :class="`point-value--${selectedPointValue.tone}`"
          >
            {{ selectedPointValue.display }}
            <small>{{ selectedPointValue.unit }}</small>
          </div>

          <div class="point-detail__ranges" aria-label="实时曲线范围">
            <button
              v-for="option in rangeOptions"
              :key="option.value"
              type="button"
              :class="{ active: store.range === option.value }"
              :aria-pressed="store.range === option.value"
              @click="store.setRange(option.value)"
            >
              {{ option.label }}
            </button>
          </div>
          <div class="point-detail__chart">
            <TrendChart
              :option="chartOption"
              :loading="store.seriesLoading"
              :empty="!store.series?.points.length"
              :aria-label="`${store.selectedPoint.name}实时曲线`"
              :height="180"
            />
            <div class="point-detail__legend">
              <span><i />实时 / 聚合</span>
              <span><i class="dashed" />补数 / 初始化</span>
            </div>
            <div class="point-detail__stats">
              <span>最高 <b>{{ statistics.max }}</b></span>
              <span>最低 <b>{{ statistics.min }}</b></span>
              <span>均值 <b>{{ statistics.average }}</b></span>
            </div>
          </div>

          <dl class="point-properties">
            <div>
              <dt>资源 ID</dt>
              <dd>{{ store.selectedPoint.resource_id }}</dd>
            </div>
            <div>
              <dt>采集时间</dt>
              <dd>
                {{
                  collectionTime(
                    store.selectedPoint.realtime?.save_time,
                  )
                }}
              </dd>
            </div>
            <div>
              <dt>值含义</dt>
              <dd>{{ store.selectedPoint.mapper || "—" }}</dd>
            </div>
            <div>
              <dt>过滤参数</dt>
              <dd>{{ store.selectedPoint.filter || "—" }}</dd>
            </div>
          </dl>

          <section class="point-rules">
            <h3>告警规则（只读）</h3>
            <p v-if="store.selectedPoint.event_rules.length === 0">
              当前测点没有告警规则
            </p>
            <article
              v-for="(rule, index) in store.selectedPoint.event_rules"
              :key="rule.id || index"
            >
              <div>
                <strong>{{ rule.content || `规则 ${index + 1}` }}</strong>
                <span>{{ ruleLevel(rule) }}</span>
              </div>
              <dl>
                <div>
                  <dt>告警条件</dt>
                  <dd>{{ ruleCondition(rule) }}</dd>
                </div>
                <div>
                  <dt>恢复条件</dt>
                  <dd>{{ ruleCondition(rule, "restore_") }}</dd>
                </div>
              </dl>
            </article>
          </section>

          <div
            v-if="
              store.selectedPoint.spot_type === 3 ||
              store.selectedPoint.access.includes('w')
            "
            class="point-readonly"
          >
            <strong>一期只读</strong>
            <span>
              当前点位仅展示 access={{ store.selectedPoint.access }}，
              不提供控制操作。
            </span>
          </div>
        </div>
      </template>
      <div v-else class="point-detail__empty">
        <svg
          width="56"
          height="40"
          viewBox="0 0 56 40"
          fill="none"
          aria-hidden="true"
        >
          <path
            d="M2 22h14l6-14 8 26 6-12h18"
            stroke="currentColor"
            stroke-width="2.5"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
        </svg>
        <p>选择测点查看实时曲线与详情</p>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.realtime-view {
  position: relative;
  display: flex;
  min-width: 920px;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  animation: dv-fade 0.3s ease;
}

.device-rail {
  display: flex;
  width: 220px;
  min-height: 0;
  flex: none;
  flex-direction: column;
  border-right: 1px solid var(--color-border);
  background: var(--color-surface);
}

.device-rail__heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 18px 8px;
  color: var(--color-faint);
  font-size: 12px;
  font-weight: 600;
}

.device-rail__heading b {
  font-family: var(--font-mono);
  font-weight: 500;
}

.device-rail__items {
  min-height: 0;
  flex: 1;
  overflow-y: auto;
  padding: 4px 8px 14px;
}

.device-row {
  display: flex;
  width: 100%;
  min-height: 46px;
  align-items: center;
  gap: 9px;
  border: 0;
  border-radius: var(--radius-control);
  padding: 6px 10px;
  background: transparent;
  cursor: pointer;
  text-align: left;
  transition: background var(--transition-fast);
}

.device-row:hover {
  background: var(--color-surface-muted);
}

.device-row--active {
  background: var(--color-primary-soft);
}

.device-row > span:nth-child(2) {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
}

.device-row strong,
.device-row small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.device-row strong {
  color: var(--color-ink);
  font-size: 13px;
  font-weight: 600;
}

.device-row--active strong {
  color: var(--color-primary-hover);
}

.device-row small {
  margin-top: 2px;
  color: var(--color-faint);
  font-size: 11px;
}

.device-row__alarm {
  border-radius: var(--radius-pill);
  padding: 1px 6px;
  background: var(--color-danger);
  color: var(--color-on-primary);
  font-family: var(--font-mono);
  font-size: 10px;
}

.point-workspace {
  min-width: 420px;
  min-height: 0;
  flex: 1;
  overflow-y: auto;
  padding: 20px 22px;
}

.realtime-error {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-button);
  padding: 10px 12px;
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 13px;
}

.device-heading {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 18px;
}

.device-heading__identity {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 10px;
}

.device-heading h1 {
  flex: none;
  margin: 0;
  font-size: 20px;
  white-space: nowrap;
}

.device-heading__identity small {
  min-width: 0;
}

.device-heading__identity > span {
  flex: none;
  border-radius: var(--radius-tag);
  padding: 3px 10px;
  background: var(--point-type-ai-bg);
  color: var(--point-type-ai-color);
  font-size: 12px;
  font-weight: 600;
}

.device-heading__identity small {
  overflow: hidden;
  color: var(--color-faint);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.device-heading__status {
  flex: none;
  border-radius: var(--radius-pill);
  padding: 3px 10px;
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-size: 12px;
  font-weight: 600;
}

.device-heading__status--offline {
  background: var(--level-1-soft);
  color: var(--color-danger);
}

.device-heading__count {
  margin-left: auto;
  color: var(--color-faint);
  font-size: 12px;
  white-space: nowrap;
}

.point-table {
  overflow: hidden;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.point-table__head,
.point-row {
  display: grid;
  grid-template-columns: minmax(160px, 1fr) 88px 112px 150px 44px;
  align-items: center;
  gap: 10px;
  padding: 11px 18px;
}

.point-table__head {
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface-muted);
  color: var(--color-recovered);
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}

.point-row {
  width: 100%;
  min-height: 60px;
  border: 0;
  border-bottom: 1px solid var(--color-divider);
  background: var(--color-surface);
  cursor: pointer;
  text-align: left;
  transition: background var(--transition-fast);
}

.point-row:last-of-type {
  border-bottom: 0;
}

.point-row:hover,
.point-row--active {
  background: var(--color-row-hover);
}

.point-row__identity {
  display: flex;
  min-width: 0;
  flex-direction: column;
}

.point-row__mobile-meta {
  display: none;
}

.point-row__identity strong,
.point-row__identity small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.point-row__identity strong {
  font-size: 14px;
  font-weight: 600;
}

.point-row__identity small {
  margin-top: 2px;
  color: var(--color-disabled);
  font-family: var(--font-mono);
  font-size: 11px;
}

.point-type {
  justify-self: start;
  border-radius: 5px;
  padding: 2px 8px;
  background: var(--point-type-bg, var(--space-type-unknown-bg));
  color: var(--point-type-color, var(--color-muted));
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}

.point-value {
  color: var(--color-ink);
  font-family: var(--font-display);
  font-size: 22px;
  font-weight: 700;
  white-space: nowrap;
}

.point-value small {
  color: var(--color-faint);
  font-family: var(--font-sans);
  font-size: 12px;
  font-weight: 400;
}

.point-value--success {
  color: var(--color-value-normal);
}

.point-value--warning {
  color: var(--color-value-warning);
}

.point-value--danger {
  color: var(--color-danger);
}

.point-value--muted {
  color: var(--color-disabled);
}

.point-time {
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 1.35;
}

.point-access {
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 11px;
}

.point-empty {
  display: grid;
  min-height: 220px;
  place-items: center;
  color: var(--color-disabled);
  font-size: 14px;
}

.point-detail {
  width: 300px;
  min-height: 0;
  flex: none;
  overflow-y: auto;
  background: var(--color-canvas);
}

/* 空态与画布同色、无分隔线；选中测点后才呈现面板白底与左边框 */
.point-detail--open {
  border-left: 1px solid var(--color-border);
  background: var(--color-surface);
}

.point-detail__body {
  padding: 20px;
  animation: dv-slide 0.25s ease;
}

.point-detail__tags {
  display: flex;
  align-items: center;
  gap: 9px;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 11px;
}

.point-detail__tags :deep(.status-dot-wrap) {
  margin-left: auto;
}

.point-detail h2 {
  margin: 12px 0 8px;
  font-size: 17px;
}

.point-detail__value {
  font-family: var(--font-display);
  font-size: 46px;
  font-weight: 700;
  line-height: 1.1;
}

.point-detail__value small {
  color: var(--color-faint);
  font-size: 18px;
}

.point-detail__ranges {
  display: flex;
  gap: 5px;
  margin-top: 16px;
}

.point-detail__ranges button {
  min-height: 32px;
  flex: 1;
  border: 1px solid var(--color-border);
  border-radius: 7px;
  padding: 0 4px;
  background: var(--color-surface);
  color: var(--color-muted);
  cursor: pointer;
  font-size: 11px;
}

.point-detail__ranges button.active {
  border-color: var(--color-sidebar);
  background: var(--color-sidebar);
  color: var(--color-on-dark-accent);
}

.point-detail__chart {
  margin-top: 10px;
  border-top: 1px solid var(--color-divider);
  padding-top: 8px;
}

.point-detail__legend,
.point-detail__stats {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 10px;
}

.point-detail__legend i {
  display: inline-block;
  width: 19px;
  margin-right: 4px;
  border-top: 2px solid var(--color-primary);
  vertical-align: middle;
}

.point-detail__legend i.dashed {
  border-top-style: dashed;
}

.point-detail__stats {
  margin-top: 8px;
  font-size: 11px;
}

.point-detail__stats b {
  color: var(--color-ink);
}

.point-properties {
  display: flex;
  flex-direction: column;
  gap: 11px;
  margin: 16px 0 0;
  border-top: 1px solid var(--color-divider);
  padding-top: 16px;
}

.point-properties div,
.point-rules dl div {
  display: flex;
  justify-content: space-between;
  gap: 10px;
}

.point-properties dt,
.point-rules dt {
  flex: none;
  color: var(--color-faint);
  font-size: 12px;
}

.point-properties dd,
.point-rules dd {
  margin: 0;
  font-family: var(--font-mono);
  font-size: 11px;
  text-align: right;
  word-break: break-all;
}

.point-rules {
  margin-top: 18px;
}

.point-rules h3 {
  margin: 0 0 10px;
  font-size: 13px;
}

.point-rules > p {
  color: var(--color-faint);
  font-size: 12px;
}

.point-rules article {
  margin-top: 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  padding: 10px;
  background: var(--color-surface-muted);
}

.point-rules article > div {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.point-rules article strong {
  overflow: hidden;
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.point-rules article > div span {
  flex: none;
  color: var(--color-orange);
  font-size: 10px;
}

.point-rules dl {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin: 8px 0 0;
}

.point-readonly {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 16px;
  border: 1px solid var(--color-primary-border);
  border-radius: var(--radius-panel);
  padding: 14px;
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-size: 12px;
}

.point-detail__empty {
  display: flex;
  min-height: 420px;
  height: 100%;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 12px;
  padding: 40px;
  color: var(--color-disabled);
  text-align: center;
}

.point-detail__empty svg {
  display: block;
}

.point-detail__mobile-heading {
  display: none;
}

@media (max-width: 639px) {
  .realtime-view {
    min-width: 0;
    height: 100%;
    flex-direction: column;
    overflow: visible;
  }

  .device-rail {
    width: 100%;
    min-height: auto;
    border-right: 0;
    border-bottom: 1px solid var(--color-divider);
    padding: 12px 0 11px;
  }

  .device-rail__heading {
    display: none;
  }

  .device-rail__items {
    display: flex;
    flex: none;
    gap: 8px;
    overflow-x: auto;
    padding: 0 14px;
  }

  .device-row {
    width: auto;
    min-width: max-content;
    min-height: 44px;
    flex: none;
    border: 1px solid var(--color-border);
    border-radius: var(--radius-pill);
    padding: 0 15px;
    background: var(--color-surface);
  }

  .device-row--active {
    border-color: var(--color-sidebar);
    background: var(--color-sidebar);
  }

  .device-row > span:nth-child(2) {
    flex: none;
  }

  .device-row small,
  .device-row__alarm {
    display: none;
  }

  .device-row--active strong {
    color: var(--color-on-dark-accent);
  }

  .point-workspace {
    min-width: 0;
    overflow: visible;
    padding: 14px;
  }

  .device-heading {
    flex-wrap: wrap;
    gap: 9px;
    margin-bottom: 13px;
  }

  .device-heading__identity {
    flex-wrap: wrap;
  }

  .device-heading__identity small,
  .device-heading__count {
    display: none;
  }

  .device-heading h1 {
    font-size: 18px;
  }

  .point-table {
    display: flex;
    overflow: visible;
    flex-direction: column;
    gap: 10px;
    border: 0;
    background: transparent;
    box-shadow: none;
  }

  .point-table__head {
    display: none;
  }

  .point-row {
    display: flex;
    min-height: 72px;
    align-items: center;
    gap: 12px;
    border: 1px solid var(--color-border);
    border-radius: var(--radius-panel);
    padding: 13px 15px;
  }

  .point-row__identity {
    flex: 1;
  }

  .point-row__identity small {
    max-width: 190px;
  }

  .point-row > .point-type {
    display: none;
  }

  .point-row__desktop-id {
    display: none;
  }

  .point-row__mobile-meta {
    display: flex;
    min-width: 0;
    align-items: center;
    gap: 7px;
    margin-top: 4px;
  }

  .point-row__mobile-meta .point-type {
    display: inline-flex;
    flex: none;
    padding: 1px 7px;
    font-size: 10px;
  }

  .point-row__mobile-meta small {
    min-width: 0;
  }

  .point-value {
    font-size: 22px;
    text-align: right;
  }

  .point-time,
  .point-access {
    display: none;
  }

  .point-detail {
    position: fixed;
    z-index: var(--z-sheet);
    inset: 0;
    display: none;
    width: min(100%, var(--mobile-content-width));
    height: 100dvh;
    margin: 0 auto;
    border-left: 0;
    background: var(--color-canvas);
  }

  .point-detail--open {
    display: block;
    animation: dv-slide 0.22s ease;
  }

  .point-detail__mobile-heading {
    display: flex;
    min-height: 62px;
    align-items: center;
    gap: 12px;
    padding: 10px 16px;
    background: var(--color-sidebar);
    color: var(--color-sidebar-strong);
  }

  .point-detail__mobile-heading button {
    min-width: 44px;
    min-height: 44px;
    border: 0;
    padding: 0;
    background: transparent;
    color: var(--color-sidebar-text);
    cursor: pointer;
    font-size: 30px;
  }

  .point-detail__mobile-heading span {
    display: flex;
    flex-direction: column;
  }

  .point-detail__mobile-heading strong {
    font-size: 15px;
  }

  .point-detail__mobile-heading small {
    color: var(--color-on-dark-faint);
    font-family: var(--font-mono);
    font-size: 11px;
  }

  .point-detail__body {
    padding: 20px 16px 32px;
  }

  .point-detail__value {
    font-size: 52px;
  }

  .point-detail__ranges button {
    min-height: 44px;
  }
}
</style>
