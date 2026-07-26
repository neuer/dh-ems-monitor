import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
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

import { apiClient } from "../src/api/client.js";
import {
  fetchAlarmStatistics,
  normalizeAlarmStatistics,
} from "../src/api/statistics.js";
import { useHistoryStore } from "../src/stores/history.js";
import { useStatisticsStore } from "../src/stores/statistics.js";
import StatisticsView from "../src/views/StatisticsView.vue";


const BEGIN = "2026-07-01T00:00:00.000Z";
const END = "2026-07-04T00:00:00.000Z";
const stats = {
  total: 8,
  delta_pct: 100,
  mtta_avg_s: 120.5,
  mtta_median_s: 90,
  mttr_avg_s: 1800,
  by_level: { 1: 2, 2: 0, 3: 6, 4: 0, 5: 0 },
  by_type: { 2: 5, unknown: 3 },
  top_devices: [
    {
      resource_id: "0_0001",
      name: "1# UPS",
      count: 5,
      percentage: 62.5,
    },
  ],
  top_points: [
    {
      resource_id: "0_0001_1_1_0",
      name: "输出电压",
      count: 4,
      percentage: 50,
    },
  ],
  daily: [
    {
      date: "2026-07-01",
      by_level: { 1: 2, 2: 0, 3: 0, 4: 0, 5: 0 },
    },
    {
      date: "2026-07-02",
      by_level: { 1: 0, 2: 0, 3: 0, 4: 0, 5: 0 },
    },
    {
      date: "2026-07-03",
      by_level: { 1: 0, 2: 0, 3: 6, 4: 0, 5: 0 },
    },
  ],
  silenced_blocked: 2,
  debounce_merged: 3,
};


beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});


describe("alarm statistics transport", () => {
  it("sends the bounded range and strict inclusion switch", async () => {
    const get = vi.spyOn(apiClient, "get").mockResolvedValueOnce({
      data: stats,
    });

    const result = await fetchAlarmStatistics({
      begin: BEGIN,
      end: END,
      includeSilenced: false,
    });

    expect(result.total).toBe(8);
    expect(get).toHaveBeenCalledWith("/alarms/stats", {
      params: {
        from: BEGIN,
        to: END,
        include_silenced: false,
      },
    });
  });

  it("rejects extra fields, malformed totals, and discontinuous days", () => {
    expect(() => normalizeAlarmStatistics({
      ...stats,
      leaked: "value",
    })).toThrow(/statistics/i);
    expect(() => normalizeAlarmStatistics({
      ...stats,
      total: -1,
    })).toThrow(/total/i);
    expect(() => normalizeAlarmStatistics({
      ...stats,
      daily: [stats.daily[0], stats.daily[2]],
    })).toThrow(/daily/i);
  });
});


describe("statistics store and view", () => {
  it("validates custom Shanghai ranges and ignores non-alarm realtime events", async () => {
    vi.useFakeTimers();
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useStatisticsStore();
    store.stopped = false;
    const get = vi.spyOn(apiClient, "get").mockResolvedValue({
      data: stats,
    });

    expect(await store.applyCustomRange({
      start: "2026-07-01T08:00",
      end: "2026-07-04T08:00",
    })).toBe(true);
    expect(store.begin).toBe(BEGIN);
    expect(store.end).toBe(END);

    const requests = get.mock.calls.length;
    store.onRealtimeEvent({
      detail: {
        ch: "device:0_0001",
        type: "values",
        data: {},
      },
    }, store.generation);
    await vi.advanceTimersByTimeAsync(300);
    expect(get).toHaveBeenCalledTimes(requests);

    store.onRealtimeEvent({
      detail: {
        ch: "alarms",
        type: "alarm",
        data: { guid: "alarm-1" },
      },
    }, store.generation);
    await vi.advanceTimersByTimeAsync(300);
    expect(get).toHaveBeenCalledTimes(requests + 1);

    expect(await store.applyCustomRange({
      start: "2025-01-01T08:00",
      end: "2026-07-04T08:00",
    })).toBe(false);
    expect(store.error).toContain("365 天");
    store.stop();
  });

  it("keeps polling safe while a custom time input is incomplete", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useStatisticsStore();
    store.stopped = false;
    store.range = "custom";
    store.customStart = "";
    store.customEnd = "";

    await expect(store.load()).resolves.toBeUndefined();

    expect(store.loading).toBe(false);
    expect(store.error).toContain("上海时间");
    store.stop();
  });

  it("renders dense metrics, distributions, daily stack, and Top10", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useStatisticsStore();
    store.stats = normalizeAlarmStatistics(stats);
    store.initialized = true;
    store.begin = BEGIN;
    store.end = END;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/statistics", name: "statistics", component: StatisticsView },
        { path: "/history", name: "history", component: { template: "<div />" } },
      ],
    });
    await router.push("/statistics");
    await router.isReady();
    const push = vi.spyOn(router, "push");

    const wrapper = mount(StatisticsView, {
      global: {
        plugins: [pinia, router],
        stubs: { TrendChart: { template: "<div data-testid='daily-chart' />" } },
      },
    });
    await flushPromises();

    expect(wrapper.find("[data-testid='stats-metrics']").exists()).toBe(true);
    expect(wrapper.text()).toContain("8");
    expect(wrapper.text()).toContain("MTTA");
    expect(wrapper.text()).toContain("中位数");
    expect(wrapper.find("[data-testid='stats-levels']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='stats-types']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='stats-top-devices']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='stats-top-points']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='daily-chart']").exists()).toBe(true);

    const topDevice = wrapper.get(
      "[data-testid='stats-top-devices'] button",
    );
    await topDevice.trigger("click");
    expect(push).toHaveBeenCalledWith({
      name: "history",
      query: {
        q: "0_0001",
        begin: BEGIN,
        end: END,
        include_silenced: "false",
      },
    });
  });

  it("hydrates the history filters carried by a Top10 jump", () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const history = useHistoryStore();

    expect(history.applyRouteQuery({
      q: "0_0001_1_1_0",
      begin: BEGIN,
      end: END,
      include_silenced: "false",
    })).toBe(true);
    expect(history.q).toBe("0_0001_1_1_0");
    expect(history.range).toBe("custom");
    expect(history.includeSilenced).toBe(false);
    expect(history.rangeWindow()).toEqual({
      begin: BEGIN,
      end: END,
    });
  });
});
