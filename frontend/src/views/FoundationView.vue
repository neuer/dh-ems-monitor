<script setup>
import { storeToRefs } from "pinia";
import { computed, onBeforeUnmount, ref } from "vue";

import { StatusDot, UiTag } from "../components/base/index.js";
import { moreNavigation } from "../components/shell/navigation.js";
import { useAuthStore } from "../stores/auth.js";
import { useInterfaceStore } from "../stores/interface.js";

defineOptions({ name: "FoundationView" });

const authStore = useAuthStore();
const { activeAlarmCount } = storeToRefs(useInterfaceStore());
const desktopToast = ref("");
let desktopToastTimer = null;

const profileInitial = computed(
  () =>
    authStore.user?.display_name?.trim().charAt(0) ||
    authStore.user?.username?.trim().charAt(0).toUpperCase() ||
    "运",
);

function showDesktopToast(label) {
  desktopToast.value = `「${label}」建议在桌面端使用`;
  window.clearTimeout(desktopToastTimer);
  desktopToastTimer = window.setTimeout(() => {
    desktopToast.value = "";
  }, 2200);
}

onBeforeUnmount(() => window.clearTimeout(desktopToastTimer));
</script>

<template>
  <div class="more-view">
    <section>
      <h2>移动端可用</h2>
      <div class="more-view__list">
        <RouterLink
          v-for="item in moreNavigation.filter((entry) => !entry.desktop)"
          :key="item.name"
          :to="{ name: item.name }"
          class="more-view__item"
        >
          <span>
            <strong>{{ item.label }}</strong>
            <small>{{ item.titleEn }}</small>
          </span>
          <b
            v-if="item.name === 'alarms' && activeAlarmCount"
            class="more-view__badge"
          >{{ activeAlarmCount }}</b>
          <i>›</i>
        </RouterLink>
      </div>
    </section>
    <section>
      <h2>更多功能 · 建议桌面端</h2>
      <div class="more-view__list">
        <button
          v-for="item in moreNavigation.filter(
            (entry) =>
              entry.desktop
              && (!entry.adminOnly || authStore.user?.role === 'admin'),
          )"
          :key="item.name"
          type="button"
          class="more-view__item more-view__item--desktop"
          @click="showDesktopToast(item.label)"
        >
          <span>
            <strong>{{ item.label }}</strong>
            <small>{{ item.titleEn }}</small>
          </span>
          <UiTag pill>桌面端</UiTag>
        </button>
      </div>
    </section>
    <div class="more-view__profile">
      <span>{{ profileInitial }}</span>
      <div>
        <strong>
          {{ authStore.user?.display_name || "运维值班" }} ·
          {{ authStore.user?.username || "—" }}
        </strong>
        <small>
          {{
            authStore.user?.role === "admin" ? "管理员" : "查看者"
          }}
          · 一期只读
        </small>
      </div>
      <StatusDot tone="success" pulse />
    </div>
    <Transition name="more-view-toast">
      <div v-if="desktopToast" class="more-view__toast" role="status">
        {{ desktopToast }}
      </div>
    </Transition>
  </div>
</template>

<style scoped>
.more-view {
  display: flex;
  min-height: 100%;
  flex-direction: column;
  gap: 16px;
  padding: 16px;
  animation: dv-fade 300ms ease;
}

.more-view h2 {
  margin: 0;
  padding: 0 4px 8px;
  color: var(--color-faint);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 1px;
}

.more-view__list {
  overflow: hidden;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-card);
  background: var(--color-surface);
}

.more-view__item {
  display: flex;
  min-height: 66px;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--color-surface-muted);
  color: var(--color-ink);
}

.more-view__item:last-child {
  border-bottom: 0;
}

.more-view__item > span {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
}

.more-view__item strong {
  font-size: 15px;
  font-weight: 600;
}

.more-view__item small {
  margin-top: 2px;
  color: var(--color-faint);
  font-family: var(--font-mono);
  font-size: 11px;
}

.more-view__item i {
  color: var(--color-disabled);
  font-size: 18px;
  font-style: normal;
}

.more-view__badge {
  display: flex;
  min-width: 20px;
  height: 20px;
  flex: none;
  align-items: center;
  justify-content: center;
  border-radius: 10px;
  padding: 0 6px;
  background: var(--color-danger);
  color: var(--color-on-primary);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 700;
}

.more-view__item--desktop {
  width: 100%;
  border: 0;
  background: transparent;
  cursor: pointer;
  text-align: left;
}

.more-view__item--desktop:hover {
  background: var(--color-surface-muted);
}

.more-view__profile {
  display: flex;
  align-items: center;
  gap: 11px;
  border-radius: var(--radius-card);
  padding: 14px 16px;
  background: var(--color-sidebar);
  color: var(--color-sidebar-strong);
}

.more-view__profile > span {
  display: grid;
  width: 36px;
  height: 36px;
  flex: none;
  place-items: center;
  border-radius: 50%;
  background: linear-gradient(135deg, var(--color-primary), var(--color-info));
  font-weight: 700;
}

.more-view__profile > div {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
}

.more-view__profile small {
  margin-top: 2px;
  color: var(--color-on-dark-faint);
  font-family: var(--font-mono);
  font-size: 11px;
}

.more-view__toast {
  position: fixed;
  z-index: var(--z-toast);
  right: 16px;
  bottom: 84px;
  left: 16px;
  width: min(398px, calc(100vw - 32px));
  margin: 0 auto;
  border-radius: var(--radius-panel);
  padding: 12px 16px;
  background: rgba(13, 21, 38, 0.94);
  box-shadow: var(--shadow-sheet);
  color: var(--color-sidebar-strong);
  font-size: 13px;
  text-align: center;
}

.more-view-toast-enter-active,
.more-view-toast-leave-active {
  transition: opacity 200ms ease;
}

.more-view-toast-enter-from,
.more-view-toast-leave-to {
  opacity: 0;
}
</style>
