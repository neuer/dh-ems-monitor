<script setup>
import { computed, onBeforeUnmount, ref } from "vue";
import { useRoute } from "vue-router";

import {
  DataTable,
  FilterChip,
  SpaceTree,
  StatusDot,
  TrendChart,
  UiButton,
  UiCard,
  UiModal,
  UiTag,
} from "../components/base/index.js";
import { moreNavigation } from "../components/shell/navigation.js";
import { useAuthStore } from "../stores/auth.js";

defineOptions({ name: "FoundationView" });

const route = useRoute();
const authStore = useAuthStore();
const selectedStatus = ref("全部");
const modalOpen = ref(false);
const expandedIds = ref(new Set(["root", "building"]));
const selectedTreeId = ref("room");
const desktopToast = ref("");
let desktopToastTimer = null;

const isMore = computed(() => route.name === "more");
const profileInitial = computed(
  () =>
    authStore.user?.display_name?.trim().charAt(0) ||
    authStore.user?.username?.trim().charAt(0).toUpperCase() ||
    "运",
);
const statuses = ["全部", "未受理", "处理中", "已确认"];
const columns = [
  { key: "level", label: "级别", width: "76px" },
  { key: "time", label: "时间", width: "94px" },
  { key: "content", label: "告警内容 / 设备" },
  { key: "value", label: "触发值", width: "100px" },
  { key: "status", label: "状态", width: "86px" },
];
const rows = [
  {
    id: "foundation-alarm",
    level: "重要",
    time: "08:31:44",
    content: "界面数据通道等待业务页面接入",
    value: "—",
    status: "只读",
  },
];
const treeNodes = [
  {
    id: "root",
    name: "华东数据中心",
    type: "园区",
    shortType: "园",
    children: [
      {
        id: "building",
        name: "A栋",
        type: "楼宇",
        shortType: "栋",
        children: [{ id: "room", name: "机房二", type: "机房", shortType: "房" }],
      },
    ],
  },
];
const chartOption = {
  animationDuration: 300,
  grid: { left: 8, right: 8, top: 16, bottom: 8, containLabel: true },
  tooltip: { trigger: "axis" },
  xAxis: {
    type: "category",
    boundaryGap: false,
    data: ["-5h", "-4h", "-3h", "-2h", "-1h", "现在"],
    axisLine: { lineStyle: { color: "#e4e8ee" } },
    axisLabel: { color: "#9aa4b2", fontFamily: "JetBrains Mono", fontSize: 10 },
  },
  yAxis: {
    type: "value",
    axisLabel: { color: "#9aa4b2", fontFamily: "JetBrains Mono", fontSize: 10 },
    splitLine: { lineStyle: { color: "#f0f2f5" } },
  },
  series: [
    {
      type: "line",
      smooth: true,
      symbol: "none",
      lineStyle: { width: 2, color: "#0f9d8f" },
      areaStyle: { color: "rgba(15,157,143,.12)" },
      data: [38, 42, 41, 45, 43, 46],
    },
  ],
};

function toggleTree(node) {
  const next = new Set(expandedIds.value);
  if (next.has(node.id)) next.delete(node.id);
  else next.add(node.id);
  expandedIds.value = next;
}

function showDesktopToast(label) {
  desktopToast.value = `「${label}」建议在桌面端使用`;
  window.clearTimeout(desktopToastTimer);
  desktopToastTimer = window.setTimeout(() => {
    desktopToast.value = "";
  }, 2200);
}

onBeforeUnmount(() => window.clearTimeout(desktopToastTimer));
</script>

<template>
  <div v-if="isMore" class="more-view">
    <section>
      <h2>移动端可用</h2>
      <div class="more-view__list">
        <RouterLink
          v-for="item in moreNavigation.filter((entry) => !entry.desktop)"
          :key="item.name"
          :to="{ name: item.name }"
          class="more-view__item"
        >
          <span>
            <strong>{{ item.label }}</strong>
            <small>{{ item.titleEn }}</small>
          </span>
          <i>›</i>
        </RouterLink>
      </div>
    </section>
    <section>
      <h2>更多功能 · 建议桌面端</h2>
      <div class="more-view__list">
        <button
          v-for="item in moreNavigation.filter(
            (entry) =>
              entry.desktop
              && (!entry.adminOnly || authStore.user?.role === 'admin'),
          )"
          :key="item.name"
          type="button"
          class="more-view__item more-view__item--desktop"
          @click="showDesktopToast(item.label)"
        >
          <span>
            <strong>{{ item.label }}</strong>
            <small>{{ item.titleEn }}</small>
          </span>
          <UiTag pill>桌面端</UiTag>
        </button>
      </div>
    </section>
    <div class="more-view__profile">
      <span>{{ profileInitial }}</span>
      <div>
        <strong>
          {{ authStore.user?.display_name || "运维值班" }} ·
          {{ authStore.user?.username || "—" }}
        </strong>
        <small>
          {{
            authStore.user?.role === "admin" ? "管理员" : "查看者"
          }}
          · 一期只读
        </small>
      </div>
      <StatusDot tone="success" pulse />
    </div>
    <Transition name="more-view-toast">
      <div v-if="desktopToast" class="more-view__toast" role="status">
        {{ desktopToast }}
      </div>
    </Transition>
  </div>

  <div v-else class="foundation-view">
    <section class="foundation-view__intro">
      <div>
        <span class="foundation-view__eyebrow">{{ route.meta.titleEn }}</span>
        <h1>{{ route.meta.title }}</h1>
        <p>页面骨架沿用确认原型；业务数据与完整交互将在对应任务接入。</p>
      </div>
      <div class="foundation-view__intro-state">
        <StatusDot tone="success" pulse />
        <span>只读模式</span>
      </div>
    </section>

    <div class="foundation-view__kpis">
      <UiCard v-for="item in ['活动告警', '在线设备', '在线测点', '数据新鲜度']" :key="item">
        <div class="foundation-kpi">
          <span>{{ item }}</span>
          <strong>—</strong>
          <small>等待平台 API 接入</small>
        </div>
      </UiCard>
    </div>

    <div class="foundation-view__grid">
      <UiCard title="状态与筛选" subtitle="沿用原型语义、圆角与 44px 移动点击区">
        <div class="foundation-view__chips" data-hide-scrollbar>
          <FilterChip
            v-for="status in statuses"
            :key="status"
            :active="selectedStatus === status"
            :count="status === '全部' ? 0 : null"
            @click="selectedStatus = status"
          >
            {{ status }}
          </FilterChip>
        </div>
        <div class="foundation-view__tags">
          <UiTag tone="level-1">紧急</UiTag>
          <UiTag tone="level-2">严重</UiTag>
          <UiTag tone="level-3">重要</UiTag>
          <UiTag tone="level-4">次要</UiTag>
          <UiTag tone="level-5">提示</UiTag>
        </div>
        <div class="foundation-view__buttons">
          <UiButton variant="primary" @click="modalOpen = true">查看基础弹层</UiButton>
          <UiButton>重置</UiButton>
        </div>
      </UiCard>

      <UiCard title="关键趋势 · 组件基线" subtitle="ECharts 自适应容器尺寸">
        <TrendChart
          :option="chartOption"
          :height="174"
          aria-label="关键趋势，最近五小时由 38 上升至当前 46，期间最高 46"
        />
      </UiCard>

      <UiCard title="空间 / 设备树" subtitle="展开、选择与层级缩进">
        <SpaceTree
          :nodes="treeNodes"
          :expanded-ids="expandedIds"
          :selected-id="selectedTreeId"
          @toggle="toggleTree"
          @select="selectedTreeId = $event.id"
        />
      </UiCard>

      <div class="foundation-view__table">
        <DataTable :columns="columns" :rows="rows">
          <template #cell-level>
            <UiTag tone="level-3">重要</UiTag>
          </template>
          <template #cell-time="{ value }">
            <span class="mono foundation-view__muted">{{ value }}</span>
          </template>
          <template #cell-status>
            <UiTag tone="primary" pill>只读</UiTag>
          </template>
        </DataTable>
      </div>
    </div>

    <UiModal
      :open="modalOpen"
      title="基础弹层"
      description="保留原型 16px 圆角、遮罩与移动端底部 sheet 适配。"
      @close="modalOpen = false"
    >
      <p class="foundation-view__modal-copy">
        这是脚手架的可访问性与视觉基线验证。正式页面不会伪造任何尚未接入的操作结果。
      </p>
      <template #footer>
        <UiButton @click="modalOpen = false">关闭</UiButton>
        <UiButton variant="primary" @click="modalOpen = false">知道了</UiButton>
      </template>
    </UiModal>
  </div>
</template>

<style scoped>
.foundation-view {
  display: flex;
  min-width: 900px;
  flex-direction: column;
  gap: 20px;
  padding: 24px 26px;
  animation: dv-fade 300ms ease;
}

.foundation-view__intro {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  border-radius: var(--radius-card);
  padding: 18px 20px;
  background: linear-gradient(135deg, var(--color-sidebar), #17263f);
  color: var(--color-sidebar-strong);
}

.foundation-view__eyebrow {
  color: #6f8ba3;
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 1px;
}

.foundation-view__intro h1 {
  margin: 2px 0;
  font-size: 23px;
}

.foundation-view__intro p {
  margin: 0;
  color: #8aa6bd;
  font-size: 12px;
}

.foundation-view__intro-state {
  display: flex;
  flex: none;
  align-items: center;
  gap: 7px;
  border: 1px solid rgba(55, 201, 143, 0.4);
  border-radius: var(--radius-pill);
  padding: 5px 11px;
  background: rgba(55, 201, 143, 0.16);
  color: #7defe0;
  font-size: 12px;
}

.foundation-view__kpis {
  display: grid;
  grid-template-columns: repeat(4, minmax(150px, 1fr));
  gap: 16px;
}

.foundation-kpi {
  display: flex;
  flex-direction: column;
}

.foundation-kpi > span {
  color: var(--color-muted);
  font-size: 13px;
}

.foundation-kpi strong {
  color: var(--color-ink);
  font-family: var(--font-display);
  font-size: 40px;
  line-height: 1.15;
}

.foundation-kpi small {
  color: var(--color-faint);
  font-size: 12px;
}

.foundation-view__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(360px, 1fr));
  gap: 20px;
  align-items: start;
}

.foundation-view__chips {
  display: flex;
  gap: 8px;
  overflow-x: auto;
}

.foundation-view__tags,
.foundation-view__buttons {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 14px;
}

.foundation-view__buttons {
  padding-top: 14px;
  border-top: 1px solid var(--color-divider);
}

.foundation-view__table {
  grid-column: 1 / -1;
}

.foundation-view__muted {
  color: var(--color-faint);
  font-size: 12px;
}

.foundation-view__modal-copy {
  margin: 0;
  color: var(--color-muted);
  line-height: 1.7;
}

.more-view {
  display: flex;
  min-height: 100%;
  flex-direction: column;
  gap: 16px;
  padding: 16px;
  animation: dv-fade 300ms ease;
}

.more-view h2 {
  margin: 0;
  padding: 0 4px 8px;
  color: var(--color-faint);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 1px;
}

.more-view__list {
  overflow: hidden;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
}

.more-view__item {
  display: flex;
  min-height: 66px;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid #f4f6f9;
  color: var(--color-ink);
}

.more-view__item:last-child {
  border-bottom: 0;
}

.more-view__item > span {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
}

.more-view__item strong {
  font-size: 15px;
  font-weight: 600;
}

.more-view__item small {
  margin-top: 2px;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 11px;
}

.more-view__item i {
  color: #c4ccd6;
  font-size: 18px;
  font-style: normal;
}

.more-view__item--desktop {
  width: 100%;
  border: 0;
  background: transparent;
  color: var(--color-muted);
  cursor: pointer;
  text-align: left;
}

.more-view__item--desktop:hover {
  background: var(--color-surface-muted);
}

.more-view__profile {
  display: flex;
  align-items: center;
  gap: 11px;
  border-radius: var(--radius-card);
  padding: 14px 16px;
  background: var(--color-sidebar);
  color: var(--color-sidebar-strong);
}

.more-view__profile > span {
  display: grid;
  width: 36px;
  height: 36px;
  flex: none;
  place-items: center;
  border-radius: 50%;
  background: linear-gradient(135deg, var(--color-primary), var(--color-info));
  font-weight: 700;
}

.more-view__profile > div {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
}

.more-view__profile small {
  margin-top: 2px;
  color: #6f8ba3;
  font-family: var(--font-mono);
  font-size: 11px;
}

.more-view__toast {
  position: fixed;
  z-index: 50;
  right: 16px;
  bottom: 84px;
  left: 16px;
  width: min(398px, calc(100vw - 32px));
  margin: 0 auto;
  border-radius: var(--radius-panel);
  padding: 12px 16px;
  background: rgba(13, 21, 38, 0.94);
  box-shadow: var(--shadow-sheet);
  color: var(--color-sidebar-strong);
  font-size: 13px;
  text-align: center;
}

.more-view-toast-enter-active,
.more-view-toast-leave-active {
  transition: opacity 200ms ease;
}

.more-view-toast-enter-from,
.more-view-toast-leave-to {
  opacity: 0;
}

@media (max-width: 639px) {
  .foundation-view {
    min-width: 0;
    gap: 14px;
    padding: 16px;
  }

  .foundation-view__intro {
    align-items: flex-start;
    padding: 18px 20px;
  }

  .foundation-view__intro h1 {
    font-size: 20px;
  }

  .foundation-view__intro p {
    max-width: 220px;
  }

  .foundation-view__intro-state {
    padding-inline: 8px;
  }

  .foundation-view__intro-state > span:last-child {
    display: none;
  }

  .foundation-view__kpis {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
  }

  .foundation-kpi strong {
    font-size: 28px;
  }

  .foundation-view__grid {
    display: flex;
    flex-direction: column;
    gap: 14px;
  }

  .foundation-view__grid > * {
    width: 100%;
  }

  .foundation-view__chips {
    margin-right: -16px;
    padding-right: 16px;
  }

  .foundation-view__table {
    display: none;
  }
}
</style>
