<script setup>
import { onBeforeUnmount, onMounted } from "vue";

import { SESSION_EXPIRED_EVENT } from "./api/session.js";
import AppShell from "./components/shell/AppShell.vue";
import { useAuthStore } from "./stores/auth.js";
import LoginView from "./views/LoginView.vue";

const auth = useAuthStore();

function sessionExpired() {
  void auth.logout();
}

onMounted(() => {
  window.addEventListener(SESSION_EXPIRED_EVENT, sessionExpired);
  void auth.bootstrap();
});

onBeforeUnmount(() => {
  window.removeEventListener(SESSION_EXPIRED_EVENT, sessionExpired);
});
</script>

<template>
  <div v-if="!auth.initialized" class="app-starting" aria-label="正在恢复会话" />
  <AppShell v-else-if="auth.user" />
  <LoginView v-else />
</template>

<style scoped>
.app-starting {
  width: 100%;
  height: 100%;
  background: var(--color-sidebar);
}
</style>
