<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
} from "vue";

import { isExportExpired } from "../api/exports.js";
import { useExportStore } from "../stores/exports.js";


defineOptions({ name: "DownloadCenterView" });

const store = useExportStore();

const summary = computed(() => [
  { label: "任务总数", value: store.jobs.length, tone: "neutral" },
  { label: "处理中", value: store.pendingCount, tone: "active" },
  { label: "可下载", value: store.successCount, tone: "success" },
  { label: "失败", value: store.failedCount, tone: "danger" },
]);
// 跨代理契约：stores/exports.js 的 downloadingId（下载中为任务 id，否则
// null）；宽松判空同时兼容该字段尚未落地时的 undefined。
const anyDownloading = computed(() => store.downloadingId != null);

onMounted(() => {
  void store.start();
});
onBeforeUnmount(() => store.stop());

function kindLabel(kind) {
  return kind === "point_data" ? "测点数据" : "告警列表";
}

function statusLabel(job) {
  if (job.status === "queued") return "排队中";
  if (job.status === "running") return "生成中";
  if (job.status === "failed") return "失败";
  if (isExportExpired(job)) return "已过期";
  return "可下载";
}

function statusTone(job) {
  return isExportExpired(job) ? "expired" : job.status;
}

function canDownload(job) {
  return job.status === "success" && !isExportExpired(job);
}

// disabled 按钮不触发 hover 提示的浏览器差异较大，title 同时供无障碍朗读。
function downloadTitle(job) {
  if (store.downloadingId === job.id) return "正在下载该文件";
  if (canDownload(job) && anyDownloading.value) {
    return "另一任务正在下载，请稍候";
  }
  if (job.status === "failed") return "任务生成失败，无法下载";
  if (job.status !== "success") return "文件生成中，完成后可下载";
  if (isExportExpired(job)) return "文件已过期，完成后仅保留 7 天";
  return "下载 Excel 文件";
}

function rangeLabel(job) {
  const begin = job.kind === "point_data"
    ? job.params.start
    : job.params.from;
  const end = job.kind === "point_data"
    ? job.params.end
    : job.params.to;
  return `${formatTime(begin)} — ${formatTime(end)}`;
}

function detailLabel(job) {
  if (job.kind === "point_data") {
    return `${job.params.point_ids.length} 个测点 · ${job.params.granularity}`;
  }
  const filters = [
    job.params.levels.length ? `${job.params.levels.join("/")}级` : null,
    job.params.types.length ? `${job.params.types.length} 类事件` : null,
    job.params.q ? `“${job.params.q}”` : null,
  ].filter(Boolean);
  return filters.length ? filters.join(" · ") : "全部历史筛选结果";
}

function errorLabel(error) {
  return {
    row_limit_exceeded: "超过行数上限",
    invalid_job: "任务数据无效",
    processing_failed: "生成过程失败",
  }[error] || "生成过程失败";
}

function formatTime(value) {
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
</script>

<template>
  <div class="download-view">
    <section class="download-hero">
      <div>
        <p>EXPORT OPERATIONS · PRIVATE TASKS</p>
        <h1>下载中心</h1>
        <span>后台流式生成 Excel；每位用户仅能查看和下载自己的任务。</span>
      </div>
      <div class="download-retention">
        <strong>7 DAYS</strong>
        <span>文件完成后保留 7 天</span>
      </div>
    </section>

    <section class="download-summary" data-testid="export-summary">
      <article
        v-for="item in summary"
        :key="item.label"
        :class="`download-summary--${item.tone}`"
      >
        <span class="download-summary__label">
          {{ item.label }}
          <i aria-hidden="true" />
        </span>
        <strong>{{ item.value }}</strong>
      </article>
    </section>

    <p v-if="store.error || store.actionError" class="download-error" role="alert">
      {{ store.actionError || store.error }}
    </p>

    <section class="download-card" data-testid="export-table">
      <header>
        <div>
          <span>01</span>
          <div>
            <h2>导出任务</h2>
            <p>RECENT 100 · AUTO REFRESH 5S</p>
          </div>
        </div>
        <small :class="{ active: store.loading }">
          {{ store.loading ? "正在对账" : "状态已同步" }}
        </small>
      </header>

      <div class="download-grid download-grid--head">
        <span>类型 / 范围</span>
        <span>筛选摘要</span>
        <span>行数</span>
        <span>创建时间</span>
        <span>状态</span>
        <span>文件</span>
      </div>
      <div v-if="store.jobs.length" class="download-table">
        <div
          v-for="job in store.jobs"
          :key="job.id"
          class="download-grid download-row"
        >
          <div>
            <strong>{{ kindLabel(job.kind) }}</strong>
            <small>{{ rangeLabel(job) }}</small>
          </div>
          <div>
            <span>{{ detailLabel(job) }}</span>
            <small>任务 #{{ job.id }}</small>
          </div>
          <b>{{ job.row_count ?? "—" }}</b>
          <time :datetime="job.created_at">{{ formatTime(job.created_at) }}</time>
          <div>
            <span
              class="download-status"
              :class="`download-status--${statusTone(job)}`"
            >
              {{ statusLabel(job) }}
            </span>
            <small v-if="job.error">{{ errorLabel(job.error) }}</small>
          </div>
          <button
            type="button"
            data-testid="export-download"
            :disabled="!canDownload(job) || anyDownloading"
            :title="downloadTitle(job)"
            @click="store.download(job)"
          >
            {{ store.downloadingId === job.id ? "下载中…" : "下载 XLSX" }}
          </button>
        </div>
      </div>
      <p
        v-else-if="!store.initialized && store.loading"
        class="download-empty"
        role="status"
      >
        正在载入导出任务…
      </p>
      <p v-else class="download-empty">
        暂无导出任务。可从历史趋势或历史告警页面创建。
      </p>
    </section>
  </div>
</template>

<style scoped>
.download-view {
  min-width: 920px;
  min-height: 100%;
  padding: 24px;
  background:
    linear-gradient(135deg, rgb(15 157 143 / 4%), transparent 42%),
    var(--color-canvas);
  color: var(--color-ink);
}

.download-hero,
.download-summary,
.download-card {
  max-width: 1440px;
  margin: 0 auto;
}

.download-hero {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-modal);
  padding: 20px 22px;
  background: var(--gradient-hero);
}

.download-hero p,
.download-card header p {
  margin: 0 0 5px;
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.12em;
}

.download-hero h1 {
  margin: 0 0 6px;
  font-size: 24px;
}

.download-hero span,
.download-retention span {
  color: var(--color-muted);
  font-size: 13px;
}

.download-retention {
  display: grid;
  justify-items: end;
}

.download-retention strong {
  color: var(--color-ink);
  font-family: var(--font-mono);
  font-size: 22px;
}

.download-summary {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 12px;
  padding: 18px 0;
}

.download-summary article {
  display: grid;
  align-content: center;
  gap: 2px;
  min-height: 88px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  padding: 16px 18px;
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.download-summary__label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  color: var(--color-muted);
  font-size: 12px;
}

.download-summary__label i {
  width: 8px;
  height: 8px;
  flex: none;
  border-radius: 50%;
  background: var(--color-faint);
}

.download-summary strong {
  font-family: var(--font-display);
  font-size: 30px;
  line-height: 1.2;
}

.download-summary--active i { background: var(--color-info); }
.download-summary--success i { background: var(--color-primary); }
.download-summary--danger i { background: var(--color-danger); }

.download-summary--active strong { color: var(--color-info); }
.download-summary--success strong { color: var(--color-primary); }
.download-summary--danger strong { color: var(--color-danger); }

.download-card {
  /* overflow: clip 不产生滚动容器，sticky 表头相对页面滚动生效 */
  overflow: hidden;
  overflow: clip;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.download-card > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 70px;
  border-bottom: 1px solid var(--color-border);
  padding: 0 18px;
}

.download-card > header > div {
  display: flex;
  align-items: center;
  gap: 12px;
}

.download-card > header > div > span {
  color: var(--color-faint);
  font: 700 10px/20px var(--font-mono);
}

.download-card h2 {
  margin: 0;
  font-size: 16px;
}

.download-card header small {
  color: var(--color-muted);
}

.download-card header small.active {
  color: var(--color-primary);
}

.download-grid {
  display: grid;
  grid-template-columns: 2.2fr 1.7fr 0.55fr 0.85fr 0.8fr 0.8fr;
  align-items: center;
  column-gap: 14px;
}

.download-grid--head {
  position: sticky;
  z-index: 1;
  top: 0;
  min-height: 38px;
  border-bottom: 1px solid var(--color-border);
  padding: 0 18px;
  background: var(--color-surface-muted);
  color: var(--color-recovered);
  font-size: 12px;
  font-weight: 600;
}

.download-row {
  min-height: 74px;
  border-bottom: 1px solid var(--color-divider);
  padding: 8px 18px;
  font-size: 12px;
}

.download-row:hover {
  background: var(--color-row-hover);
}

.download-row:last-child { border-bottom: 0; }

.download-row > div {
  display: grid;
  gap: 4px;
  min-width: 0;
}

.download-row strong,
.download-row span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.download-row small,
.download-row time {
  color: var(--color-muted);
  font-size: 11px;
}

.download-row > b {
  font-family: var(--font-mono);
}

.download-status {
  width: fit-content;
  border-radius: var(--radius-pill);
  padding: 4px 8px;
  background: var(--color-divider);
  color: var(--color-muted);
  font-size: 11px;
  font-weight: 700;
}

.download-status--running,
.download-status--queued {
  background: var(--level-5-soft);
  color: var(--color-info);
}

.download-status--success {
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
}

.download-status--failed {
  background: var(--color-danger-soft);
  color: var(--color-danger);
}

.download-status--expired {
  background: var(--color-recovered-soft);
  color: var(--color-recovered);
}

.download-status + small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.download-row button {
  min-width: 92px;
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--color-primary);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  color: var(--color-primary);
  cursor: pointer;
  font-size: 12px;
  font-weight: 600;
}

.download-row button:disabled {
  border-color: var(--color-input-border-strong);
  color: var(--color-disabled);
  cursor: not-allowed;
}

.download-error {
  max-width: 1440px;
  margin: 0 auto 12px;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-button);
  padding: 10px 12px;
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 13px;
}

.download-empty {
  margin: 0;
  padding: 54px 18px;
  color: var(--color-muted);
  text-align: center;
}
</style>
