<script setup>
import { storeToRefs } from "pinia";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import { useInterfaceStore } from "../../stores/interface.js";
import { useOverviewStore } from "../../stores/overview.js";
import { LEVEL_META } from "../../utils/alarmMeta.js";
import { formatShanghaiDate, formatShanghaiTime } from "../../utils/time.js";
import BrandMark from "./BrandMark.vue";

defineOptions({ name: "BigscreenShell" });

const router = useRouter();
const interfaceStore = useInterfaceStore();
const overviewStore = useOverviewStore();
const { connections } = storeToRefs(interfaceStore);
const outer = ref(null);
const viewport = ref({ width: 1920, height: 1080 });
const now = ref(new Date());
let resizeObserver = null;
let clockTimer = null;

const scale = computed(() =>
  Math.min(viewport.value.width / 1920, viewport.value.height / 1080),
);
const canvasStyle = computed(() => ({
  transform: `scale(${scale.value})`,
}));
const time = computed(() => formatShanghaiTime(now.value, true));
const date = computed(() => formatShanghaiDate(now.value));
const tickerItems = computed(() => {
  const items = (overviewStore.snapshot?.recent_alarms ?? [])
    .filter((alarm) =>
      alarm.occurred
      && !alarm.recovered
      && !alarm.manual_closed
    )
    .slice(0, 7)
    .map((alarm) => [
      alarm.event_time
        ? formatShanghaiTime(new Date(alarm.event_time), true)
        : "—",
      levelName(alarm.level),
      alarm.event_source || alarm.resource_id,
      alarm.content,
      alarm.snapshot,
    ].filter(Boolean).join(" · "));
  return items.length
    ? items
    : ["当前没有未恢复告警 · 平台只读监控通道正常"];
});

function connectionTone(connection) {
  if (connection.healthy === false || connection.tone === "danger") return "danger";
  if (connection.stale || connection.tone === "warning") return "warning";
  return "success";
}

function levelName(level) {
  return LEVEL_META.find((item) => item.value === Number(level))?.label ?? "未知";
}

onMounted(() => {
  resizeObserver = new ResizeObserver(([entry]) => {
    viewport.value = {
      width: entry.contentRect.width,
      height: entry.contentRect.height,
    };
  });
  resizeObserver.observe(outer.value);
  clockTimer = window.setInterval(() => {
    now.value = new Date();
  }, 1000);
});

onBeforeUnmount(() => {
  resizeObserver?.disconnect();
  window.clearInterval(clockTimer);
});
</script>

<template>
  <div ref="outer" class="bigscreen-shell">
    <div class="bigscreen-shell__canvas" :style="canvasStyle">
      <header class="bigscreen-shell__header">
        <div class="bigscreen-shell__brand">
          <BrandMark :size="42" />
          <div>
            <h1>数据中心动环监控预警系统</h1>
            <p>COMMAND CENTER · 指挥中心总览</p>
          </div>
        </div>
        <div class="bigscreen-shell__header-right">
          <div class="bigscreen-shell__connections">
            <div
              v-for="connection in connections"
              :key="connection.key"
              :aria-label="`${connection.key}：${connection.value}`"
            >
              <span
                class="bigscreen-shell__status"
                :class="`bigscreen-shell__status--${connectionTone(connection)}`"
                aria-hidden="true"
              />
              <span>{{ connection.key }}</span>
              <strong>{{ connection.value }}</strong>
            </div>
          </div>
          <div class="bigscreen-shell__clock">
            <strong>{{ time }}</strong>
            <span>{{ date }}</span>
          </div>
          <button type="button" class="bigscreen-shell__exit" @click="router.push({ name: 'overview' })">
            ← 退出大屏
          </button>
        </div>
      </header>

      <main class="bigscreen-shell__content">
        <slot />
      </main>

      <footer class="bigscreen-shell__ticker">
        <strong>实时事件</strong>
        <div>
          <div class="bigscreen-shell__ticker-track">
            <span class="bigscreen-shell__ticker-group">
              <span
                v-for="(item, index) in tickerItems"
                :key="`primary-${index}`"
                >{{ item }}</span
              >
            </span>
            <span class="bigscreen-shell__ticker-group" aria-hidden="true">
              <span
                v-for="(item, index) in tickerItems"
                :key="`copy-${index}`"
                >{{ item }}</span
              >
            </span>
          </div>
        </div>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.bigscreen-shell {
  position: fixed;
  display: flex;
  overflow: hidden;
  align-items: center;
  justify-content: center;
  inset: 0;
  background: #05070c;
}

.bigscreen-shell__canvas {
  position: relative;
  display: flex;
  width: 1920px;
  height: 1080px;
  flex: none;
  flex-direction: column;
  overflow: hidden;
  transform-origin: center center;
  background:
    radial-gradient(1200px 700px at 28% -12%, #12233f 0%, #0a0e17 60%),
    #080b12;
  color: #cfe0ee;
}

.bigscreen-shell__header {
  display: flex;
  height: 80px;
  flex: none;
  align-items: center;
  justify-content: space-between;
  padding: 0 34px;
  border-bottom: 1px solid rgba(120, 180, 220, 0.16);
  background: linear-gradient(180deg, rgba(40, 224, 200, 0.06), transparent);
}

.bigscreen-shell__brand,
.bigscreen-shell__header-right,
.bigscreen-shell__connections,
.bigscreen-shell__connections > div {
  display: flex;
  align-items: center;
}

.bigscreen-shell__brand {
  gap: 16px;
}

.bigscreen-shell__brand h1 {
  margin: 0;
  color: var(--color-sidebar-strong);
  font-size: 23px;
  font-weight: 700;
  letter-spacing: 0.5px;
}

.bigscreen-shell__brand p {
  margin: 3px 0 0;
  color: var(--color-on-dark-faint);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 1.5px;
}

.bigscreen-shell__header-right {
  gap: 20px;
}

.bigscreen-shell__connections {
  gap: 20px;
}

.bigscreen-shell__connections > div {
  gap: 7px;
  white-space: nowrap;
}

.bigscreen-shell__connections span {
  color: #9fb8cc;
  font-size: 13px;
}

.bigscreen-shell__connections strong {
  color: var(--color-sidebar-strong);
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 500;
}

.bigscreen-shell__status {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}

.bigscreen-shell__status--success {
  background: #37d29a;
  box-shadow: 0 0 8px #37d29a;
  animation: dv-blink 2.4s infinite;
}

.bigscreen-shell__status--warning {
  background: #f0a528;
  box-shadow: 0 0 8px #f0a528;
  animation: dv-blink 1.8s infinite;
}

.bigscreen-shell__status--danger {
  background: #ff3b5c;
  box-shadow: 0 0 8px #ff3b5c;
  animation: dv-blink 1s infinite;
}

.bigscreen-shell__clock {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  padding-left: 16px;
  border-left: 1px solid rgba(255, 255, 255, 0.12);
}

.bigscreen-shell__clock strong {
  color: var(--color-sidebar-strong);
  font-family: var(--font-display);
  font-size: 27px;
  letter-spacing: 1px;
  line-height: 1;
}

.bigscreen-shell__clock span {
  margin-top: 3px;
  color: var(--color-on-dark-text);
  font-size: 12px;
}

.bigscreen-shell__exit {
  border: 1px solid rgba(120, 180, 220, 0.3);
  border-radius: var(--radius-control);
  padding: 8px 14px;
  background: rgba(255, 255, 255, 0.05);
  color: #cfe0ee;
  cursor: pointer;
  font-size: 13px;
  transition: background var(--transition-fast);
}

.bigscreen-shell__exit:hover {
  background: rgba(255, 255, 255, 0.12);
}

.bigscreen-shell__content {
  min-height: 0;
  flex: 1;
}

.bigscreen-shell__ticker {
  display: flex;
  height: 46px;
  flex: none;
  align-items: center;
  overflow: hidden;
  border-top: 1px solid rgba(120, 180, 220, 0.16);
  background: rgba(255, 59, 92, 0.06);
}

.bigscreen-shell__ticker > strong {
  display: flex;
  height: 100%;
  flex: none;
  align-items: center;
  padding: 0 18px;
  background: #ff3b5c;
  color: #0a0e17;
  font-size: 13px;
  letter-spacing: 1px;
}

.bigscreen-shell__ticker > div {
  flex: 1;
  overflow: hidden;
  color: #e6b8c0;
  font-family: var(--font-mono);
  font-size: 13px;
  white-space: nowrap;
}

.bigscreen-shell__ticker-track {
  display: inline-flex;
  min-width: max-content;
  padding-left: 24px;
  animation: dv-ticker 34s linear infinite;
}

.bigscreen-shell__ticker-group {
  display: inline-flex;
  gap: 46px;
  padding-right: 46px;
}
</style>
