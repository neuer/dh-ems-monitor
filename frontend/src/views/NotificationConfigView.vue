<script setup>
import {
  computed,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
  watch,
} from "vue";

import UiButton from "../components/base/UiButton.vue";
import UiModal from "../components/base/UiModal.vue";
import { useAuthStore } from "../stores/auth.js";
import { useNotificationStore } from "../stores/notifications.js";
import { LEVEL_META } from "../utils/alarmMeta.js";


defineOptions({ name: "NotificationConfigView" });

const LEVELS = LEVEL_META;
// 与 api/notifications.js memberDraft 的联系方式校验保持一致（模块未导出，
// 这里前置同样的校验以便按成员与字段给出具体提示）。
const MEMBER_PHONE = /^\+?[0-9]{6,32}$/u;
const MEMBER_EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/u;
const MEMBER_WECOM = /^[A-Za-z0-9_.@-]{1,64}$/u;
const MEMBER_LIMIT = 100;
const CHANNELS = [
  { value: "voice", name: "语音", short: "VOICE" },
  { value: "sms", name: "短信", short: "SMS" },
  { value: "wecom", name: "企业微信", short: "WECOM" },
  { value: "email", name: "邮件", short: "EMAIL" },
];
const TEMPLATE_KINDS = [
  { value: "alarm", name: "告警产生" },
  { value: "remind", name: "重复提醒" },
  { value: "recover", name: "恢复通知" },
  { value: "storm_summary", name: "风暴汇总" },
];

const store = useNotificationStore();
const auth = useAuthStore();
const matrixDraft = ref([]);
const matrixDirty = ref(false);
const groupOpen = ref(false);
const editingGroupId = ref(null);
const groupError = ref("");
const feedback = ref("");
// 反馈条色调：success 成功 / warning 部分失败或提示 / error 失败
const feedbackTone = ref("success");
// 待确认删除的通知组：非空时打开 UiModal 确认弹层（替代原生 confirm）
const pendingRemoveGroup = ref(null);
const activeTemplate = ref("alarm");
const testDraft = reactive({
  channel: "wecom",
  memberId: null,
  text: "动环监控通知渠道测试",
});
const groupDraft = reactive({
  name: "",
  members: [],
});

const isAdmin = computed(() => auth.user?.role === "admin");
const members = computed(() =>
  store.groups.flatMap((group) =>
    group.members.map((member) => ({
      ...member,
      groupName: group.name,
    })),
  ),
);
const selectedTestMember = computed(() =>
  members.value.find((member) => member.id === testDraft.memberId) || null,
);
const selectedContact = computed(() => {
  const member = selectedTestMember.value;
  if (!member) return "请选择接收成员";
  if (["voice", "sms"].includes(testDraft.channel)) {
    return member.phone || "该成员未配置手机号";
  }
  if (testDraft.channel === "email") {
    return member.email || "该成员未配置邮箱";
  }
  return member.wecom || "该成员未配置企微账号";
});
const testEnabled = computed(() => {
  const member = selectedTestMember.value;
  if (!member || !member.enabled || !testDraft.text.trim()) return false;
  if (["voice", "sms"].includes(testDraft.channel)) return Boolean(member.phone);
  if (testDraft.channel === "email") return Boolean(member.email);
  return Boolean(member.wecom);
});
const groupTitle = computed(() =>
  editingGroupId.value === null ? "新增通知组" : "编辑通知组",
);

watch(
  () => store.matrix,
  (rows) => {
    // 用户改过矩阵后，30s 轮询不再冲掉未保存的草稿
    if (matrixDirty.value) return;
    matrixDraft.value = rows.map((row) => ({ ...row }));
  },
  { deep: true, immediate: true },
);
watch(
  members,
  (items) => {
    if (!items.some((item) => item.id === testDraft.memberId)) {
      testDraft.memberId = items[0]?.id ?? null;
    }
  },
  { immediate: true },
);

onMounted(() => {
  if (isAdmin.value) void store.startConfig();
});
onBeforeUnmount(() => store.stopConfig());

function toggleChannel(row, channel) {
  // 保存请求飞行中禁止继续改开关，避免草稿与在途请求互相覆盖
  if (store.mutating) return;
  row[channel] = !row[channel];
  matrixDirty.value = true;
}

function markMatrixDirty() {
  matrixDirty.value = true;
}

async function saveMatrix() {
  feedback.value = "";
  try {
    await store.saveMatrix(matrixDraft.value);
    matrixDirty.value = false;
    if (store.actionError) {
      // 已保存但刷新失败：按警示而非成功展示
      feedbackTone.value = "warning";
      feedback.value = store.actionError;
    } else {
      feedbackTone.value = "success";
      feedback.value = "通知矩阵已保存";
    }
  } catch {
    feedbackTone.value = "error";
    feedback.value = store.actionError;
  }
}

function emptyMember() {
  return {
    name: "",
    phone: "",
    email: "",
    wecom: "",
    enabled: true,
  };
}

function openGroup(group = null) {
  editingGroupId.value = group?.id ?? null;
  groupDraft.name = group?.name ?? "";
  groupDraft.members = group
    ? group.members.map((member) => ({
        name: member.name,
        phone: member.phone || "",
        email: member.email || "",
        wecom: member.wecom || "",
        enabled: member.enabled,
      }))
    : [emptyMember()];
  groupError.value = "";
  groupOpen.value = true;
}

function addMember() {
  if (groupDraft.members.length < MEMBER_LIMIT) {
    groupDraft.members.push(emptyMember());
  }
}

function removeMember(index) {
  groupDraft.members.splice(index, 1);
}

// 逐成员逐字段校验，返回空串表示通过；错误指明第 N 位成员与具体字段。
function memberError(member, index) {
  const phone = member.phone.trim();
  const email = member.email.trim();
  const wecom = member.wecom.trim();
  const ordinal = `第 ${index + 1} 位成员`;
  if (!member.name.trim()) return `${ordinal}必须填写姓名`;
  if (phone && !MEMBER_PHONE.test(phone)) {
    return `${ordinal}的手机号格式不正确`;
  }
  if (email && !MEMBER_EMAIL.test(email)) {
    return `${ordinal}的邮箱格式不正确`;
  }
  if (wecom && !MEMBER_WECOM.test(wecom)) {
    return `${ordinal}的企微账号格式不正确`;
  }
  if (!phone && !email && !wecom) {
    return `${ordinal}至少填写一种联系方式`;
  }
  return "";
}

async function submitGroup() {
  groupError.value = "";
  if (!groupDraft.name.trim()) {
    groupError.value = "请输入通知组名称";
    return;
  }
  for (const [index, member] of groupDraft.members.entries()) {
    const error = memberError(member, index);
    if (error) {
      groupError.value = error;
      return;
    }
  }
  try {
    const result = await store.saveGroup(
      {
        name: groupDraft.name,
        members: groupDraft.members.map((member) => ({
          ...member,
          phone: member.phone.trim() || null,
          email: member.email.trim() || null,
          wecom: member.wecom.trim() || null,
        })),
      },
      editingGroupId.value,
    );
    if (store.actionError) {
      feedbackTone.value = "warning";
      feedback.value = store.actionError;
    } else {
      feedbackTone.value = "success";
      feedback.value = editingGroupId.value === null
        ? `已创建通知组“${result.name}”`
        : `已更新通知组“${result.name}”`;
    }
    groupOpen.value = false;
  } catch {
    groupError.value = store.actionError;
  }
}

function askRemoveGroup(group) {
  pendingRemoveGroup.value = group;
}

async function confirmRemoveGroup() {
  const group = pendingRemoveGroup.value;
  if (!group) return;
  try {
    await store.removeGroup(group.id);
    if (store.actionError) {
      feedbackTone.value = "warning";
      feedback.value = store.actionError;
    } else {
      feedbackTone.value = "success";
      feedback.value = "通知组已删除";
    }
  } catch {
    feedbackTone.value = "error";
    feedback.value = store.actionError;
  } finally {
    pendingRemoveGroup.value = null;
  }
}

async function selectPreviewLevel(level) {
  await store.setPreviewLevel(level);
}

async function sendTest() {
  feedback.value = "";
  if (!testEnabled.value) {
    feedbackTone.value = "warning";
    feedback.value = selectedContact.value;
    return;
  }
  try {
    const result = await store.sendTest({
      channel: testDraft.channel,
      memberId: testDraft.memberId,
      text: testDraft.text,
    });
    if (result.status === "sent") {
      feedbackTone.value = "success";
      feedback.value = `测试发送成功 · ${result.cost_ms ?? 0}ms`;
    } else {
      feedbackTone.value = "warning";
      feedback.value = `测试流水已记录 · ${statusName(result.status)}`;
    }
  } catch {
    feedbackTone.value = "error";
    feedback.value = store.actionError;
  }
}

function statusName(status) {
  return {
    pending: "待发送",
    retrying: "重试中",
    sent: "已发送",
    failed: "失败",
    cancelled: "已取消",
    unknown: "结果未知",
  }[status] || status;
}
</script>

<template>
  <section
    v-if="!isAdmin"
    class="notify-access"
    role="status"
  >
    <strong>仅管理员可访问通知配置</strong>
    <span>查看者仍可在“通知记录”页面查询发送流水。</span>
  </section>

  <section v-else class="notify-config">
    <div class="notify-config__intro">
      <div>
        <p class="notify-config__eyebrow">ROUTING · GROUPS · TEMPLATE</p>
        <h1>通知配置</h1>
        <p>
          按告警级别配置渠道与固定通知组。所有模板均为纯文本，不含链接；
          配置只影响平台通知，不向 EMS 写入任何规则或控制量。
        </p>
      </div>
      <div class="notify-config__intro-actions">
        <span class="notify-config__safe">一期平台本地配置</span>
        <UiButton
          data-testid="notify-test-send"
          variant="secondary"
          :disabled="store.mutating || !testEnabled"
          @click="sendTest"
        >
          发送渠道测试
        </UiButton>
      </div>
    </div>

    <div
      v-if="feedback"
      class="notify-config__feedback"
      :class="`notify-config__feedback--${feedbackTone}`"
      role="status"
    >
      {{ feedback }}
    </div>
    <div v-if="store.error" class="notify-config__error" role="alert">
      {{ store.error }}
    </div>

    <section class="notify-card" data-testid="notify-matrix">
      <header class="notify-card__header">
        <div>
          <span class="notify-card__index">01</span>
          <div>
            <h2>级别 → 渠道矩阵</h2>
            <p>每级选择实际发送渠道与唯一通知组</p>
          </div>
        </div>
        <UiButton
          size="small"
          :disabled="store.mutating || matrixDraft.length !== 5 || !matrixDirty"
          @click="saveMatrix"
        >
          保存矩阵
        </UiButton>
      </header>

      <div
        v-if="store.configLoading && !matrixDraft.length"
        class="notify-empty"
      >
        正在加载通知矩阵…
      </div>
      <div
        v-else-if="store.configInitialized && !matrixDraft.length"
        class="notify-empty"
      >
        通知矩阵暂不可用
        <UiButton size="small" @click="store.loadConfig()">重新加载</UiButton>
      </div>
      <div v-else class="matrix-table">
        <div class="matrix-table__head">
          <span>级别</span>
          <span v-for="channel in CHANNELS" :key="channel.value">
            {{ channel.name }}
            <small>{{ channel.short }}</small>
          </span>
          <span>通知组</span>
        </div>
        <div
          v-for="row in matrixDraft"
          :key="row.level"
          class="matrix-table__row"
          data-testid="notify-matrix-row"
        >
          <div class="matrix-table__level">
            <i :style="{ background: LEVELS[row.level - 1].color }" />
            <strong>{{ row.level }}</strong>
            <span>{{ LEVELS[row.level - 1].label }}</span>
          </div>
          <button
            v-for="channel in CHANNELS"
            :key="channel.value"
            type="button"
            class="matrix-toggle"
            :class="{ 'matrix-toggle--on': row[channel.value] }"
            :aria-pressed="row[channel.value]"
            :aria-label="`${LEVELS[row.level - 1].label}${channel.name}`"
            :disabled="store.mutating"
            @click="toggleChannel(row, channel.value)"
          >
            <span />
          </button>
          <select
            v-model.number="row.group_id"
            aria-label="通知组"
            :disabled="store.mutating"
            @change="markMatrixDirty"
          >
            <option
              v-for="group in store.groups"
              :key="group.id"
              :value="group.id"
            >
              {{ group.name }}
            </option>
          </select>
        </div>
      </div>
    </section>

    <div class="notify-config__grid">
      <section class="notify-card" data-testid="notify-groups">
        <header class="notify-card__header">
          <div>
            <span class="notify-card__index">02</span>
            <div>
              <h2>通知组与成员</h2>
              <p>姓名与各渠道联系方式由管理员维护</p>
            </div>
          </div>
          <UiButton size="small" @click="openGroup()">新增通知组</UiButton>
        </header>

        <div class="group-list">
          <div
            v-if="store.configLoading && !store.groups.length"
            class="notify-empty"
          >
            正在加载通知组…
          </div>
          <div
            v-else-if="!store.groups.length"
            class="notify-empty"
          >
            尚未创建通知组
          </div>
          <article
            v-for="group in store.groups"
            :key="group.id"
            class="group-card"
          >
            <header>
              <div>
                <strong>{{ group.name }}</strong>
                <span>{{ group.members.length }} 位成员</span>
              </div>
              <div class="group-card__actions">
                <button type="button" @click="openGroup(group)">编辑</button>
                <button type="button" @click="askRemoveGroup(group)">删除</button>
              </div>
            </header>
            <div v-if="group.members.length" class="group-card__members">
              <div v-for="member in group.members" :key="member.id">
                <span
                  class="group-card__status"
                  :class="{ 'group-card__status--off': !member.enabled }"
                />
                <strong>{{ member.name }}</strong>
                <small>{{ member.phone || "—" }}</small>
                <small>{{ member.wecom || member.email || "—" }}</small>
              </div>
            </div>
            <p v-else class="group-card__empty">尚未添加成员</p>
          </article>
        </div>
      </section>

      <section class="notify-card" data-testid="notify-template-preview">
        <header class="notify-card__header">
          <div>
            <span class="notify-card__index">03</span>
            <div>
              <h2>纯文本模板预览</h2>
              <p>与 worker 实际发送渲染器保持一致</p>
            </div>
          </div>
        </header>
        <div class="template-levels" aria-label="模板级别">
          <button
            v-for="level in LEVELS"
            :key="level.value"
            type="button"
            :class="{ active: store.previewLevel === level.value }"
            @click="selectPreviewLevel(level.value)"
          >
            {{ level.value }} {{ level.label }}
          </button>
        </div>
        <div class="template-kinds" aria-label="模板类型">
          <button
            v-for="kind in TEMPLATE_KINDS"
            :key="kind.value"
            type="button"
            :class="{ active: activeTemplate === kind.value }"
            @click="activeTemplate = kind.value"
          >
            {{ kind.name }}
          </button>
        </div>
        <pre>{{ store.preview?.[activeTemplate] || "模板加载中…" }}</pre>
        <p class="template-note">
          级别、对象路径、告警内容、快照值与上海时间由服务端填充；链接会在发送边界再次拒绝或移除。
        </p>
      </section>
    </div>

    <section class="notify-card notify-test">
      <header class="notify-card__header">
        <div>
          <span class="notify-card__index">04</span>
          <div>
            <h2>渠道测试发送</h2>
            <p>绕过告警路由，但写入通知流水与审计</p>
          </div>
        </div>
      </header>
      <div class="notify-test__fields">
        <label>
          <span>渠道</span>
          <select v-model="testDraft.channel">
            <option
              v-for="channel in CHANNELS"
              :key="channel.value"
              :value="channel.value"
            >
              {{ channel.name }}
            </option>
          </select>
        </label>
        <label>
          <span>接收成员</span>
          <select v-model.number="testDraft.memberId">
            <option
              v-for="member in members"
              :key="member.id"
              :value="member.id"
              :disabled="!member.enabled"
            >
              {{ member.name }} · {{ member.groupName }}
            </option>
          </select>
        </label>
        <label class="notify-test__message">
          <span>测试消息（纯文本）</span>
          <input
            v-model="testDraft.text"
            type="text"
            maxlength="500"
            autocomplete="off"
          >
        </label>
        <UiButton
          :disabled="store.mutating || !testEnabled"
          @click="sendTest"
        >
          发送并记录
        </UiButton>
      </div>
      <p class="notify-test__contact">{{ selectedContact }}</p>
    </section>
  </section>

  <UiModal
    v-if="isAdmin"
    v-model:open="groupOpen"
    :title="groupTitle"
    width="760px"
    :dismissible="!store.mutating"
  >
    <div class="group-editor" data-testid="notify-group-editor">
      <label>
        <span>通知组名称</span>
        <input
          v-model="groupDraft.name"
          type="text"
          maxlength="128"
          autocomplete="off"
        >
      </label>
      <div class="group-editor__members-head">
        <div>
          <strong>成员联系方式</strong>
          <span>至少填写手机号、邮箱、企微账号中的一项</span>
          <span
            v-if="groupDraft.members.length >= MEMBER_LIMIT"
            class="group-editor__limit"
          >
            已达 {{ MEMBER_LIMIT }} 位成员上限
          </span>
        </div>
        <button
          type="button"
          :disabled="groupDraft.members.length >= MEMBER_LIMIT"
          :title="groupDraft.members.length >= MEMBER_LIMIT ? `每组最多 ${MEMBER_LIMIT} 位成员` : ''"
          @click="addMember"
        >
          ＋ 添加成员
        </button>
      </div>
      <div class="group-editor__members">
        <div
          v-for="(member, index) in groupDraft.members"
          :key="index"
          class="group-editor__member"
        >
          <input
            v-model="member.name"
            type="text"
            placeholder="姓名"
            maxlength="128"
          >
          <input
            v-model="member.phone"
            type="tel"
            placeholder="手机号"
            maxlength="32"
          >
          <input
            v-model="member.email"
            type="email"
            placeholder="邮箱"
            maxlength="320"
          >
          <input
            v-model="member.wecom"
            type="text"
            placeholder="企微账号"
            maxlength="64"
          >
          <label class="group-editor__enabled">
            <input v-model="member.enabled" type="checkbox">
            启用
          </label>
          <button
            type="button"
            class="group-editor__remove"
            aria-label="删除成员"
            @click="removeMember(index)"
          >
            ×
          </button>
        </div>
      </div>
      <p v-if="groupError" class="group-editor__error" role="alert">
        {{ groupError }}
      </p>
    </div>
    <template #footer>
      <UiButton
        variant="secondary"
        :disabled="store.mutating"
        @click="groupOpen = false"
      >
        取消
      </UiButton>
      <UiButton
        variant="primary"
        :loading="store.mutating"
        @click="submitGroup"
      >
        保存通知组
      </UiButton>
    </template>
  </UiModal>

  <UiModal
    v-if="isAdmin"
    :open="pendingRemoveGroup !== null"
    title="删除通知组"
    width="460px"
    :dismissible="!store.mutating"
    @close="pendingRemoveGroup = null"
  >
    <div v-if="pendingRemoveGroup" class="group-remove">
      <p class="group-remove__target">
        <strong>{{ pendingRemoveGroup.name }}</strong>
        <span>{{ pendingRemoveGroup.members.length }} 位成员</span>
      </p>
      <p class="group-remove__note">
        删除后不可恢复；仍被通知矩阵引用的通知组需先改派级别，否则删除会被拒绝。
      </p>
    </div>
    <template #footer>
      <UiButton :disabled="store.mutating" @click="pendingRemoveGroup = null">
        取消
      </UiButton>
      <UiButton
        variant="danger"
        :loading="store.mutating"
        data-testid="notify-group-remove-confirm"
        @click="confirmRemoveGroup"
      >
        确认删除
      </UiButton>
    </template>
  </UiModal>
</template>

<style scoped>
.notify-config {
  min-width: 920px;
  padding: 24px;
  color: var(--color-ink);
}

.notify-access {
  display: flex;
  min-height: 280px;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 8px;
  margin: 24px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.notify-access strong {
  font-size: 18px;
}

.notify-access span {
  color: var(--color-muted);
  font-size: 13px;
}

.notify-config__intro {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 24px;
  margin-bottom: 18px;
}

.notify-config__eyebrow {
  margin: 0 0 5px;
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 1.5px;
}

.notify-config__intro h1 {
  margin: 0;
  font-size: 24px;
}

.notify-config__intro p:not(.notify-config__eyebrow) {
  max-width: 720px;
  margin: 7px 0 0;
  color: var(--color-muted);
  font-size: 13px;
  line-height: 1.65;
}

.notify-config__intro-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.notify-config__safe {
  padding: 5px 10px;
  border-radius: var(--radius-pill);
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-size: 11px;
  font-weight: 700;
}

.notify-config__feedback,
.notify-config__error {
  margin-bottom: 14px;
  padding: 10px 14px;
  border: 1px solid var(--color-primary-border);
  border-radius: var(--radius-button);
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-size: 12px;
}

.notify-config__feedback--warning {
  border-color: var(--color-warning-soft-border);
  background: var(--color-warning-soft);
  color: var(--color-warning-soft-text);
}

.notify-config__feedback--error,
.notify-config__error {
  border-color: var(--color-danger-soft-border);
  background: var(--color-danger-soft);
  color: var(--color-error-text);
}

.notify-card {
  overflow: hidden;
  margin-bottom: 18px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.notify-card__header {
  display: flex;
  min-height: 68px;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 0 20px;
  border-bottom: 1px solid var(--color-border);
}

.notify-card__header > div {
  display: flex;
  align-items: center;
  gap: 12px;
}

.notify-card__header h2 {
  margin: 0;
  font-size: 15px;
}

.notify-card__header p {
  margin: 3px 0 0;
  color: var(--color-muted);
  font-size: 11px;
}

.notify-card__index {
  color: var(--color-disabled);
  font-family: var(--font-display);
  font-size: 26px;
  font-weight: 700;
}

.matrix-table__head,
.matrix-table__row {
  display: grid;
  grid-template-columns: 130px repeat(4, minmax(96px, 1fr)) minmax(180px, 1.35fr);
  align-items: center;
}

.matrix-table__head {
  min-height: 42px;
  padding: 0 20px;
  background: var(--color-surface-muted);
  color: var(--color-recovered);
  font-size: 12px;
  font-weight: 600;
  text-align: center;
}

.matrix-table__head > span:first-child,
.matrix-table__head > span:last-child {
  text-align: left;
}

.matrix-table__head small {
  display: block;
  margin-top: 2px;
  color: var(--color-disabled);
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 0.5px;
}

.matrix-table__row {
  min-height: 58px;
  padding: 0 20px;
  border-top: 1px solid var(--color-divider);
}

.matrix-table__row select,
.notify-test select,
.notify-test input,
.group-editor input {
  min-height: 38px;
  border: 1px solid var(--color-input-border);
  border-radius: var(--radius-control);
  outline: none;
  background: var(--color-surface-muted);
  color: var(--color-ink);
  font: inherit;
  font-size: 12px;
}

.matrix-table__row select:focus,
.notify-test select:focus,
.notify-test input:focus,
.group-editor input:focus {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.matrix-table__row select:disabled {
  color: var(--color-disabled);
  cursor: not-allowed;
}

.matrix-table__row select {
  width: 100%;
  padding: 0 10px;
}

.matrix-table__level {
  display: flex;
  align-items: center;
  gap: 8px;
}

.matrix-table__level i {
  width: 3px;
  height: 28px;
  border-radius: 3px;
}

.matrix-table__level strong {
  font-family: var(--font-display);
  font-size: 22px;
}

.matrix-table__level span {
  color: var(--color-muted);
  font-size: 12px;
}

.matrix-toggle {
  display: flex;
  width: 42px;
  height: 24px;
  align-items: center;
  justify-self: center;
  padding: 2px;
  border: 0;
  border-radius: var(--radius-pill);
  background: var(--color-input-border);
  cursor: pointer;
  transition: background var(--transition-fast);
}

.matrix-toggle span {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--color-surface);
  box-shadow: 0 1px 3px rgba(20, 32, 50, 0.18);
  transition: transform var(--transition-fast);
}

.matrix-toggle:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.matrix-toggle--on {
  background: var(--color-primary);
}

.matrix-toggle--on span {
  transform: translateX(18px);
}

.notify-config__grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(360px, 0.85fr);
  gap: 18px;
}

.group-list {
  padding: 12px;
}

.notify-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 10px;
  padding: 32px 20px;
  color: var(--color-faint);
  font-size: 12px;
  text-align: center;
}

.group-card {
  overflow: hidden;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-panel);
  background: var(--color-surface-muted);
}

.group-card + .group-card {
  margin-top: 10px;
}

.group-card > header {
  display: flex;
  min-height: 50px;
  align-items: center;
  justify-content: space-between;
  padding: 0 12px;
  border-bottom: 1px solid var(--color-border);
}

.group-card > header strong {
  display: block;
  font-size: 13px;
}

.group-card > header span {
  color: var(--color-muted);
  font-size: 11px;
}

.group-card__actions {
  display: flex;
  gap: 8px;
}

.group-card__actions button,
.group-editor__members-head button,
.group-editor__remove {
  border: 0;
  background: transparent;
  color: var(--color-primary-hover);
  cursor: pointer;
  font: inherit;
  font-size: 11px;
  font-weight: 700;
}

.group-card__actions button {
  min-height: 34px;
  border-radius: var(--radius-tag);
  padding: 0 8px;
}

.group-card__actions button:hover {
  background: var(--color-primary-soft);
}

.group-card__actions button:last-child,
.group-editor__remove {
  color: var(--color-danger);
}

.group-card__members > div {
  display: grid;
  grid-template-columns: 10px minmax(90px, 0.8fr) 120px minmax(120px, 1.3fr);
  align-items: center;
  gap: 8px;
  min-height: 38px;
  padding: 0 12px;
  border-top: 1px solid var(--color-divider);
  font-size: 11px;
}

.group-card__members > div:first-child {
  border-top: 0;
}

.group-card__members small {
  overflow: hidden;
  color: var(--color-muted);
  font-family: var(--font-mono);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.group-card__status {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--color-success);
}

.group-card__status--off {
  background: var(--color-disabled);
}

.group-card__empty {
  margin: 0;
  padding: 16px;
  color: var(--color-muted);
  font-size: 11px;
  text-align: center;
}

.template-levels,
.template-kinds {
  display: flex;
  gap: 6px;
  padding: 14px 16px 0;
}

.template-kinds {
  padding-top: 8px;
}

.template-levels button,
.template-kinds button {
  min-height: 30px;
  padding: 0 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  background: var(--color-surface);
  color: var(--color-muted);
  cursor: pointer;
  font: inherit;
  font-size: 11px;
}

.template-levels button.active,
.template-kinds button.active {
  border-color: var(--color-primary);
  background: var(--color-primary-soft);
  color: var(--color-primary);
  font-weight: 700;
}

.notify-card pre {
  min-height: 176px;
  margin: 12px 16px;
  padding: 16px;
  border: 1px solid #26374c;
  border-radius: var(--radius-panel);
  overflow-x: auto;
  background: var(--color-sidebar);
  color: #dce8f3;
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 1.75;
  white-space: pre-wrap;
}

.template-note {
  margin: 0;
  padding: 0 16px 16px;
  color: var(--color-muted);
  font-size: 11px;
  line-height: 1.6;
}

.notify-test__fields {
  display: grid;
  grid-template-columns: 150px 230px minmax(280px, 1fr) auto;
  align-items: end;
  gap: 12px;
  padding: 16px 20px 8px;
}

.notify-test label,
.group-editor > label {
  display: grid;
  gap: 6px;
  color: var(--color-muted);
  font-size: 11px;
}

.notify-test select,
.notify-test input {
  width: 100%;
  padding: 0 10px;
  box-sizing: border-box;
}

.notify-test__contact {
  margin: 0;
  padding: 0 20px 16px;
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 11px;
}

.group-editor {
  display: grid;
  gap: 16px;
}

.group-editor > label input {
  padding: 0 10px;
}

.group-editor__members-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
}

.group-editor__members-head strong {
  display: block;
  font-size: 13px;
}

.group-editor__members-head span {
  display: block;
  margin-top: 3px;
  color: var(--color-muted);
  font-size: 11px;
}

.group-editor__members-head .group-editor__limit {
  color: var(--color-warning);
  font-weight: 700;
}

.group-editor__members-head button:disabled {
  color: var(--color-faint);
  cursor: default;
}

.group-editor__member {
  display: grid;
  grid-template-columns: 110px 130px minmax(160px, 1fr) 120px 62px 28px;
  align-items: center;
  gap: 7px;
  padding: 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-panel);
  background: var(--color-surface-muted);
}

.group-editor__member + .group-editor__member {
  margin-top: 8px;
}

.group-editor__member input:not([type="checkbox"]) {
  min-width: 0;
  padding: 0 8px;
  background: var(--color-surface);
}

.group-editor__enabled {
  display: flex;
  align-items: center;
  gap: 4px;
  color: var(--color-muted);
  font-size: 11px;
}

.group-editor__enabled input {
  min-height: auto;
}

.group-editor__remove {
  font-size: 18px;
}

.group-editor__error {
  margin: 0;
  color: var(--color-danger);
  font-size: 11px;
}

.group-remove {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.group-remove__target {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  padding: 12px 14px;
  background: var(--color-surface-muted);
}

.group-remove__target strong {
  font-size: 14px;
}

.group-remove__target span {
  color: var(--color-muted);
  font-size: 12px;
}

.group-remove__note {
  margin: 0;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-control);
  padding: 8px 12px;
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 12px;
}

@media (max-width: 1180px) {
  .notify-config__grid {
    grid-template-columns: 1fr;
  }
}
</style>
