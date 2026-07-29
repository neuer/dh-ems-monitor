import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { defineComponent, nextTick } from "vue";
import {
  createMemoryHistory,
  createRouter,
} from "vue-router";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";

import { buildPointChartOption } from "../src/charts/pointChart.js";
import MobileShell from "../src/components/shell/MobileShell.vue";
import { useDeviceStore } from "../src/stores/device.js";
import {
  edgeSwipeOffset,
  pullOffset,
  shouldCloseEdgeSwipe,
  shouldTriggerRefresh,
  useMobileRefresh,
} from "../src/utils/mobileGestures.js";
import RealtimeView from "../src/views/RealtimeView.vue";

function routerFor(path = "/") {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        path: "/",
        name: "overview",
        component: { template: "<div />" },
        meta: { title: "监控总览", titleEn: "OVERVIEW" },
      },
      {
        path: "/alarms",
        name: "alarms",
        component: { template: "<div />" },
        meta: { title: "告警中心", titleEn: "ALARM CENTER" },
      },
      {
        path: "/realtime",
        name: "realtime",
        component: RealtimeView,
        meta: { title: "实时数据", titleEn: "REALTIME" },
      },
      {
        path: "/trends",
        name: "trends",
        component: { template: "<div />" },
        meta: { title: "历史趋势", titleEn: "TREND ANALYSIS" },
      },
      {
        path: "/history",
        name: "history",
        component: { template: "<div />" },
        meta: { title: "历史告警", titleEn: "ALARM HISTORY" },
      },
      {
        path: "/more",
        name: "more",
        component: { template: "<div />" },
        meta: { title: "更多", titleEn: "MORE" },
      },
    ],
  });
  return router.push(path).then(() => router.isReady()).then(() => router);
}

const normalizedPoint = {
  resource_id: "point-ai",
  name: "输出负载率",
  spot_type: 1,
  spotTypeName: "模拟量 AI",
  spotTypeStyle: {
    "--point-type-bg": "#eaf1ff",
    "--point-type-color": "#3b6fd6",
  },
  unit: "%",
  mapper: null,
  mapperValues: {},
  access: "r",
  event_rules: [],
  filter: "filter=DefFilter;max=100;min=0;times=2",
  parent_id: "dev-1",
  realtime: {
    value: "61.2",
    save_time: "2026-07-26T01:40:00Z",
  },
  readOnly: true,
};

const normalizedSeries = {
  point_id: "point-ai",
  unit: "%",
  granularity: "raw",
  points: [
    {
      t: "2026-07-26T01:39:50Z",
      timestamp: Date.parse("2026-07-26T01:39:50Z"),
      v: 60.8,
      min: null,
      max: null,
      last: null,
      src: "realtime",
    },
    {
      t: "2026-07-26T01:40:00Z",
      timestamp: Date.parse("2026-07-26T01:40:00Z"),
      v: 61.2,
      min: null,
      max: null,
      last: null,
      src: "realtime",
    },
  ],
};

beforeEach(() => {
  sessionStorage.clear();
  vi.stubGlobal(
    "ResizeObserver",
    class ResizeObserver {
      observe() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("prototype mobile gesture thresholds", () => {
  it("uses 0.5 pull damping, an 88px cap, and a 56px release threshold", () => {
    expect(pullOffset(40)).toBe(20);
    expect(pullOffset(176)).toBe(88);
    expect(pullOffset(400)).toBe(88);
    expect(shouldTriggerRefresh(55.9)).toBe(false);
    expect(shouldTriggerRefresh(56)).toBe(true);
  });

  it("starts at the 46px edge, rejects vertical intent, and closes beyond 92px", () => {
    expect(
      edgeSwipeOffset({
        startX: 46,
        startY: 100,
        currentX: 137,
        currentY: 104,
        left: 0,
      }),
    ).toBe(91);
    expect(
      edgeSwipeOffset({
        startX: 47,
        startY: 100,
        currentX: 180,
        currentY: 102,
        left: 0,
      }),
    ).toBeNull();
    expect(
      edgeSwipeOffset({
        startX: 20,
        startY: 100,
        currentX: 80,
        currentY: 180,
        left: 0,
      }),
    ).toBeNull();
    expect(shouldCloseEdgeSwipe(92)).toBe(false);
    expect(shouldCloseEdgeSwipe(92.1)).toBe(true);
  });
});

describe("mobile shell and point sheet integration", () => {
  it("shows the prototype pull indicator and invokes the active view refresh", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const router = await routerFor();
    const refresh = vi.fn().mockResolvedValue();
    const RefreshProbe = defineComponent({
      name: "RefreshProbe",
      setup() {
        useMobileRefresh(refresh);
      },
      template: "<div>刷新探针</div>",
    });
    const wrapper = mount(MobileShell, {
      global: { plugins: [pinia, router] },
      slots: { default: RefreshProbe },
    });
    await nextTick();
    const content = wrapper.find(".mobile-shell__content");

    await content.trigger("touchstart", {
      touches: [{ clientX: 120, clientY: 100 }],
    });
    await content.trigger("touchmove", {
      touches: [{ clientX: 122, clientY: 276 }],
    });

    expect(wrapper.text()).toContain("释放刷新");
    expect(wrapper.find(".mobile-shell__pull").attributes("style")).toContain(
      "88px",
    );

    await content.trigger("touchend");
    await flushPromises();

    expect(refresh).toHaveBeenCalledOnce();
    expect(wrapper.text()).toContain("已更新");
    wrapper.unmount();
  });

  it("resets the pull gesture on touchcancel without triggering a refresh", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const router = await routerFor();
    const refresh = vi.fn().mockResolvedValue();
    const RefreshProbe = defineComponent({
      name: "RefreshProbe",
      setup() {
        useMobileRefresh(refresh);
      },
      template: "<div>刷新探针</div>",
    });
    const wrapper = mount(MobileShell, {
      global: { plugins: [pinia, router] },
      slots: { default: RefreshProbe },
    });
    await nextTick();
    const content = wrapper.find(".mobile-shell__content");

    await content.trigger("touchstart", {
      touches: [{ clientX: 120, clientY: 100 }],
    });
    await content.trigger("touchmove", {
      touches: [{ clientX: 122, clientY: 276 }],
    });
    expect(wrapper.text()).toContain("释放刷新");

    await content.trigger("touchcancel");
    await flushPromises();

    expect(refresh).not.toHaveBeenCalled();
    expect(wrapper.find(".mobile-shell__pull").exists()).toBe(false);
    wrapper.unmount();
  });

  it("closes the full-screen point sheet after a horizontal edge swipe", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useDeviceStore();
    store.catalog = [
      {
        resource_id: "dev-1",
        name: "1#UPS",
        device_type: "UPS",
        comm_status: 1,
        active_alarms: 0,
      },
    ];
    store.device = {
      ...store.catalog[0],
      location: "机房301",
      data_stale: false,
    };
    store.selectedDeviceId = "dev-1";
    store.points = [normalizedPoint];
    store.selectedPointId = "point-ai";
    store.series = normalizedSeries;
    store.realtime = "live";
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop");
    const selectPoint = vi
      .spyOn(store, "selectPoint")
      .mockImplementation(async (pointId) => {
        store.selectedPointId = pointId;
      });
    const router = await routerFor(
      "/realtime?device=dev-1&point=point-ai",
    );
    const wrapper = mount(RealtimeView, {
      global: {
        plugins: [pinia, router],
        stubs: {
          TrendChart: {
            props: ["ariaLabel"],
            template: "<div data-chart>{{ ariaLabel }}</div>",
          },
        },
      },
    });
    await nextTick();
    const sheet = wrapper.find(".point-detail");

    await sheet.trigger("touchstart", {
      touches: [{ clientX: 20, clientY: 100 }],
    });
    await sheet.trigger("touchmove", {
      touches: [{ clientX: 130, clientY: 104 }],
    });
    expect(sheet.attributes("style")).toContain("110px");
    await sheet.trigger("touchend");
    await flushPromises();

    expect(selectPoint).toHaveBeenCalledWith(null);
    wrapper.unmount();
  });
});

describe("mobile trend cursor contract", () => {
  it("uses a dashed snapped axis cursor and a white emphasized point", () => {
    const option = buildPointChartOption(
      normalizedPoint,
      normalizedSeries,
    );

    expect(option.tooltip.triggerOn).toBe("mousemove|click");
    expect(option.tooltip.axisPointer).toMatchObject({
      type: "line",
      snap: true,
      lineStyle: { type: "dashed" },
    });
    expect(option.series[0].emphasis.itemStyle).toMatchObject({
      color: "#fff",
      borderWidth: 2.5,
    });
  });
});
