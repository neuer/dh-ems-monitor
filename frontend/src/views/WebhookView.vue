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
import UiTag from "../components/base/UiTag.vue";
import { useAuthStore } from "../stores/auth.js";
import { useWebhookStore } from "../stores/webhooks.js";
import { LEVEL_META } from "../utils/alarmMeta.js";
import { formatShanghaiDateTime } from "../utils/time.js";

defineOptions({ name: "WebhookView" });

const LEVELS = LEVEL_META;
const EVENTS = [
  { value: "occur", name: "发生" },
  { value: "recover", name: "恢复" },
  { value: "ack", name: "确认" },
];
const DELIVERY_STATUSES = [
  { value: "pending", name: "待投递" },
  { value: "retrying", name: "重试中" },
  { value: "sent", name: "已送达" },
  { value: "failed", name: "失败" },
];

const store = useWebhookStore();
const auth = useAuthStore();
const editorOpen = ref(false);
const editingId = ref(null);
const editorError = ref("");
const feedback = ref("");
// 反馈条色调：success 成功 / warning 部分失败 / error 失败
const feedbackTone = ref("success");
const draft = reactive(emptyDraft());

const isAdmin = computed(() => auth.user?.role === "admin");
const editorTitle = computed(() =>
  editingId.value === null ? "新增 Webhook 端点" : "编辑 Webhook 端点",
);
const deliveriesEndpoint = computed(() =>
  store.endpoints.find((item) => item.id === store.deliveriesEndpointId) ||
  null,
);
const deliveryPageCount = computed(() =>
  Math.max(1, Math.ceil(store.deliveriesTotal / store.deliveriesPageSize)),
);
const deliveryPageNumbers = computed(() => {
  const start = Math.max(
    1,
    Math.min(store.deliveriesPage - 2, deliveryPageCount.value - 4),
  );
  const end = Math.min(deliveryPageCount.value, start + 4);
  return Array.from(
    { length: Math.max(0, end - start + 1) },
    (_, index) => start + index,
  );
});

onMounted(() => {
  void store.start();
});
onBeforeUnmount(() => {
  store.stop();
});

function emptyDraft() {
  return {
    name: "",
    url: "",
    secret: "",
    enabled: true,
    level_filter: [1, 2, 3, 4, 5],
    event_filter: ["occur", "recover", "ack"],
  };
}

function replaceDraft(next) {
  Object.assign(draft, emptyDraft(), next);
}

function openCreate() {
  editingId.value = null;
  editorError.value = "";
  replaceDraft(emptyDraft());
  editorOpen.value = true;
}

function openEdit(endpoint) {
  editingId.value = endpoint.id;
  editorError.value = "";
  replaceDraft({
    name: endpoint.name,
    url: endpoint.url,
    secret: "",
    enabled: endpoint.enabled,
    level_filter: [...endpoint.level_filter],
    event_filter: [...endpoint.event_filter],
  });
  editorOpen.value = true;
}

function toggleLevel(level) {
  const selected = new Set(draft.level_filter);
  if (selected.has(level)) selected.delete(level);
  else selected.add(level);
  draft.level_filter = [...selected].sort((left, right) => left - right);
}

function toggleEvent(event) {
  const selected = new Set(draft.event_filter);
  if (selected.has(event)) selected.delete(event);
  else selected.add(event);
  draft.event_filter = [...selected];
}

function urlError(value) {
  const trimmed = value.trim();
  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    return "URL 格式无效，请输入完整地址（例如 https://intranet.example.com/hook）";
  }
  if (!["http:", "https:"].includes(parsed.protocol)) {
    return "URL 仅支持 http:// 或 https:// 协议（仅限内网地址）";
  }
  if (!parsed.hostname) {
    return "URL 缺少有效的主机名";
  }
  return "";
}

async function submitEndpoint() {
  editorError.value = "";
  feedback.value = "";
  if (!draft.name.trim()) {
    editorError.value = "请填写端点名称";
    return;
  }
  const invalidUrl = urlError(draft.url);
  if (invalidUrl) {
    editorError.value = invalidUrl;
    return;
  }
  if (editingId.value === null && draft.secret.length < 16) {
    editorError.value = "HMAC 密钥至少 16 个字符";
    return;
  }
  if (
    editingId.value !== null &&
    draft.secret.length > 0 &&
    draft.secret.length < 16
  ) {
    editorError.value = "更换密钥时至少 16 个字符，留空表示保留现有密钥";
    return;
  }
  if (!draft.level_filter.length) {
    editorError.value = "至少选择一个告警级别";
    return;
  }
  if (!draft.event_filter.length) {
    editorError.value = "至少选择一种投递事件";
    return;
  }
  try {
    const result = await store.save(
      { ...draft, secret: draft.secret === "" ? null : draft.secret },
      editingId.value,
    );
    if (store.actionError) {
      // 已保存但列表刷新失败：按警示而非成功展示
      feedbackTone.value = "warning";
    } else {
      feedbackTone.value = "success";
      feedback.value = editingId.value === null
        ? `已创建 Webhook 端点 #${result.id}`
        : `已更新 Webhook 端点 #${result.id}`;
    }
    editorOpen.value = false;
  } catch {
    feedbackTone.value = "error";
    editorError.value = store.actionError;
  }
}

async function toggleEndpoint(endpoint) {
  feedback.value = "";
  try {
    await store.toggle(endpoint);
    if (store.actionError) {
      feedbackTone.value = "warning";
    } else {
      feedbackTone.value = "success";
      feedback.value = endpoint.enabled ? "端点已停用" : "端点已启用";
    }
  } catch {
    feedbackTone.value = "error";
  }
}

async function removeEndpoint(endpoint) {
  if (!window.confirm(`删除 Webhook 端点“${endpoint.name}”？投递流水会保留。`)) {
    return;
  }
  feedback.value = "";
  try {
    await store.remove(endpoint.id);
    if (store.actionError) {
      feedbackTone.value = "warning";
    } else {
      feedbackTone.value = "success";
      feedback.value = "Webhook 端点已删除";
    }
  } catch {
    feedbackTone.value = "error";
  }
}

async function sendTest(endpoint) {
  feedback.value = "";
  try {
    const delivery = await store.sendTest(endpoint.id);
    if (delivery.status === "sent") {
      feedbackTone.value = "success";
      feedback.value =
        `测试事件已投递：HTTP ${delivery.http_code ?? "—"} · ${delivery.cost_ms ?? "—"}ms`;
    } else {
      feedbackTone.value = "error";
      feedback.value = delivery.error || `投递失败（状态：${delivery.status}）`;
    }
  } catch {
    feedbackTone.value = "error";
  }
}

function levelNames(levels) {
  if (levels.length === 5) return "全部级别";
  return levels
    .map((level) => LEVELS.find((item) => item.value === level)?.label)
    .join("、");
}

function eventNames(events) {
  return events
    .map((event) => EVENTS.find((item) => item.value === event)?.name)
    .join(" / ");
}

function deliveryStatusName(value) {
  return DELIVERY_STATUSES.find((item) => item.value === value)?.name || value;
}

function deliveryStatusTone(value) {
  return {
    pending: "neutral",
    retrying: "warning",
    sent: "success",
    failed: "danger",
  }[value] || "neutral";
}

function timeLabel(value) {
  if (!value) return "—";
  return formatShanghaiDateTime(new Date(value));
}
</script>

<template>
  <section v-if="!isAdmin" class="webhook-access" role="status">
    <strong>仅管理员可访问 Webhook 管理</strong>
    <span>查看者可在“通知记录”页面查询渠道发送流水。</span>
  </section>

  <main v-else class="webhook-workspace">
    <header class="webhook-toolbar">
      <div class="webhook-intro">
        <p>WEBHOOK ENDPOINTS</p>
        <h1>Webhook 管理</h1>
        <span>
          告警发生 / 恢复 / 确认按 HMAC 签名全量投递到内网端点，不经过降噪与通知矩阵。
          密钥只写不读；连续失败 20 次端点自动停用。
        </span>
      </div>
      <UiButton
        data-testid="webhook-create"
        variant="primary"
        size="small"
        @click="openCreate"
      >
        ＋ 新增端点
      </UiButton>
    </header>

    <p
      v-if="store.actionError || feedback"
      class="webhook-feedback"
      :class="`webhook-feedback--${feedbackTone}`"
      role="status"
    >
      {{ store.actionError || feedback }}
    </p>

    <section class="webhook-table" data-testid="webhook-table">
      <div class="webhook-grid webhook-grid--head">
        <span>端点</span>
        <span>投递范围</span>
        <span>状态</span>
        <span>连续失败</span>
        <span>操作</span>
      </div>
      <div v-if="store.loading && !store.endpoints.length" class="webhook-empty">
        正在加载 Webhook 端点…
      </div>
      <div v-else-if="store.error && !store.endpoints.length" class="webhook-empty">
        {{ store.error }}
        <UiButton size="small" @click="store.load()">重新加载</UiButton>
      </div>
      <div v-else-if="!store.endpoints.length" class="webhook-empty">
        尚未创建 Webhook 端点
      </div>
      <template v-else>
        <article
          v-for="endpoint in store.endpoints"
          :key="endpoint.id"
          class="webhook-grid webhook-row"
        >
          <span class="webhook-name">
            <strong>{{ endpoint.name }}</strong>
            <small :title="endpoint.url">{{ endpoint.url }}</small>
          </span>
          <span class="webhook-scope">
            <UiTag tone="primary">{{ levelNames(endpoint.level_filter) }}</UiTag>
            <UiTag>{{ eventNames(endpoint.event_filter) }}</UiTag>
          </span>
          <span class="webhook-state">
            <UiTag
              :tone="!endpoint.enabled ? 'neutral' : endpoint.disabled_note ? 'danger' : 'success'"
              pill
            >
              {{ !endpoint.enabled ? "已停用" : endpoint.disabled_note ? "自动停用" : "运行中" }}
            </UiTag>
            <small v-if="endpoint.disabled_note" :title="endpoint.disabled_note">
              {{ endpoint.disabled_note }}
            </small>
          </span>
          <span
            class="webhook-fails"
            :class="{ 'webhook-fails--hot': endpoint.fail_count > 0 }"
          >
            {{ endpoint.fail_count }} / 20
          </span>
          <span class="webhook-actions" data-testid="webhook-row-actions">
            <button type="button" @click="openEdit(endpoint)">编辑</button>
            <button type="button" @click="toggleEndpoint(endpoint)">
              {{ endpoint.enabled ? "停用" : "启用" }}
            </button>
            <button
              type="button"
              :disabled="store.testingId === endpoint.id"
              @click="sendTest(endpoint)"
            >
              {{ store.testingId === endpoint.id ? "发送中…" : "发送测试" }}
            </button>
            <button type="button" @click="store.openDeliveries(endpoint.id)">
              流水
            </button>
            <button type="button" class="danger" @click="removeEndpoint(endpoint)">
              删除
            </button>
          </span>
        </article>
      </template>
    </section>

    <UiModal
      :open="editorOpen"
      :title="editorTitle"
      description="URL 保存、测试与每次投递都会重新解析并校验内网地址；禁止跟随重定向。"
      width="640px"
      :dismissible="!store.mutating"
      @close="editorOpen = false"
    >
      <form
        class="webhook-editor"
        data-testid="webhook-editor"
        @submit.prevent="submitEndpoint"
      >
        <label class="editor-field">
          <span>端点名称</span>
          <input
            v-model="draft.name"
            type="text"
            maxlength="128"
            required
            placeholder="例如：运维工单系统"
          >
        </label>
        <label class="editor-field">
          <span>投递 URL</span>
          <input
            v-model="draft.url"
            type="text"
            maxlength="2048"
            required
            placeholder="https://intranet.example.com/dcm-webhook"
          >
        </label>
        <label class="editor-field">
          <span>HMAC 密钥</span>
          <input
            v-model="draft.secret"
            type="password"
            minlength="16"
            maxlength="1024"
            autocomplete="new-password"
            :required="editingId === null"
            :placeholder="editingId === null ? '至少 16 个字符' : '已安全托管 · 不回显，留空表示保留'"
          >
          <small>签名头 X-DCM-Signature = HMAC_SHA256(密钥, 时间戳.报文)</small>
        </label>
        <fieldset>
          <legend>告警级别</legend>
          <div class="level-options">
            <button
              v-for="level in LEVELS"
              :key="level.value"
              type="button"
              :class="{ active: draft.level_filter.includes(level.value) }"
              @click="toggleLevel(level.value)"
            >
              {{ level.label }}
            </button>
          </div>
        </fieldset>
        <fieldset>
          <legend>投递事件</legend>
          <div class="level-options">
            <button
              v-for="event in EVENTS"
              :key="event.value"
              type="button"
              :class="{ active: draft.event_filter.includes(event.value) }"
              @click="toggleEvent(event.value)"
            >
              {{ event.name }}
            </button>
          </div>
        </fieldset>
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
          @click="submitEndpoint"
        >
          保存端点
        </UiButton>
      </template>
    </UiModal>

    <UiModal
      :open="store.deliveriesEndpointId !== null"
      :title="deliveriesEndpoint ? `投递流水 · ${deliveriesEndpoint.name}` : '投递流水'"
      width="860px"
      @close="store.closeDeliveries()"
    >
      <section class="delivery-table" data-testid="webhook-deliveries">
        <div class="delivery-grid delivery-grid--head">
          <span>时间</span>
          <span>事件</span>
          <span>状态</span>
          <span>尝试</span>
          <span>HTTP / 耗时</span>
          <span>结果</span>
        </div>
        <div
          v-if="store.deliveriesLoading && !store.deliveries.length"
          class="webhook-empty"
        >
          正在加载投递流水…
        </div>
        <div
          v-else-if="store.deliveriesError"
          class="webhook-empty"
        >
          {{ store.deliveriesError }}
          <UiButton size="small" @click="store.loadDeliveries()">重试</UiButton>
        </div>
        <div v-else-if="!store.deliveries.length" class="webhook-empty">
          暂无投递流水
        </div>
        <template v-else>
          <div
            v-for="row in store.deliveries"
            :key="row.id"
            class="delivery-grid delivery-row"
          >
            <span class="delivery-time">{{ timeLabel(row.created_at) }}</span>
            <span>
              {{ EVENTS.find((item) => item.value === row.event)?.name || row.event }}
              <small v-if="row.alarm_guid" :title="row.alarm_guid">GUID</small>
            </span>
            <span>
              <UiTag :tone="deliveryStatusTone(row.status)" pill>
                {{ deliveryStatusName(row.status) }}
              </UiTag>
            </span>
            <!-- /4 为最大尝试次数：首发 1 次 + 后端 1/5/15min 三次重试 -->
            <span>{{ row.attempt }}<small>/4</small></span>
            <span>
              {{ row.http_code ?? "—" }} ·
              {{ row.cost_ms === null ? "—" : `${row.cost_ms}ms` }}
            </span>
            <span class="delivery-result" :title="row.error || ''">
              {{ row.error || "送达成功" }}
            </span>
          </div>
        </template>
      </section>
      <template #footer>
        <span class="delivery-pagination">
          共 <strong>{{ store.deliveriesTotal }}</strong> 条
        </span>
        <button
          type="button"
          :disabled="store.deliveriesPage <= 1"
          @click="store.setDeliveriesPage(store.deliveriesPage - 1)"
        >
          上一页
        </button>
        <button
          v-for="page in deliveryPageNumbers"
          :key="page"
          type="button"
          :class="{ active: page === store.deliveriesPage }"
          @click="store.setDeliveriesPage(page)"
        >
          {{ page }}
        </button>
        <button
          type="button"
          :disabled="store.deliveriesPage >= deliveryPageCount"
          @click="store.setDeliveriesPage(store.deliveriesPage + 1)"
        >
          下一页
        </button>
      </template>
    </UiModal>
  </main>
</template>

<style scoped>
.webhook-access {
  display: flex;
  height: 100%;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--color-muted);
}

.webhook-access strong {
  color: var(--color-ink);
  font-size: 16px;
}

.webhook-workspace {
  display: flex;
  height: 100%;
  min-width: 960px;
  min-height: 0;
  flex-direction: column;
  gap: 14px;
  padding: 20px 22px;
  animation: dv-fade 300ms ease;
}

.webhook-toolbar {
  display: flex;
  flex: none;
  align-items: flex-end;
  justify-content: space-between;
  gap: 24px;
}

.webhook-intro p {
  margin: 0 0 5px;
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 1.5px;
}

.webhook-intro h1 {
  margin: 0 0 7px;
  font-size: 24px;
}

.webhook-intro span {
  color: var(--color-muted);
  font-size: 12px;
}

.webhook-feedback {
  flex: none;
  margin: 0;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  padding: 8px 12px;
  background: var(--color-surface);
  color: var(--color-muted);
  font-size: 12px;
}

.webhook-feedback--success {
  color: var(--color-primary-hover);
}

.webhook-feedback--warning {
  border-color: var(--color-warning);
  color: var(--color-warning);
}

.webhook-feedback--error {
  border-color: var(--color-danger);
  color: var(--color-danger);
}

.webhook-table {
  display: flex;
  min-height: 0;
  flex: 1;
  flex-direction: column;
  overflow: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
}

.webhook-grid {
  display: grid;
  grid-template-columns: minmax(200px, 1.2fr) minmax(180px, 1fr) 130px 90px 260px;
  gap: 14px;
  align-items: center;
  padding: 10px 16px;
}

.webhook-grid--head {
  position: sticky;
  top: 0;
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface-subtle);
  color: var(--color-faint);
  font-size: 11px;
  font-weight: 700;
}

.webhook-row + .webhook-row {
  border-top: 1px solid var(--color-border);
}

.webhook-name,
.webhook-state {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.webhook-name strong {
  font-size: 13px;
}

.webhook-name small,
.webhook-state small {
  overflow: hidden;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.webhook-scope {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.webhook-fails {
  font-family: var(--font-mono);
  font-size: 12px;
}

.webhook-fails--hot {
  color: var(--color-danger);
  font-weight: 700;
}

.webhook-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.webhook-actions button {
  border: 0;
  background: transparent;
  color: var(--color-primary);
  cursor: pointer;
  font-size: 12px;
  padding: 0;
}

.webhook-actions button:disabled {
  color: var(--color-faint);
  cursor: default;
}

.webhook-actions button.danger {
  color: var(--color-danger);
}

.webhook-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 48px 16px;
  color: var(--color-faint);
  font-size: 12px;
}

.webhook-editor {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.webhook-editor fieldset {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  margin: 0;
  padding: 10px 12px 12px;
}

.webhook-editor legend {
  color: var(--color-faint);
  font-size: 11px;
  font-weight: 700;
  padding: 0 4px;
}

.editor-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.editor-field span {
  font-size: 12px;
  font-weight: 700;
}

.editor-field input {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  font-size: 13px;
  min-height: 36px;
  padding: 0 10px;
}

.editor-field small {
  color: var(--color-faint);
  font-size: 11px;
}

.editor-check {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}

.editor-error {
  margin: 0;
  color: var(--color-danger);
  font-size: 12px;
}

.level-options {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.level-options button {
  border: 1px solid var(--color-border);
  border-radius: var(--radius-pill);
  background: var(--color-surface);
  color: var(--color-muted);
  cursor: pointer;
  font-size: 12px;
  min-height: 30px;
  padding: 0 14px;
}

.level-options button.active {
  border-color: var(--color-primary);
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-weight: 700;
}

.delivery-table {
  display: flex;
  flex-direction: column;
  max-height: 50vh;
  overflow: auto;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
}

.delivery-grid {
  display: grid;
  grid-template-columns: 150px 90px 90px 52px 110px minmax(140px, 1fr);
  gap: 10px;
  align-items: center;
  padding: 8px 12px;
  font-size: 12px;
}

.delivery-grid--head {
  position: sticky;
  top: 0;
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface-subtle);
  color: var(--color-faint);
  font-size: 11px;
  font-weight: 700;
}

.delivery-row + .delivery-row {
  border-top: 1px solid var(--color-border);
}

.delivery-time {
  font-family: var(--font-mono);
  font-size: 11px;
}

.delivery-result {
  overflow: hidden;
  color: var(--color-muted);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.delivery-pagination {
  margin-right: auto;
  color: var(--color-faint);
  font-size: 12px;
}
</style>
