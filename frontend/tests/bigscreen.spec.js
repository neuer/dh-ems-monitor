import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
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

import {
  fetchBigscreen,
  normalizeBigscreen,
} from "../src/api/bigscreen.js";
import { apiClient } from "../src/api/client.js";
import BigscreenShell from "../src/components/shell/BigscreenShell.vue";
import { useBigscreenStore } from "../src/stores/bigscreen.js";
import { useInterfaceStore } from "../src/stores/interface.js";
import { useOverviewStore } from "../src/stores/overview.js";
import BigscreenView from "../src/views/BigscreenView.vue";


const generatedAt = "2026-07-26T10:00:00+00:00";
const bigscreenSnapshot = {
  generated_at: generatedAt,
  room: {
    resource_id: "space_room_301",
    name: "机房 301",
  },
  heatmap: [
    {
      point_id: "temp-1",
      name: "温度",
      device_name: "1#温湿度",
      value: 23.4,
      save_time: "2026-07-26T09:59:55+00:00",
      stale: false,
    },
    {
      point_id: "temp-2",
      name: "回风温度",
      device_name: "1#精密空调",
      value: 29.1,
      save_time: "2026-07-26T09:58:00+00:00",
      stale: true,
    },
  ],
  kpis: {
    pue: {
      value: 1.32,
      save_time: "2026-07-26T09:59:58+00:00",
      stale: false,
      samples: 1,
    },
    it_load: {
      value: 68,
      save_time: "2026-07-26T09:59:56+00:00",
      stale: false,
      samples: 1,
    },
    cold_aisle_temp: {
      value: 23.4,
      save_time: "2026-07-26T09:59:55+00:00",
      stale: false,
      samples: 1,
    },
    ups_load: {
      value: 43,
      save_time: "2026-07-26T09:59:54+00:00",
      stale: false,
      samples: 2,
    },
  },
};

const overviewSnapshot = {
  generated_at: generatedAt,
  alarm_by_level: { 1: 1, 2: 0, 3: 0, 4: 0, 5: 0 },
  devices: {
    total: 10,
    online: 9,
    offline: 1,
    offline_list: ["2#UPS"],
  },
  subsystems: [
    {
      name: "供配电",
      en: "POWER",
      abbr: "PWR",
      health: 90,
      devices: 2,
      online: 1,
      active_alarms: 1,
    },
    {
      name: "制冷暖通",
      en: "HVAC",
      abbr: "HVAC",
      health: 100,
      devices: 2,
      online: 2,
      active_alarms: 0,
    },
    {
      name: "环境动力",
      en: "ENVIRONMENT",
      abbr: "ENV",
      health: 100,
      devices: 2,
      online: 2,
      active_alarms: 0,
    },
    {
      name: "消防",
      en: "FIRE",
      abbr: "FIRE",
      health: 100,
      devices: 2,
      online: 2,
      active_alarms: 0,
    },
    {
      name: "安防",
      en: "SECURITY",
      abbr: "SEC",
      health: 100,
      devices: 2,
      online: 2,
      active_alarms: 0,
    },
  ],
  link: {
    online: true,
    connected_since: "2026-07-26T09:00:00+00:00",
    last_data_push_at: "2026-07-26T09:59:55+00:00",
    last_alarm_push_at: "2026-07-26T09:59:54+00:00",
    queue_backlog: 0,
  },
  recent_alarms: [
    {
      guid: "alarm-1",
      resource_id: "temp-2",
      resource_kind: "point",
      occurred: true,
      level: 1,
      event_type: 2,
      content: "回风温度过高",
      snapshot: "29.1 ℃",
      event_time: "2026-07-26T09:59:30+00:00",
      event_location: "华东园区/机房 301",
      event_source: "1#精密空调",
      masked: false,
      silenced: false,
      storm_merged: false,
      dedup_count: 1,
      dedup_parent_guid: null,
      last_occur_at: "2026-07-26T09:59:30+00:00",
      recovered: false,
      recover_time: null,
      recover_source: null,
      acked: false,
      ack_by: null,
      ack_time: null,
      ack_note: null,
      manual_closed: false,
      closed_by: null,
      closed_time: null,
      closed_note: null,
      remind_count: 0,
      ems_accept_time: null,
      ems_confirm_time: null,
    },
  ],
  trend_24h: Array.from({ length: 24 }, (_, index) => ({
    ts: 1_722_000_000 + index * 3600,
    1: 0,
    2: 0,
    3: 0,
    4: 0,
    5: 0,
    total: 0,
  })),
};


function router() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "overview", component: { template: "<div />" } },
      {
        path: "/bigscreen",
        name: "bigscreen",
        component: { template: "<div />" },
      },
    ],
  });
}


beforeEach(() => {
  sessionStorage.clear();
  vi.stubGlobal(
    "ResizeObserver",
    class ResizeObserver {
      static callback = null;

      constructor(callback) {
        ResizeObserver.callback = callback;
      }

      observe() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});


describe("bigscreen read contract", () => {
  it("normalizes a bounded snapshot and rejects hidden or malformed fields", async () => {
    expect(normalizeBigscreen(bigscreenSnapshot)).toEqual(bigscreenSnapshot);
    expect(() =>
      normalizeBigscreen({
        ...bigscreenSnapshot,
        token: "must-not-leak",
      }),
    ).toThrow(/bigscreen/);
    expect(() =>
      normalizeBigscreen({
        ...bigscreenSnapshot,
        heatmap: Array.from({ length: 61 }, () => (
          bigscreenSnapshot.heatmap[0]
        )),
      }),
    ).toThrow(/heatmap/);

    vi.spyOn(apiClient, "get").mockResolvedValueOnce({
      data: bigscreenSnapshot,
    });
    await expect(fetchBigscreen()).resolves.toEqual(bigscreenSnapshot);
    expect(apiClient.get).toHaveBeenCalledWith("/bigscreen");
  });

  it("polls the dedicated snapshot and stops cleanly", async () => {
    vi.useFakeTimers();
    const pinia = createPinia();
    setActivePinia(pinia);
    vi.spyOn(apiClient, "get").mockResolvedValue({
      data: bigscreenSnapshot,
    });
    const store = useBigscreenStore();

    await store.start();
    expect(store.snapshot.room.name).toBe("机房 301");
    expect(apiClient.get).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(30_000);
    expect(apiClient.get).toHaveBeenCalledTimes(2);

    store.stop();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(apiClient.get).toHaveBeenCalledTimes(2);
  });
});


describe("prototype-preserving bigscreen", () => {
  it("never reports green connections before the first overview snapshot", () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    const ui = useInterfaceStore();

    overview.realtime = "connecting";
    overview.syncInterface();
    expect(ui.connections.map(({ value }) => value)).toEqual([
      "同步中",
      "等待快照",
      "等待快照",
    ]);
    expect(ui.connections.every(({ stale }) => stale)).toBe(true);

    overview.realtime = "disconnected";
    overview.syncInterface();
    expect(ui.connections.map(({ value }) => value)).toEqual([
      "实时断流",
      "断流",
      "断流",
    ]);
    expect(ui.connections.every(({ healthy }) => healthy === false)).toBe(
      true,
    );
  });

  it("renders 60 fixed heat slots, actual KPIs, subsystems, alarms, and no actions", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    overview.snapshot = structuredClone(overviewSnapshot);
    overview.realtime = "live";
    const bigscreen = useBigscreenStore();
    bigscreen.snapshot = structuredClone(bigscreenSnapshot);
    vi.spyOn(bigscreen, "start").mockResolvedValue();
    const wrapper = mount(BigscreenView, {
      global: { plugins: [pinia] },
    });
    await nextTick();

    expect(wrapper.findAll("[data-subsystem]")).toHaveLength(5);
    expect(wrapper.findAll("[data-testid='heat-cell']")).toHaveLength(60);
    expect(wrapper.find("[data-point-id='temp-1']").text()).toContain("23.4");
    expect(wrapper.findAll("[data-kpi]")).toHaveLength(4);
    expect(wrapper.text()).toContain("1.32");
    expect(wrapper.text()).toContain("33℃");
    expect(wrapper.findAll("[data-alarm]")).toHaveLength(1);
    // 告警卡严格三行：chip+类型+时间 / 设备名 / 位置·快照·状态，无内容行。
    expect(wrapper.text()).toContain("1#精密空调");
    expect(wrapper.text()).not.toContain("回风温度过高");
    expect(wrapper.findAll("button")).toHaveLength(0);
    expect(wrapper.text()).not.toMatch(/确认告警|快速静默|规则编辑|设备控制/);
    wrapper.unmount();
  });

  it("maps acked/silenced to the three platform status pills", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    const snapshot = structuredClone(overviewSnapshot);
    const base = snapshot.recent_alarms[0];
    snapshot.recent_alarms = [
      { ...base, guid: "alarm-open", acked: false, silenced: false },
      { ...base, guid: "alarm-acked", acked: true, silenced: false },
      { ...base, guid: "alarm-silenced", acked: false, silenced: true },
    ];
    overview.snapshot = snapshot;
    overview.realtime = "live";
    const bigscreen = useBigscreenStore();
    bigscreen.snapshot = structuredClone(bigscreenSnapshot);
    vi.spyOn(bigscreen, "start").mockResolvedValue();
    const wrapper = mount(BigscreenView, {
      global: { plugins: [pinia] },
    });
    await nextTick();

    const statuses = wrapper
      .findAll("[data-alarm] footer b")
      .map((pill) => pill.text());
    expect(statuses).toEqual(["未确认", "已确认", "已静默"]);
    wrapper.unmount();
  });

  it("keeps disconnected and stale data visible instead of inventing live state", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    overview.snapshot = structuredClone(overviewSnapshot);
    overview.realtime = "stale";
    const bigscreen = useBigscreenStore();
    bigscreen.snapshot = structuredClone(bigscreenSnapshot);
    vi.spyOn(bigscreen, "start").mockResolvedValue();

    const wrapper = mount(BigscreenView, {
      global: { plugins: [pinia] },
    });
    await nextTick();

    expect(wrapper.find("[role='status']").text()).toContain("实时通道已断开");
    expect(wrapper.find("[data-point-id='temp-2']").classes()).toContain(
      "bigscreen-view__heat-cell--stale",
    );
    wrapper.unmount();
  });

  it("uniformly scales the 1920x1080 canvas and streams real alarms through the ticker", async () => {
    const route = router();
    await route.push("/bigscreen");
    await route.isReady();
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    overview.snapshot = structuredClone(overviewSnapshot);
    const ui = useInterfaceStore();
    ui.connections = [
      { key: "平台", value: "就绪", healthy: true },
      { key: "数据", value: "5s前", healthy: true },
      { key: "告警", value: "6s前", healthy: true },
    ];
    const wrapper = mount(BigscreenShell, {
      global: { plugins: [pinia, route] },
    });

    ResizeObserver.callback([
      { contentRect: { width: 960, height: 540 } },
    ]);
    await nextTick();

    expect(wrapper.find(".bigscreen-shell__canvas").attributes("style"))
      .toContain("scale(0.5)");
    expect(wrapper.find(".bigscreen-shell__ticker").text()).toContain(
      "回风温度过高",
    );
    expect(wrapper.findAll(".bigscreen-shell__ticker-track > span"))
      .toHaveLength(2);
    wrapper.unmount();
  });
});
