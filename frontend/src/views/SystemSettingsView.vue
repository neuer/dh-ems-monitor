<script setup>
import {
  computed,
  onMounted,
  reactive,
  ref,
  watch,
} from "vue";

import UiButton from "../components/base/UiButton.vue";
import { useAuthStore } from "../stores/auth.js";
import { useSystemStore } from "../stores/system.js";


defineOptions({ name: "SystemSettingsView" });

const store = useSystemStore();
const auth = useAuthStore();
const feedback = ref("");
// success / error / note 三态：保存结果必须分流，失败不得用成功色。
const feedbackTone = ref("success");
const isAdmin = computed(() => auth.user?.role === "admin");
const draft = reactive({
  ems: {
    base_url: "",
    username: "",
    password: "",
    version: "",
    recv_host: "",
    recv_port: 8800,
    allowed_sources: "",
    trusted_proxies: "",
  },
  debounce_window_min: 5,
  storm_global: 50,
  storm_device: 10,
  storm_summary: 5,
  remind_interval: 30,
  recover_enabled: true,
  freshness_seconds: 60,
  backfill_gap: 2,
  init_data_days: 7,
  init_alarm_days: 30,
  reconcile_at: "02:30",
  webhook_cidrs: "",
  webhook_ports: "",
  wecom_webhook_url: "",
  smtp: {
    host: "",
    port: 465,
    user: "",
    password: "",
    from: "",
  },
  sms: {
    base_url: "",
    app_key: "",
    app_secret: "",
  },
});

watch(
  () => store.settings,
  (settings) => {
    if (!settings) return;
    Object.assign(draft.ems, {
      base_url: settings.ems.base_url,
      username: settings.ems.username,
      password: "",
      version: settings.ems.version,
      recv_host: settings.ems.recv_host,
      recv_port: settings.ems.recv_port,
      allowed_sources: settings.ems.allowed_sources.join("\n"),
      trusted_proxies: settings.ems.trusted_proxies.join("\n"),
    });
    draft.debounce_window_min = settings.debounce.window_min;
    draft.storm_global = settings.storm.global_per_min;
    draft.storm_device = settings.storm.device_per_min;
    draft.storm_summary = settings.storm.summary_interval_min;
    draft.remind_interval = settings.remind.interval_min;
    draft.recover_enabled = settings.recover_notice.enabled;
    draft.freshness_seconds = settings.freshness.data_stall_alarm_s;
    draft.backfill_gap = settings.backfill.batch_gap_s;
    draft.init_data_days = settings.backfill.init_data_days;
    draft.init_alarm_days = settings.backfill.init_alarm_days;
    draft.reconcile_at = settings.reconcile.daily_at;
    draft.webhook_cidrs = settings.webhook.allowed_cidrs.join("\n");
    draft.webhook_ports = settings.webhook.allowed_ports.join(", ");
    draft.wecom_webhook_url = "";
    Object.assign(draft.smtp, {
      host: settings.smtp.host,
      port: settings.smtp.port,
      user: settings.smtp.user,
      password: "",
      from: settings.smtp.from,
    });
    Object.assign(draft.sms, {
      base_url: settings.sms.base_url,
      app_key: settings.sms.app_key,
      app_secret: "",
    });
  },
  { immediate: true, deep: true },
);

onMounted(() => {
  if (isAdmin.value && !store.settingsLoaded) void store.loadSettings();
});

async function save() {
  feedback.value = "";
  const settings = store.settings;
  if (!settings) return;
  const webhookPorts = [
    ...new Set(
      draft.webhook_ports
        .split(/[\s,]+/u)
        .filter(Boolean)
        .map(Number),
    ),
  ];
  if (
    webhookPorts.length === 0
    || webhookPorts.some(
      (port) => !Number.isInteger(port) || port < 1 || port > 65_535,
    )
  ) {
    store.settingsError =
      "Webhook 允许端口须为 1–65535 的整数、去重后至少 1 个（可用逗号或空格分隔）";
    return;
  }
  // 契约（openapi.yaml SystemSettingsPatch）：顶层与嵌套对象均为部分提交且
  // minProperties 1。与 store.settings 逐字段 diff，仅提交变更字段——
  // EMS 未配置时 base_url 等为 ""，整包提交会被 minLength 1 拒绝。
  const patch = {};
  const ems = {
    base_url: draft.ems.base_url.trim(),
    username: draft.ems.username.trim(),
    version: draft.ems.version.trim(),
    recv_host: draft.ems.recv_host.trim(),
    recv_port: Number(draft.ems.recv_port),
    allowed_sources: lines(draft.ems.allowed_sources),
    trusted_proxies: lines(draft.ems.trusted_proxies),
  };
  const emsPatch = {};
  for (const [key, value] of Object.entries(ems)) {
    const current = settings.ems[key];
    const changed = Array.isArray(value)
      ? !sameList(value, current)
      : value !== current;
    if (changed) emsPatch[key] = value;
  }
  // 密钥字段仅写不读：非空才提交。
  const emsPassword = draft.ems.password.trim();
  if (emsPassword) emsPatch.password = emsPassword;
  if (Object.keys(emsPatch).length > 0) patch.ems = emsPatch;

  const scalarBlocks = {
    debounce: { window_min: Number(draft.debounce_window_min) },
    storm: {
      global_per_min: Number(draft.storm_global),
      device_per_min: Number(draft.storm_device),
      summary_interval_min: Number(draft.storm_summary),
    },
    remind: { interval_min: Number(draft.remind_interval) },
    recover_notice: { enabled: draft.recover_enabled },
    freshness: {
      data_stall_alarm_s: Number(draft.freshness_seconds),
    },
    backfill: {
      batch_gap_s: Number(draft.backfill_gap),
      init_data_days: Number(draft.init_data_days),
      init_alarm_days: Number(draft.init_alarm_days),
    },
    reconcile: { daily_at: draft.reconcile_at },
  };
  for (const [key, values] of Object.entries(scalarBlocks)) {
    const changed = Object.fromEntries(
      Object.entries(values).filter(
        ([field, value]) => value !== settings[key][field],
      ),
    );
    if (Object.keys(changed).length > 0) patch[key] = changed;
  }

  const webhookPatch = {};
  const webhookCidrs = lines(draft.webhook_cidrs);
  if (!sameList(webhookCidrs, settings.webhook.allowed_cidrs)) {
    webhookPatch.allowed_cidrs = webhookCidrs;
  }
  if (!sameList(webhookPorts, settings.webhook.allowed_ports)) {
    webhookPatch.allowed_ports = webhookPorts;
  }
  if (Object.keys(webhookPatch).length > 0) patch.webhook = webhookPatch;

  const wecomWebhook = draft.wecom_webhook_url.trim();
  if (wecomWebhook) {
    patch.wecom = {
      mode: "group_robot",
      webhook_url: wecomWebhook,
    };
  }
  // smtp/sms 的文本字段契约 minLength 1 且无 null 约定：清空字段无法停用
  // 渠道，空值一律视为“保留现状”（与密钥字段同语义），UI 已注明停用需
  // 联系后端支持。
  const smtpPatch = {};
  const smtpPort = Number(draft.smtp.port);
  if (smtpPort !== settings.smtp.port) smtpPatch.port = smtpPort;
  for (const [key, value] of Object.entries({
    host: draft.smtp.host.trim(),
    user: draft.smtp.user.trim(),
    from: draft.smtp.from.trim(),
  })) {
    if (value && value !== settings.smtp[key]) smtpPatch[key] = value;
  }
  const smtpPassword = draft.smtp.password.trim();
  if (smtpPassword) smtpPatch.password = smtpPassword;
  if (Object.keys(smtpPatch).length > 0) patch.smtp = smtpPatch;

  const smsPatch = {};
  for (const [key, value] of Object.entries({
    base_url: draft.sms.base_url.trim(),
    app_key: draft.sms.app_key.trim(),
  })) {
    if (value && value !== settings.sms[key]) smsPatch[key] = value;
  }
  const smsSecret = draft.sms.app_secret.trim();
  if (smsSecret) smsPatch.app_secret = smsSecret;
  if (Object.keys(smsPatch).length > 0) patch.sms = smsPatch;

  if (Object.keys(patch).length === 0) {
    feedbackTone.value = "note";
    feedback.value = "设置没有变更，无需保存";
    return;
  }
  try {
    await store.saveSettings(patch);
    draft.ems.password = "";
    draft.wecom_webhook_url = "";
    draft.smtp.password = "";
    draft.sms.app_secret = "";
    feedbackTone.value = "success";
    feedback.value = "系统设置已保存；EMS 连接参数在 collector 下一次安全重连时生效，通知渠道由 worker 定时自动重载，采集与补数参数在 collector 重启后生效";
  } catch {
    // store.saveSettings 已把服务端 detail 拼进 settingsError；
    // actionError 与固定文案依次为兜底。读出后清空，避免与顶部错误横幅双份同现。
    feedbackTone.value = "error";
    feedback.value = store.settingsError
      || store.actionError
      || "保存失败，请核对设置值";
    store.settingsError = "";
  }
}

function sameList(left, right) {
  return Array.isArray(right)
    && left.length === right.length
    && left.every((item, index) => item === right[index]);
}

function lines(value) {
  return value
    .split(/[\n,]+/u)
    .map((item) => item.trim())
    .filter(Boolean);
}
</script>

<template>
  <section v-if="!isAdmin" class="settings-access" role="status">
    <strong>仅管理员可访问系统设置</strong>
    <span>系统状态页仍向所有已认证值守用户开放。</span>
  </section>

  <section v-else class="system-settings">
    <header class="system-settings__hero">
      <div>
        <span>SYSTEM PARAMETERS · ENCRYPTED CREDENTIALS</span>
        <h1>系统设置</h1>
        <p>EMS 连接与平台参数；一期只读仅表示绝不向 EMS 写规则或控制量。</p>
      </div>
      <div>
        <strong>凭据密文落库</strong>
        <small>密钥字段仅写不读</small>
      </div>
    </header>

    <div v-if="store.settingsError" class="settings-feedback" role="alert">
      {{ store.settingsError }}
    </div>

    <template v-if="store.settings">
      <section class="settings-card settings-card--ems">
        <header>
          <div>
            <span>EMS CONNECTION</span>
            <h2>EMS 连接配置</h2>
          </div>
          <b>
            {{ store.settings.ems.password_configured ? "口令已配置" : "口令未配置" }}
          </b>
        </header>
        <div class="settings-form settings-form--three">
          <label class="settings-field settings-field--wide">
            <span>北向地址 base_url</span>
            <input v-model="draft.ems.base_url" name="ems-base-url">
          </label>
          <label class="settings-field">
            <span>账号 username</span>
            <input v-model="draft.ems.username" name="ems-username" autocomplete="off">
          </label>
          <label class="settings-field">
            <span>
              口令 password
              <i>{{ store.settings.ems.password_configured ? "已配置" : "未配置" }}</i>
            </span>
            <input
              v-model="draft.ems.password"
              name="ems-password"
              type="password"
              autocomplete="new-password"
              placeholder="留空则保留现有口令"
            >
          </label>
          <label class="settings-field">
            <span>协议版本 version</span>
            <input v-model="draft.ems.version" name="ems-version">
          </label>
          <label class="settings-field">
            <span>接收主机 recv_host</span>
            <input v-model="draft.ems.recv_host" name="ems-recv-host">
          </label>
          <label class="settings-field">
            <span>接收端口 recv_port</span>
            <input
              v-model.number="draft.ems.recv_port"
              name="ems-recv-port"
              type="number"
              min="1"
              max="65535"
            >
          </label>
          <label class="settings-field">
            <span>推送来源白名单 allowed_sources</span>
            <textarea
              v-model="draft.ems.allowed_sources"
              name="ems-allowed-sources"
              rows="4"
              placeholder="每行一个 IP 或 CIDR"
            />
          </label>
          <label class="settings-field">
            <span>可信代理 trusted_proxies</span>
            <textarea
              v-model="draft.ems.trusted_proxies"
              name="ems-trusted-proxies"
              rows="4"
              placeholder="默认留空"
            />
          </label>
        </div>
        <p class="settings-note">
          保存 EMS 项不会调用任何 EMS 写接口；collector 在下一次安全重连时读取新配置。
        </p>
      </section>

      <div class="settings-grid">
        <section class="settings-card">
          <header>
            <div>
              <span>ALARM NOISE</span>
              <h2>降噪与提醒</h2>
            </div>
          </header>
          <div class="settings-form settings-form--two">
            <label class="settings-field">
              <span>防抖窗口 · min</span>
              <input v-model.number="draft.debounce_window_min" type="number" min="0.01">
            </label>
            <label class="settings-field">
              <span>重复提醒 · min</span>
              <input v-model.number="draft.remind_interval" type="number" min="0.01">
            </label>
            <label class="settings-field">
              <span>全局风暴阈值 · /min</span>
              <input v-model.number="draft.storm_global" type="number" min="1">
            </label>
            <label class="settings-field">
              <span>单设备风暴阈值 · /min</span>
              <input v-model.number="draft.storm_device" type="number" min="1">
            </label>
            <label class="settings-field">
              <span>风暴汇总间隔 · min</span>
              <input v-model.number="draft.storm_summary" type="number" min="0.01">
            </label>
            <label class="settings-toggle">
              <input v-model="draft.recover_enabled" type="checkbox">
              <span>
                <strong>恢复通知</strong>
                <small>固定 1–3 级 · 企业微信</small>
              </span>
            </label>
          </div>
        </section>

        <section class="settings-card">
          <header>
            <div>
              <span>COLLECTION SAFETY</span>
              <h2>采集与补数</h2>
            </div>
          </header>
          <div class="settings-lock">
            <strong>心跳协议锁定</strong>
            <span>15 秒 · 连续 2 次失败</span>
          </div>
          <div class="settings-form settings-form--two">
            <label class="settings-field">
              <span>数据断流告警 · s</span>
              <input v-model.number="draft.freshness_seconds" type="number" min="60">
            </label>
            <label class="settings-field">
              <span>补数批间隔 · s</span>
              <input v-model.number="draft.backfill_gap" type="number" min="2">
            </label>
            <label class="settings-field">
              <span>初始化数据 · days</span>
              <input v-model.number="draft.init_data_days" type="number" min="0" max="7">
            </label>
            <label class="settings-field">
              <span>初始化告警 · days</span>
              <input v-model.number="draft.init_alarm_days" type="number" min="1" max="30">
            </label>
            <label class="settings-field">
              <span>每日对账时间</span>
              <input v-model="draft.reconcile_at" type="time">
            </label>
          </div>
          <p class="settings-note">
            每批固定 ≤100 测点、≤1 天，严格串行且间隔 ≥2 秒；保存后重启 collector 生效。
          </p>
        </section>

        <section class="settings-card settings-card--wide">
          <header>
            <div>
              <span>NETWORK ALLOWLIST</span>
              <h2>Webhook 网络策略</h2>
            </div>
            <b>端点仍在 Webhook 配置页管理</b>
          </header>
          <div class="settings-form settings-form--two">
            <label class="settings-field">
              <span>允许网段 allowed_cidrs</span>
              <textarea
                v-model="draft.webhook_cidrs"
                rows="4"
                placeholder="每行一个 CIDR"
              />
            </label>
            <label class="settings-field">
              <span>允许端口 allowed_ports</span>
              <textarea
                v-model="draft.webhook_ports"
                rows="4"
                placeholder="80, 443"
              />
            </label>
          </div>
          <div class="settings-lock settings-lock--inline">
            <strong>语音降级锁定</strong>
            <span>provider=none · fallback=sms</span>
          </div>
        </section>

        <section class="settings-card settings-card--wide">
          <header>
            <div>
              <span>NOTIFICATION CREDENTIALS</span>
              <h2>正式通知渠道</h2>
            </div>
            <b>密钥仅写不读</b>
          </header>
          <div class="settings-provider">
            <div class="settings-provider__head">
              <strong>企业微信 · 群机器人</strong>
              <span>
                {{ store.settings.wecom.webhook_configured ? "Webhook 已配置" : "Webhook 未配置" }}
              </span>
            </div>
            <label class="settings-field settings-field--wide">
              <span>机器人 webhook_url</span>
              <input
                v-model="draft.wecom_webhook_url"
                name="wecom-webhook-url"
                type="password"
                autocomplete="new-password"
                placeholder="留空则保留现有地址"
              >
            </label>
          </div>

          <div class="settings-form settings-form--three settings-provider">
            <div class="settings-provider__head settings-field--wide">
              <strong>邮件 · SMTP TLS</strong>
              <span>
                {{ store.settings.smtp.password_configured ? "口令已配置" : "口令未配置" }}
              </span>
            </div>
            <label class="settings-field">
              <span>SMTP 主机</span>
              <input v-model="draft.smtp.host" name="smtp-host">
            </label>
            <label class="settings-field">
              <span>SMTP 端口</span>
              <input v-model.number="draft.smtp.port" name="smtp-port" type="number" min="1" max="65535">
            </label>
            <label class="settings-field">
              <span>SMTP 用户</span>
              <input v-model="draft.smtp.user" name="smtp-user" autocomplete="off">
            </label>
            <label class="settings-field">
              <span>发件地址</span>
              <input v-model="draft.smtp.from" name="smtp-from" type="email">
            </label>
            <label class="settings-field">
              <span>SMTP 口令</span>
              <input
                v-model="draft.smtp.password"
                name="smtp-password"
                type="password"
                autocomplete="new-password"
                placeholder="留空则保留"
              >
            </label>
          </div>

          <div class="settings-form settings-form--three settings-provider">
            <div class="settings-provider__head settings-field--wide">
              <strong>短信平台</strong>
              <span>
                {{ store.settings.sms.app_secret_configured ? "密钥已配置" : "密钥未配置" }}
              </span>
            </div>
            <label class="settings-field settings-field--wide">
              <span>短信 API base_url</span>
              <input v-model="draft.sms.base_url" name="sms-base-url">
            </label>
            <label class="settings-field">
              <span>app_key</span>
              <input v-model="draft.sms.app_key" name="sms-app-key" autocomplete="off">
            </label>
            <label class="settings-field">
              <span>app_secret</span>
              <input
                v-model="draft.sms.app_secret"
                name="sms-app-secret"
                type="password"
                autocomplete="new-password"
                placeholder="留空则保留"
              >
            </label>
          </div>
          <p class="settings-note">
            生产首次启用前须按 M0 核对真实企微方式、短信契约与 SMTP 信任链；保存不会发送测试消息。
            保存按变更字段提交；已配置的渠道不支持通过清空字段来停用（接口契约不接受空值），需停用请联系后端支持。
          </p>
        </section>
      </div>

      <footer class="settings-actions">
        <span
          v-if="feedback"
          :class="`settings-actions__feedback--${feedbackTone}`"
          role="status"
        >{{ feedback }}</span>
        <UiButton
          data-action="save-settings"
          variant="primary"
          :disabled="store.settingsLoading"
          @click="save"
        >
          {{ store.settingsLoading ? "保存中…" : "保存系统设置" }}
        </UiButton>
      </footer>
    </template>
    <p v-else class="settings-loading" role="status">
      正在载入系统设置…
    </p>
  </section>
</template>

<style scoped>
.system-settings {
  min-width: 920px;
  padding: 24px 26px 110px;
  color: var(--color-ink);
}

.system-settings__hero {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  margin-bottom: 20px;
  padding: 20px 22px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-modal);
  background: var(--gradient-hero);
}

.system-settings__hero > div:first-child > span,
.settings-card header span {
  color: var(--color-primary);
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 1.2px;
}

.system-settings__hero h1 {
  margin: 4px 0 5px;
  font-size: 24px;
}

.system-settings__hero p {
  margin: 0;
  color: var(--color-muted);
  font-size: 13px;
}

.system-settings__hero > div:last-child {
  display: grid;
  gap: 3px;
  text-align: right;
}

.system-settings__hero small {
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 10px;
}

.settings-access {
  display: grid;
  place-content: center;
  height: 100%;
  gap: 8px;
  color: var(--color-muted);
  text-align: center;
}

.settings-access strong {
  color: var(--color-ink);
  font-size: 18px;
}

.settings-feedback {
  margin-bottom: 14px;
  padding: 10px 13px;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-button);
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 13px;
}

.settings-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 20px;
  margin-top: 20px;
}

.settings-card {
  padding: 20px 22px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}

.settings-card--wide {
  grid-column: 1 / -1;
}

.settings-card header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 16px;
}

.settings-card h2 {
  margin: 3px 0 0;
  font-size: 16px;
}

.settings-card header > b {
  padding: 4px 9px;
  border-radius: var(--radius-pill);
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-size: 11px;
}

.settings-form {
  display: grid;
  gap: 14px;
}

.settings-form--three {
  grid-template-columns: repeat(3, 1fr);
}

.settings-form--two {
  grid-template-columns: repeat(2, 1fr);
}

.settings-field {
  display: grid;
  align-content: start;
  gap: 6px;
}

.settings-field--wide {
  grid-column: span 2;
}

.settings-field > span {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--color-muted);
  font-size: 12px;
}

.settings-field i {
  padding: 1px 7px;
  border-radius: var(--radius-pill);
  background: var(--color-primary-soft);
  color: var(--color-primary-hover);
  font-size: 10px;
  font-style: normal;
}

.settings-field input,
.settings-field textarea {
  width: 100%;
  min-height: 42px;
  border: 1px solid var(--color-input-border);
  border-radius: var(--radius-button);
  outline: none;
  background: var(--color-surface);
  padding: 9px 11px;
  color: var(--color-ink);
  font: inherit;
  font-size: 13px;
}

.settings-field textarea {
  resize: vertical;
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 1.6;
}

.settings-provider {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--color-divider);
}

.settings-provider:first-of-type {
  margin-top: 0;
  padding-top: 0;
  border-top: 0;
}

.settings-provider__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
}

.settings-provider__head strong {
  font-size: 13px;
}

.settings-provider__head span {
  color: var(--color-primary-hover);
  font-family: var(--font-mono);
  font-size: 10px;
}

.settings-field input:focus,
.settings-field textarea:focus {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.settings-toggle {
  display: flex;
  min-height: 44px;
  align-items: center;
  gap: 10px;
  padding: 8px 11px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-button);
}

.settings-toggle input {
  width: 16px;
  height: 16px;
  flex: none;
  margin: 0;
  accent-color: var(--color-primary);
}

.settings-toggle span {
  display: grid;
  gap: 2px;
}

.settings-toggle strong {
  font-size: 12px;
}

.settings-toggle small {
  color: var(--color-faint);
  font-size: 10px;
}

.settings-note {
  margin: 13px 0 0;
  color: var(--color-faint);
  font-size: 11px;
}

.settings-loading {
  margin: 48px 0;
  color: var(--color-faint);
  text-align: center;
}

.settings-lock {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 14px;
  padding: 10px 12px;
  border: 1px solid var(--color-primary-border);
  border-radius: var(--radius-button);
  background: var(--color-primary-soft);
  font-size: 12px;
}

.settings-lock strong {
  color: var(--color-primary-hover);
}

.settings-lock span {
  color: var(--color-muted);
  font-family: var(--font-mono);
  font-size: 11px;
}

.settings-lock--inline {
  margin: 14px 0 0;
}

.settings-actions {
  position: sticky;
  bottom: 0;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 14px;
  margin-top: 20px;
  padding: 12px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-panel);
  background: rgba(255, 255, 255, 0.95);
  /* 上向投影为 sticky 栏专有形态，tokens 无对应值，保留硬编码 */
  box-shadow: var(--shadow-sticky);
  backdrop-filter: blur(10px);
}

.settings-actions span {
  font-size: 12px;
}

.settings-actions__feedback--note {
  color: var(--color-muted);
}

.settings-actions__feedback--success {
  color: var(--color-primary-hover);
}

.settings-actions__feedback--error {
  color: var(--color-danger);
}
</style>
