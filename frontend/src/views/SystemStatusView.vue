<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
} from "vue";

import StatusDot from "../components/base/StatusDot.vue";
import UiButton from "../components/base/UiButton.vue";
import UiModal from "../components/base/UiModal.vue";
import { useAuthStore } from "../stores/auth.js";
import { useSystemStore } from "../stores/system.js";
import { shanghaiInputToIso, toShanghaiInput } from "../utils/time.js";


defineOptions({ name: "SystemStatusView" });

const store = useSystemStore();
const auth = useAuthStore();
const feedback = ref("");
const backfillOpen = ref(false);
const backfillDraft = reactive({
  kind: "both",
  start: "",
  end: "",
});

const isAdmin = computed(() => auth.user?.role === "admin");
const health = computed(() => store.health);
const heroState = computed(() => {
  const online = health.value?.ems_session?.online;
  if (online === true) return { tone: "success", label: "EMS 会话在线" };
  if (online === false) return { tone: "danger", label: "EMS 会话离线" };
  return {
    tone: "muted",
    label: store.statusError ? "状态未知" : "状态加载中",
  };
});
const combinedJobs = computed(() => [
  ...store.jobs.sync.map((job) => ({
    ...job,
    rowKey: `sync-${job.id}`,
    category: "配置同步",
    detail: syncStats(job.stats),
    createdAt: job.started_at,
    progress: null,
  })),
  ...store.jobs.backfill.map((job) => ({
    ...job,
    rowKey: `backfill-${job.id}`,
    category: jobName(job.kind),
    detail: `${shortTime(job.window_start)} — ${shortTime(job.window_end)}`,
    createdAt: job.created_at,
    progress: job.batches_total === null
      ? null
      : Math.round(job.batches_done / Math.max(job.batches_total, 1) * 100),
  })),
].sort((left, right) =>
  Date.parse(right.createdAt) - Date.parse(left.createdAt)));

// 进度条与原型同语义：距上次心跳的消耗比例
// (now - last_heartbeat_at)/15s（心跳间隔契约锁定 15s，见铁律 6），
// 随时间增长、心跳到达即归零，超间隔后截断为 100%。heartbeat_streak
// 是连续成功心跳次数，仅在下方文案展示，不驱动进度条。
const heartbeatProgress = computed(() => {
  const last = health.value?.ems_session.last_heartbeat_at;
  if (!last) return 0;
  const elapsed = (Date.now() - Date.parse(last)) / 15_000;
  return Number.isFinite(elapsed) ? Math.min(Math.max(elapsed, 0), 1) * 100 : 0;
});

onMounted(() => {
  void store.startStatus();
  if (isAdmin.value && !store.settingsLoaded) {
    void store.loadSettings();
  }
});
onBeforeUnmount(() => store.stopStatus());

async function manualSync() {
  feedback.value = "";
  try {
    await store.manualSync();
    feedback.value = "全量配置同步任务已创建";
  } catch {
    feedback.value = store.actionError;
  }
}

async function initialize() {
  feedback.value = "";
  try {
    await store.initialize({
      alarmDays: store.settings?.backfill.init_alarm_days ?? 30,
      dataDays: store.settings?.backfill.init_data_days ?? 7,
    });
    feedback.value = "首次上线初始化任务已创建";
  } catch {
    feedback.value = store.actionError;
  }
}

function openBackfill() {
  const now = new Date();
  const start = new Date(now.getTime() - 24 * 60 * 60 * 1_000);
  backfillDraft.start = toShanghaiInput(start);
  backfillDraft.end = toShanghaiInput(now);
  backfillOpen.value = true;
}

async function submitBackfill() {
  feedback.value = "";
  // 本地时间换算失败（含空值）属于输入问题，直接提示，不碰 store；
  // 只有 store 调用失败才展示 store.actionError。
  let windowStart;
  let windowEnd;
  try {
    windowStart = shanghaiInputToIso(backfillDraft.start);
    windowEnd = shanghaiInputToIso(backfillDraft.end);
  } catch (error) {
    if (error instanceof TypeError) {
      feedback.value = "请填写有效的起止时间";
      return;
    }
    throw error;
  }
  try {
    await store.backfill({
      kind: backfillDraft.kind,
      windowStart,
      windowEnd,
      pointIds: null,
    });
    feedback.value = "手动补数任务已创建";
    backfillOpen.value = false;
  } catch {
    feedback.value = store.actionError;
  }
}

function jobName(kind) {
  return {
    data: "数据补数",
    alarm: "告警补数",
    init_data: "初始化数据",
    init_alarm: "初始化告警",
  }[kind] || kind;
}

function jobStatus(status) {
  return {
    queued: "等待中",
    running: "执行中",
    success: "已完成",
    failed: "失败",
  }[status] || status;
}

function triggerName(trigger) {
  return {
    startup: "启动",
    schedule: "定时",
    manual: "手动",
    reconnect: "重连",
    deploy: "上线",
  }[trigger] || trigger;
}

function syncStats(stats) {
  if (!stats) return "等待统计";
  const values = ["added", "changed", "deleted"]
    .filter((key) => Number.isInteger(stats[key]))
    .map((key) => `${{ added: "新增", changed: "变更", deleted: "下线" }[key]} ${stats[key]}`);
  return values.join(" · ") || "同步完成";
}

function shortTime(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(value));
}

function fullTime(value) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(new Date(value));
}
</script>

<template>
  <section class="system-status">
    <header class="system-status__hero">
      <div>
        <span>SYSTEM · CONNECTION · JOBS</span>
        <h1>系统状态</h1>
        <p>采集链路、推送新鲜度、自监控与后台任务统一对账。</p>
      </div>
      <div class="system-status__hero-state">
        <StatusDot :tone="heroState.tone" pulse />
        <strong>{{ heroState.label }}</strong>
        <small>一期只读 · 不展示 token</small>
      </div>
    </header>

    <div v-if="store.statusError" class="system-status__error" role="alert">
      {{ store.statusError }}
    </div>

    <div v-if="health" class="system-status__grid">
      <div class="system-status__column">
        <article class="status-card">
          <header>
            <strong>连接状态</strong>
            <span>{{ health.ems_session.online ? "CONNECTED" : "DISCONNECTED" }}</span>
          </header>
          <dl class="connection-list">
            <div>
              <dt><StatusDot :tone="health.ems_session.online ? 'success' : 'danger'" pulse /> EMS 北向会话</dt>
              <dd>{{ health.ems_session.online ? "正常" : "中断" }}</dd>
            </div>
            <div>
              <dt><StatusDot :tone="health.data_push.stalled ? 'danger' : 'success'" /> 数据推送</dt>
              <dd>{{ health.data_push.stalled ? "断流" : "新鲜" }}</dd>
            </div>
            <div>
              <dt><StatusDot :tone="health.selfmon.channels_ok ? 'success' : 'warning'" /> 通知渠道</dt>
              <dd>{{ health.selfmon.channels_ok ? "正常" : "需关注" }}</dd>
            </div>
            <div>
              <dt><StatusDot :tone="health.selfmon.webhooks_ok ? 'success' : 'warning'" /> Webhook</dt>
              <dd>{{ health.selfmon.webhooks_ok ? "正常" : "需关注" }}</dd>
            </div>
          </dl>
        </article>

        <article class="status-card status-card--heartbeat">
          <header>
            <strong>心跳检测 heart</strong>
            <span>/north/heart</span>
          </header>
          <div class="heartbeat-value">
            <strong>
              {{
                health.ems_session.last_heartbeat_at
                  ? Math.max(
                    0,
                    Math.round(
                      (Date.now() - Date.parse(health.ems_session.last_heartbeat_at))
                        / 1000,
                    ),
                  )
                  : "—"
              }}
            </strong>
            <span>秒前 · 间隔 15s · 连续 2 次失败断线</span>
          </div>
          <div class="heartbeat-track">
            <i :style="{ width: `${heartbeatProgress}%` }" />
          </div>
          <small>连续健康检查 {{ health.ems_session.heartbeat_streak }} 次</small>
        </article>

        <article class="status-card">
          <header>
            <strong>会话与推送事实</strong>
            <span>Asia/Shanghai</span>
          </header>
          <dl class="fact-list">
            <div>
              <dt>连接建立</dt>
              <dd>{{ fullTime(health.ems_session.connected_since) }}</dd>
            </div>
            <div>
              <dt>最近数据推送</dt>
              <dd>{{ fullTime(health.data_push.last_at) }}</dd>
            </div>
            <div>
              <dt>最近告警推送</dt>
              <dd>{{ fullTime(health.alarm_push.last_at) }}</dd>
            </div>
            <div>
              <dt>会话凭据</dt>
              <dd>已安全托管 · 不回显</dd>
            </div>
          </dl>
        </article>
      </div>

      <div class="system-status__column">
        <div class="metric-grid">
          <article>
            <span>今日入库值</span>
            <strong>{{ health.data_push.rows_today.toLocaleString("en-US") }}</strong>
            <small>{{ health.queue.rate_per_s.toFixed(2) }} rows/s</small>
          </article>
          <article>
            <span>队列积压</span>
            <strong>{{ health.queue.backlog }}</strong>
            <small>今日峰值 {{ health.queue.peak_today }}</small>
          </article>
          <article>
            <span>今日告警</span>
            <strong>{{ health.alarm_push.today_occur }}</strong>
            <small>恢复 {{ health.alarm_push.today_recover }}</small>
          </article>
          <article>
            <span>磁盘使用</span>
            <strong>{{ health.selfmon.disk_used_pct.toFixed(1) }}%</strong>
            <small>阈值 85%</small>
          </article>
        </div>

        <article class="status-card">
          <header>
            <strong>告警对账与自监控</strong>
            <span>{{ health.storm_active ? "STORM" : "STEADY" }}</span>
          </header>
          <dl class="fact-list">
            <div>
              <dt>最近告警对账</dt>
              <dd>
                {{ fullTime(health.reconcile.last_at) }} · 修复
                {{ health.reconcile.fixed }}
              </dd>
            </div>
            <div>
              <dt>EMS 凭据 / 配置</dt>
              <dd>{{ health.selfmon.credentials_ok ? "正常" : "异常" }}</dd>
            </div>
            <div>
              <dt>告警风暴</dt>
              <dd>{{ health.storm_active ? "抑制中" : "未触发" }}</dd>
            </div>
            <div>
              <dt>最近备份</dt>
              <dd>{{ fullTime(health.selfmon.last_backup_at) }}</dd>
            </div>
          </dl>
        </article>

        <article class="status-card status-card--codes">
          <header>
            <strong>V2.23 错误码摘要</strong>
            <span>error_code</span>
          </header>
          <div class="error-code-grid">
            <span><b class="error-code--ok">0</b>访问成功</span>
            <span><b class="error-code--fatal">2</b>TOKEN 异常 · 自动重登</span>
            <span><b class="error-code--minor">3</b>version 异常 · 停止重试</span>
            <span><b class="error-code--fatal">100</b>凭据错误 · 停止重试</span>
            <span><b class="error-code--fatal">106</b>心跳超时 · 自动重连</span>
            <span><b class="error-code--major">1/4/5</b>参数或服务异常</span>
          </div>
        </article>
      </div>
    </div>

    <div v-else class="system-status__placeholder" role="status">
      {{ store.statusError ? "系统状态暂不可用，正在自动重试" : "正在载入系统状态…" }}
    </div>

    <section class="system-jobs">
      <header>
        <div>
          <span>OPERATION QUEUE</span>
          <h2>同步与补数任务</h2>
        </div>
        <div v-if="isAdmin" class="system-jobs__actions">
          <UiButton
            data-action="manual-sync"
            :disabled="store.actionBusy"
            @click="manualSync"
          >
            全量配置同步
          </UiButton>
          <UiButton :disabled="store.actionBusy" @click="openBackfill">
            手动补数
          </UiButton>
          <UiButton
            data-action="initialize"
            variant="primary"
            :disabled="store.actionBusy"
            @click="initialize"
          >
            首次初始化
          </UiButton>
        </div>
      </header>
      <p v-if="feedback" class="system-jobs__feedback" role="status">
        {{ feedback }}
      </p>
      <div class="job-table">
        <div class="job-table__head">
          <span>任务</span>
          <span>触发</span>
          <span>范围 / 结果</span>
          <span>进度</span>
          <span>创建时间</span>
          <span>状态</span>
        </div>
        <div
          v-for="job in combinedJobs"
          :key="job.rowKey"
          data-system-job
          class="job-table__row"
        >
          <strong>#{{ job.id }} · {{ job.category }}</strong>
          <span>{{ triggerName(job.trigger) }}</span>
          <span>{{ job.detail }}</span>
          <span>{{ job.progress === null ? "—" : `${job.progress}%` }}</span>
          <time :datetime="job.createdAt">{{ fullTime(job.createdAt) }}</time>
          <b :class="`job-status job-status--${job.status}`">
            {{ jobStatus(job.status) }}
          </b>
        </div>
        <div v-if="combinedJobs.length === 0" class="job-table__empty">
          暂无同步或补数任务
        </div>
      </div>
    </section>

    <UiModal
      v-model:open="backfillOpen"
      title="创建手动补数任务"
    >
      <div class="backfill-form">
        <label>
          <span>补数类型</span>
          <select v-model="backfillDraft.kind">
            <option value="both">告警 + 数据</option>
            <option value="alarm">仅告警</option>
            <option value="data">仅数据</option>
          </select>
        </label>
        <label>
          <span>开始时间 · 上海时间</span>
          <input v-model="backfillDraft.start" type="datetime-local">
        </label>
        <label>
          <span>结束时间 · 上海时间</span>
          <input v-model="backfillDraft.end" type="datetime-local">
        </label>
        <p>服务端强制按 ≤1 天切片、每批 ≤100 测点并全局串行。</p>
      </div>
      <template #footer>
        <UiButton @click="backfillOpen = false">取消</UiButton>
        <UiButton
          variant="primary"
          :disabled="store.actionBusy"
          @click="submitBackfill"
        >
          创建任务
        </UiButton>
      </template>
    </UiModal>
  </section>
</template>

<style scoped>
.system-status {
  min-width: 920px;
  padding: 24px 26px 48px;
  color: var(--color-ink);
}

.system-status__hero {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
  padding: 14px 20px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-modal);
  background: var(--gradient-hero);
}

.system-status__hero span,
.system-jobs header span {
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 1.25px;
}

.system-status__hero h1 {
  margin: 3px 0 4px;
  font-size: 24px;
}

.system-status__hero p {
  margin: 0;
  color: var(--color-muted);
  font-size: 13px;
}

.system-status__hero-state {
  display: grid;
  grid-template-columns: auto auto;
  align-items: center;
  gap: 5px 8px;
  text-align: right;
}

.system-status__hero-state small {
  grid-column: 1 / -1;
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 10px;
}

.system-status__error,
.system-jobs__feedback {
  margin-bottom: 14px;
  padding: 10px 13px;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-button);
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 13px;
}

.system-status__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(420px, 1fr));
  align-items: start;
  gap: 20px;
}

.system-status__placeholder {
  display: grid;
  min-height: 240px;
  place-items: center;
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-card);
  color: var(--color-faint);
  font-size: 13px;
}

.system-status__column {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.status-card,
.system-jobs,
.metric-grid article {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.status-card {
  padding: 20px 22px;
}

.status-card > header,
.system-jobs > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.status-card > header strong {
  font-size: 15px;
}

.status-card > header span {
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 11px;
}

.connection-list,
.fact-list {
  margin: 8px 0 0;
}

.connection-list div,
.fact-list div {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 41px;
  border-bottom: 1px solid var(--color-divider);
}

.connection-list dt {
  display: flex;
  align-items: center;
  gap: 9px;
}

.connection-list dt,
.fact-list dt {
  color: var(--color-muted);
  font-size: 13px;
}

.connection-list dd,
.fact-list dd {
  margin: 0;
  font-family: var(--font-mono);
  font-size: 12px;
  text-align: right;
}

.heartbeat-value {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-top: 12px;
}

.heartbeat-value strong {
  color: var(--color-primary);
  font-family: var(--font-display);
  font-size: 38px;
}

.heartbeat-value span,
.status-card--heartbeat small {
  color: var(--color-muted);
  font-size: 12px;
}

.heartbeat-track {
  height: 8px;
  margin: 3px 0 9px;
  overflow: hidden;
  border-radius: 5px;
  background: var(--color-border-light);
}

.heartbeat-track i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: linear-gradient(90deg, var(--color-connect), var(--color-primary));
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 12px;
}

.metric-grid article {
  padding: 17px 18px;
}

.metric-grid span {
  color: var(--color-muted);
  font-size: 12px;
}

.metric-grid strong {
  display: block;
  margin: 7px 0 3px;
  font-family: var(--font-display);
  font-size: 29px;
}

.metric-grid small {
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 10px;
}

.error-code-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 0 18px;
  margin-top: 10px;
}

.error-code-grid span {
  display: flex;
  gap: 10px;
  padding: 9px 0;
  border-bottom: 1px solid var(--color-surface-subtle);
  color: var(--color-muted);
  font-size: 12px;
}

.error-code-grid b {
  min-width: 32px;
  font-family: var(--font-mono);
}

.error-code--ok {
  color: var(--color-primary);
}

.error-code--fatal {
  color: var(--level-1);
}

.error-code--major {
  color: var(--level-2);
}

.error-code--minor {
  color: var(--level-3);
}

.system-jobs {
  margin-top: 20px;
  overflow: hidden;
}

.system-jobs > header {
  padding: 16px 20px;
  border-bottom: 1px solid var(--color-border-light);
}

.system-jobs h2 {
  margin: 3px 0 0;
  font-size: 17px;
}

.system-jobs__actions {
  display: flex;
  gap: 8px;
}

.system-jobs__feedback {
  margin: 12px 20px 0;
  border-color: var(--color-primary-border);
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
}

.job-table__head,
.job-table__row {
  display: grid;
  grid-template-columns: 1.05fr 0.55fr 1.65fr 0.55fr 1.1fr 0.65fr;
  align-items: center;
  gap: 12px;
  min-width: 900px;
}

.job-table__head {
  padding: 10px 20px;
  background: var(--color-surface-muted);
  color: var(--color-recovered);
  font-size: 11px;
  font-weight: 700;
}

.job-table__row {
  min-height: 54px;
  padding: 8px 20px;
  border-top: 1px solid var(--color-divider);
  font-size: 12px;
}

.job-table__row > span,
.job-table__row time {
  color: var(--color-muted);
}

.job-table__row time {
  font-family: var(--font-mono);
  font-size: 11px;
}

.job-status {
  width: fit-content;
  padding: 3px 8px;
  border-radius: var(--radius-pill);
  font-size: 11px;
}

.job-status--success {
  background: rgba(15, 157, 143, 0.12);
  color: var(--color-primary-hover);
}

.job-status--running,
.job-status--queued {
  background: var(--level-5-soft);
  color: #2f6fb2;
}

.job-status--failed {
  background: var(--level-1-soft);
  color: var(--color-error-text);
}

.job-table__empty {
  padding: 30px;
  color: var(--color-faint);
  text-align: center;
}

.backfill-form {
  display: grid;
  gap: 14px;
}

.backfill-form label {
  display: grid;
  gap: 6px;
  color: var(--color-muted);
  font-size: 12px;
}

.backfill-form input,
.backfill-form select {
  min-height: 42px;
  border: 1px solid var(--color-input-border);
  border-radius: var(--radius-button);
  background: var(--color-surface);
  padding: 0 11px;
  color: var(--color-ink);
  font: inherit;
}

.backfill-form p {
  margin: 0;
  color: var(--color-faint);
  font-size: 12px;
}
</style>
