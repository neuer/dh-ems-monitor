<script setup>
import { storeToRefs } from "pinia";
import {
  computed,
  onBeforeUnmount,
  onMounted,
  provide,
  ref,
} from "vue";
import { useRoute, useRouter } from "vue-router";

import { useInterfaceStore } from "../../stores/interface.js";
import { formatShanghaiTime } from "../../utils/time.js";
import {
  MOBILE_REFRESH_KEY,
  pullOffset,
  shouldTriggerRefresh,
} from "../../utils/mobileGestures.js";
import BrandMark from "./BrandMark.vue";
import NavIcon from "./NavIcon.vue";
import { mobileNavigation, mobilePages } from "./navigation.js";

defineOptions({ name: "MobileShell" });

const route = useRoute();
const router = useRouter();
const interfaceStore = useInterfaceStore();
const { activeAlarmCount } = storeToRefs(interfaceStore);
const now = ref(new Date());
const pull = ref(0);
const refreshing = ref(false);
const refreshMessage = ref("");
const refreshHandler = ref(null);
const pullGesture = ref(null);
let timer = null;
let refreshMessageTimer = null;

const moreRouteNames = new Set(
  mobilePages
    .filter((page) => !page.tab || page.name === "more")
    .map((page) => page.name),
);
const mobileTitles = Object.fromEntries(
  mobilePages.map((page) => [page.name, [page.title, page.titleEn]]),
);
const showBack = computed(() => ["trends", "history"].includes(String(route.name)));
const mobileTime = computed(() => formatShanghaiTime(now.value));
const mobileTitle = computed(
  () => mobileTitles[String(route.name)]?.[0] || route.meta.title,
);
const mobileTitleEn = computed(
  () => mobileTitles[String(route.name)]?.[1] || route.meta.titleEn,
);
const pullLabel = computed(() => {
  if (refreshing.value) return "正在刷新…";
  return shouldTriggerRefresh(pull.value) ? "释放刷新" : "下拉刷新";
});
const pullStyle = computed(() => ({
  "--pull-distance": `${pull.value}px`,
  transform: `translate(-50%, ${Math.max(0, pull.value - 38)}px)`,
  opacity: String(Math.min(1, pull.value / 30)),
  transition: pullGesture.value
    ? "none"
    : "transform .25s ease, opacity .25s ease",
}));

provide(MOBILE_REFRESH_KEY, (handler) => {
  refreshHandler.value = handler;
  return () => {
    if (refreshHandler.value === handler) {
      refreshHandler.value = null;
    }
  };
});

function active(name) {
  return name === "more" ? moreRouteNames.has(String(route.name)) : route.name === name;
}

function back() {
  router.push({ name: "more" });
}

function touchPoint(event) {
  const touch = event.touches?.[0];
  if (
    !touch ||
    !Number.isFinite(touch.clientX) ||
    !Number.isFinite(touch.clientY)
  ) {
    return null;
  }
  return { x: touch.clientX, y: touch.clientY };
}

function scrollTarget(start, root) {
  let element = start instanceof Element ? start : root;
  while (element && element !== root) {
    const style = window.getComputedStyle(element);
    if (
      /(auto|scroll)/.test(style.overflowY) &&
      element.scrollHeight > element.clientHeight
    ) {
      return element;
    }
    element = element.parentElement;
  }
  return root;
}

function startPull(event) {
  if (refreshing.value || !refreshHandler.value) return;
  const point = touchPoint(event);
  if (!point) return;
  const target = scrollTarget(event.target, event.currentTarget);
  pullGesture.value = {
    target,
    startX: point.x,
    startY: point.y,
    enabled: target.scrollTop <= 0,
  };
}

function movePull(event) {
  if (!pullGesture.value?.enabled || refreshing.value) return;
  const point = touchPoint(event);
  if (!point) return;
  const deltaX = point.x - pullGesture.value.startX;
  const deltaY = point.y - pullGesture.value.startY;
  if (Math.abs(deltaX) > Math.abs(deltaY) + 6) {
    pull.value = 0;
    pullGesture.value = null;
    return;
  }
  if (deltaY > 0 && pullGesture.value.target.scrollTop <= 0) {
    if (event.cancelable) event.preventDefault();
    pull.value = pullOffset(deltaY);
  } else if (pull.value) {
    pull.value = 0;
  }
}

async function endPull() {
  const shouldRefresh = shouldTriggerRefresh(pull.value);
  pullGesture.value = null;
  if (!shouldRefresh || !refreshHandler.value) {
    pull.value = 0;
    return;
  }
  pull.value = 50;
  refreshing.value = true;
  const handler = refreshHandler.value;
  try {
    await handler();
    refreshMessage.value = `已更新 · ${formatShanghaiTime(
      new Date(),
      true,
    )}`;
  } catch {
    refreshMessage.value = "刷新失败，请稍后重试";
  } finally {
    pull.value = 0;
    refreshing.value = false;
    window.clearTimeout(refreshMessageTimer);
    refreshMessageTimer = window.setTimeout(() => {
      refreshMessage.value = "";
    }, 2_200);
  }
}

function cancelPull() {
  // touchcancel 来自系统打断（来电、手势被接管等），不视为"释放"：
  // 只复位手势与下拉距离，绝不触发刷新。
  pullGesture.value = null;
  pull.value = 0;
}

onMounted(() => {
  timer = window.setInterval(() => {
    now.value = new Date();
  }, 1000);
});

onBeforeUnmount(() => {
  window.clearInterval(timer);
  window.clearTimeout(refreshMessageTimer);
});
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
        <strong>{{ mobileTitle }}</strong>
        <span>{{ mobileTitleEn }}</span>
      </div>
      <RouterLink :to="{ name: 'alarms' }" class="mobile-shell__alarm-link" aria-label="告警中心">
        <NavIcon name="alarm" :size="21" />
        <span v-if="activeAlarmCount" class="mobile-shell__alarm-badge">
          {{ activeAlarmCount }}
        </span>
      </RouterLink>
    </header>

    <main
      class="mobile-shell__content"
      @touchstart="startPull"
      @touchmove="movePull"
      @touchend="endPull"
      @touchcancel="cancelPull"
    >
      <div
        v-if="pull > 0 || refreshing"
        class="mobile-shell__pull"
        :style="pullStyle"
        aria-live="polite"
      >
        <span
          v-if="refreshing"
          class="mobile-shell__pull-spinner"
          aria-hidden="true"
        />
        <span v-else class="mobile-shell__pull-arrow" aria-hidden="true">
          ↓
        </span>
        <strong>{{ pullLabel }}</strong>
      </div>
      <slot />
    </main>

    <Transition name="mobile-shell-toast">
      <div
        v-if="refreshMessage"
        class="mobile-shell__toast"
        role="status"
      >
        {{ refreshMessage }}
      </div>
    </Transition>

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
  z-index: var(--z-header-mobile);
  display: flex;
  min-height: 60px;
  flex: none;
  align-items: center;
  gap: 12px;
  padding: 8px 18px;
  background: var(--color-sidebar);
  color: var(--color-sidebar-strong);
}

.mobile-shell__back {
  width: 32px;
  min-height: 44px;
  border: 0;
  padding: 0;
  background: transparent;
  color: var(--color-sidebar-text);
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
  color: var(--color-on-dark-faint);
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
  color: var(--color-on-dark-bright);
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
  color: var(--color-on-primary);
  font-family: var(--font-mono);
  font-size: 9px;
  font-weight: 700;
}

.mobile-shell__alarm-badge {
  top: 1px;
  right: 1px;
}

.mobile-shell__content {
  position: relative;
  min-height: 0;
  flex: 1;
  overflow: auto;
  overscroll-behavior: contain;
  -webkit-overflow-scrolling: touch;
}

.mobile-shell__pull {
  position: absolute;
  z-index: var(--z-pull);
  top: 6px;
  left: 50%;
  display: flex;
  align-items: center;
  gap: 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-pill);
  padding: 7px 15px;
  background: var(--color-surface);
  box-shadow: 0 4px 14px rgba(20, 32, 50, 0.12);
  color: var(--color-ink-secondary);
  pointer-events: none;
  transform: translateX(-50%);
}

.mobile-shell__pull strong {
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}

.mobile-shell__pull-arrow {
  color: var(--color-primary);
  font-size: 16px;
  line-height: 1;
}

.mobile-shell__pull-spinner {
  width: 15px;
  height: 15px;
  border: 2px solid var(--color-input-border-strong);
  border-top-color: var(--color-primary);
  border-radius: 50%;
  animation: mobile-pull-spin 0.8s linear infinite;
}

.mobile-shell__toast {
  position: absolute;
  z-index: var(--z-toast);
  right: 16px;
  bottom: calc(76px + env(safe-area-inset-bottom, 0px));
  left: 16px;
  border-radius: var(--radius-panel);
  padding: 12px 16px;
  background: rgba(13, 21, 38, 0.94);
  box-shadow: var(--shadow-sheet);
  color: var(--color-sidebar-strong);
  font-size: 13px;
  text-align: center;
}

.mobile-shell-toast-enter-active,
.mobile-shell-toast-leave-active {
  transition: opacity 0.2s ease;
}

.mobile-shell-toast-enter-from,
.mobile-shell-toast-leave-to {
  opacity: 0;
}

@keyframes mobile-pull-spin {
  to {
    transform: rotate(360deg);
  }
}

.mobile-shell__tabs {
  position: relative;
  z-index: var(--z-header-mobile);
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
  color: var(--color-faint);
  font-size: 11px;
  font-weight: 600;
}

.mobile-shell__tab:hover {
  color: var(--color-faint);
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
  z-index: var(--z-home-indicator);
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
</style>
