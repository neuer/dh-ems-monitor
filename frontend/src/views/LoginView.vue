<script setup>
import { ref } from "vue";

import BrandMark from "../components/shell/BrandMark.vue";
import { useAuthStore } from "../stores/auth.js";

defineOptions({ name: "LoginView" });

const auth = useAuthStore();
const username = ref("");
const password = ref("");

async function submit() {
  try {
    await auth.login(username.value.trim(), password.value);
    password.value = "";
  } catch {
    password.value = "";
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
        <button type="submit" :disabled="auth.busy">
          {{ auth.busy ? "正在验证…" : "登录平台" }}
        </button>
      </form>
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
  color: #5f7a92;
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
  color: #8aa6bd;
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
  color: #9db0c6;
  font-size: 12px;
}

.login-view input {
  width: 100%;
  min-height: 46px;
  border: 1px solid rgba(120, 180, 220, 0.22);
  border-radius: var(--radius-control);
  padding: 0 13px;
  outline: none;
  background: rgba(13, 21, 38, 0.7);
  color: var(--color-sidebar-strong);
}

.login-view input:focus {
  border-color: var(--color-primary-bright);
  box-shadow: 0 0 0 3px rgba(40, 224, 200, 0.12);
}

.login-view button {
  min-height: 46px;
  border: 0;
  border-radius: var(--radius-button);
  background: var(--color-primary);
  color: #fff;
  cursor: pointer;
  font-weight: 700;
}

.login-view button:disabled {
  cursor: wait;
  opacity: 0.65;
}

.login-view__error {
  margin: -4px 0;
  color: #ff8e8b;
  font-size: 12px;
}

.login-view footer {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 24px;
  color: #6f8ba3;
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
