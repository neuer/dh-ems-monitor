<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
} from "vue";
import { useRoute, useRouter } from "vue-router";

import UiButton from "../components/base/UiButton.vue";
import { useExportStore } from "../stores/exports.js";
import { useHistoryStore } from "../stores/history.js";
import { toShanghaiInput } from "../stores/trends.js";
import {
  EVENT_TYPES as EVENT_TYPE_NAMES,
  LEVEL_META,
  levelMeta,
} from "../utils/alarmMeta.js";
import { formatShanghaiDateTime } from "../utils/time.js";

defineOptions({ name: "HistoryView" });

const LEVELS = LEVEL_META;
// 类型筛选的展示顺序沿用原型分组，名称统一取自 alarmMeta
const EVENT_TYPE_ORDER = [0, 2, 4, 21, 7, 3, 5, 30];
const EVENT_TYPES = EVENT_TYPE_ORDER.map((value) => ({
  value,
  name: EVENT_TYPE_NAMES[value],
}));
const RANGE_OPTIONS = [
  { value: "24h", name: "近 24 小时" },
  { value: "7d", name: "近 7 天" },
  { value: "30d", name: "近 30 天" },
  { value: "custom", name: "自定义" },
];
const RECOVERY_FILTERS = [
  { value: null, name: "全部" },
  { value: false, name: "未恢复" },
  { value: true, name: "已恢复" },
];
const ACK_FILTERS = [
  { value: null, name: "全部" },
  { value: false, name: "未确认" },
  { value: true, name: "已确认" },
];

const store = useHistoryStore();
const exportStore = useExportStore();
const route = useRoute();
const router = useRouter();
const query = ref(store.q);
// Custom range drafts: the store window only changes after 应用 succeeds,
// so polling and exports keep using the last applied window while editing.
const customStartDraft = ref("");
const customEndDraft = ref("");
const customEditing = ref(false);
const showCustomForm = computed(
  () => customEditing.value || store.range === "custom",
);

const pageButtons = computed(() => {
  const pages = new Set([
    1,
    store.pageCount,
    store.page - 1,
    store.page,
    store.page + 1,
  ]);
  return [...pages]
    .filter((page) => page >= 1 && page <= store.pageCount)
    .sort((left, right) => left - right);
});

onMounted(() => {
  if (store.applyRouteQuery(route?.query)) {
    query.value = store.q;
  }
  if (store.range === "custom") {
    seedCustomDrafts();
  }
  void store.start();
});
onBeforeUnmount(() => {
  exportStore.clearError();
  store.stop();
});

function levelStyle(level) {
  const meta = levelMeta(level);
  return {
    "--level-color": meta.colorVar,
    "--level-soft": meta.softVar,
  };
}

function typeName(eventType) {
  return EVENT_TYPES.find((item) => item.value === eventType)?.name ||
    (eventType === null ? "类型未知" : `类型 ${eventType}`);
}

function deviceName(alarm) {
  return alarm.event_source?.split("/").filter(Boolean).at(-1) ||
    alarm.resource_id;
}

function locationName(alarm) {
  return alarm.event_location || alarm.event_source || "—";
}

function triggerValue(alarm) {
  return alarm.snapshot || "—";
}

function recoveryName(alarm) {
  if (alarm.manual_closed) return "已关闭";
  return alarm.recovered ? "已恢复" : "未恢复";
}

function ackName(alarm) {
  return alarm.acked ? "已确认" : "未确认";
}

function sortMark(key) {
  if (store.sort !== key) return "↕";
  return store.order === "asc" ? "↑" : "↓";
}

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

function submitQuery() {
  void store.setQuery(query.value);
}

function resetFilters() {
  query.value = "";
  void store.resetFilters();
}

async function queueExport() {
  let window;
  try {
    window = store.rangeWindow();
  } catch {
    exportStore.actionError = "请先应用有效的自定义时间范围";
    return;
  }
  const job = await exportStore.create("alarm_list", {
    from: window.begin,
    to: window.end,
    levels: [...store.levels],
    types: [...store.types],
    recovered: store.recovered,
    acked: store.acked,
    include_silenced: store.includeSilenced,
    q: store.q || null,
    sort: store.sort,
    order: store.order,
  });
  if (job) await router.push({ name: "downloads" });
}
</script>

<template>
  <div class="history-view">
    <section class="history-toolbar" aria-label="历史告警筛选">
      <div
        class="history-filter-row history-filter-row--time"
        data-testid="history-time-filter"
      >
        <span class="history-filter-label">时间范围</span>
        <div class="history-segments" data-hide-scrollbar>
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
        <form class="history-query" @submit.prevent="submitQuery">
          <input
            v-model="query"
            type="search"
            maxlength="256"
            placeholder="搜索内容、设备、路径、类型或来源"
            aria-label="搜索历史告警"
          >
          <button type="submit" :disabled="store.loading">查询</button>
        </form>
      </div>

      <form
        v-if="showCustomForm"
        class="history-custom"
        aria-label="自定义历史告警时间"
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
        <span aria-hidden="true">至</span>
        <label>
          <span>结束（上海时间）</span>
          <input
            v-model="customEndDraft"
            type="datetime-local"
            required
          >
        </label>
        <button type="submit" :disabled="store.loading">应用</button>
        <small>单次最多查询 365 天 · Asia/Shanghai</small>
      </form>

      <div
        class="history-filter-row"
        data-testid="history-level-filter"
      >
        <span class="history-filter-label">告警级别</span>
        <div class="history-chips" data-hide-scrollbar>
          <button
            v-for="level in LEVELS"
            :key="level.value"
            type="button"
            :style="levelStyle(level.value)"
            :class="{ active: store.levels.includes(level.value) }"
            :aria-pressed="store.levels.includes(level.value)"
            @click="store.toggleLevel(level.value)"
          >
            {{ level.label }}
          </button>
        </div>
      </div>

      <div
        class="history-filter-row"
        data-testid="history-type-filter"
      >
        <span class="history-filter-label">告警类型</span>
        <div class="history-chips history-chips--type" data-hide-scrollbar>
          <button
            v-for="eventType in EVENT_TYPES"
            :key="eventType.value"
            type="button"
            :class="{ active: store.types.includes(eventType.value) }"
            :aria-pressed="store.types.includes(eventType.value)"
            @click="store.toggleType(eventType.value)"
          >
            {{ eventType.name }}
          </button>
        </div>
      </div>

      <div
        class="history-filter-row history-filter-row--state"
        data-testid="history-state-filter"
      >
        <div class="history-state-group">
          <span>恢复状态</span>
          <div class="history-state-segments">
            <button
              v-for="filter in RECOVERY_FILTERS"
              :key="String(filter.value)"
              type="button"
              :class="{ active: store.recovered === filter.value }"
              :aria-pressed="store.recovered === filter.value"
              @click="store.setRecovered(filter.value)"
            >
              {{ filter.name }}
            </button>
          </div>
        </div>
        <div class="history-state-group">
          <span>处理状态</span>
          <div class="history-state-segments">
            <button
              v-for="filter in ACK_FILTERS"
              :key="String(filter.value)"
              type="button"
              :class="{ active: store.acked === filter.value }"
              :aria-pressed="store.acked === filter.value"
              @click="store.setAcked(filter.value)"
            >
              {{ filter.name }}
            </button>
          </div>
        </div>
        <label class="history-silenced">
          <input
            type="checkbox"
            :checked="store.includeSilenced"
            @change="store.setIncludeSilenced($event.target.checked)"
          >
          包含静默
        </label>
        <div class="history-toolbar-actions">
          <span>
            共 <b>{{ store.total }}</b> 条
          </span>
          <UiButton
            data-testid="history-export"
            size="small"
            class="history-export"
            :disabled="
              store.loading
              || exportStore.creating
              || store.total > 50000
            "
            :title="
              store.total > 50000
                ? '当前结果超过 5 万行，请缩小筛选范围'
                : '按当前筛选创建后台 Excel 任务'
            "
            @click="queueExport"
          >
            {{ exportStore.creating ? "正在创建" : "导出 Excel" }}
          </UiButton>
          <UiButton size="small" @click="resetFilters">重置</UiButton>
        </div>
      </div>
    </section>

    <p v-if="store.error" class="history-error" role="alert">
      {{ store.error }}
    </p>
    <p
      v-if="exportStore.actionError"
      class="history-error"
      role="alert"
    >
      {{ exportStore.actionError }}
    </p>

    <section
      class="history-table"
      data-testid="history-table"
      aria-label="历史告警列表"
    >
      <div class="history-grid history-grid--head" role="row">
        <button type="button" @click="store.setSort('level')">
          级别 <span>{{ sortMark("level") }}</span>
        </button>
        <button type="button" @click="store.setSort('time')">
          时间 <span>{{ sortMark("time") }}</span>
        </button>
        <span>内容 / 设备</span>
        <span>位置</span>
        <span>触发值</span>
        <span>恢复</span>
        <span>处理</span>
      </div>

      <div class="history-table__body">
        <div
          v-for="alarm in store.items"
          :key="alarm.guid"
          class="history-grid history-row"
          :class="{ 'history-row--silenced': alarm.silenced }"
          :style="levelStyle(alarm.level)"
          role="row"
        >
          <span class="history-level-tag">
            {{ levelMeta(alarm.level).label }}
          </span>
          <span class="history-type-mobile">
            {{ typeName(alarm.event_type) }}
          </span>
          <time :datetime="alarm.event_time">
            {{ formatShanghaiDateTime(alarm.event_time) }}
          </time>
          <div class="history-copy">
            <strong>{{ alarm.content || "未命名告警" }}</strong>
            <small class="history-copy__desktop">
              {{ deviceName(alarm) }} · {{ typeName(alarm.event_type) }}
            </small>
            <small class="history-copy__mobile">
              {{ deviceName(alarm) }} · {{ locationName(alarm) }}
            </small>
          </div>
          <span class="history-location">{{ locationName(alarm) }}</span>
          <span class="history-snapshot">{{ triggerValue(alarm) }}</span>
          <span
            class="history-recovery"
            :class="{ recovered: alarm.recovered || alarm.manual_closed }"
          >
            {{ recoveryName(alarm) }}
          </span>
          <span
            class="history-ack"
            :class="{ acked: alarm.acked }"
          >
            {{ ackName(alarm) }}
          </span>
          <span v-if="alarm.silenced" class="history-silenced-tag">已静默</span>
        </div>

        <div v-if="store.loading && !store.initialized" class="history-empty">
          正在载入历史告警
        </div>
        <div
          v-else-if="!store.loading && store.items.length === 0"
          class="history-empty"
        >
          当前条件下没有历史告警
        </div>
      </div>
    </section>

    <nav
      v-if="store.total > 0"
      class="history-pagination"
      aria-label="历史告警分页"
    >
      <span>
        第 <b>{{ store.page }}</b> / {{ store.pageCount }} 页
      </span>
      <button
        type="button"
        :disabled="store.page === 1 || store.loading"
        @click="store.goToPage(store.page - 1)"
      >
        上一页
      </button>
      <button
        v-for="page in pageButtons"
        :key="page"
        type="button"
        :disabled="store.loading"
        class="history-pagination__number"
        :class="{ active: page === store.page }"
        :aria-current="page === store.page ? 'page' : undefined"
        @click="store.goToPage(page)"
      >
        {{ page }}
      </button>
      <button
        type="button"
        :disabled="store.page === store.pageCount || store.loading"
        @click="store.goToPage(store.page + 1)"
      >
        下一页
      </button>
    </nav>
  </div>
</template>

<style scoped>
.history-view {
  display: flex;
  min-width: 920px;
  height: 100%;
  min-height: 0;
  flex-direction: column;
  background: var(--color-surface);
  animation: dv-fade 300ms ease;
}

.history-toolbar {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 11px;
  border-bottom: 1px solid var(--color-border);
  padding: 16px 24px;
  background: var(--color-surface);
}

.history-filter-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.history-filter-label {
  width: 64px;
  flex: none;
  color: var(--color-muted);
  font-size: 13px;
  font-weight: 600;
}

.history-segments,
.history-chips,
.history-state-segments {
  display: flex;
  align-items: center;
  gap: 8px;
}

.history-segments button,
.history-chips button,
.history-state-segments button {
  min-height: 30px;
  flex: none;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  padding: 0 11px;
  background: var(--color-surface);
  color: var(--color-muted);
  cursor: pointer;
  font-family: inherit;
  font-size: 12px;
  transition:
    background var(--transition-fast),
    border-color var(--transition-fast),
    color var(--transition-fast);
}

.history-segments button,
.history-chips button {
  border-radius: var(--radius-pill);
  padding-inline: 12px;
  font-size: 13px;
}

.history-segments button.active,
.history-state-segments button.active {
  border-color: var(--color-sidebar);
  background: var(--color-sidebar);
  color: var(--color-on-dark-accent);
}

.history-chips button.active {
  border-color: var(--level-color, var(--color-primary-border));
  background: var(--level-soft, var(--color-primary-soft));
  color: var(--level-color, var(--color-primary-hover));
}

.history-chips--type button.active {
  border-color: var(--color-primary-border);
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
}

.history-query {
  display: flex;
  min-width: 238px;
  margin-left: auto;
}

.history-query input {
  width: 210px;
  min-width: 0;
  border: 1px solid var(--color-input-border);
  border-right: 0;
  border-radius: var(--radius-control) 0 0 var(--radius-control);
  padding: 0 11px;
  outline: none;
  color: var(--color-ink);
  font-family: inherit;
  font-size: 12px;
}

.history-query input:focus {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.history-query button,
.history-custom > button {
  min-height: 32px;
  border: 0;
  border-radius: 0 var(--radius-control) var(--radius-control) 0;
  padding: 0 13px;
  background: var(--color-primary);
  color: var(--color-on-primary);
  cursor: pointer;
  font-size: 12px;
}

.history-query button:disabled,
.history-custom > button:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.history-custom {
  display: flex;
  align-items: end;
  gap: 8px;
  padding-left: 72px;
}

.history-custom label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  color: var(--color-muted);
  font-size: 11px;
}

.history-custom input {
  min-height: 34px;
  border: 1px solid var(--color-input-border);
  border-radius: var(--radius-control);
  padding: 0 10px;
  color: var(--color-ink-secondary);
  font-family: var(--font-mono);
  font-size: 12px;
}

.history-custom > button {
  border-radius: var(--radius-control);
}

.history-custom small {
  align-self: center;
  color: var(--color-faint);
  font-size: 11px;
}

.history-filter-row--state {
  gap: 16px;
}

.history-state-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

.history-state-group > span {
  color: var(--color-muted);
  font-size: 13px;
  font-weight: 600;
}

.history-silenced {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--color-muted);
  cursor: pointer;
  font-size: 12px;
  white-space: nowrap;
}

.history-silenced input {
  width: 16px;
  height: 16px;
  margin: 0;
  accent-color: var(--color-primary);
}

.history-toolbar-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-left: auto;
}

.history-toolbar-actions > span {
  color: var(--color-muted);
  font-size: 13px;
  white-space: nowrap;
}

.history-toolbar-actions b {
  color: var(--color-primary);
  font-family: var(--font-mono);
}

.history-error {
  flex: none;
  margin: 0;
  padding: 8px 24px;
  border-bottom: 1px solid var(--color-danger-soft-border);
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 12px;
}

.history-table {
  display: flex;
  min-height: 0;
  flex: 1;
  flex-direction: column;
  overflow: hidden;
  background: var(--color-surface);
}

.history-grid {
  display: grid;
  grid-template-columns: 70px 158px minmax(190px, 1fr) 168px 92px 78px 78px;
  align-items: center;
  gap: 10px;
}

.history-grid--head {
  position: sticky;
  z-index: 1;
  top: 0;
  flex: none;
  border-bottom: 1px solid var(--color-border);
  padding: 11px 24px;
  background: var(--color-surface-muted);
  color: var(--color-recovered);
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}

.history-grid--head button {
  border: 0;
  padding: 0;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font: inherit;
  text-align: left;
}

.history-grid--head button span {
  color: var(--color-faint);
}

.history-table__body {
  min-height: 0;
  flex: 1;
  overflow-y: auto;
}

.history-row {
  position: relative;
  min-height: 61px;
  border-bottom: 1px solid var(--color-divider);
  padding: 12px 24px;
}

.history-row--silenced {
  background: var(--color-surface-subtle);
  color: var(--color-recovered);
  filter: saturate(0.45);
}

.history-level-tag {
  border-radius: var(--radius-tag);
  padding: 3px 0;
  background: var(--level-soft);
  color: var(--level-color);
  font-size: 11px;
  font-weight: 700;
  text-align: center;
}

.history-row time {
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 12px;
}

.history-type-mobile,
.history-copy small.history-copy__mobile {
  display: none;
}

.history-copy {
  min-width: 0;
}

.history-copy strong,
.history-copy small {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.history-copy strong {
  font-size: 14px;
  font-weight: 600;
}

.history-copy small {
  margin-top: 2px;
  color: var(--color-faint);
  font-size: 12px;
}

.history-location,
.history-snapshot {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.history-location {
  color: var(--color-muted);
  font-size: 12px;
}

.history-snapshot {
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 700;
}

.history-recovery,
.history-ack {
  font-size: 12px;
  font-weight: 600;
}

.history-recovery {
  color: var(--color-value-warning);
}

.history-recovery.recovered {
  color: var(--color-recovered);
}

.history-ack {
  color: var(--color-muted);
  font-weight: 400;
}

.history-ack.acked {
  color: var(--color-primary-hover);
}

.history-silenced-tag {
  display: none;
}

.history-empty {
  display: flex;
  min-height: 240px;
  align-items: center;
  justify-content: center;
  color: var(--color-disabled);
  font-size: 14px;
}

.history-pagination {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  border-top: 1px solid var(--color-border);
  padding: 10px 24px;
  background: var(--color-surface);
}

.history-pagination > span {
  margin-right: auto;
  color: var(--color-faint);
  font-size: 12px;
}

.history-pagination b {
  color: var(--color-ink-secondary);
  font-family: var(--font-mono);
}

.history-pagination button {
  min-width: 34px;
  min-height: 32px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  padding: 0 10px;
  background: var(--color-surface);
  color: var(--color-muted);
  cursor: pointer;
  font-size: 13px;
}

.history-pagination button:disabled {
  cursor: not-allowed;
  color: var(--color-disabled);
}

.history-pagination button.active {
  border-color: var(--color-sidebar);
  background: var(--color-sidebar);
  color: var(--color-on-primary);
}

@media (max-width: 639px) {
  .history-view {
    min-width: 0;
    height: auto;
    min-height: 100%;
    overflow-x: hidden;
    background: var(--color-canvas);
  }

  .history-toolbar {
    gap: 10px;
    padding: 12px 14px;
  }

  .history-filter-row {
    align-items: flex-start;
    flex-direction: column;
    gap: 6px;
  }

  /* 移动端筛芯片自明，隐藏组内小标题（原型无标签）以保首屏密度 */
  .history-filter-label,
  .history-state-group > span {
    display: none;
  }

  .history-segments,
  .history-chips {
    width: 100%;
    overflow-x: auto;
    padding-bottom: 2px;
    scrollbar-width: none;
  }

  .history-segments::-webkit-scrollbar,
  .history-chips::-webkit-scrollbar {
    display: none;
  }

  .history-segments button,
  .history-chips button,
  .history-state-segments button {
    min-height: 44px;
  }

  .history-query {
    width: 100%;
    min-width: 0;
    margin-left: 0;
  }

  .history-query input {
    width: auto;
    flex: 1;
  }

  .history-query button {
    min-height: 44px;
  }

  .history-custom {
    align-items: stretch;
    flex-direction: column;
    gap: 7px;
    padding-left: 0;
  }

  .history-custom > span {
    display: none;
  }

  .history-custom input,
  .history-custom > button {
    min-height: 44px;
  }

  .history-custom small {
    align-self: flex-start;
  }

  .history-filter-row--state {
    gap: 9px;
  }

  .history-state-group {
    width: 100%;
    justify-content: space-between;
  }

  .history-state-segments {
    overflow-x: auto;
  }

  .history-silenced {
    min-height: 44px;
  }

  .history-toolbar-actions {
    width: 100%;
    margin-left: 0;
  }

  .history-toolbar-actions > span {
    margin-right: auto;
  }

  .history-export {
    display: none;
  }

  .history-table {
    flex: none;
    overflow: visible;
    padding: 12px 14px 0;
    background: transparent;
  }

  .history-grid--head {
    display: none;
  }

  .history-table__body {
    display: flex;
    overflow: visible;
    flex-direction: column;
    gap: 10px;
  }

  .history-row {
    display: grid;
    min-height: 0;
    grid-template-columns: auto minmax(0, 1fr) auto;
    gap: 7px 8px;
    border: 1px solid var(--color-border);
    border-left: 3px solid var(--level-color);
    border-radius: var(--radius-panel);
    padding: 13px 14px;
    background: var(--color-surface);
    box-shadow: var(--shadow-card);
  }

  .history-row--silenced {
    background: var(--color-surface-subtle);
  }

  .history-level-tag {
    grid-area: 1 / 1;
    min-width: 48px;
    padding-inline: 8px;
  }

  .history-type-mobile {
    display: block;
    grid-area: 1 / 2;
    align-self: center;
    overflow: hidden;
    color: var(--color-faint);
    font-size: 12px;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .history-row time {
    grid-area: 1 / 3;
    align-self: center;
    color: var(--color-faint);
    font-size: 11px;
  }

  .history-copy {
    grid-area: 2 / 1 / 2 / 4;
  }

  .history-copy strong {
    font-size: 15px;
  }

  .history-copy small.history-copy__desktop {
    display: none;
  }

  .history-copy small.history-copy__mobile {
    display: block;
  }

  .history-location {
    display: none;
  }

  .history-snapshot {
    grid-area: 3 / 1;
    align-self: center;
    color: var(--color-ink-secondary);
  }

  .history-recovery {
    grid-area: 3 / 2;
    align-self: center;
    justify-self: end;
  }

  .history-ack {
    grid-area: 3 / 3;
    align-self: center;
  }

  .history-silenced-tag {
    display: block;
    grid-area: 1 / 2;
    align-self: center;
    justify-self: end;
    color: var(--color-faint);
    font-size: 11px;
  }

  .history-pagination {
    flex-wrap: wrap;
    justify-content: center;
    border-top: 0;
    padding: 14px 14px 24px;
    background: var(--color-canvas);
  }

  .history-pagination > span {
    width: 100%;
    margin: 0;
    text-align: center;
  }

  .history-pagination__number {
    display: none;
  }


  .history-pagination button {
    min-width: 44px;
    min-height: 44px;
  }
}
</style>
