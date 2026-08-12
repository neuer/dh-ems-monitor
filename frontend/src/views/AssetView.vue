<script>
export function formatInterruptionDuration(commSince, now = Date.now()) {
  if (!commSince) return "时长未知";
  const started = Date.parse(commSince);
  const elapsed = now - started;
  if (!Number.isFinite(started) || elapsed < 0) return "时长未知";
  const minutes = Math.floor(elapsed / 60_000);
  if (minutes < 1) return "不足1分钟";
  const days = Math.floor(minutes / 1_440);
  const hours = Math.floor((minutes % 1_440) / 60);
  const remainingMinutes = minutes % 60;
  if (days) return `${days}天${hours ? `${hours}小时` : ""}`;
  if (hours) {
    return `${hours}小时${remainingMinutes ? `${remainingMinutes}分钟` : ""}`;
  }
  return `${remainingMinutes}分钟`;
}
</script>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

import SpaceTree from "../components/base/SpaceTree.vue";
import StatusDot from "../components/base/StatusDot.vue";
import UiButton from "../components/base/UiButton.vue";
import { useAssetsStore } from "../stores/assets.js";

defineOptions({ name: "AssetView" });

const route = useRoute();
const router = useRouter();
const store = useAssetsStore();
const now = ref(Date.now());
const query = ref(store.q);
const deviceType = ref(store.deviceType);
const commStatus = ref(
  store.commStatus === null ? "" : String(store.commStatus),
);
let clockTimer = null;

const selectedPath = computed(() => {
  const parts = store.selectedNode?.path.split(" / ") || [];
  return parts.slice(0, -1).join(" / ");
});

function statusName(device) {
  if (device.comm_status === 1) return "通信正常";
  return device.data_stale ? "数据过期" : "通信中断";
}

function statusDetail(device) {
  if (device.comm_status === 1) return "通信正常";
  return `${statusName(device)} · ${formatInterruptionDuration(
    device.comm_since,
    now.value,
  )}`;
}

function devicePath(device) {
  return findSpace(store.tree, device.parent_id)?.path || "所属空间未知";
}

// 卡片 meta 行只展示直接所属空间（路径末段），全路径放 title。
function deviceSpaceName(device) {
  return devicePath(device).split(" / ").at(-1);
}

function openDevice(device) {
  void router.push({
    name: "realtime",
    query: { device: device.resource_id },
  });
}

async function submitFilters() {
  await store.applyFilters({
    q: query.value,
    deviceType: deviceType.value,
    commStatus: commStatus.value,
  });
}

async function resetFilters() {
  query.value = "";
  deviceType.value = "";
  commStatus.value = "";
  await store.resetFilters();
}

function findSpace(nodes, id) {
  for (const node of nodes) {
    if (node.id === id) return node;
    const child = findSpace(node.children || [], id);
    if (child) return child;
  }
  return null;
}

function routeQueryValue(value) {
  const candidate = Array.isArray(value) ? value[0] : value;
  return typeof candidate === "string" ? candidate : "";
}

function applyRouteFilters() {
  const status = routeQueryValue(route.query.comm_status);
  store.setFilters({
    q: routeQueryValue(route.query.q),
    deviceType: routeQueryValue(route.query.device_type),
    commStatus: status === "0" || status === "1" ? status : null,
  });
  query.value = store.q;
  deviceType.value = store.deviceType;
  commStatus.value =
    store.commStatus === null ? "" : String(store.commStatus);
}

onMounted(() => {
  applyRouteFilters();
  clockTimer = window.setInterval(() => {
    now.value = Date.now();
  }, 60_000);
  void store.start();
});

// 同路由前进/后退时同步筛选；手动筛选不改路由，不会与此回写打架。
watch(
  () => route.query,
  () => {
    if (route.name !== "topology") return;
    applyRouteFilters();
    void store.loadDevices();
  },
);

onBeforeUnmount(() => {
  window.clearInterval(clockTimer);
  store.stop();
});
</script>

<template>
  <div class="asset-view">
    <aside class="asset-tree-panel">
      <div class="asset-tree-panel__heading">空间 / 设备树</div>
      <div v-if="store.loading && store.tree.length === 0" class="asset-tree-panel__state">
        正在载入空间
      </div>
      <SpaceTree
        v-else
        :nodes="store.tree"
        :expanded-ids="store.expandedIds"
        :selected-id="store.selectedSpaceId"
        select-branches
        aria-label="空间设备树"
        @toggle="store.toggleSpace"
        @select="store.selectSpace"
      />
    </aside>

    <section class="asset-workspace">
      <div v-if="store.error" class="asset-error" role="alert">
        <StatusDot tone="danger" pulse />
        <span>{{ store.error }}</span>
        <UiButton size="small" @click="store.load()">重试</UiButton>
      </div>

      <template v-if="store.selectedNode">
        <div class="asset-breadcrumb">{{ selectedPath || "空间根节点" }}</div>
        <div class="asset-title">
          <h1>{{ store.selectedNode.name }}</h1>
          <span :style="store.selectedNode.typeStyle">
            {{ store.selectedNode.spaceTypeName }}
          </span>
        </div>

        <section class="asset-summary" aria-label="空间设备摘要">
          <article>
            <span>设备数量</span>
            <strong>{{ store.summary.devices }}</strong>
            <small>
              正常 {{ store.summary.online }} · 中断 {{ store.summary.offline }}
            </small>
          </article>
          <article>
            <span>测点数量</span>
            <strong>{{ store.summary.point_count }}</strong>
            <small>当前筛选范围</small>
          </article>
          <article>
            <span>活动告警</span>
            <strong class="asset-summary__alarm">
              {{ store.summary.active_alarms }}
            </strong>
            <small>设备及所属测点</small>
          </article>
        </section>

        <form class="asset-filters" aria-label="设备筛选" @submit.prevent="submitFilters">
          <label>
            <span>搜索设备</span>
            <input
              v-model="query"
              type="search"
              maxlength="128"
              placeholder="名称或资源 ID"
            />
          </label>
          <label>
            <span>设备类型</span>
            <input
              v-model="deviceType"
              type="text"
              maxlength="128"
              list="asset-device-types"
              placeholder="全部类型"
            />
            <datalist id="asset-device-types">
              <option v-for="type in store.knownDeviceTypes" :key="type" :value="type" />
            </datalist>
          </label>
          <label>
            <span>通信状态</span>
            <select v-model="commStatus">
              <option value="">全部状态</option>
              <option value="1">通信正常</option>
              <option value="0">通信中断</option>
            </select>
          </label>
          <UiButton type="submit" variant="primary" :loading="store.filtering">
            查询
          </UiButton>
          <UiButton v-if="store.hasFilters" type="button" variant="ghost" @click="resetFilters">
            重置
          </UiButton>
        </form>

        <div class="asset-section-heading">
          <h2>设备列表</h2>
          <span>共 {{ store.total }} 台</span>
        </div>

        <div v-if="store.loading && store.devices.length === 0" class="asset-empty">
          正在载入设备
        </div>
        <div v-else-if="store.devices.length === 0" class="asset-empty">
          当前筛选下暂无设备
        </div>
        <div v-else class="asset-device-grid">
          <button
            v-for="device in store.devices"
            :key="device.resource_id"
            type="button"
            class="asset-device"
            :class="{ 'asset-device--offline': device.comm_status === 0 }"
            :data-device-id="device.resource_id"
            @click="openDevice(device)"
          >
            <span class="asset-device__heading">
              <StatusDot
                :tone="device.comm_status === 1 ? 'success' : 'danger'"
                :pulse="device.comm_status === 0"
              />
              <strong>{{ device.name }}</strong>
              <b v-if="device.active_alarms">{{ device.active_alarms }}</b>
            </span>
            <span class="asset-device__meta">
              <span class="asset-device__meta-text" :title="devicePath(device)">
                {{ device.device_type || "未分类设备" }} ·
                {{ deviceSpaceName(device) }}
              </span>
              <span
                class="asset-device__status"
                :class="{
                  'asset-device__status--offline': device.comm_status === 0,
                }"
              >
                {{ statusDetail(device) }}
              </span>
            </span>
            <span class="asset-device__footer">
              <span>测点 <b>{{ device.point_count }}</b></span>
              <span>实时数据 →</span>
            </span>
          </button>
        </div>

        <nav v-if="store.pageCount > 1" class="asset-pagination" aria-label="设备分页">
          <UiButton
            size="small"
            :disabled="store.page === 1"
            @click="store.goToPage(store.page - 1)"
          >
            上一页
          </UiButton>
          <span>第 {{ store.page }} / {{ store.pageCount }} 页</span>
          <UiButton
            size="small"
            :disabled="store.page === store.pageCount"
            @click="store.goToPage(store.page + 1)"
          >
            下一页
          </UiButton>
        </nav>

        <section
          v-if="store.selectedNode.spaceType === 5"
          class="asset-heatmap"
          aria-labelledby="asset-heatmap-title"
        >
          <div class="asset-heatmap__heading">
            <h2 id="asset-heatmap-title">机房冷通道温度热力图</h2>
            <span>
              20°C
              <i aria-hidden="true" />
              33°C
            </span>
          </div>
          <div class="asset-heatmap__empty">
            <span class="asset-heatmap__grid" aria-hidden="true">
              <i v-for="index in 60" :key="index" />
            </span>
            <strong>暂无可定位的温度数据</strong>
            <small>当前数据未提供温度测点空间坐标</small>
          </div>
        </section>
      </template>

      <div v-else-if="!store.loading" class="asset-empty asset-empty--page">
        当前没有可浏览的空间节点
      </div>
    </section>
  </div>
</template>

<style scoped>
.asset-view {
  display: flex;
  min-width: 920px;
  height: 100%;
  min-height: 0;
  animation: asset-fade 300ms ease;
}

.asset-tree-panel {
  width: 296px;
  min-height: 0;
  flex: none;
  overflow-y: auto;
  border-right: 1px solid var(--color-border);
  padding: 14px 10px;
  background: var(--color-surface);
}

.asset-tree-panel__heading {
  padding: 2px 10px 10px;
  color: var(--color-faint);
  font-size: 12px;
  font-weight: 600;
}

.asset-tree-panel__state {
  padding: 30px 10px;
  color: var(--color-disabled);
  font-size: 13px;
  text-align: center;
}

.asset-workspace {
  min-width: 0;
  min-height: 0;
  flex: 1;
  overflow-y: auto;
  padding: 22px 26px 30px;
}

.asset-error {
  display: flex;
  align-items: center;
  gap: 9px;
  margin-bottom: 14px;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-button);
  padding: 8px 10px 8px 12px;
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 13px;
}

.asset-error span:nth-child(2) {
  flex: 1;
}

.asset-breadcrumb {
  min-height: 18px;
  margin-bottom: 6px;
  color: var(--color-faint);
  font-family: var(--font-sans);
  font-size: 12px;
}

.asset-title {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 20px;
}

.asset-title h1 {
  margin: 0;
  font-size: 23px;
}

.asset-title span {
  border-radius: var(--radius-tag);
  padding: 3px 10px;
  background: var(--space-type-bg, var(--space-type-unknown-bg));
  color: var(--space-type-color, var(--space-type-unknown-color));
  font-size: 12px;
  font-weight: 600;
}

.asset-summary {
  display: grid;
  grid-template-columns: repeat(3, minmax(150px, 1fr));
  gap: 16px;
  margin-bottom: 18px;
}

.asset-summary article {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  padding: 16px 18px;
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.asset-summary span,
.asset-summary small {
  display: block;
  color: var(--color-faint);
  font-size: 12px;
}

.asset-summary strong {
  display: block;
  margin: 2px 0;
  font-family: var(--font-display);
  font-size: 32px;
  line-height: 1.1;
}

.asset-summary .asset-summary__alarm {
  color: var(--color-danger);
}

.asset-filters {
  display: grid;
  grid-template-columns: minmax(190px, 1.4fr) minmax(150px, 1fr) 150px auto auto;
  align-items: end;
  gap: 10px;
  margin-bottom: 20px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  padding: 12px;
  background: var(--color-surface);
}

.asset-filters label {
  display: grid;
  gap: 5px;
}

.asset-filters label > span {
  color: var(--color-faint);
  font-size: 11px;
  font-weight: 600;
}

.asset-filters input,
.asset-filters select {
  width: 100%;
  min-height: 40px;
  border: 1px solid var(--color-input-border);
  border-radius: var(--radius-control);
  padding: 0 11px;
  background: var(--color-surface);
  color: var(--color-ink);
  font: inherit;
  font-size: 13px;
}

.asset-filters input:focus,
.asset-filters select:focus {
  border-color: var(--color-primary);
  outline: none;
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.asset-section-heading,
.asset-heatmap__heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.asset-section-heading {
  margin-bottom: 12px;
}

.asset-section-heading h2,
.asset-heatmap h2 {
  margin: 0;
  font-size: 15px;
}

.asset-section-heading span {
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 11px;
}

.asset-device-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(238px, 1fr));
  gap: 14px;
  margin-bottom: 16px;
}

.asset-device {
  display: flex;
  min-width: 0;
  min-height: 130px;
  flex-direction: column;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  padding: 14px 16px;
  background: var(--color-surface);
  color: var(--color-ink);
  cursor: pointer;
  font: inherit;
  text-align: left;
  transition:
    border-color var(--transition-fast),
    box-shadow var(--transition-fast),
    transform var(--transition-fast);
}

.asset-device:hover,
.asset-device:focus-visible {
  border-color: var(--color-primary-border);
  box-shadow: var(--shadow-hover);
  transform: translateY(-1px);
}

.asset-device--offline {
  border-color: rgba(229, 50, 47, 0.45);
  background:
    linear-gradient(90deg, var(--level-1-soft), transparent 12px),
    var(--color-surface);
}

.asset-device__heading {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 8px;
  margin-bottom: 7px;
}

.asset-device__heading strong {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  font-size: 15px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.asset-device__heading b {
  flex: none;
  border-radius: var(--radius-pill);
  padding: 1px 7px;
  background: var(--color-danger);
  color: var(--color-surface);
  font-family: var(--font-mono);
  font-size: 10px;
}

.asset-device__meta {
  display: flex;
  min-width: 0;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: var(--color-faint);
  font-size: 12px;
}

.asset-device__meta-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.asset-device__status {
  flex: none;
  border-radius: var(--radius-pill);
  padding: 2px 8px;
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-size: 11px;
  font-weight: 600;
}

.asset-device__status--offline {
  background: var(--level-1-soft);
  color: var(--color-danger);
}

.asset-device__footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: auto;
  padding-top: 12px;
  color: var(--color-muted);
  font-size: 12px;
}

.asset-device__footer b {
  color: var(--color-ink);
  font-family: var(--font-mono);
}

.asset-device__footer > span:last-child {
  color: var(--color-primary);
  font-weight: 600;
}

.asset-pagination {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
  margin: 2px 0 20px;
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 11px;
}

.asset-heatmap {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-panel);
  padding: 18px 20px;
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.asset-heatmap__heading {
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}

.asset-heatmap__heading span {
  display: flex;
  align-items: center;
  gap: 9px;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 11px;
}

.asset-heatmap__heading i {
  width: 190px;
  height: 8px;
  border-radius: 4px;
  /* 一次性热力色带（20°C→33°C 蓝→红），无对应 token，有意保留字面值 */
  background: linear-gradient(
    90deg,
    rgb(24, 86, 104),
    rgb(32, 150, 142),
    rgb(214, 182, 74),
    rgb(224, 124, 58),
    rgb(226, 58, 74)
  );
}

.asset-heatmap__empty {
  position: relative;
  display: grid;
  min-height: 200px;
  place-items: center;
  align-content: center;
  gap: 5px;
  overflow: hidden;
  border-radius: var(--radius-control);
  color: var(--color-muted);
  text-align: center;
}

.asset-heatmap__grid {
  position: absolute;
  inset: 0;
  display: grid;
  grid-template-columns: repeat(12, 1fr);
  gap: 5px;
  opacity: 0.32;
}

.asset-heatmap__grid i {
  border-radius: 5px;
  background: var(--color-surface-muted);
}

.asset-heatmap__empty strong,
.asset-heatmap__empty small {
  position: relative;
  z-index: 1;
  border-radius: 6px;
  padding: 3px 8px;
  background: var(--color-surface);
}

.asset-heatmap__empty small {
  color: var(--color-faint);
}

.asset-empty {
  display: grid;
  min-height: 160px;
  place-items: center;
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-card);
  margin-bottom: 20px;
  color: var(--color-disabled);
  font-size: 13px;
}

.asset-empty--page {
  min-height: 50vh;
}

@keyframes asset-fade {
  from {
    opacity: 0;
    transform: translateY(3px);
  }
}

@media (max-width: 1100px) {
  .asset-filters {
    grid-template-columns: 1fr 1fr 150px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .asset-view {
    animation: none;
  }

  .asset-device {
    transition: none;
  }
}
</style>
