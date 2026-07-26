import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";

import {
  createDeviceSocket,
  formatPointValue,
  mergeDeviceValues,
  normalizeDeviceDetail,
  normalizeDevicePoints,
  normalizePointSeries,
} from "../src/api/device.js";
import { apiClient } from "../src/api/client.js";
import { setSessionToken } from "../src/api/session.js";
import { buildPointChartOption } from "../src/charts/pointChart.js";
import { useDeviceStore } from "../src/stores/device.js";
import {
  shanghaiInputToIso,
  useTrendStore,
} from "../src/stores/trends.js";
import RealtimeView from "../src/views/RealtimeView.vue";
import TrendView from "../src/views/TrendView.vue";

const device = {
  resource_id: "dev-1",
  name: "1#UPS",
  device_type: "UPS",
  parent_id: "room-301",
  location: "project_root/park-1/building-1/floor-3/",
  comm_status: 1,
  data_stale: false,
  comm_since: "2026-07-26T00:00:00Z",
  last_seen: "2026-07-26T01:59:50Z",
  active_alarms: 1,
  point_count: 3,
  is_deleted: false,
};

const points = [
  {
    resource_id: "point-ai",
    name: "输出负载率",
    spot_type: 1,
    unit: "%",
    mapper: null,
    access: "r",
    event_rules: [
      {
        id: "rule-1",
        operator: ">",
        operand: "85",
        restore_operator: "<",
        restore_operand: "80",
        level: "2",
        disabled: "false",
        content: "输出负载率过高",
      },
    ],
    filter: "filter=DefFilter;max=100;min=0;times=2",
    parent_id: "dev-1",
    realtime: {
      value: "82.44",
      save_time: "2026-07-26T01:59:50Z",
    },
  },
  {
    resource_id: "point-di",
    name: "旁路状态",
    spot_type: 2,
    unit: null,
    mapper: "0=正常;1=旁路供电",
    access: "r",
    event_rules: [],
    filter: "filter=DefFilter;max=1;min=0;times=2",
    parent_id: "dev-1",
    realtime: {
      value: "1",
      save_time: "2026-07-26T01:59:40Z",
    },
  },
  {
    resource_id: "point-ao",
    name: "设定温度",
    spot_type: 3,
    unit: "℃",
    mapper: null,
    access: "rw",
    event_rules: [],
    filter: "filter=DefFilter;max=30;min=16;times=2",
    parent_id: "dev-1",
    realtime: {
      value: "22",
      save_time: "2026-07-26T01:59:30Z",
    },
  },
];

const aiSeries = {
  point_id: "point-ai",
  unit: "%",
  granularity: "raw",
  points: [
    {
      t: "2026-07-26T01:59:20Z",
      v: 81,
      min: null,
      max: null,
      last: null,
      src: "realtime",
    },
    {
      t: "2026-07-26T01:59:30Z",
      v: 81.5,
      min: null,
      max: null,
      last: null,
      src: "backfill",
    },
    {
      t: "2026-07-26T01:59:40Z",
      v: 82,
      min: null,
      max: null,
      last: null,
      src: "backfill",
    },
    {
      t: "2026-07-26T01:59:50Z",
      v: 82.44,
      min: null,
      max: null,
      last: null,
      src: "realtime",
    },
  ],
};

const diSeries = {
  point_id: "point-di",
  unit: null,
  granularity: "5m",
  points: [
    {
      t: "2026-07-26T01:50:00Z",
      v: 0.4,
      min: 0,
      max: 1,
      last: 0,
      src: null,
    },
    {
      t: "2026-07-26T01:55:00Z",
      v: 0.6,
      min: 0,
      max: 1,
      last: 1,
      src: null,
    },
  ],
};

function devicePage() {
  return {
    total: 1,
    page: 1,
    page_size: 200,
    summary: {
      devices: 1,
      online: 1,
      offline: 0,
      point_count: 3,
      active_alarms: 1,
    },
    items: [device],
  };
}

function viewRouter(path = "/realtime?device=dev-1&point=point-ai") {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        path: "/realtime",
        name: "realtime",
        component: RealtimeView,
      },
      {
        path: "/trends",
        name: "trends",
        component: TrendView,
      },
    ],
  });
  return router.push(path).then(() => router.isReady()).then(() => router);
}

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
  vi.useRealTimers();
});

describe("device detail transport and chart contract", () => {
  it("normalizes the read-only point contract and formats DI through mapper", () => {
    const normalizedDevice = normalizeDeviceDetail(device);
    const normalized = normalizeDevicePoints(points, "dev-1");

    expect(normalizedDevice.point_count).toBe(3);
    expect(formatPointValue(normalized[0])).toMatchObject({
      display: "82.4",
      unit: "%",
    });
    expect(formatPointValue(normalized[1])).toMatchObject({
      display: "旁路供电",
      unit: "",
    });
    expect(normalized[2]).toMatchObject({
      spotTypeName: "控制量 AO",
      access: "rw",
      readOnly: true,
    });
    expect(() =>
      normalizeDevicePoints(
        [
          points[0],
          {
            ...points[1],
            resource_id: "point-ai",
          },
        ],
        "dev-1",
      ),
    ).toThrow(/duplicate/i);
    expect(() =>
      normalizeDevicePoints(
        [
          {
            ...points[0],
            realtime: {
              value: "NaN",
              save_time: "2026-07-26T01:59:50Z",
            },
          },
        ],
        "dev-1",
      ),
    ).toThrow(/realtime/i);
  });

  it("uses DI last values, threshold mark lines, and dashed backfill segments", () => {
    const normalizedPoints = normalizeDevicePoints(points, "dev-1");
    const ai = normalizePointSeries(aiSeries, "point-ai");
    const di = normalizePointSeries(diSeries, "point-di");
    const aiOption = buildPointChartOption(normalizedPoints[0], ai);
    const diOption = buildPointChartOption(normalizedPoints[1], di);

    expect(
      aiOption.series.some(
        (series) => series.lineStyle?.type === "dashed",
      ),
    ).toBe(true);
    expect(
      aiOption.series.every((series) => series.data.length >= 2),
    ).toBe(true);
    expect(aiOption.series[0].data[0][0]).toBe(
      Date.parse("2026-07-26T01:59:20Z"),
    );
    expect(aiOption.series.at(-1).data.at(-1)[0]).toBe(
      Date.parse("2026-07-26T01:59:50Z"),
    );
    expect(
      aiOption.series
        .flatMap((series) => series.markLine?.data || [])
        .map((line) => line.yAxis),
    ).toEqual([85, 80]);
    expect(diOption.series.every((series) => series.step === "end")).toBe(
      true,
    );
    expect(diOption.series.flatMap((series) => series.data)).toEqual([
      [Date.parse("2026-07-26T01:50:00Z"), 0],
      [Date.parse("2026-07-26T01:55:00Z"), 1],
    ]);
  });

  it("rejects malformed, duplicate, out-of-order, and oversized series", () => {
    expect(() =>
      normalizePointSeries(
        {
          ...aiSeries,
          points: [...aiSeries.points].reverse(),
        },
        "point-ai",
      ),
    ).toThrow(/order/i);
    expect(() =>
      normalizePointSeries(
        {
          ...aiSeries,
          points: Array.from({ length: 10_001 }, (_, index) => ({
            ...aiSeries.points[0],
            t: new Date(
              Date.parse("2026-07-25T00:00:00Z") + index * 1_000,
            ).toISOString(),
          })),
        },
        "point-ai",
      ),
    ).toThrow(/bounds/i);
  });

  it("authenticates in frames, subscribes without URL credentials, and accepts only its device", () => {
    class FakeSocket {
      static instances = [];

      constructor(url) {
        this.url = url;
        this.sent = [];
        FakeSocket.instances.push(this);
      }

      send(value) {
        this.sent.push(JSON.parse(value));
      }

      close() {}
    }
    const onReady = vi.fn();
    const onEvent = vi.fn();
    createDeviceSocket({
      token: "secret.jwt",
      deviceId: "dev-1",
      onReady,
      onEvent,
      WebSocketImpl: FakeSocket,
      location: { protocol: "http:", host: "monitor.test" },
    });
    const socket = FakeSocket.instances[0];

    expect(socket.url).toBe("ws://monitor.test/api/v1/ws");
    expect(socket.url).not.toContain("secret.jwt");
    socket.onopen();
    expect(socket.sent).toEqual([
      { token: "secret.jwt" },
      { sub: ["device:dev-1"] },
    ]);
    socket.onmessage({
      data: JSON.stringify({
        type: "ready",
        sub: ["device:dev-1"],
      }),
    });
    socket.onmessage({
      data: JSON.stringify({
        ch: "device:dev-2",
        type: "values",
        data: { status: 1, points: [] },
      }),
    });
    socket.onmessage({
      data: JSON.stringify({
        ch: "device:dev-1",
        type: "values",
        data: {
          status: 1,
          points: [{ id: "point-ai", v: "83.2", t: 1_785_031_195 }],
        },
      }),
    });

    expect(onReady).toHaveBeenCalledOnce();
    expect(onEvent).toHaveBeenCalledOnce();
  });

  it("merges only known, newer device values and keeps the server timestamp", () => {
    const normalized = normalizeDevicePoints(points, "dev-1");
    const merged = mergeDeviceValues(normalized, {
      status: 0,
      points: [
        { id: "point-ai", v: "84.1", t: 1_785_031_195 },
        { id: "point-di", v: "0", t: 1_785_031_130 },
        { id: "unknown", v: "12", t: 1_785_031_195 },
      ],
    });

    expect(merged.points[0].realtime).toEqual({
      value: "84.1",
      save_time: "2026-07-26T01:59:55Z",
    });
    expect(merged.points[1].realtime.value).toBe("1");
    expect(merged.status).toBe(0);
  });

  it("starts a device switch with a clean snapshot and socket generation", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    setSessionToken("test.jwt");
    const store = useDeviceStore();
    store.catalog = [
      normalizeDeviceDetail(device),
      normalizeDeviceDetail({
        ...device,
        resource_id: "dev-2",
        name: "2#UPS",
      }),
    ];
    store.selectedDeviceId = "dev-1";
    store.stopped = false;
    store.snapshotSync = true;
    store.bufferedEvents = [
      {
        status: 1,
        points: [{ id: "point-ai", v: "84", t: 1_785_031_195 }],
      },
    ];
    store.reconnectDelayMs = 32_000;
    const close = vi.fn();
    store.socket = { close, onclose: vi.fn() };
    const openSocket = vi
      .spyOn(store, "openSocket")
      .mockImplementation(() => {});

    await store.switchDevice("dev-2");

    expect(close).toHaveBeenCalledOnce();
    expect(store.socket).toBeNull();
    expect(store.snapshotSync).toBe(false);
    expect(store.bufferedEvents).toEqual([]);
    expect(store.reconnectDelayMs).toBe(1_000);
    expect(openSocket).toHaveBeenCalledWith(
      "test.jwt",
      store.generation,
      null,
    );
  });

  it("validates custom Shanghai ranges without throwing into the view", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useTrendStore();
    store.stopped = false;

    expect(shanghaiInputToIso("2026-07-26T10:00")).toBe(
      "2026-07-26T02:00:00.000Z",
    );
    await expect(
      store.applyCustomRange({
        start: "not-a-date",
        end: "2026-07-26T10:00",
      }),
    ).resolves.toBe(false);
    expect(store.error).toContain("上海时间");
  });

  it("loads realtime series with normalized ISO query boundaries", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useDeviceStore();
    store.stopped = false;
    store.selectedPointId = "point-ai";
    const get = vi.spyOn(apiClient, "get").mockResolvedValue({
      data: aiSeries,
    });

    await store.loadSeries();

    expect(get).toHaveBeenCalledOnce();
    expect(get.mock.calls[0][0]).toBe("/points/point-ai/values");
    expect(get.mock.calls[0][1].params).toMatchObject({
      granularity: "auto",
    });
    expect(get.mock.calls[0][1].params.start).toMatch(
      /^\d{4}-\d{2}-\d{2}T/,
    );
    expect(get.mock.calls[0][1].params.end).toMatch(
      /^\d{4}-\d{2}-\d{2}T/,
    );
    expect(store.series?.point_id).toBe("point-ai");
  });
});

describe("prototype-preserving realtime and trend views", () => {
  it("keeps the three-column realtime hierarchy and never renders an EMS write control", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useDeviceStore();
    store.catalog = [normalizeDeviceDetail(device)];
    store.device = normalizeDeviceDetail(device);
    store.points = normalizeDevicePoints(points, "dev-1");
    store.selectedPointId = "point-ao";
    store.series = normalizePointSeries(aiSeries, "point-ai");
    store.initialized = true;
    store.realtime = "live";
    const start = vi.spyOn(store, "start").mockResolvedValue();
    const stop = vi.spyOn(store, "stop");
    const router = await viewRouter();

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

    expect(start).toHaveBeenCalledWith({
      deviceId: "dev-1",
      pointId: "point-ai",
    });
    expect(wrapper.text()).toContain("设备");
    expect(wrapper.text()).toContain("点位名称");
    expect(wrapper.text()).toContain("采集时间");
    expect(wrapper.text()).toContain("告警规则（只读）");
    expect(wrapper.text()).toContain("一期只读");
    expect(wrapper.find("input[type='number']").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("下发");

    wrapper.unmount();
    expect(stop).toHaveBeenCalledOnce();
  });

  it("preserves range segments, same-device point chips, and per-point statistics", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useTrendStore();
    store.catalog = [normalizeDeviceDetail(device)];
    store.device = normalizeDeviceDetail(device);
    store.points = normalizeDevicePoints(points, "dev-1");
    store.selectedPointIds = ["point-ai", "point-di"];
    store.seriesByPoint = {
      "point-ai": normalizePointSeries(aiSeries, "point-ai"),
      "point-di": normalizePointSeries(diSeries, "point-di"),
    };
    store.initialized = true;
    const start = vi.spyOn(store, "start").mockResolvedValue();
    const stop = vi.spyOn(store, "stop");
    const router = await viewRouter(
      "/trends?device=dev-1&point=point-ai",
    );

    const wrapper = mount(TrendView, {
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
    await flushPromises();

    expect(start).toHaveBeenCalledWith({
      deviceId: "dev-1",
      pointId: "point-ai",
    });
    expect(wrapper.text()).toContain("时间范围");
    expect(wrapper.text()).toContain("近 24 小时");
    expect(wrapper.text()).toContain("自定义");
    expect(wrapper.text()).toContain("输出负载率");
    expect(wrapper.text()).toContain("最高");
    expect(wrapper.text()).toContain("最低");
    expect(wrapper.text()).toContain("均值");

    wrapper.unmount();
    expect(stop).toHaveBeenCalledOnce();
  });
});
