<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { RouterView, useRoute, useRouter } from "vue-router";

import { useOverviewStore } from "../../stores/overview.js";
import BigscreenShell from "./BigscreenShell.vue";
import DesktopShell from "./DesktopShell.vue";
import MobileShell from "./MobileShell.vue";
import { mobilePages } from "./navigation.js";

defineOptions({ name: "AppShell" });

const route = useRoute();
const router = useRouter();
const overviewStore = useOverviewStore();
const mobileMediaQuery = window.matchMedia("(max-width: 639px)");
const isMobile = ref(mobileMediaQuery.matches);
const mobileRouteNames = new Set(mobilePages.map((page) => page.name));

const isBigscreen = computed(() => route.meta.shell === "bigscreen");
const isMobileRoute = computed(() => mobileRouteNames.has(String(route.name)));

function syncViewport(event) {
  isMobile.value = event.matches;
}

watch(
  [isMobile, isBigscreen, () => route.name],
  ([mobile, bigscreen]) => {
    if (route.name == null || !mobile) return;
    if (bigscreen) {
      // 移动端不渲染 1920 固定画布，直达 /bigscreen 时回到移动端首页。
      void router.replace({ name: "overview" });
      return;
    }
    if (!isMobileRoute.value) {
      void router.replace({ name: "more" });
    }
  },
  { immediate: true },
);

onMounted(() => {
  mobileMediaQuery.addEventListener("change", syncViewport);
  void overviewStore.start();
});

onBeforeUnmount(() => {
  mobileMediaQuery.removeEventListener("change", syncViewport);
  overviewStore.stop();
});
</script>

<template>
  <RouterView v-slot="{ Component }">
    <BigscreenShell v-if="isBigscreen && !isMobile">
      <component :is="Component" />
    </BigscreenShell>
    <MobileShell v-else-if="isMobile">
      <component :is="Component" v-if="isMobileRoute" />
    </MobileShell>
    <DesktopShell v-else>
      <component :is="Component" />
    </DesktopShell>
  </RouterView>
</template>
