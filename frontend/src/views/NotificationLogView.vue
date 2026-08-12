<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
} from "vue";

import UiButton from "../components/base/UiButton.vue";
import UiTag from "../components/base/UiTag.vue";
import { useNotificationStore } from "../stores/notifications.js";
import { formatShanghaiTime } from "../utils/time.js";


defineOptions({ name: "NotificationLogView" });

const CHANNELS = [
  { value: null, name: "全部渠道" },
  { value: "voice", name: "语音" },
  { value: "sms", name: "短信" },
  { value: "wecom", name: "企业微信" },
  { value: "email", name: "邮件" },
];
const STATUSES = [
  { value: null, name: "全部状态" },
  { value: "pending", name: "待发送" },
  { value: "retrying", name: "重试中" },
  { value: "sent", name: "已发送" },
  { value: "failed", name: "失败" },
  { value: "cancelled", name: "已取消" },
  { value: "unknown", name: "结果未知" },
];
const KINDS = [
  { value: null, name: "全部类型" },
  { value: "alarm", name: "告警" },
  { value: "remind", name: "重复提醒" },
  { value: "recover", name: "恢复" },
  { value: "storm_summary", name: "风暴汇总" },
  { value: "selfmon", name: "平台自监控" },
  { value: "test", name: "渠道测试" },
];

const store = useNotificationStore();
const query = ref(store.logFilters.q);
let queryTimer = null;

const dayFormatter = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

const pageCount = computed(() =>
  Math.max(1, Math.ceil(store.logTotal / store.logPageSize)),
);
const pageNumbers = computed(() => {
  const start = Math.max(
    1,
    Math.min(store.logPage - 2, pageCount.value - 4),
  );
  const end = Math.min(pageCount.value, start + 4);
  return Array.from(
    { length: Math.max(0, end - start + 1) },
    (_, index) => start + index,
  );
});
// 每行的时间展示在 script 侧一次算好，模板不再对展示字符串做反向解析。
const logRows = computed(() =>
  store.logs.map((row) => ({ row, time: timeLabel(row.created_at) })),
);

onMounted(() => {
  void store.startLogs();
});
onBeforeUnmount(() => {
  window.clearTimeout(queryTimer);
  store.stopLogs();
});

function setFilter(name, value) {
  void store.setLogFilters({ [name]: value });
}

function search() {
  window.clearTimeout(queryTimer);
  queryTimer = window.setTimeout(() => {
    void store.setLogFilters({ q: query.value.trim() });
  }, 300);
}

function clearSearch() {
  window.clearTimeout(queryTimer);
  query.value = "";
  void store.setLogFilters({ q: "" });
}

function resetFilters() {
  window.clearTimeout(queryTimer);
  query.value = "";
  void store.setLogFilters({
    channel: null,
    status: null,
    kind: null,
    q: "",
  });
}

function channelName(value) {
  return CHANNELS.find((item) => item.value === value)?.name || value;
}

function kindName(value) {
  return KINDS.find((item) => item.value === value)?.name || value;
}

function statusName(value) {
  return STATUSES.find((item) => item.value === value)?.name || value;
}

function statusTone(value) {
  return {
    pending: "neutral",
    retrying: "warning",
    sent: "success",
    failed: "danger",
    cancelled: "neutral",
    // 供应商已受理但本地未写回，需人工判断是否重投（issue #57）
    unknown: "warning",
  }[value] || "neutral";
}

function timeLabel(value) {
  const time = new Date(value).getTime();
  if (Number.isNaN(time)) return { date: "—", time: "—" };
  const parts = Object.fromEntries(
    dayFormatter
      .formatToParts(time)
      .filter(({ type }) => type !== "literal")
      .map(({ type, value: partValue }) => [type, partValue]),
  );
  return {
    date: `${parts.year}-${parts.month}-${parts.day}`,
    time: formatShanghaiTime(time, true),
  };
}

function detailLabel(row) {
  if (row.status === "sent") {
    return row.detail?.startsWith("fallback:sms")
      ? "语音降级短信"
      : row.detail || "发送成功";
  }
  return row.error || row.detail || "—";
}
</script>

<template>
  <section class="notification-log">
    <div class="notification-log__intro">
      <div>
        <p>DELIVERY RECORDS</p>
        <h1>通知记录</h1>
        <span>
          查询每条告警 × 渠道 × 接收人的发送状态、耗时与有限失败分类。
          消息正文和渠道密钥不在页面或 API 中返回。
        </span>
      </div>
      <div class="notification-log__summary">
        <strong>{{ store.logTotal }}</strong>
        <span>条流水</span>
      </div>
    </div>

    <section
      class="notification-log__filters"
      data-testid="notification-log-filters"
    >
      <div class="notification-log__search">
        <span aria-hidden="true">⌕</span>
        <input
          v-model="query"
          type="search"
          maxlength="128"
          placeholder="搜索接收人、告警 GUID、内容、对象或位置"
          @input="search"
        >
        <button
          v-if="query"
          type="button"
          aria-label="清空搜索"
          @click="clearSearch"
        >
          ×
        </button>
      </div>
      <div class="filter-line">
        <strong>渠道</strong>
        <button
          v-for="item in CHANNELS"
          :key="String(item.value)"
          type="button"
          :class="{ active: store.logFilters.channel === item.value }"
          @click="setFilter('channel', item.value)"
        >
          {{ item.name }}
        </button>
      </div>
      <div class="filter-line">
        <strong>状态</strong>
        <button
          v-for="item in STATUSES"
          :key="String(item.value)"
          type="button"
          :class="{ active: store.logFilters.status === item.value }"
          @click="setFilter('status', item.value)"
        >
          {{ item.name }}
        </button>
      </div>
      <div class="filter-line filter-line--last">
        <strong>类型</strong>
        <button
          v-for="item in KINDS"
          :key="String(item.value)"
          type="button"
          :class="{ active: store.logFilters.kind === item.value }"
          @click="setFilter('kind', item.value)"
        >
          {{ item.name }}
        </button>
        <button
          type="button"
          class="filter-line__reset"
          @click="resetFilters"
        >
          重置筛选
        </button>
      </div>
    </section>

    <div v-if="store.logError" class="notification-log__error" role="alert">
      <span>{{ store.logError }}</span>
      <UiButton size="small" @click="store.loadLogs()">重试</UiButton>
    </div>

    <section
      class="notification-table"
      data-testid="notification-log-table"
      :aria-busy="store.logLoading"
    >
      <div class="notification-table__head">
        <span>创建时间</span>
        <span>类型 / 渠道</span>
        <span>告警 / 内容</span>
        <span>接收人</span>
        <span>状态</span>
        <span>尝试</span>
        <span>耗时 / 结果</span>
      </div>
      <div
        v-if="store.logLoading && !store.logs.length"
        class="notification-table__empty"
      >
        正在加载通知流水…
      </div>
      <div
        v-for="entry in logRows"
        :key="entry.row.id"
        class="notification-table__row"
      >
        <div class="notification-table__time">
          <strong>{{ entry.time.time }}</strong>
          <span>{{ entry.time.date }}</span>
        </div>
        <div>
          <strong>{{ kindName(entry.row.kind) }}</strong>
          <span>{{ channelName(entry.row.channel) }}</span>
        </div>
        <div class="notification-table__alarm">
          <strong>{{ entry.row.alarm_content || (entry.row.kind === "test" ? "渠道测试" : "平台事件") }}</strong>
          <span>{{ entry.row.alarm_guid || "无告警 GUID" }}</span>
        </div>
        <div class="notification-table__receiver">{{ entry.row.receiver }}</div>
        <div>
          <UiTag :tone="statusTone(entry.row.status)" pill>
            {{ statusName(entry.row.status) }}
          </UiTag>
        </div>
        <div class="notification-table__attempt">
          <!-- /4 为最大尝试次数：首发 1 次 + 后端 notification_pipeline._RETRY_DELAYS 的 3 次重试 -->
          {{ entry.row.attempt }}<span>/4</span>
        </div>
        <div class="notification-table__result">
          <strong>{{ entry.row.cost_ms === null ? "—" : `${entry.row.cost_ms}ms` }}</strong>
          <span>{{ detailLabel(entry.row) }}</span>
        </div>
      </div>
      <div
        v-if="store.logInitialized && !store.logLoading && !store.logs.length"
        class="notification-table__empty"
      >
        当前筛选下没有通知流水
      </div>
    </section>

    <footer v-if="store.logTotal > 0" class="notification-log__pagination">
      <span>
        共 <strong>{{ store.logTotal }}</strong> 条 · 每页 {{ store.logPageSize }} 条
      </span>
      <div>
        <button
          type="button"
          :disabled="store.logPage <= 1"
          @click="store.setLogPage(store.logPage - 1)"
        >
          上一页
        </button>
        <button
          v-for="page in pageNumbers"
          :key="page"
          type="button"
          :class="{ active: page === store.logPage }"
          @click="store.setLogPage(page)"
        >
          {{ page }}
        </button>
        <button
          type="button"
          :disabled="store.logPage >= pageCount"
          @click="store.setLogPage(store.logPage + 1)"
        >
          下一页
        </button>
      </div>
    </footer>
  </section>
</template>

<style scoped>
.notification-log {
  min-width: 920px;
  padding: 24px;
  color: var(--color-ink);
}

.notification-log__intro {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 24px;
  margin-bottom: 18px;
}

.notification-log__intro p {
  margin: 0 0 5px;
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 1.5px;
}

.notification-log__intro h1 {
  margin: 0 0 7px;
  font-size: 24px;
}

.notification-log__intro > div:first-child > span {
  color: var(--color-muted);
  font-size: 13px;
  line-height: 1.6;
}

.notification-log__summary {
  display: flex;
  min-width: 118px;
  align-items: baseline;
  justify-content: center;
  gap: 5px;
  padding: 8px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-panel);
  background: var(--color-surface);
}

.notification-log__summary strong {
  color: var(--color-primary);
  font-family: var(--font-display);
  font-size: 28px;
}

.notification-log__summary span {
  color: var(--color-muted);
  font-size: 11px;
}

.notification-log__filters,
.notification-table {
  overflow: hidden;
  margin-bottom: 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.notification-log__search {
  display: flex;
  min-height: 50px;
  align-items: center;
  gap: 9px;
  padding: 0 16px;
  border-bottom: 1px solid var(--color-divider);
}

.notification-log__search > span {
  color: var(--color-faint);
  font-size: 20px;
}

.notification-log__search input {
  min-width: 0;
  flex: 1;
  border: 0;
  color: var(--color-ink);
  font: inherit;
  font-size: 13px;
}

.notification-log__search button {
  width: 28px;
  height: 28px;
  border: 0;
  border-radius: 50%;
  background: var(--color-canvas);
  color: var(--color-muted);
  cursor: pointer;
}

.filter-line {
  display: flex;
  min-height: 47px;
  align-items: center;
  gap: 7px;
  padding: 0 16px;
  border-bottom: 1px solid var(--color-divider);
}

.filter-line--last {
  border-bottom: 0;
}

.filter-line > strong {
  width: 42px;
  flex: none;
  color: var(--color-recovered);
  font-size: 11px;
}

.filter-line button {
  min-height: 30px;
  padding: 0 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-pill);
  background: var(--color-surface);
  color: var(--color-muted);
  cursor: pointer;
  font: inherit;
  font-size: 13px;
}

.filter-line button.active {
  border-color: var(--color-sidebar);
  background: var(--color-sidebar);
  color: var(--color-on-dark-accent);
}

.filter-line .filter-line__reset {
  margin-left: auto;
  border-radius: var(--radius-control);
}

.notification-log__error {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 14px;
  padding: 10px 14px;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-button);
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 12px;
}

.notification-log__error span {
  flex: 1;
}

.notification-table__head,
.notification-table__row {
  display: grid;
  grid-template-columns:
    142px 108px minmax(220px, 1fr) minmax(130px, 0.7fr)
    92px 62px minmax(132px, 0.72fr);
  align-items: center;
  gap: 10px;
}

.notification-table__head {
  min-height: 42px;
  padding: 0 18px;
  background: var(--color-surface-muted);
  color: var(--color-recovered);
  font-size: 12px;
  font-weight: 600;
}

.notification-table__row {
  min-height: 60px;
  padding: 0 18px;
  border-top: 1px solid var(--color-divider);
  font-size: 12px;
}

.notification-table__row:hover {
  background: var(--color-row-hover);
}

.notification-table__row > div {
  min-width: 0;
}

.notification-table__row strong,
.notification-table__row span {
  display: block;
}

.notification-table__row span {
  overflow: hidden;
  margin-top: 3px;
  color: var(--color-faint);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notification-table__time strong,
.notification-table__time span,
.notification-table__alarm span,
.notification-table__receiver,
.notification-table__attempt {
  font-family: var(--font-mono);
}

.notification-table__time strong {
  font-size: 12px;
}

.notification-table__alarm strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.notification-table__receiver {
  overflow: hidden;
  color: var(--color-ink-secondary);
  font-size: 11px;
  text-overflow: ellipsis;
}

.notification-table__attempt {
  font-weight: 700;
  text-align: center;
}

.notification-table__attempt span {
  display: inline;
  margin-left: 2px;
}

.notification-table__result strong {
  font-family: var(--font-mono);
  font-size: 11px;
}

.notification-table__empty {
  padding: 46px;
  color: var(--color-faint);
  font-size: 12px;
  text-align: center;
}

.notification-log__pagination {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}

.notification-log__pagination > span {
  color: var(--color-muted);
  font-size: 11px;
}

.notification-log__pagination > span strong {
  color: var(--color-primary);
  font-family: var(--font-mono);
}

.notification-log__pagination > div {
  display: flex;
  gap: 5px;
}

.notification-log__pagination button {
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

.notification-log__pagination button.active {
  border-color: var(--color-sidebar);
  background: var(--color-sidebar);
  color: var(--color-on-primary);
}

.notification-log__pagination button:disabled {
  cursor: not-allowed;
  color: var(--color-disabled);
}
</style>
