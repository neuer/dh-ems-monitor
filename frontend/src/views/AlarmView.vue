<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from "vue";

import FilterChip from "../components/base/FilterChip.vue";
import UiButton from "../components/base/UiButton.vue";
import UiModal from "../components/base/UiModal.vue";
import { useAlarmStore } from "../stores/alarms.js";
import { useAuthStore } from "../stores/auth.js";

defineOptions({ name: "AlarmView" });

const LEVELS = [
  { value: 1, name: "紧急", color: "var(--level-1)" },
  { value: 2, name: "严重", color: "var(--level-2)" },
  { value: 3, name: "重要", color: "var(--level-3)" },
  { value: 4, name: "次要", color: "var(--level-4)" },
  { value: 5, name: "提示", color: "var(--level-5)" },
];
const STATUS_FILTERS = [
  { value: null, key: "all", name: "全部" },
  { value: false, key: "unacked", name: "未确认" },
  { value: true, key: "acked", name: "已确认" },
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
};
const TIMELINE_NAMES = {
  occur: "告警产生",
  dedup: "重复告警",
  notify: "通知发送",
  remind: "告警提醒",
  ems_accept: "EMS 受理 · 参考",
  ems_confirm: "EMS 确认 · 参考",
  ack: "平台确认",
  recover: "告警恢复",
  close: "人工关闭",
  webhook: "Webhook 通知",
};

const store = useAlarmStore();
const auth = useAuthStore();
const selectedGuids = ref([]);
const actionGuid = ref(null);
const ackModalOpen = ref(false);
const pendingGuids = ref([]);
const ackNote = ref("");
const feedback = ref("");
const silenceModalOpen = ref(false);
const silenceAlarm = ref(null);
const silenceDuration = ref(120);
const silenceReason = ref("");
const silenceError = ref("");

const SILENCE_DURATIONS = [
  { value: 30, name: "30 分钟" },
  { value: 120, name: "2 小时" },
  { value: 480, name: "8 小时" },
  { value: 1440, name: "24 小时" },
];

const isAdmin = computed(() => auth.user?.role === "admin");
const allPageSelected = computed(() =>
  store.items.length > 0 &&
  store.items.every((alarm) => selectedGuids.value.includes(alarm.guid)),
);
const selectedCount = computed(() => selectedGuids.value.length);
const detailAlarm = computed(() => store.detail || store.selectedAlarm);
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
  void store.start();
  document.addEventListener("click", closeActionMenu);
});
onBeforeUnmount(() => {
  store.stop();
  document.removeEventListener("click", closeActionMenu);
});

watch(
  () => store.items.map((alarm) => alarm.guid),
  (visibleGuids) => {
    selectedGuids.value = selectedGuids.value.filter(
      (guid) => visibleGuids.includes(guid),
    );
  },
);

function levelMeta(level) {
  return LEVELS.find((item) => item.value === level) || LEVELS[4];
}

function levelActive(level) {
  return level === null
    ? store.levels.length === 0
    : store.levels.includes(level);
}

function statusActive(value) {
  return store.acked === value;
}

function selectLevel(level) {
  selectedGuids.value = [];
  void store.setLevel(level);
}

function selectStatus(value) {
  selectedGuids.value = [];
  void store.setStatus(value);
}

function sortMark(key) {
  if (store.sort !== key) return "↕";
  return store.order === "asc" ? "↑" : "↓";
}

function togglePageSelection() {
  if (allPageSelected.value) {
    selectedGuids.value = [];
    return;
  }
  selectedGuids.value = store.items.map((alarm) => alarm.guid);
}

function toggleSelection(guid) {
  const selected = new Set(selectedGuids.value);
  if (selected.has(guid)) selected.delete(guid);
  else selected.add(guid);
  selectedGuids.value = [...selected];
}

function openAlarm(alarm) {
  void store.selectAlarm(alarm.guid);
}

function toggleActionMenu(guid) {
  actionGuid.value = actionGuid.value === guid ? null : guid;
}

function closeActionMenu() {
  actionGuid.value = null;
}

function openAckModal(guids) {
  pendingGuids.value = [...guids];
  ackNote.value = "";
  feedback.value = "";
  actionGuid.value = null;
  ackModalOpen.value = true;
}

async function submitAck() {
  try {
    const count = await store.acknowledge(
      pendingGuids.value,
      ackNote.value,
    );
    feedback.value = store.actionError || (
      count
        ? `已确认 ${count} 条告警`
        : "所选告警已确认，无需重复处理"
    );
    selectedGuids.value = [];
    ackModalOpen.value = false;
  } catch {
    feedback.value = store.actionError;
  }
}

function canQuickSilence(alarm) {
  return alarm?.resource_kind === "point" && !alarm.silenced;
}

function openSilenceModal(alarm) {
  actionGuid.value = null;
  feedback.value = "";
  silenceError.value = "";
  silenceAlarm.value = alarm;
  silenceDuration.value = 120;
  silenceReason.value = "";
  silenceModalOpen.value = true;
}

async function submitSilence() {
  if (silenceReason.value.trim().length < 2) {
    silenceError.value = "必填原因至少 2 个字符";
    return;
  }
  try {
    const result = await store.quickSilence(
      silenceAlarm.value.resource_id,
      silenceDuration.value,
      silenceReason.value,
    );
    const affected = result.affected_alarm_count;
    feedback.value = store.actionError ||
      `已静默 ${affected} 条当前告警，后续同测点告警将在窗口内抑制通知`;
    silenceModalOpen.value = false;
  } catch {
    silenceError.value = store.actionError;
  }
}

function eventTypeName(eventType) {
  if (eventType === null) return "类型未知";
  return EVENT_TYPES[eventType] || `类型 ${eventType}`;
}

function deviceName(alarm) {
  return alarm.event_source?.split("/").filter(Boolean).at(-1) ||
    alarm.resource_id;
}

function alarmContent(alarm) {
  return alarm.content || "未命名告警";
}

function statusName(alarm) {
  if (alarm.silenced) return "已静默";
  return alarm.acked ? "已确认" : "未确认";
}

function formatTime(value, compact = false) {
  if (!value) return "—";
  const options = compact
    ? {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }
    : {
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      };
  return new Intl.DateTimeFormat("zh-CN", {
    ...options,
    timeZone: "Asia/Shanghai",
  }).format(new Date(value));
}
</script>

<template>
  <div class="alarm-workspace">
    <main class="alarm-main">
      <section
        class="alarm-level-filters"
        data-testid="alarm-level-filters"
        aria-label="按告警级别筛选"
      >
        <button
          type="button"
          class="level-filter"
          :class="{ 'level-filter--active': levelActive(null) }"
          @click="selectLevel(null)"
        >
          全部
          <span>{{ store.counts.status.all }}</span>
        </button>
        <button
          v-for="level in LEVELS"
          :key="level.value"
          type="button"
          class="level-filter"
          :class="{ 'level-filter--active': levelActive(level.value) }"
          :style="{ '--level-color': level.color }"
          @click="selectLevel(level.value)"
        >
          <i aria-hidden="true" />
          {{ level.name }}
          <span>{{ store.counts.level[level.value] }}</span>
        </button>
      </section>

      <section
        class="alarm-status-toolbar"
        data-testid="alarm-status-filters"
        aria-label="按处理状态筛选"
      >
        <span class="alarm-status-toolbar__label">处理状态</span>
        <FilterChip
          v-for="status in STATUS_FILTERS"
          :key="status.key"
          compact
          :active="statusActive(status.value)"
          :count="store.counts.status[status.key]"
          @click="selectStatus(status.value)"
        >
          {{ status.name }}
        </FilterChip>
        <span class="alarm-status-toolbar__spacer" />
        <span v-if="selectedCount" class="selected-summary">
          已选 {{ selectedCount }} 条
        </span>
        <UiButton
          v-if="isAdmin"
          data-testid="alarm-batch-ack"
          size="small"
          variant="primary"
          :disabled="selectedCount === 0"
          @click="openAckModal(selectedGuids)"
        >
          批量确认
        </UiButton>
      </section>

      <p
        v-if="feedback || store.actionError"
        class="alarm-feedback"
        role="status"
      >
        {{ feedback || store.actionError }}
      </p>

      <section
        class="alarm-table"
        data-testid="alarm-table"
        aria-label="活动告警列表"
      >
        <div
          class="alarm-grid alarm-grid--head"
          :class="{ 'alarm-grid--admin': isAdmin }"
          role="row"
        >
          <span v-if="isAdmin" class="alarm-select-cell">
            <input
              type="checkbox"
              aria-label="选择本页全部告警"
              :checked="allPageSelected"
              @change="togglePageSelection"
            >
          </span>
          <button type="button" @click="store.setSort('level')">
            级别 <span>{{ sortMark("level") }}</span>
          </button>
          <button type="button" @click="store.setSort('time')">
            时间 <span>{{ sortMark("time") }}</span>
          </button>
          <span>告警内容 / 设备</span>
          <span>触发值</span>
          <button type="button" @click="store.setSort('status')">
            状态 <span>{{ sortMark("status") }}</span>
          </button>
          <span v-if="isAdmin" class="sr-only">操作</span>
        </div>

        <div class="alarm-table__body">
          <div v-if="store.loading && !store.items.length" class="alarm-empty">
            正在加载活动告警…
          </div>
          <div v-else-if="store.error && !store.items.length" class="alarm-empty">
            {{ store.error }}
            <UiButton size="small" @click="store.load()">重新加载</UiButton>
          </div>
          <div v-else-if="!store.items.length" class="alarm-empty">
            当前筛选下没有活动告警
          </div>
          <div
            v-for="alarm in store.items"
            v-else
            :key="alarm.guid"
            class="alarm-grid alarm-row"
            :class="{
              'alarm-grid--admin': isAdmin,
              'alarm-row--selected': alarm.guid === store.selectedGuid,
              'alarm-row--silenced': alarm.silenced,
            }"
            :style="{ '--level-color': levelMeta(alarm.level).color }"
            :data-alarm-guid="alarm.guid"
            :role="isAdmin ? 'group' : 'button'"
            tabindex="0"
            @click="openAlarm(alarm)"
            @keydown.enter="openAlarm(alarm)"
            @keydown.space.prevent="openAlarm(alarm)"
          >
            <span v-if="isAdmin" class="alarm-select-cell" @click.stop>
              <input
                type="checkbox"
                :aria-label="`选择告警 ${alarmContent(alarm)}`"
                :checked="selectedGuids.includes(alarm.guid)"
                @change="toggleSelection(alarm.guid)"
              >
            </span>
            <span
              class="alarm-level-tag"
              :style="{
                color: levelMeta(alarm.level).color,
                background: `var(--level-${alarm.level}-soft)`,
              }"
            >
              {{ levelMeta(alarm.level).name }}
            </span>
            <time :datetime="alarm.last_occur_at || alarm.event_time">
              {{ formatTime(alarm.last_occur_at || alarm.event_time, true) }}
            </time>
            <span class="alarm-copy">
              <strong>{{ alarmContent(alarm) }}</strong>
              <small>
                {{ deviceName(alarm) }} · {{ eventTypeName(alarm.event_type) }}
                <template v-if="alarm.dedup_count > 1">
                  · 重复 {{ alarm.dedup_count }} 次
                </template>
              </small>
            </span>
            <span class="alarm-snapshot">{{ alarm.snapshot || "—" }}</span>
            <span
              class="alarm-status"
              :class="{
                'alarm-status--acked': alarm.acked && !alarm.silenced,
                'alarm-status--silenced': alarm.silenced,
              }"
            >
              {{ statusName(alarm) }}
            </span>
            <span v-if="isAdmin" class="alarm-actions" @click.stop>
              <button
                type="button"
                data-testid="alarm-row-actions"
                class="alarm-actions__trigger"
                :aria-expanded="actionGuid === alarm.guid"
                :aria-label="`处理 ${alarmContent(alarm)}`"
                @click.stop="toggleActionMenu(alarm.guid)"
              >
                ⋮
              </button>
              <span
                v-if="actionGuid === alarm.guid"
                class="alarm-actions__menu"
                role="menu"
                @click.stop
              >
                <button
                  type="button"
                  role="menuitem"
                  :disabled="alarm.acked"
                  @click="openAckModal([alarm.guid])"
                >
                  {{ alarm.acked ? "已确认" : "确认告警" }}
                </button>
                <button
                  type="button"
                  role="menuitem"
                  data-testid="quick-silence"
                  :disabled="!canQuickSilence(alarm)"
                  :title="
                    alarm.resource_kind !== 'point'
                      ? '快速静默仅支持测点告警'
                      : alarm.silenced
                        ? '该告警已静默'
                        : undefined
                  "
                  @click="openSilenceModal(alarm)"
                >
                  快速静默
                  <small>
                    {{
                      alarm.resource_kind !== "point"
                        ? "仅支持测点告警"
                        : alarm.silenced
                          ? "该告警已静默"
                          : "30 分钟至 24 小时"
                    }}
                  </small>
                </button>
              </span>
            </span>
          </div>
        </div>
      </section>

      <nav class="alarm-pagination" aria-label="活动告警分页">
        <span>
          第 <b>{{ store.page }}</b> / {{ store.pageCount }} 页
          · 共 {{ store.total }} 条
        </span>
        <button
          type="button"
          :disabled="store.page <= 1"
          @click="store.goToPage(store.page - 1)"
        >
          上一页
        </button>
        <button
          v-for="page in pageButtons"
          :key="page"
          type="button"
          :class="{ 'alarm-pagination__page--active': page === store.page }"
          :aria-current="page === store.page ? 'page' : undefined"
          @click="store.goToPage(page)"
        >
          {{ page }}
        </button>
        <button
          type="button"
          :disabled="store.page >= store.pageCount"
          @click="store.goToPage(store.page + 1)"
        >
          下一页
        </button>
      </nav>
    </main>

    <aside class="alarm-detail" data-testid="alarm-detail">
      <div v-if="!detailAlarm" class="alarm-detail__empty">
        <svg
          class="alarm-detail__bell"
          aria-hidden="true"
          viewBox="0 0 20 20"
          fill="none"
          stroke="currentColor"
          stroke-width="1.4"
        >
          <path d="M10 2.5v2M4 9a6 6 0 0 1 12 0c0 5 1.5 6 1.5 6h-15S4 14 4 9Z" />
          <path d="M8 17a2 2 0 0 0 4 0" />
        </svg>
        <p>选择左侧告警查看详情与处理</p>
      </div>
      <div v-else class="alarm-detail__content">
        <header class="alarm-detail__heading">
          <span
            class="alarm-level-tag"
            :style="{
              color: levelMeta(detailAlarm.level).color,
              background: `var(--level-${detailAlarm.level}-soft)`,
            }"
          >
            {{ levelMeta(detailAlarm.level).name }}告警
          </span>
          <span>{{ eventTypeName(detailAlarm.event_type) }}</span>
          <button
            type="button"
            aria-label="关闭详情"
            @click="store.clearSelection()"
          >
            ×
          </button>
        </header>
        <h2>{{ alarmContent(detailAlarm) }}</h2>
        <p class="alarm-detail__source">
          {{ deviceName(detailAlarm) }} · {{ detailAlarm.event_source || "来源未知" }}
        </p>

        <dl class="alarm-detail__facts">
          <div>
            <dt>触发值</dt>
            <dd class="alarm-detail__value">{{ detailAlarm.snapshot || "—" }}</dd>
          </div>
          <div>
            <dt>产生时间</dt>
            <dd>{{ formatTime(detailAlarm.event_time) }}</dd>
          </div>
          <div>
            <dt>告警路径</dt>
            <dd>{{ detailAlarm.event_location || "—" }}</dd>
          </div>
          <div>
            <dt>资源 ID</dt>
            <dd>{{ detailAlarm.resource_id }}</dd>
          </div>
        </dl>

        <h3>处理生命周期</h3>
        <div v-if="store.detailLoading" class="alarm-detail__loading">
          正在读取时间线…
        </div>
        <ol v-else class="alarm-timeline">
          <li
            v-for="(entry, index) in store.detail?.timeline || []"
            :key="`${entry.ts}-${entry.kind}-${index}`"
          >
            <span class="alarm-timeline__mark">✓</span>
            <span>
              <strong>{{ TIMELINE_NAMES[entry.kind] }}</strong>
              <small>{{ entry.detail }}</small>
              <time :datetime="entry.ts">{{ formatTime(entry.ts) }}</time>
            </span>
          </li>
          <li v-if="store.detail && !store.detail.timeline.length">
            <span class="alarm-timeline__mark">✓</span>
            <span>
              <strong>告警产生</strong>
              <small>生命周期明细暂未记录</small>
              <time :datetime="store.detail.event_time">
                {{ formatTime(store.detail.event_time) }}
              </time>
            </span>
          </li>
        </ol>

        <div v-if="isAdmin" class="alarm-detail__actions">
          <UiButton
            v-if="!detailAlarm.acked"
            variant="primary"
            block
            @click="openAckModal([detailAlarm.guid])"
          >
            确认告警
          </UiButton>
          <button
            type="button"
            class="alarm-detail__silence"
            :disabled="!canQuickSilence(detailAlarm)"
            :title="
              detailAlarm.resource_kind !== 'point'
                ? '快速静默仅支持测点告警'
                : detailAlarm.silenced
                  ? '该告警已静默'
                  : undefined
            "
            @click="openSilenceModal(detailAlarm)"
          >
            {{ detailAlarm.silenced ? "该告警已静默" : "快速静默" }}
          </button>
        </div>
      </div>
    </aside>

    <UiModal
      :open="ackModalOpen"
      title="确认告警"
      :description="`将确认 ${pendingGuids.length} 条平台本地告警，操作会写入审计日志。`"
      :dismissible="!store.mutating"
      @close="ackModalOpen = false"
    >
      <label class="ack-note">
        <span>处理备注（选填）</span>
        <textarea
          v-model="ackNote"
          rows="4"
          maxlength="4096"
          placeholder="填写现场检查或处置说明"
        />
        <small>{{ ackNote.length }} / 4096</small>
      </label>
      <template #footer>
        <UiButton
          :disabled="store.mutating"
          @click="ackModalOpen = false"
        >
          取消
        </UiButton>
        <UiButton
          variant="primary"
          :loading="store.mutating"
          @click="submitAck"
        >
          确认
        </UiButton>
      </template>
    </UiModal>

    <UiModal
      :open="silenceModalOpen"
      title="快速静默"
      :description="
        silenceAlarm
          ? `仅静默测点“${deviceName(silenceAlarm)}”的平台本地告警与通知。`
          : ''
      "
      :dismissible="!store.mutating"
      @close="silenceModalOpen = false"
    >
      <form class="quick-silence-form" @submit.prevent="submitSilence">
        <fieldset>
          <legend>静默时长</legend>
          <div class="quick-silence-options">
            <label
              v-for="duration in SILENCE_DURATIONS"
              :key="duration.value"
            >
              <input
                v-model="silenceDuration"
                type="radio"
                :value="duration.value"
              >
              <span>{{ duration.name }}</span>
            </label>
          </div>
        </fieldset>
        <label class="ack-note">
          <span>必填原因</span>
          <textarea
            v-model="silenceReason"
            rows="4"
            minlength="2"
            maxlength="512"
            required
            placeholder="填写检修、施工或其他静默原因"
          />
          <small>{{ silenceReason.length }} / 512</small>
        </label>
        <p class="quick-silence-help">
          生效后当前告警会变灰；窗口结束后，新告警恢复正常通知。
        </p>
        <p v-if="silenceError" class="quick-silence-error" role="alert">
          {{ silenceError }}
        </p>
      </form>
      <template #footer>
        <UiButton
          :disabled="store.mutating"
          @click="silenceModalOpen = false"
        >
          取消
        </UiButton>
        <UiButton
          variant="primary"
          :loading="store.mutating"
          @click="submitSilence"
        >
          确认静默
        </UiButton>
      </template>
    </UiModal>
  </div>
</template>

<style scoped>
.alarm-workspace {
  display: flex;
  height: 100%;
  min-height: 0;
  min-width: 900px;
  animation: dv-fade 300ms ease;
}

.alarm-main {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  gap: 14px;
  padding: 20px 22px;
}

.alarm-level-filters,
.alarm-status-toolbar {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.level-filter {
  display: inline-flex;
  min-height: 34px;
  align-items: center;
  gap: 7px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  padding: 0 13px;
  background: var(--color-surface);
  color: var(--color-muted);
  cursor: pointer;
  font-size: 13px;
}

.level-filter:hover {
  border-color: #c7cfda;
}

.level-filter--active {
  border-color: #7ed4c9;
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
}

.level-filter i {
  width: 3px;
  height: 15px;
  border-radius: 2px;
  background: var(--level-color);
}

.level-filter span,
.selected-summary {
  font-family: var(--font-mono);
  font-size: 11px;
  opacity: 0.8;
}

.alarm-status-toolbar__label {
  margin-right: 2px;
  color: var(--color-faint);
  font-size: 12px;
}

.alarm-status-toolbar__spacer {
  flex: 1;
}

.alarm-feedback {
  margin: -4px 0;
  color: var(--color-primary-hover);
  font-size: 12px;
}

.alarm-table {
  display: flex;
  min-height: 0;
  flex: 1;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.alarm-grid {
  display: grid;
  grid-template-columns: 72px 88px minmax(200px, 1fr) 96px 84px;
  align-items: center;
  gap: 10px;
}

.alarm-grid--admin {
  grid-template-columns: 28px 72px 88px minmax(200px, 1fr) 96px 84px 34px;
}

.alarm-grid--head {
  flex: none;
  padding: 12px 18px;
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface-muted);
  color: #8a94a3;
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}

.alarm-grid--head button {
  border: 0;
  padding: 0;
  background: transparent;
  color: inherit;
  cursor: pointer;
  font: inherit;
  text-align: left;
}

.alarm-grid--head button span {
  color: var(--color-faint);
}

.alarm-select-cell {
  display: flex;
  align-items: center;
  justify-content: center;
}

.alarm-select-cell input {
  width: 16px;
  height: 16px;
  margin: 0;
  accent-color: var(--color-primary);
  cursor: pointer;
}

.alarm-table__body {
  min-height: 0;
  flex: 1;
  overflow-y: auto;
}

.alarm-row {
  position: relative;
  min-height: 61px;
  padding: 13px 18px;
  border-bottom: 1px solid var(--color-divider);
  cursor: pointer;
  transition: background 120ms ease;
}

.alarm-row::before {
  position: absolute;
  width: 3px;
  border-radius: 0 2px 2px 0;
  background: var(--level-color);
  content: "";
  inset: 8px auto 8px 0;
}

.alarm-row:hover,
.alarm-row--selected {
  background: #f2fbfa;
}

.alarm-row--silenced {
  background: #f3f5f8;
  color: #8a94a3;
  filter: saturate(0.42);
}

.alarm-row--silenced:hover,
.alarm-row--silenced.alarm-row--selected {
  background: #eceff3;
}

.alarm-level-tag,
.alarm-status {
  border-radius: var(--radius-tag);
  padding: 3px 0;
  font-size: 11px;
  font-weight: 700;
  text-align: center;
}

.alarm-row time {
  color: #8a94a3;
  font-family: var(--font-mono);
  font-size: 12px;
}

.alarm-copy {
  min-width: 0;
}

.alarm-copy strong,
.alarm-copy small {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.alarm-copy strong {
  font-size: 14px;
}

.alarm-copy small {
  margin-top: 2px;
  color: var(--color-faint);
  font-size: 12px;
}

.alarm-snapshot {
  overflow: hidden;
  color: var(--color-ink);
  font-family: var(--font-mono);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.alarm-status {
  border-radius: var(--radius-pill);
  background: var(--level-1-soft);
  color: var(--color-danger);
  font-weight: 600;
}

.alarm-status--acked {
  background: rgba(15, 157, 143, 0.12);
  color: var(--color-primary);
}

.alarm-status--silenced {
  background: rgba(138, 148, 163, 0.14);
  color: #7b8491;
}

.alarm-actions {
  position: relative;
}

.alarm-actions__trigger {
  width: 34px;
  height: 34px;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--color-muted);
  cursor: pointer;
  font-size: 22px;
  line-height: 1;
}

.alarm-actions__trigger:hover {
  background: var(--color-surface-subtle);
}

.alarm-actions__menu {
  position: absolute;
  z-index: 4;
  top: 38px;
  right: 0;
  display: flex;
  width: 186px;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--color-border);
  border-radius: 10px;
  background: var(--color-surface);
  box-shadow: 0 10px 28px rgba(20, 32, 50, 0.18);
}

.alarm-actions__menu button {
  display: flex;
  min-height: 40px;
  flex-direction: column;
  justify-content: center;
  border: 0;
  padding: 8px 12px;
  background: transparent;
  cursor: pointer;
  font-size: 12px;
  text-align: left;
}

.alarm-actions__menu button:hover:not(:disabled) {
  background: var(--color-surface-muted);
}

.alarm-actions__menu button:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.alarm-actions__menu small {
  color: var(--color-faint);
  font-size: 10px;
}

.alarm-empty {
  display: flex;
  min-height: 220px;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--color-disabled);
}

.alarm-pagination {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
}

.alarm-pagination > span {
  margin-right: auto;
  color: var(--color-faint);
  font-size: 12px;
}

.alarm-pagination b {
  color: var(--color-ink-secondary);
  font-family: var(--font-mono);
}

.alarm-pagination button {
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

.alarm-pagination button:disabled {
  cursor: not-allowed;
  color: var(--color-disabled);
}

.alarm-pagination__page--active {
  border-color: var(--color-primary) !important;
  background: var(--color-primary) !important;
  color: #fff !important;
}

.alarm-detail {
  width: 360px;
  min-height: 0;
  flex: none;
  overflow-y: auto;
  border-left: 1px solid var(--color-border);
  background: var(--color-surface);
}

.alarm-detail__empty {
  display: flex;
  min-height: 400px;
  height: 100%;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 40px;
  color: var(--color-disabled);
  text-align: center;
}

.alarm-detail__bell {
  width: 46px;
  height: 46px;
}

.alarm-detail__content {
  padding: 22px;
  animation: dv-slide 250ms ease;
}

.alarm-detail__heading {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--color-faint);
  font-size: 12px;
}

.alarm-detail__heading .alarm-level-tag {
  padding-inline: 10px;
}

.alarm-detail__heading button {
  margin-left: auto;
  border: 0;
  background: transparent;
  color: var(--color-faint);
  cursor: pointer;
  font-size: 20px;
}

.alarm-detail h2 {
  margin: 8px 0 4px;
  font-size: 19px;
  line-height: 1.35;
}

.alarm-detail__source {
  margin: 0 0 18px;
  color: var(--color-muted);
  font-size: 13px;
}

.alarm-detail__facts {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px 14px;
  margin: 0 0 20px;
  padding: 16px;
  border-radius: var(--radius-panel);
  background: var(--color-surface-muted);
}

.alarm-detail__facts div {
  min-width: 0;
}

.alarm-detail__facts dt {
  color: var(--color-faint);
  font-size: 11px;
}

.alarm-detail__facts dd {
  margin: 3px 0 0;
  overflow-wrap: anywhere;
  color: var(--color-ink-secondary);
  font-family: var(--font-mono);
  font-size: 12px;
}

.alarm-detail__facts .alarm-detail__value {
  color: var(--color-danger);
  font-size: 18px;
  font-weight: 700;
}

.alarm-detail h3 {
  margin: 0 0 12px;
  color: var(--color-ink-secondary);
  font-size: 13px;
}

.alarm-detail__loading {
  padding: 18px 0;
  color: var(--color-faint);
  font-size: 12px;
}

.alarm-timeline {
  margin: 0 0 20px;
  padding: 0;
  list-style: none;
}

.alarm-timeline li {
  position: relative;
  display: flex;
  gap: 13px;
  padding-bottom: 18px;
}

.alarm-timeline li:not(:last-child)::before {
  position: absolute;
  top: 26px;
  bottom: 0;
  left: 12px;
  width: 2px;
  background: #cdeee8;
  content: "";
}

.alarm-timeline__mark {
  position: relative;
  z-index: 1;
  display: flex;
  width: 26px;
  height: 26px;
  flex: none;
  align-items: center;
  justify-content: center;
  border: 2px solid #7ed4c9;
  border-radius: 50%;
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-size: 12px;
}

.alarm-timeline strong,
.alarm-timeline small,
.alarm-timeline time {
  display: block;
}

.alarm-timeline strong {
  font-size: 14px;
}

.alarm-timeline small,
.alarm-timeline time {
  color: var(--color-faint);
  font-size: 11px;
}

.alarm-timeline time {
  margin-top: 2px;
  font-family: var(--font-mono);
}

.alarm-detail__actions {
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.alarm-detail__silence {
  min-height: 40px;
  border: 1px solid #a8ded8;
  border-radius: var(--radius-button);
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  cursor: pointer;
  font-size: 12px;
  font-weight: 600;
}

.alarm-detail__silence:disabled {
  border-color: #d4dae2;
  background: transparent;
  color: var(--color-faint);
  cursor: not-allowed;
}

.ack-note {
  display: flex;
  flex-direction: column;
  gap: 8px;
  color: var(--color-ink-secondary);
  font-size: 13px;
  font-weight: 600;
}

.ack-note textarea {
  width: 100%;
  resize: vertical;
  border: 1px solid #cdd6df;
  border-radius: var(--radius-control);
  padding: 10px 12px;
  outline: none;
  font-weight: 400;
  line-height: 1.5;
}

.ack-note textarea:focus {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px rgba(15, 157, 143, 0.14);
}

.ack-note small {
  align-self: flex-end;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-weight: 400;
}

.quick-silence-form,
.quick-silence-form fieldset {
  display: flex;
  flex-direction: column;
}

.quick-silence-form {
  gap: 18px;
}

.quick-silence-form fieldset {
  gap: 8px;
  margin: 0;
  border: 0;
  padding: 0;
}

.quick-silence-form legend {
  margin-bottom: 8px;
  color: var(--color-ink-secondary);
  font-size: 13px;
  font-weight: 600;
}

.quick-silence-options {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 7px;
}

.quick-silence-options input {
  position: absolute;
  opacity: 0;
}

.quick-silence-options span {
  display: flex;
  min-height: 42px;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  color: var(--color-muted);
  cursor: pointer;
  font-size: 12px;
}

.quick-silence-options input:checked + span {
  border-color: #7ed4c9;
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-weight: 700;
}

.quick-silence-help,
.quick-silence-error {
  margin: 0;
  font-size: 11px;
}

.quick-silence-help {
  color: var(--color-faint);
}

.quick-silence-error {
  color: var(--color-danger);
}

@media (max-width: 1100px) {
  .alarm-detail {
    width: 320px;
  }
}

@media (max-width: 639px) {
  .alarm-workspace {
    display: block;
    min-width: 0;
    height: auto;
    min-height: 100%;
    overflow-x: hidden;
  }

  .alarm-main {
    min-width: 0;
    gap: 11px;
    padding: 12px 14px 22px;
  }

  .alarm-level-filters,
  .alarm-status-toolbar {
    flex-wrap: nowrap;
    overflow-x: auto;
    padding-bottom: 2px;
    scrollbar-width: none;
  }

  .alarm-level-filters::-webkit-scrollbar,
  .alarm-status-toolbar::-webkit-scrollbar {
    display: none;
  }

  .level-filter {
    min-height: 44px;
    flex: none;
  }

  .alarm-status-toolbar__spacer {
    display: none;
  }

  .selected-summary {
    margin-left: auto;
    white-space: nowrap;
  }

  .alarm-table {
    min-height: auto;
    overflow: visible;
    border: 0;
    border-radius: 0;
    background: transparent;
    box-shadow: none;
  }

  .alarm-grid--head {
    display: none;
  }

  .alarm-table__body {
    display: flex;
    overflow: visible;
    flex-direction: column;
    gap: 10px;
  }

  .alarm-row,
  .alarm-row.alarm-grid--admin {
    display: grid;
    min-height: 0;
    grid-template-columns: auto minmax(0, 1fr) auto;
    gap: 7px 8px;
    border: 1px solid var(--color-border);
    border-left: 3px solid var(--level-color);
    border-radius: var(--radius-panel);
    padding: 13px 14px;
    background: var(--color-surface);
    box-shadow: 0 1px 2px rgba(20, 32, 50, 0.04);
  }

  .alarm-row::before {
    display: none;
  }

  .alarm-row--silenced {
    background: var(--color-surface-subtle);
  }

  .alarm-row .alarm-level-tag {
    grid-area: 1 / 1;
    min-width: 48px;
    padding-inline: 8px;
  }

  .alarm-row time {
    grid-area: 1 / 3;
    align-self: center;
  }

  .alarm-copy {
    grid-area: 2 / 1 / 2 / 4;
  }

  .alarm-copy strong {
    font-size: 15px;
  }

  .alarm-copy small {
    color: var(--color-muted);
  }

  .alarm-snapshot {
    grid-area: 3 / 1;
    align-self: center;
    color: var(--color-danger);
    font-size: 14px;
    font-weight: 700;
  }

  .alarm-status {
    grid-area: 3 / 3;
    min-width: 64px;
    padding-inline: 10px;
  }

  .alarm-row .alarm-select-cell {
    position: absolute;
    z-index: 1;
    top: 16px;
    left: 14px;
  }

  .alarm-row.alarm-grid--admin .alarm-level-tag {
    margin-left: 24px;
  }

  .alarm-row .alarm-actions {
    grid-area: 3 / 2;
    justify-self: end;
  }

  .alarm-actions__trigger {
    min-width: 44px;
    min-height: 44px;
    margin: -5px 0;
  }

  .alarm-pagination {
    flex-wrap: wrap;
    justify-content: center;
  }

  .alarm-pagination > span {
    width: 100%;
    margin: 0;
    text-align: center;
  }

  .alarm-pagination button {
    min-width: 44px;
    min-height: 44px;
  }

  .alarm-detail {
    display: none;
  }

  .quick-silence-options {
    grid-template-columns: 1fr 1fr;
  }
}
</style>
