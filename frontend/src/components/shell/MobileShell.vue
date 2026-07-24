<script setup>
import { storeToRefs } from "pinia";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";

import { useInterfaceStore } from "../../stores/interface.js";
import { formatShanghaiTime } from "../../utils/time.js";
import BrandMark from "./BrandMark.vue";
import NavIcon from "./NavIcon.vue";
import { mobileNavigation } from "./navigation.js";

defineOptions({ name: "MobileShell" });

const route = useRoute();
const router = useRouter();
const interfaceStore = useInterfaceStore();
const { activeAlarmCount } = storeToRefs(interfaceStore);
const now = ref(new Date());
let timer = null;

const moreRouteNames = new Set(["more", "trends", "history"]);
const showBack = computed(() => ["trends", "history"].includes(String(route.name)));
const mobileTime = computed(() => formatShanghaiTime(now.value));

function active(name) {
  return name === "more" ? moreRouteNames.has(String(route.name)) : route.name === name;
}

function back() {
  router.push({ name: "more" });
}

onMounted(() => {
  timer = window.setInterval(() => {
    now.value = new Date();
  }, 1000);
});

onBeforeUnmount(() => window.clearInterval(timer));
</script>

<template>
  <div class="mobile-shell">
    <div class="mobile-shell__status">
      <span class="mobile-shell__clock">
        {{ mobileTime }}
      </span>
      <div class="mobile-shell__system-icons" aria-hidden="true">
        <span class="mobile-shell__signal">▮▮▮▮</span>
        <span>⌁</span>
        <span class="mobile-shell__battery" />
      </div>
    </div>

    <header class="mobile-shell__header">
      <button
        v-if="showBack"
        type="button"
        class="mobile-shell__back"
        aria-label="返回更多"
        @click="back"
      >
        ‹
      </button>
      <BrandMark v-else />
      <div class="mobile-shell__title">
        <strong>{{ route.meta.title }}</strong>
        <span>{{ route.meta.titleEn }}</span>
      </div>
      <RouterLink :to="{ name: 'alarms' }" class="mobile-shell__alarm-link" aria-label="告警中心">
        <NavIcon name="alarm" :size="21" />
        <span v-if="activeAlarmCount" class="mobile-shell__alarm-badge">
          {{ activeAlarmCount }}
        </span>
      </RouterLink>
    </header>

    <main class="mobile-shell__content">
      <slot />
    </main>

    <nav class="mobile-shell__tabs" aria-label="移动端主导航">
      <RouterLink
        v-for="item in mobileNavigation"
        :key="item.name"
        :to="{ name: item.name }"
        class="mobile-shell__tab"
        :class="{ 'mobile-shell__tab--active': active(item.name) }"
      >
        <span class="mobile-shell__tab-icon">
          <NavIcon :name="item.icon" :size="22" />
          <span v-if="item.badge === 'alarms' && activeAlarmCount" class="mobile-shell__tab-badge">
            {{ activeAlarmCount }}
          </span>
        </span>
        <span>{{ item.label }}</span>
      </RouterLink>
    </nav>
    <div class="mobile-shell__home-indicator" aria-hidden="true"><span /></div>
  </div>
</template>

<style scoped>
.mobile-shell {
  position: relative;
  display: flex;
  width: min(100%, var(--mobile-content-width));
  height: 100vh;
  height: 100dvh;
  flex-direction: column;
  overflow: hidden;
  margin: 0 auto;
  background: var(--color-canvas);
  box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.05);
}

.mobile-shell__status {
  display: flex;
  min-height: calc(env(safe-area-inset-top, 0px) + 27px);
  flex: none;
  align-items: flex-end;
  justify-content: space-between;
  padding: calc(env(safe-area-inset-top, 0px) + 3px) 24px 3px;
  background: var(--color-sidebar);
  color: var(--color-sidebar-strong);
}

.mobile-shell__clock {
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 700;
  letter-spacing: 0.3px;
}

.mobile-shell__system-icons {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 14px;
}

.mobile-shell__signal {
  overflow: hidden;
  width: 19px;
  font-size: 8px;
  letter-spacing: 0;
  transform: skewY(-12deg);
}

.mobile-shell__battery {
  position: relative;
  display: block;
  width: 24px;
  height: 11px;
  border: 1px solid rgba(234, 244, 255, 0.55);
  border-radius: 3px;
}

.mobile-shell__battery::before {
  position: absolute;
  inset: 2px 5px 2px 2px;
  border-radius: 1px;
  background: var(--color-sidebar-strong);
  content: "";
}

.mobile-shell__battery::after {
  position: absolute;
  top: 3px;
  right: -3px;
  width: 2px;
  height: 5px;
  border-radius: 0 1px 1px 0;
  background: rgba(234, 244, 255, 0.55);
  content: "";
}

.mobile-shell__header {
  position: relative;
  z-index: 20;
  display: flex;
  min-height: 60px;
  flex: none;
  align-items: center;
  gap: 12px;
  padding: 13px 18px;
  background: var(--color-sidebar);
  color: var(--color-sidebar-strong);
}

.mobile-shell__back {
  width: 32px;
  min-height: 44px;
  border: 0;
  padding: 0;
  background: transparent;
  color: #9fb8cc;
  cursor: pointer;
  font-size: 30px;
  line-height: 1;
}

.mobile-shell__title {
  display: flex;
  min-width: 0;
  flex: 1;
  flex-direction: column;
}

.mobile-shell__title strong {
  overflow: hidden;
  color: var(--color-sidebar-strong);
  font-size: 16px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mobile-shell__title span {
  margin-top: 2px;
  color: #6f8ba3;
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 1px;
}

.mobile-shell__alarm-link {
  position: relative;
  display: grid;
  min-width: 44px;
  min-height: 44px;
  flex: none;
  place-items: center;
  color: #cfe0ee;
}

.mobile-shell__alarm-badge,
.mobile-shell__tab-badge {
  position: absolute;
  display: flex;
  min-width: 16px;
  height: 16px;
  align-items: center;
  justify-content: center;
  border-radius: 8px;
  padding: 0 4px;
  background: var(--color-danger);
  color: #fff;
  font-family: var(--font-mono);
  font-size: 9px;
  font-weight: 700;
}

.mobile-shell__alarm-badge {
  top: 1px;
  right: 1px;
}

.mobile-shell__content {
  min-height: 0;
  flex: 1;
  overflow: auto;
  overscroll-behavior: contain;
  -webkit-overflow-scrolling: touch;
}

.mobile-shell__tabs {
  position: relative;
  z-index: 20;
  display: flex;
  flex: none;
  border-top: 1px solid var(--color-border);
  padding: 7px 4px calc(9px + env(safe-area-inset-bottom, 0px));
  background: var(--color-surface);
}

.mobile-shell__tab {
  display: flex;
  min-width: 0;
  min-height: 44px;
  flex: 1;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  color: #95a1b2;
  font-size: 11px;
  font-weight: 600;
}

.mobile-shell__tab:hover {
  color: #95a1b2;
}

.mobile-shell__tab--active,
.mobile-shell__tab--active:hover {
  color: var(--color-primary);
}

.mobile-shell__tab-icon {
  position: relative;
  display: flex;
}

.mobile-shell__tab-badge {
  top: -6px;
  left: 14px;
}

.mobile-shell__home-indicator {
  position: absolute;
  z-index: 60;
  right: 0;
  bottom: 0;
  left: 0;
  display: flex;
  height: calc(env(safe-area-inset-bottom, 0px) + 5px);
  align-items: flex-end;
  justify-content: center;
  padding-bottom: 1px;
  pointer-events: none;
}

.mobile-shell__home-indicator span {
  width: 130px;
  height: 4px;
  border-radius: 3px;
  background: var(--color-sidebar);
  opacity: 0.82;
}

@media (min-width: 640px) {
  .mobile-shell {
    border-radius: 46px;
  }
}
</style>
