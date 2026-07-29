<script setup>
import { BarChart, LineChart } from "echarts/charts";
import {
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TooltipComponent,
} from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

defineOptions({ name: "TrendChart" });

echarts.use([
  BarChart,
  LineChart,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TooltipComponent,
  CanvasRenderer,
]);

// ECharts option 读不到 CSS 变量，loading 配色保持字面值。
// keep in sync with tokens.css --color-primary / --color-muted
const LOADING_OPTION = {
  text: "加载中",
  color: "#0f9d8f",
  textColor: "#64708a",
  maskColor: "transparent",
};

const props = defineProps({
  option: { type: Object, required: true },
  height: { type: [Number, String], default: 180 },
  loading: Boolean,
  empty: Boolean,
  emptyText: { type: String, default: "暂无趋势数据" },
  ariaLabel: { type: String, required: true },
});

const root = ref(null);
const accessibleLabel = computed(() =>
  props.empty ? `${props.ariaLabel}：${props.emptyText}` : props.ariaLabel,
);
let chart = null;
let observer = null;

function applyOption() {
  if (!chart) return;
  chart.setOption(props.option, { notMerge: true, lazyUpdate: false });
}

onMounted(() => {
  chart = echarts.init(root.value, undefined, {
    renderer: "canvas",
  });
  applyOption();
  // 仅挂载时已处于 loading 才显示蒙层，避免每次挂载闪一帧。
  if (props.loading) chart.showLoading(LOADING_OPTION);

  observer = new ResizeObserver((entries) => {
    if (entries.some((entry) => entry.contentRect.width > 0 && entry.contentRect.height > 0)) {
      chart?.resize();
    }
  });
  observer.observe(root.value);
});

watch(
  () => props.option,
  () => applyOption(),
  { deep: true },
);

watch(
  () => props.loading,
  (loading) => {
    if (!chart) return;
    if (loading) chart.showLoading(LOADING_OPTION);
    else chart.hideLoading();
  },
);

onBeforeUnmount(() => {
  observer?.disconnect();
  chart?.dispose();
  chart = null;
});
</script>

<template>
  <div
    class="trend-chart"
    role="img"
    :aria-label="accessibleLabel"
    :style="{ height: typeof height === 'number' ? `${height}px` : height }"
  >
    <div ref="root" class="trend-chart__canvas" aria-hidden="true" />
    <div v-if="empty && !loading" class="trend-chart__empty" aria-hidden="true">{{ emptyText }}</div>
  </div>
</template>

<style scoped>
.trend-chart {
  position: relative;
  width: 100%;
  min-height: 80px;
}

.trend-chart__canvas {
  width: 100%;
  height: 100%;
}

.trend-chart__empty {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: var(--color-surface);
  color: var(--color-disabled);
  font-size: 13px;
}

@media (max-width: 639px) {
  .trend-chart__canvas {
    touch-action: pan-y;
  }
}
</style>
