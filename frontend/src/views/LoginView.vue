<script setup>
import { computed, ref } from "vue";
import { useRouter } from "vue-router";

import { getSessionToken } from "../api/session.js";
import UiButton from "../components/base/UiButton.vue";
import BrandMark from "../components/shell/BrandMark.vue";
import { useAuthStore } from "../stores/auth.js";

defineOptions({ name: "LoginView" });

const auth = useAuthStore();
// App 经 main.js 全局安装 router；独立挂载（单测）时 useRouter 为 undefined，
// 此时跳过跳转即可。
const router = useRouter();
const username = ref("");
const password = ref("");
const retrying = ref(false);

// bootstrap 遇瞬时失败（网络/5xx）时 token 仍在但 user 为空：
// 登录页给出轻量手动重试入口，不自动循环重试。
const showSessionRetry = computed(() =>
  auth.initialized && !auth.user && Boolean(getSessionToken()));

async function submit() {
  try {
    await auth.login(username.value.trim(), password.value);
    // 登出后 URL 可能停在原页（含 adminOnly 页）；登录成功统一回到
    // overview，让路由守卫按新会话的角色重新评估目标页面。
    await router?.replace({ name: "overview" });
  } catch {
    // 登录失败：auth.error 已携带提示。
  } finally {
    password.value = "";
  }
}

async function retrySession() {
  if (retrying.value) return;
  retrying.value = true;
  try {
    await auth.retryBootstrap();
  } finally {
    retrying.value = false;
  }
}
</script>

<template>
  <main class="login-view">
    <section class="login-view__panel">
      <header>
        <BrandMark />
        <div>
          <strong>动环监控预警</strong>
          <span>MONITORING · READ ONLY</span>
        </div>
      </header>
      <div class="login-view__copy">
        <span>平台登录</span>
        <h1>进入值守工作台</h1>
        <p>使用 AD 域账号登录；一期仅提供监控、查询与平台内告警闭环。</p>
      </div>
      <form @submit.prevent="submit">
        <label>
          <span>账号</span>
          <input
            v-model="username"
            name="username"
            autocomplete="username"
            maxlength="128"
            required
            autofocus
          />
        </label>
        <label>
          <span>密码</span>
          <input
            v-model="password"
            name="password"
            type="password"
            autocomplete="current-password"
            maxlength="1024"
            required
          />
        </label>
        <p v-if="auth.error" class="login-view__error" role="alert">
          {{ auth.error }}
        </p>
        <UiButton
          type="submit"
          variant="primary"
          size="large"
          block
          :loading="auth.busy"
        >
          {{ auth.busy ? "正在验证…" : "登录平台" }}
        </UiButton>
      </form>
      <div v-if="showSessionRetry" class="login-view__retry" role="status">
        <span>上次会话尚未恢复，可能是网络波动。</span>
        <button
          type="button"
          data-action="retry-bootstrap"
          :disabled="retrying"
          @click="retrySession"
        >
          {{ retrying ? "正在重试…" : "点此重试" }}
        </button>
      </div>
      <footer>
        <i />
        一期纯只读 · 不向 EMS 写入规则或控制量
      </footer>
    </section>
  </main>
</template>

<style scoped>
.login-view {
  display: grid;
  width: 100%;
  min-height: 100vh;
  min-height: 100dvh;
  place-items: center;
  padding: 24px;
  background:
    radial-gradient(800px 500px at 50% -10%, #243449, transparent),
    var(--color-sidebar);
}

.login-view__panel {
  width: min(100%, 430px);
  border: 1px solid rgba(120, 180, 220, 0.18);
  border-radius: 20px;
  padding: 28px;
  background: rgba(22, 35, 61, 0.82);
  box-shadow: var(--shadow-modal);
  color: var(--color-sidebar-strong);
}

.login-view header {
  display: flex;
  align-items: center;
  gap: 12px;
}

.login-view header strong,
.login-view header span {
  display: block;
}

.login-view header strong {
  font-size: 15px;
}

.login-view header span {
  margin-top: 2px;
  color: var(--color-on-dark-muted);
  font-family: var(--font-mono);
  font-size: 9px;
  letter-spacing: 1px;
}

.login-view__copy {
  margin: 34px 0 26px;
}

.login-view__copy > span {
  color: var(--color-primary-bright);
  font-family: var(--font-mono);
  font-size: 11px;
  letter-spacing: 1.5px;
}

.login-view h1 {
  margin: 6px 0;
  font-family: var(--font-display);
  font-size: 32px;
}

.login-view__copy p {
  margin: 0;
  color: var(--color-on-dark-text);
  font-size: 13px;
  line-height: 1.7;
}

.login-view form {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.login-view label span {
  display: block;
  margin-bottom: 7px;
  color: var(--color-sidebar-text);
  font-size: 12px;
}

.login-view input {
  width: 100%;
  min-height: 46px;
  border: 1px solid var(--color-input-border);
  border-radius: var(--radius-control);
  padding: 0 13px;
  outline: none;
  background: rgba(13, 21, 38, 0.7);
  color: var(--color-sidebar-strong);
}

.login-view input:focus {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 3px var(--color-primary-ring);
}

.login-view__error {
  margin: -4px 0;
  border: 1px solid var(--color-danger-soft-border);
  border-radius: var(--radius-button);
  padding: 9px 12px;
  background: var(--color-danger-soft);
  color: var(--color-error-text);
  font-size: 12px;
}

.login-view__retry {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 16px;
  border: 1px solid rgba(125, 239, 224, 0.28);
  border-radius: var(--radius-control);
  padding: 9px 12px;
  color: var(--color-on-dark-text);
  font-size: 12px;
}

/* 重试入口为文字型按钮；提交按钮已由 UiButton 承载，不再参与本条样式。 */
.login-view__retry button {
  min-height: 0;
  border: 0;
  padding: 0;
  background: none;
  color: var(--color-on-dark-accent);
  cursor: pointer;
  font-size: 12px;
  font-weight: 700;
}

.login-view footer {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 24px;
  color: var(--color-on-dark-faint);
  font-size: 11px;
}

.login-view footer i {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--color-success);
  box-shadow: 0 0 8px var(--color-success);
}
</style>
