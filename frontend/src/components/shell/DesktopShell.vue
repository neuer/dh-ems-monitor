<script setup>
import { storeToRefs } from "pinia";
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";

import { useInterfaceStore } from "../../stores/interface.js";
import { useAuthStore } from "../../stores/auth.js";
import { useOverviewStore } from "../../stores/overview.js";
import StatusDot from "../base/StatusDot.vue";
import UiButton from "../base/UiButton.vue";
import BrandMark from "./BrandMark.vue";
import NavIcon from "./NavIcon.vue";
import { desktopNavigation } from "./navigation.js";

defineOptions({ name: "DesktopShell" });

const route = useRoute();
const router = useRouter();
const interfaceStore = useInterfaceStore();
const authStore = useAuthStore();
const overviewStore = useOverviewStore();
const { activeAlarmCount, connections } = storeToRefs(interfaceStore);
const visibleNavigation = computed(() =>
  desktopNavigation.map((group) => ({
    ...group,
    items: group.items.filter(
      (item) => !item.adminOnly || authStore.user?.role === "admin",
    ),
  })),
);
const profileInitial = computed(
  () =>
    authStore.user?.display_name?.trim().charAt(0) ||
    authStore.user?.username?.trim().charAt(0).toUpperCase() ||
    "运",
);

// 与 BigscreenShell 同一判断顺序：healthy === false 恒伴随 stale（见
// stores/overview.js syncInterface），必须先判 danger，否则断流被黄点吞掉。
function connectionTone(connection) {
  if (connection.healthy === false || connection.tone === "danger") return "danger";
  if (connection.stale || connection.tone === "warning") return "warning";
  return "success";
}

async function logout() {
  overviewStore.stop();
  await authStore.logout();
}
</script>

<template>
  <div class="desktop-shell">
    <aside class="desktop-shell__sidebar">
      <div class="desktop-shell__brand">
        <BrandMark />
        <div>
          <div class="desktop-shell__brand-title">动环监控预警</div>
          <div class="desktop-shell__brand-subtitle">MONITORING · READ ONLY</div>
        </div>
      </div>

      <nav class="desktop-shell__nav" aria-label="主导航">
        <section v-for="group in visibleNavigation" :key="group.label">
          <h2 class="desktop-shell__nav-heading">{{ group.label }}</h2>
          <RouterLink
            v-for="item in group.items"
            :key="item.name"
            :to="{ name: item.name }"
            class="desktop-shell__nav-item"
            :class="{ 'desktop-shell__nav-item--active': route.name === item.name }"
          >
            <NavIcon :name="item.icon" :size="17" />
            <span>{{ item.label }}</span>
            <span
              v-if="item.badge === 'alarms' && activeAlarmCount"
              class="desktop-shell__badge"
            >
              {{ activeAlarmCount }}
            </span>
          </RouterLink>
        </section>
      </nav>

      <div class="desktop-shell__profile">
        <div class="desktop-shell__avatar">{{ profileInitial }}</div>
        <div class="desktop-shell__profile-copy">
          <div>{{ authStore.user?.display_name || "运维值班" }}</div>
          <div class="desktop-shell__profile-meta">
            {{ authStore.user?.username }} ·
            {{ authStore.user?.role === "admin" ? "管理员" : "查看者" }} · 一期只读
          </div>
        </div>
        <button
          type="button"
          class="desktop-shell__logout"
          aria-label="退出登录"
          title="退出登录"
          @click="logout"
        >
          ↪
        </button>
      </div>
    </aside>

    <div class="desktop-shell__workspace">
      <header class="desktop-shell__header">
        <div class="desktop-shell__crumb">
          <strong>{{ route.meta.title }}</strong>
          <span>{{ route.meta.titleEn }}</span>
        </div>
        <div class="desktop-shell__header-actions">
          <div class="desktop-shell__connections" aria-label="连接状态">
            <div v-for="connection in connections" :key="connection.key">
              <StatusDot :tone="connectionTone(connection)" pulse />
              <span>{{ connection.key }}</span>
              <strong>{{ connection.value }}</strong>
            </div>
          </div>
          <UiButton variant="dark" @click="router.push({ name: 'bigscreen' })">
            <template #icon><StatusDot tone="success" /></template>
            进入大屏
          </UiButton>
        </div>
      </header>
      <main class="desktop-shell__view">
        <slot />
      </main>
    </div>
  </div>
</template>

<style scoped>
.desktop-shell {
  display: flex;
  width: 100%;
  height: 100vh;
  overflow: hidden;
}

.desktop-shell__sidebar {
  display: flex;
  width: var(--desktop-sidebar-width);
  flex: none;
  flex-direction: column;
  border-right: 1px solid rgba(120, 180, 220, 0.12);
  background: var(--color-sidebar);
  color: #c4d2e2;
}

.desktop-shell__brand {
  display: flex;
  height: var(--desktop-header-height);
  flex: none;
  align-items: center;
  gap: 11px;
  padding: 0 18px;
  border-bottom: 1px solid rgba(120, 180, 220, 0.1);
}

.desktop-shell__brand-title {
  color: var(--color-sidebar-strong);
  font-size: 14px;
  font-weight: 700;
  letter-spacing: 0.3px;
}

.desktop-shell__brand-subtitle {
  margin-top: 2px;
  color: var(--color-on-dark-muted);
  font-family: var(--font-mono);
  font-size: 9px;
  letter-spacing: 1px;
}

.desktop-shell__nav {
  flex: 1;
  padding: 14px 12px;
  overflow-y: auto;
}

.desktop-shell__nav section + section .desktop-shell__nav-heading {
  padding-top: 12px;
}

.desktop-shell__nav-heading {
  margin: 0;
  padding: 8px 10px 4px;
  color: var(--color-sidebar-heading);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 2px;
}

.desktop-shell__nav-item {
  display: flex;
  min-height: 38px;
  align-items: center;
  gap: 11px;
  margin: 3px 0;
  border-left: 2px solid transparent;
  border-radius: var(--radius-control);
  padding: 9px 11px;
  color: var(--color-sidebar-text);
  font-size: 14px;
  transition:
    color var(--transition-fast),
    background var(--transition-fast);
}

.desktop-shell__nav-item:hover {
  background: rgba(255, 255, 255, 0.05);
  color: #c4d2e2;
}

.desktop-shell__nav-item--active,
.desktop-shell__nav-item--active:hover {
  border-left-color: #14b8a6;
  background: rgba(20, 184, 166, 0.16);
  color: var(--color-on-dark-accent);
}

.desktop-shell__badge {
  min-width: 24px;
  margin-left: auto;
  border-radius: var(--radius-pill);
  padding: 1px 7px;
  background: var(--color-danger);
  color: var(--color-on-primary);
  font-family: var(--font-mono);
  font-size: 11px;
  text-align: center;
}

.desktop-shell__profile {
  display: flex;
  flex: none;
  align-items: center;
  gap: 10px;
  padding: 12px 14px;
  border-top: 1px solid rgba(120, 180, 220, 0.1);
}

.desktop-shell__avatar {
  display: flex;
  width: 30px;
  height: 30px;
  flex: none;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  background: linear-gradient(135deg, var(--color-primary), var(--color-info));
  color: var(--color-on-primary);
  font-size: 12px;
  font-weight: 700;
}

.desktop-shell__profile-copy {
  min-width: 0;
  flex: 1;
  color: var(--color-sidebar-strong);
  font-size: 13px;
}

.desktop-shell__profile-meta {
  margin-top: 2px;
  overflow: hidden;
  color: var(--color-on-dark-muted);
  font-family: var(--font-mono);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.desktop-shell__logout {
  display: grid;
  width: 30px;
  height: 30px;
  flex: none;
  place-items: center;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--color-on-dark-faint);
  cursor: pointer;
  font-size: 18px;
}

.desktop-shell__logout:hover {
  background: rgba(255, 255, 255, 0.06);
  color: var(--color-sidebar-strong);
}

.desktop-shell__workspace {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
  background: var(--color-canvas);
}

.desktop-shell__header {
  position: relative;
  z-index: var(--z-header);
  display: flex;
  height: var(--desktop-header-height);
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  padding: 0 26px;
  border-bottom: 1px solid var(--color-border);
  background: var(--color-surface);
}

.desktop-shell__crumb {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 12px;
  overflow: hidden;
  white-space: nowrap;
}

.desktop-shell__crumb strong {
  overflow: hidden;
  font-size: 18px;
  text-overflow: ellipsis;
}

.desktop-shell__crumb span {
  flex: none;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 12px;
}

.desktop-shell__header-actions,
.desktop-shell__connections,
.desktop-shell__connections > div {
  display: flex;
  flex: none;
  align-items: center;
}

.desktop-shell__header-actions {
  gap: 16px;
}

.desktop-shell__connections {
  gap: 14px;
  padding: 6px 14px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-control);
  background: var(--color-surface-subtle);
}

.desktop-shell__connections > div {
  gap: 6px;
  white-space: nowrap;
}

.desktop-shell__connections span {
  color: var(--color-muted);
  font-size: 12px;
}

.desktop-shell__connections strong {
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 500;
}

.desktop-shell__view {
  min-height: 0;
  flex: 1;
  overflow: auto;
}

@media (max-width: 1050px) {
  .desktop-shell__connections {
    display: none;
  }
}
</style>
