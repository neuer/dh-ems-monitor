<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
} from "vue";

import UiButton from "../components/base/UiButton.vue";
import UiModal from "../components/base/UiModal.vue";
import { silenceRuleDraft } from "../api/silences.js";
import { useAuthStore } from "../stores/auth.js";
import { useSilenceStore } from "../stores/silences.js";
import { LEVEL_META } from "../utils/alarmMeta.js";
import {
  shanghaiInputToIso,
  toShanghaiInput,
} from "../utils/time.js";

defineOptions({ name: "SilenceView" });

const STATE_FILTERS = [
  { value: "active", name: "当前有效" },
  { value: "expired", name: "已过期" },
  { value: "all", name: "全部规则" },
];
const SCOPE_TYPES = [
  { value: "space", name: "空间" },
  { value: "device", name: "设备" },
  { value: "point", name: "测点" },
];
const WINDOW_TYPES = [
  { value: "once", name: "一次性" },
  { value: "daily", name: "每日" },
  { value: "weekly", name: "每周" },
];
const LEVELS = LEVEL_META;
const WEEKDAYS = [
  { value: 1, name: "一" },
  { value: 2, name: "二" },
  { value: 3, name: "三" },
  { value: 4, name: "四" },
  { value: 5, name: "五" },
  { value: 6, name: "六" },
  { value: 7, name: "日" },
];

const store = useSilenceStore();
const auth = useAuthStore();
const editorOpen = ref(false);
const editingId = ref(null);
const scopeQuery = ref("");
const scopeError = ref("");
const feedback = ref("");
// 反馈条色调：success 成功 / warning 部分失败 / error 失败
const feedbackTone = ref("success");
const editorError = ref("");
// 待确认的删除目标：非空时打开 UiModal 确认弹层（替代原生 confirm）
const pendingRemove = ref(null);
const draft = reactive(emptyDraft());
let scopeTimer = null;

const isAdmin = computed(() => auth.user?.role === "admin");
const editorTitle = computed(() =>
  editingId.value === null ? "新增静默规则" : "编辑静默规则",
);

onMounted(() => {
  void store.start();
});
onBeforeUnmount(() => {
  window.clearTimeout(scopeTimer);
  store.stop();
});

function emptyDraft() {
  const now = Date.now();
  return {
    scope_type: "point",
    scope_id: "",
    include_children: false,
    window_type: "once",
    once_start: toShanghaiInput(now),
    once_end: toShanghaiInput(now + 2 * 60 * 60 * 1_000),
    daily_start: "09:00",
    daily_end: "18:00",
    weekdays: [1, 2, 3, 4, 5],
    levels: [],
    reason: "",
    enabled: true,
  };
}

function replaceDraft(next) {
  Object.assign(draft, emptyDraft(), next);
}

function openCreate() {
  editingId.value = null;
  scopeQuery.value = "";
  scopeError.value = "";
  editorError.value = "";
  replaceDraft(emptyDraft());
  editorOpen.value = true;
  void runScopeSearch();
}

function openEdit(rule) {
  const stored = silenceRuleDraft(rule);
  editingId.value = rule.id;
  scopeQuery.value = rule.scope_name;
  scopeError.value = "";
  editorError.value = "";
  const now = Date.now();
  // stored 里是 ISO 字符串，toShanghaiInput 只接受时间戳/Date；
  // Date.parse 失败（含 null）时回退到当前时间的默认窗口。
  const onceStart = Date.parse(stored.once_start);
  const onceEnd = Date.parse(stored.once_end);
  replaceDraft({
    ...stored,
    once_start: toShanghaiInput(
      Number.isFinite(onceStart) ? onceStart : now,
    ),
    once_end: toShanghaiInput(
      Number.isFinite(onceEnd) ? onceEnd : now + 2 * 60 * 60 * 1_000,
    ),
    daily_start: stored.daily_start || "09:00",
    daily_end: stored.daily_end || "18:00",
    weekdays: stored.weekdays || [1, 2, 3, 4, 5],
  });
  editorOpen.value = true;
  store.scopeOptions = [{ id: rule.scope_id, name: rule.scope_name }];
}

function selectScope(option) {
  draft.scope_id = option.id;
  scopeQuery.value = option.name;
  scopeError.value = "";
}

function changeScopeType() {
  if (draft.scope_type === "point") draft.include_children = false;
  draft.scope_id = "";
  scopeQuery.value = "";
  scopeError.value = "";
  store.scopeOptions = [];
  void runScopeSearch();
}

function searchScopes() {
  draft.scope_id = "";
  scopeError.value = "";
  window.clearTimeout(scopeTimer);
  scopeTimer = window.setTimeout(() => {
    void runScopeSearch();
  }, 300);
}

// searchScopes 失败时 store 会清空选项并写 actionError（页面反馈条被弹窗
// 遮住），这里把错误同步进弹窗内的选项区。
async function runScopeSearch() {
  await store.searchScopes(draft.scope_type, scopeQuery.value);
  scopeError.value =
    !store.scopeOptions.length && store.actionError ? store.actionError : "";
  // 搜索失败也会点亮页面反馈条（actionError），色调不能停留在成功色
  if (scopeError.value) feedbackTone.value = "error";
}

function toggleLevel(level) {
  const selected = new Set(draft.levels);
  if (selected.has(level)) selected.delete(level);
  else selected.add(level);
  draft.levels = [...selected].sort((left, right) => left - right);
}

function toggleWeekday(day) {
  const selected = new Set(draft.weekdays);
  if (selected.has(day)) selected.delete(day);
  else selected.add(day);
  draft.weekdays = [...selected].sort((left, right) => left - right);
}

function buildPayload() {
  const base = {
    scope_type: draft.scope_type,
    scope_id: draft.scope_id,
    include_children:
      draft.scope_type !== "point" && draft.include_children,
    window_type: draft.window_type,
    once_start: null,
    once_end: null,
    daily_start: null,
    daily_end: null,
    weekdays: null,
    levels: draft.levels,
    reason: draft.reason,
    enabled: draft.enabled,
  };
  if (draft.window_type === "once") {
    base.once_start = shanghaiInputToIso(draft.once_start);
    base.once_end = shanghaiInputToIso(draft.once_end);
  } else {
    base.daily_start = draft.daily_start;
    base.daily_end = draft.daily_end;
    if (draft.window_type === "weekly") {
      base.weekdays = draft.weekdays;
    }
  }
  return base;
}

async function submitRule() {
  editorError.value = "";
  feedback.value = "";
  if (!draft.scope_id) {
    editorError.value = "请从搜索结果中选择静默对象";
    return;
  }
  if (draft.reason.trim().length < 2) {
    editorError.value = "必填原因至少 2 个字符";
    return;
  }
  if (draft.window_type === "weekly" && !draft.weekdays.length) {
    editorError.value = "每周规则至少选择一天";
    return;
  }
  if (draft.window_type === "once") {
    if (!draft.once_start || !draft.once_end) {
      editorError.value = "请完整填写一次性窗口的开始与结束时间";
      return;
    }
    if (draft.once_end <= draft.once_start) {
      editorError.value = "结束时间必须晚于开始时间";
      return;
    }
  } else if (draft.daily_start === draft.daily_end) {
    editorError.value = "每日开始与结束时间不能相同";
    return;
  }
  try {
    const result = await store.save(buildPayload(), editingId.value);
    if (store.actionError) {
      // 已保存但列表刷新失败：按警示而非成功展示
      feedbackTone.value = "warning";
    } else {
      feedbackTone.value = "success";
      feedback.value = editingId.value === null
        ? `已创建静默规则 #${result.id}`
        : `已更新静默规则 #${result.id}`;
    }
    editorOpen.value = false;
  } catch {
    feedbackTone.value = "error";
    // buildPayload 在实参位置抛 TypeError 时 store 未执行，actionError
    // 可能为空，需要兜底文案让用户知道保存未生效。
    editorError.value =
      store.actionError || "提交内容无效，请检查时间与对象选择";
  }
}

async function toggleRule(rule) {
  feedback.value = "";
  try {
    await store.toggle(rule);
    if (store.actionError) {
      feedbackTone.value = "warning";
    } else {
      feedbackTone.value = "success";
      feedback.value = rule.enabled ? "规则已停用" : "规则已启用";
    }
  } catch {
    feedbackTone.value = "error";
  }
}

function askRemove(rule) {
  pendingRemove.value = rule;
}

async function confirmRemove() {
  const rule = pendingRemove.value;
  if (!rule) return;
  feedback.value = "";
  try {
    await store.remove(rule.id);
    if (store.actionError) {
      feedbackTone.value = "warning";
    } else {
      feedbackTone.value = "success";
      feedback.value = "静默规则已删除";
    }
  } catch {
    feedbackTone.value = "error";
  } finally {
    pendingRemove.value = null;
  }
}

function scopeTypeName(value) {
  return SCOPE_TYPES.find((item) => item.value === value)?.name || value;
}

function levelNames(levels) {
  if (!levels.length) return "全部级别";
  return levels
    .map((level) => LEVELS.find((item) => item.value === level)?.label)
    .join("、");
}

function scheduleText(rule) {
  if (rule.window_type === "once") {
    return `${formatTime(rule.once_start)} — ${formatTime(rule.once_end)}`;
  }
  const time = `${rule.daily_start} — ${rule.daily_end}`;
  if (rule.window_type === "daily") return `每日 ${time}`;
  const days = rule.weekdays
    .map((day) => `周${WEEKDAYS.find((item) => item.value === day)?.name}`)
    .join("、");
  return `${days} · ${time}`;
}

function formatTime(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(value));
}
</script>

<template>
  <main class="silence-workspace">
    <header class="silence-toolbar">
      <div
        class="silence-segments"
        data-testid="silence-state-filters"
        aria-label="静默规则状态"
      >
        <button
          v-for="filter in STATE_FILTERS"
          :key="filter.value"
          type="button"
          :class="{ active: store.stateFilter === filter.value }"
          :aria-pressed="store.stateFilter === filter.value"
          @click="store.setStateFilter(filter.value)"
        >
          {{ filter.name }}
        </button>
      </div>
      <span class="silence-count">共 <b>{{ store.rules.length }}</b> 条</span>
      <UiButton
        v-if="isAdmin"
        data-testid="silence-create"
        variant="primary"
        size="small"
        @click="openCreate"
      >
        ＋ 新增静默
      </UiButton>
    </header>

    <p
      v-if="store.actionError || feedback"
      class="silence-feedback"
      :class="`silence-feedback--${feedbackTone}`"
      role="status"
    >
      {{ store.actionError || feedback }}
    </p>

    <section
      class="silence-table"
      data-testid="silence-table"
      :aria-busy="store.loading"
    >
      <div
        class="silence-grid silence-grid--head"
        :class="{ 'silence-grid--admin': isAdmin }"
      >
        <span>对象 / 范围</span>
        <span>静默窗口</span>
        <span>告警级别</span>
        <span>原因</span>
        <span>状态</span>
        <span v-if="isAdmin">操作</span>
      </div>
      <div v-if="store.loading && !store.rules.length" class="silence-empty">
        正在加载静默规则…
      </div>
      <div v-else-if="store.error && !store.rules.length" class="silence-empty">
        {{ store.error }}
        <UiButton size="small" @click="store.load()">重新加载</UiButton>
      </div>
      <div v-else-if="!store.rules.length" class="silence-empty">
        当前筛选下没有静默规则
      </div>
      <template v-else>
        <article
          v-for="rule in store.rules"
          :key="rule.id"
          class="silence-grid silence-row"
          :class="{ 'silence-grid--admin': isAdmin }"
        >
          <span class="silence-object">
            <strong>{{ rule.scope_name }}</strong>
            <small>
              {{ scopeTypeName(rule.scope_type) }}
              <template v-if="rule.include_children">及全部下级</template>
              · #{{ rule.id }}
              <b v-if="rule.quick">快速静默</b>
            </small>
          </span>
          <span class="silence-window">{{ scheduleText(rule) }}</span>
          <span class="silence-levels">{{ levelNames(rule.levels) }}</span>
          <span class="silence-reason" :title="rule.reason">{{ rule.reason }}</span>
          <span
            class="silence-state"
            :class="{
              'silence-state--active': rule.active_now,
              'silence-state--disabled': !rule.enabled,
            }"
          >
            {{ !rule.enabled ? "已停用" : rule.active_now ? "静默中" : "未生效" }}
          </span>
          <span
            v-if="isAdmin"
            class="silence-actions"
            data-testid="silence-row-actions"
          >
            <button type="button" @click="openEdit(rule)">编辑</button>
            <button type="button" @click="toggleRule(rule)">
              {{ rule.enabled ? "停用" : "启用" }}
            </button>
            <button type="button" class="danger" @click="askRemove(rule)">
              删除
            </button>
          </span>
        </article>
      </template>
    </section>

    <UiModal
      :open="editorOpen"
      :title="editorTitle"
      description="规则仅作用于平台本地告警与通知，不向 EMS 写入任何配置。"
      :dismissible="!store.mutating"
      @close="editorOpen = false"
    >
      <form
        class="silence-editor"
        data-testid="silence-editor"
        @submit.prevent="submitRule"
      >
        <fieldset>
          <legend>静默对象</legend>
          <div class="editor-segments">
            <label v-for="scope in SCOPE_TYPES" :key="scope.value">
              <input
                v-model="draft.scope_type"
                type="radio"
                :value="scope.value"
                @change="changeScopeType"
              >
              <span>{{ scope.name }}</span>
            </label>
          </div>
          <label class="editor-field">
            <span>搜索并选择对象</span>
            <input
              v-model="scopeQuery"
              type="search"
              maxlength="128"
              placeholder="输入名称或 ID"
              @input="searchScopes"
            >
          </label>
          <div v-if="store.scopeOptions.length" class="scope-options">
            <button
              v-for="option in store.scopeOptions"
              :key="option.id"
              type="button"
              :class="{ selected: draft.scope_id === option.id }"
              @click="selectScope(option)"
            >
              <strong>{{ option.name }}</strong>
              <small>{{ option.id }}</small>
            </button>
          </div>
          <p v-if="scopeError" class="editor-error" role="alert">
            {{ scopeError }}
          </p>
          <label v-if="draft.scope_type !== 'point'" class="editor-check">
            <input v-model="draft.include_children" type="checkbox">
            包含全部下级对象
          </label>
        </fieldset>

        <fieldset>
          <legend>静默窗口</legend>
          <div class="editor-segments">
            <label v-for="windowType in WINDOW_TYPES" :key="windowType.value">
              <input
                v-model="draft.window_type"
                type="radio"
                :value="windowType.value"
              >
              <span>{{ windowType.name }}</span>
            </label>
          </div>
          <p class="editor-help">
            每日与每周窗口允许跨零点，均按 Asia/Shanghai 判断。
          </p>
          <div v-if="draft.window_type === 'once'" class="editor-columns">
            <label class="editor-field">
              <span>开始（上海时间）</span>
              <input v-model="draft.once_start" type="datetime-local" required>
            </label>
            <label class="editor-field">
              <span>结束（上海时间）</span>
              <input v-model="draft.once_end" type="datetime-local" required>
            </label>
          </div>
          <template v-else>
            <div
              v-if="draft.window_type === 'weekly'"
              class="weekday-options"
              aria-label="每周生效日"
            >
              <button
                v-for="day in WEEKDAYS"
                :key="day.value"
                type="button"
                :class="{ active: draft.weekdays.includes(day.value) }"
                @click="toggleWeekday(day.value)"
              >
                {{ day.name }}
              </button>
            </div>
            <div class="editor-columns">
              <label class="editor-field">
                <span>每日开始</span>
                <input v-model="draft.daily_start" type="time" required>
              </label>
              <label class="editor-field">
                <span>每日结束</span>
                <input v-model="draft.daily_end" type="time" required>
              </label>
            </div>
            <p class="editor-help">
              允许跨零点；例如 22:00 — 06:00 会延续到次日清晨。
            </p>
          </template>
        </fieldset>

        <fieldset>
          <legend>告警级别</legend>
          <div class="level-options">
            <button
              v-for="level in LEVELS"
              :key="level.value"
              type="button"
              :class="{ active: draft.levels.includes(level.value) }"
              @click="toggleLevel(level.value)"
            >
              {{ level.label }}
            </button>
          </div>
          <p class="editor-help">不选择表示静默全部告警级别。</p>
        </fieldset>

        <label class="editor-field">
          <span>必填原因</span>
          <textarea
            v-model="draft.reason"
            rows="3"
            minlength="2"
            maxlength="512"
            required
            placeholder="填写检修、施工或其他静默原因"
          />
          <small>{{ draft.reason.length }} / 512</small>
        </label>
        <label class="editor-check">
          <input v-model="draft.enabled" type="checkbox">
          保存后立即启用
        </label>
        <p v-if="editorError" class="editor-error" role="alert">
          {{ editorError }}
        </p>
      </form>
      <template #footer>
        <UiButton :disabled="store.mutating" @click="editorOpen = false">
          取消
        </UiButton>
        <UiButton
          variant="primary"
          :loading="store.mutating"
          @click="submitRule"
        >
          保存规则
        </UiButton>
      </template>
    </UiModal>

    <UiModal
      :open="pendingRemove !== null"
      title="删除静默规则"
      width="460px"
      :dismissible="!store.mutating"
      @close="pendingRemove = null"
    >
      <div v-if="pendingRemove" class="silence-confirm">
        <p class="silence-confirm__target">
          <strong>{{ pendingRemove.scope_name }}</strong>
          <span>
            {{ scopeTypeName(pendingRemove.scope_type) }} ·
            {{ scheduleText(pendingRemove) }} ·
            {{ levelNames(pendingRemove.levels) }}
          </span>
        </p>
        <p class="silence-confirm__note">
          删除后该规则立即退出通知降噪，此操作不可恢复。
        </p>
      </div>
      <template #footer>
        <UiButton :disabled="store.mutating" @click="pendingRemove = null">
          取消
        </UiButton>
        <UiButton
          variant="danger"
          :loading="store.mutating"
          data-testid="silence-remove-confirm"
          @click="confirmRemove"
        >
          确认删除
        </UiButton>
      </template>
    </UiModal>
  </main>
</template>

<style scoped>
.silence-workspace {
  display: flex;
  height: 100%;
  min-width: 920px;
  min-height: 0;
  flex-direction: column;
  gap: 14px;
  padding: 20px 22px;
  animation: dv-fade 300ms ease;
}

.silence-toolbar,
.silence-segments,
.silence-actions {
  display: flex;
  align-items: center;
}

.silence-toolbar {
  flex: none;
  gap: 12px;
}

.silence-segments {
  gap: 3px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  padding: 3px;
  background: var(--color-surface);
}

.silence-segments button {
  min-height: 32px;
  border: 0;
  border-radius: var(--radius-tag);
  padding: 0 14px;
  background: transparent;
  color: var(--color-muted);
  cursor: pointer;
  font-size: 12px;
}

.silence-segments button.active {
  background: var(--color-sidebar);
  color: var(--color-on-dark-accent);
  font-weight: 700;
}

.silence-count {
  margin-left: auto;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 12px;
}

.silence-count b {
  color: var(--color-primary);
}

.silence-feedback {
  flex: none;
  margin: -4px 0;
  border: 1px solid var(--color-primary-border);
  border-radius: var(--radius-button);
  padding: 10px 14px;
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-size: 12px;
}

.silence-feedback--warning {
  border-color: var(--color-warning-soft-border);
  background: var(--color-warning-soft);
  color: var(--color-warning-soft-text);
}

.silence-feedback--error {
  border-color: var(--color-danger-soft-border);
  background: var(--color-danger-soft);
  color: var(--color-error-text);
}

.silence-table {
  min-height: 0;
  flex: 1;
  overflow: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.silence-grid {
  display: grid;
  min-width: 850px;
  grid-template-columns:
    minmax(190px, 1.2fr) minmax(190px, 1.15fr) 110px
    minmax(140px, 0.8fr) 78px;
  align-items: center;
  gap: 14px;
}

.silence-grid--admin {
  grid-template-columns:
    minmax(190px, 1.2fr) minmax(190px, 1.15fr) 110px
    minmax(140px, 0.8fr) 78px 126px;
}

.silence-grid--head {
  position: sticky;
  z-index: 2;
  top: 0;
  min-height: 46px;
  padding: 0 18px;
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface-muted);
  color: var(--color-recovered);
  font-size: 12px;
  font-weight: 600;
}

.silence-row {
  min-height: 68px;
  padding: 12px 18px;
  border-bottom: 1px solid var(--color-divider);
  color: var(--color-ink-secondary);
  font-size: 12px;
}

.silence-row:hover {
  background: var(--color-row-hover);
}

.silence-object,
.silence-object strong,
.silence-object small {
  display: block;
  min-width: 0;
}

.silence-object strong,
.silence-reason {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.silence-object strong {
  color: var(--color-ink);
  font-size: 14px;
}

.silence-object small {
  margin-top: 3px;
  color: var(--color-faint);
}

.silence-object b {
  margin-left: 7px;
  border-radius: var(--radius-tag);
  padding: 2px 6px;
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-weight: 600;
}

.silence-window {
  color: var(--color-muted);
  font-family: var(--font-mono);
  line-height: 1.5;
}

.silence-levels {
  color: var(--color-muted);
}

.silence-state {
  border-radius: var(--radius-pill);
  padding: 4px 8px;
  background: var(--color-surface-subtle);
  color: var(--color-faint);
  text-align: center;
}

.silence-state--active {
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-weight: 600;
}

.silence-state--disabled {
  background: var(--color-surface-subtle);
  color: var(--color-faint);
}

.silence-actions {
  gap: 3px;
}

.silence-actions button {
  min-height: 34px;
  border: 0;
  border-radius: var(--radius-tag);
  padding: 0 7px;
  background: transparent;
  color: var(--color-primary-hover);
  cursor: pointer;
  font-size: 11px;
}

.silence-actions button:hover {
  background: var(--color-primary-soft);
}

.silence-actions button.danger {
  color: var(--color-danger);
}

.silence-empty {
  display: flex;
  min-height: 280px;
  align-items: center;
  justify-content: center;
  gap: 12px;
  color: var(--color-faint);
}

.silence-editor,
.silence-editor fieldset {
  display: flex;
  flex-direction: column;
}

.silence-editor {
  gap: 18px;
}

.silence-editor fieldset {
  gap: 10px;
  margin: 0;
  border: 0;
  padding: 0;
}

.silence-editor legend,
.editor-field > span {
  margin-bottom: 6px;
  color: var(--color-ink-secondary);
  font-size: 13px;
  font-weight: 700;
}

.editor-segments,
.level-options,
.weekday-options {
  display: flex;
  gap: 6px;
}

.editor-segments label {
  flex: 1;
}

.editor-segments input {
  position: absolute;
  opacity: 0;
}

/* 隐身 input 的焦点落到可见的 span 上，保证键盘焦点可辨 */
.editor-segments input:focus-visible + span {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.editor-segments span,
.level-options button,
.weekday-options button {
  display: flex;
  min-height: 38px;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  color: var(--color-muted);
  cursor: pointer;
  font-size: 12px;
}

.editor-segments span:hover,
.level-options button:hover,
.weekday-options button:hover {
  border-color: var(--color-primary-border);
}

.editor-segments input:checked + span,
.level-options button.active,
.weekday-options button.active {
  border-color: var(--color-primary-border);
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-weight: 700;
}

.level-options button {
  flex: 1;
}

.weekday-options button {
  width: 38px;
}

.editor-columns {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.editor-field {
  display: flex;
  flex-direction: column;
}

.editor-field input,
.editor-field textarea {
  width: 100%;
  border: 1px solid var(--color-input-border);
  border-radius: var(--radius-control);
  padding: 9px 11px;
  outline: none;
  color: var(--color-ink);
  font: inherit;
}

.editor-field input {
  min-height: 40px;
}

.editor-field textarea {
  resize: vertical;
  line-height: 1.5;
}

.editor-field input:focus,
.editor-field textarea:focus {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.editor-field small {
  align-self: flex-end;
  margin-top: 3px;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 10px;
}

.scope-options {
  display: flex;
  max-height: 134px;
  flex-direction: column;
  overflow: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
}

.scope-options button {
  display: flex;
  min-height: 44px;
  flex-direction: column;
  justify-content: center;
  border: 0;
  border-bottom: 1px solid var(--color-divider);
  padding: 6px 11px;
  background: var(--color-surface);
  color: var(--color-ink-secondary);
  cursor: pointer;
  text-align: left;
}

.scope-options button.selected {
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
}

.scope-options small {
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 10px;
}

.editor-check {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--color-muted);
  font-size: 12px;
}

.editor-check input {
  width: 16px;
  height: 16px;
  accent-color: var(--color-primary);
}

.editor-help {
  margin: -3px 0 0;
  color: var(--color-faint);
  font-size: 11px;
}

.editor-error {
  margin: 0;
  color: var(--color-danger);
  font-size: 12px;
}

.silence-confirm {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.silence-confirm__target {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  padding: 12px 14px;
  background: var(--color-surface-muted);
}

.silence-confirm__target strong {
  font-size: 14px;
}

.silence-confirm__target span {
  color: var(--color-muted);
  font-size: 12px;
  line-height: 1.5;
}

.silence-confirm__note {
  margin: 0;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-control);
  padding: 8px 12px;
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 12px;
}

@media (max-width: 639px) {
  .silence-workspace {
    min-width: 0;
    height: auto;
    min-height: 100%;
    gap: 12px;
    padding: 12px 14px 22px;
  }

  .silence-toolbar {
    flex-wrap: wrap;
  }

  .silence-segments {
    width: 100%;
    overflow-x: auto;
  }

  .silence-segments button {
    min-height: 44px;
    flex: 1;
    white-space: nowrap;
  }

  .silence-count {
    margin-left: 0;
  }

  .silence-table {
    overflow: visible;
    border: 0;
    background: transparent;
    box-shadow: none;
  }

  .silence-grid--head {
    display: none;
  }

  .silence-row,
  .silence-row.silence-grid--admin {
    display: grid;
    min-width: 0;
    grid-template-columns: 1fr auto;
    gap: 9px;
    margin-bottom: 10px;
    border: 1px solid var(--color-border);
    border-radius: var(--radius-panel);
    padding: 14px;
    background: var(--color-surface);
  }

  .silence-object,
  .silence-window,
  .silence-reason,
  .silence-actions {
    grid-column: 1 / -1;
  }

  .silence-state {
    grid-area: 2 / 2;
  }

  .silence-actions button {
    min-height: 44px;
  }

  .editor-columns {
    grid-template-columns: 1fr;
  }
}
</style>
