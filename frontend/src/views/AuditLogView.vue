<script setup>
import {
  computed,
  onMounted,
  reactive,
  ref,
} from "vue";

import UiButton from "../components/base/UiButton.vue";
import { useAuthStore } from "../stores/auth.js";
import { useSystemStore } from "../stores/system.js";
import {
  formatShanghaiDateTime,
  shanghaiInputToIso,
  toShanghaiInput,
} from "../utils/time.js";


defineOptions({ name: "AuditLogView" });

const ACTIONS = [
  ["", "全部操作"],
  ["login", "登录"],
  ["ack", "确认告警"],
  ["close", "关闭告警"],
  ["silence_create", "新增静默"],
  ["silence_update", "修改静默"],
  ["silence_delete", "删除静默"],
  ["config_change", "配置变更"],
  ["sync", "手动同步"],
  ["backfill", "手动补数"],
  ["initialize", "首次初始化"],
  ["notify_test", "渠道测试"],
  ["webhook_test", "Webhook 测试"],
  ["export", "导出"],
];

const store = useSystemStore();
const auth = useAuthStore();
const expanded = ref(new Set());
const isAdmin = computed(() => auth.user?.role === "admin");
const filters = reactive({
  username: "",
  action: "",
  begin: daysAgoInput(30),
  end: daysAgoInput(0, true),
  pageSize: 20,
});
const totalPages = computed(() =>
  Math.max(1, Math.ceil(store.audit.total / store.audit.page_size)));

// 视图 filters 每次挂载都会重置为默认值，因此每次挂载都按默认条件重新
// 查询，避免沿用 store 里上次筛选留下的陈旧结果。
onMounted(() => {
  if (isAdmin.value) void query();
});

async function query(page = 1) {
  try {
    const begin = shanghaiInputToIso(filters.begin);
    const end = shanghaiInputToIso(filters.end);
    if (Date.parse(end) <= Date.parse(begin)) {
      throw new TypeError("invalid audit window");
    }
    await store.loadAudit({
      username: filters.username,
      action: filters.action,
      begin,
      end,
      page,
      pageSize: filters.pageSize,
    });
  } catch {
    store.auditError = "请填写有效且结束晚于开始的审计时间范围";
  }
}

function reset() {
  filters.username = "";
  filters.action = "";
  filters.begin = daysAgoInput(30);
  filters.end = daysAgoInput(0, true);
  void query(1);
}

function toggle(id) {
  const next = new Set(expanded.value);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  expanded.value = next;
}

function actionName(action) {
  return ACTIONS.find(([value]) => value === action)?.[1] || action;
}

function formatTime(value) {
  return formatShanghaiDateTime(value);
}

function preview(row) {
  if (row.before === null && row.after === null) return "无状态快照";
  const serialized = JSON.stringify({
    before: row.before,
    after: row.after,
  });
  return serialized.length > 96
    ? `${serialized.slice(0, 96)}…`
    : serialized;
}

function pretty(value) {
  return value === null ? "—" : JSON.stringify(value, null, 2);
}

// 默认窗口按 Asia/Shanghai 墙钟取整天：开始 00:00、结束 23:59。
function daysAgoInput(days, endOfDay = false) {
  const date = toShanghaiInput(Date.now() - days * 86_400_000).slice(0, 10);
  return `${date}T${endOfDay ? "23:59" : "00:00"}`;
}
</script>

<template>
  <section v-if="!isAdmin" class="audit-access" role="status">
    <strong>仅管理员可访问审计日志</strong>
    <span>审计内容包含配置前后值，按最小权限开放。</span>
  </section>

  <section v-else class="audit-log">
    <header class="audit-log__hero">
      <div>
        <span>AUDIT TRAIL · 180+ DAYS</span>
        <h1>审计日志</h1>
        <p>登录、处置、配置、同步与导出操作统一留痕；敏感字段强制脱敏。</p>
      </div>
      <div>
        <strong>{{ store.audit.total.toLocaleString("en-US") }}</strong>
        <small>当前条件记录</small>
      </div>
    </header>

    <section class="audit-filters">
      <label>
        <span>操作人</span>
        <input v-model="filters.username" maxlength="256" placeholder="username">
      </label>
      <label>
        <span>操作类型</span>
        <select v-model="filters.action">
          <option v-for="[value, label] in ACTIONS" :key="value" :value="value">
            {{ label }}
          </option>
        </select>
      </label>
      <label>
        <span>开始时间 · 上海时间</span>
        <input v-model="filters.begin" type="datetime-local">
      </label>
      <label>
        <span>结束时间 · 上海时间</span>
        <input v-model="filters.end" type="datetime-local">
      </label>
      <div>
        <UiButton @click="reset">重置</UiButton>
        <UiButton
          variant="primary"
          :disabled="store.auditLoading"
          @click="query(1)"
        >
          查询
        </UiButton>
      </div>
    </section>

    <div v-if="store.auditError" class="audit-log__error" role="alert">
      {{ store.auditError }}
    </div>

    <section class="audit-table">
      <div class="audit-table__head">
        <span>时间</span>
        <span>操作人 / IP</span>
        <span>操作</span>
        <span>对象</span>
        <span>前后值摘要</span>
        <span />
      </div>
      <article
        v-for="row in store.audit.items"
        :key="row.id"
        data-audit-row
        class="audit-table__item"
      >
        <div class="audit-table__row">
          <time :datetime="row.created_at">{{ formatTime(row.created_at) }}</time>
          <span>
            <strong>{{ row.username }}</strong>
            <small>{{ row.client_ip || "—" }}</small>
          </span>
          <b>{{ actionName(row.action) }}</b>
          <span>
            <strong>{{ row.object_type || "—" }}</strong>
            <small>{{ row.object_id || "—" }}</small>
          </span>
          <code>{{ preview(row) }}</code>
          <button
            type="button"
            :aria-expanded="expanded.has(row.id)"
            @click="toggle(row.id)"
          >
            {{ expanded.has(row.id) ? "收起" : "详情" }}
          </button>
        </div>
        <div v-if="expanded.has(row.id)" class="audit-diff">
          <section>
            <span>BEFORE</span>
            <pre>{{ pretty(row.before) }}</pre>
          </section>
          <section>
            <span>AFTER</span>
            <pre>{{ pretty(row.after) }}</pre>
          </section>
        </div>
      </article>
      <div
        v-if="store.auditLoading && store.audit.items.length === 0"
        class="audit-table__empty"
      >
        正在加载审计记录…
      </div>
      <div
        v-else-if="store.audit.items.length === 0"
        class="audit-table__empty"
      >
        当前条件下暂无审计记录
      </div>
    </section>

    <footer class="audit-pagination">
      <span>
        第 {{ store.audit.page }} / {{ totalPages }} 页 · 共
        {{ store.audit.total }} 条
      </span>
      <div>
        <UiButton
          :disabled="store.audit.page <= 1 || store.auditLoading"
          @click="query(store.audit.page - 1)"
        >
          上一页
        </UiButton>
        <UiButton
          :disabled="store.audit.page >= totalPages || store.auditLoading"
          @click="query(store.audit.page + 1)"
        >
          下一页
        </UiButton>
      </div>
    </footer>
  </section>
</template>

<style scoped>
.audit-log {
  min-width: 920px;
  padding: 24px 26px 48px;
  color: var(--color-ink);
}

.audit-access {
  display: grid;
  place-content: center;
  height: 100%;
  gap: 8px;
  color: var(--color-muted);
  text-align: center;
}

.audit-access strong {
  color: var(--color-ink);
  font-size: 18px;
}

.audit-log__hero {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  margin-bottom: 16px;
  padding: 20px 22px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-modal);
  background: var(--gradient-hero);
}

.audit-log__hero > div:first-child > span {
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 1.2px;
}

.audit-log__hero h1 {
  margin: 4px 0 5px;
  font-size: 24px;
}

.audit-log__hero p {
  margin: 0;
  color: var(--color-muted);
  font-size: 13px;
}

.audit-log__hero > div:last-child {
  display: grid;
  text-align: right;
}

.audit-log__hero > div:last-child strong {
  font-family: var(--font-display);
  font-size: 30px;
}

.audit-log__hero small {
  color: var(--color-faint);
  font-size: 10px;
}

.audit-filters {
  display: grid;
  grid-template-columns: 0.85fr 1fr 1.25fr 1.25fr auto;
  align-items: end;
  gap: 10px;
  margin-bottom: 16px;
  padding: 14px 16px;
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: var(--color-surface);
}

.audit-filters label {
  display: grid;
  gap: 5px;
}

.audit-filters label > span {
  color: var(--color-muted);
  font-size: 11px;
}

.audit-filters input,
.audit-filters select {
  min-height: 42px;
  border: 1px solid var(--color-input-border);
  border-radius: var(--radius-control);
  outline: none;
  background: var(--color-surface);
  padding: 0 10px;
  color: var(--color-ink);
  font: inherit;
  font-size: 12px;
}

.audit-filters input:focus,
.audit-filters select:focus {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.audit-filters > div {
  display: flex;
  gap: 7px;
}

.audit-log__error {
  margin-bottom: 14px;
  padding: 10px 13px;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-button);
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 13px;
}

.audit-table {
  /* overflow: clip 不产生滚动容器，sticky 表头相对页面滚动生效；
     不支持的浏览器回退 hidden（sticky 静默失效，与现状一致）。 */
  overflow: hidden;
  overflow: clip;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
}

.audit-table__head,
.audit-table__row {
  display: grid;
  grid-template-columns: 1.05fr 0.9fr 0.72fr 1fr 1.6fr 52px;
  align-items: center;
  gap: 12px;
  min-width: 900px;
}

.audit-table__head {
  position: sticky;
  z-index: 1;
  top: 0;
  padding: 10px 16px;
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface-muted);
  color: var(--color-recovered);
  font-size: 12px;
  font-weight: 600;
}

.audit-table__item {
  border-top: 1px solid var(--color-divider);
}

.audit-table__head + .audit-table__item {
  border-top: 0;
}

.audit-table__row {
  min-height: 58px;
  padding: 8px 16px;
  font-size: 12px;
}

.audit-table__row:hover {
  background: var(--color-row-hover);
}

.audit-table__row time {
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 11px;
}

.audit-table__row > span {
  display: grid;
  min-width: 0;
  gap: 2px;
}

.audit-table__row small {
  overflow: hidden;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.audit-table__row > b {
  width: fit-content;
  padding: 3px 8px;
  border-radius: var(--radius-pill);
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-size: 11px;
}

.audit-table__row code {
  overflow: hidden;
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.audit-table__row button {
  min-height: 34px;
  padding: 0 8px;
  border: 0;
  border-radius: var(--radius-control);
  background: transparent;
  color: var(--color-primary-hover);
  cursor: pointer;
  font: inherit;
  font-size: 11px;
}

.audit-table__row button:hover {
  background: var(--color-primary-soft);
}

.audit-diff {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 1px;
  border-top: 1px solid var(--color-divider);
  background: var(--color-divider);
}

.audit-diff section {
  min-width: 0;
  padding: 13px 16px;
  background: var(--color-surface-muted);
}

.audit-diff span {
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 9px;
  letter-spacing: 1px;
}

.audit-diff pre {
  max-height: 220px;
  margin: 7px 0 0;
  overflow: auto;
  color: var(--color-ink-secondary);
  font-family: var(--font-mono);
  font-size: 10px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-all;
}

.audit-table__empty {
  padding: 36px;
  color: var(--color-faint);
  text-align: center;
}

.audit-pagination {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 12px;
  color: var(--color-muted);
  font-size: 12px;
}

.audit-pagination > div {
  display: flex;
  gap: 8px;
}
</style>
