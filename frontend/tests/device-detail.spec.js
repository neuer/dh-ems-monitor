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
import {
  getSessionToken,
  SESSION_EXPIRED_EVENT,
  setSessionToken,
} from "../src/api/session.js";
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
    const normalized = normalizeDevicePoints(points, "dev-1").points;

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
  });

  it("formats numeric values with magnitude-adaptive precision", () => {
    const [ai] = normalizeDevicePoints(points, "dev-1").points;
    const display = (value, unit = "%") =>
      formatPointValue({
        ...ai,
        unit,
        realtime: { value, save_time: "2026-07-26T01:59:50Z" },
      }).display;

    // |v| < 10 → 2 位；≥ 10 → 1 位；≥ 100 → 取整。
    expect(display("0")).toBe("0.00");
    expect(display("1.5")).toBe("1.50");
    expect(display("5.432")).toBe("5.43");
    expect(display("-5.432")).toBe("-5.43");
    expect(display("12.345")).toBe("12.3");
    expect(display("82.44")).toBe("82.4");
    expect(display("100")).toBe("100");
    expect(display("123.456")).toBe("123");
    expect(display("-123.4")).toBe("-123");
    // 单位不再硬编码精度：kW 不再被取整，未知单位不再被截断。
    expect(display("65.4", "kW")).toBe("65.4");
    expect(display("1.234", "bar")).toBe("1.23");
  });

  it("drops invalid snapshot realtime values per point and counts them", () => {
    const result = normalizeDevicePoints(
      [
        points[0],
        {
          ...points[1],
          realtime: {
            value: "NaN",
            save_time: "2026-07-26T01:59:50Z",
          },
        },
        {
          ...points[2],
          realtime: {
            value: "",
            save_time: "not-a-time",
          },
        },
      ],
      "dev-1",
    );

    expect(result.dropped).toBe(2);
    expect(result.points[0].realtime?.value).toBe("82.44");
    expect(result.points[1].realtime).toBeNull();
    expect(result.points[2].realtime).toBeNull();
  });

  it("drops invalid realtime frame points without freezing the device", () => {
    const normalized = normalizeDevicePoints(points, "dev-1").points;
    const merged = mergeDeviceValues(normalized, {
      status: 1,
      points: [
        { id: "point-ai", v: "84.1", t: 1_785_031_195 },
        { id: "point-di", v: "", t: 1_785_031_195 },
        { id: "point-ao", v: "Infinity", t: 1_785_031_195 },
        { id: "point-ai", v: "85", t: 1_785_031_196 },
        { id: "point-di", v: "1", t: -3 },
        null,
      ],
    });

    expect(merged.dropped).toBe(5);
    expect(merged.points[0].realtime).toEqual({
      value: "84.1",
      save_time: "2026-07-26T01:59:55Z",
    });
    expect(merged.points[1].realtime.value).toBe("1");
    expect(merged.points[2].realtime.value).toBe("22");
    // Structural frame errors still reject the whole frame.
    expect(() =>
      mergeDeviceValues(normalized, { status: 3, points: [] }),
    ).toThrow(/status/i);
    expect(() =>
      mergeDeviceValues(normalized, { status: 1, points: "broken" }),
    ).toThrow(/points/i);
    expect(() => mergeDeviceValues(normalized, null)).toThrow(/event/i);
  });

  it("uses DI last values, threshold mark lines, and dashed backfill segments", () => {
    const normalizedPoints = normalizeDevicePoints(points, "dev-1").points;
    const ai = normalizePointSeries(aiSeries, "point-ai");
    const di = normalizePointSeries(diSeries, "point-di");
    const aiOption = buildPointChartOption(normalizedPoints[0], ai);
    const diOption = buildPointChartOption(normalizedPoints[1], di);

    expect(
      aiOption.series.some(
        (series) => series.lineStyle?.type === "dashed",
      ),
    ).toBe(true);
    // The first sample keeps its own source run; later runs repeat the
    // boundary sample so segments stay connected.
    expect(aiOption.series.map((series) => series.name)).toEqual([
      "实时",
      "补数",
      "实时",
    ]);
    expect(aiOption.series[0].data).toEqual([
      [Date.parse("2026-07-26T01:59:20Z"), 81],
    ]);
    for (let index = 1; index < aiOption.series.length; index += 1) {
      expect(aiOption.series[index].data[0]).toEqual(
        aiOption.series[index - 1].data.at(-1),
      );
    }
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

  it("formats chart ticks and tooltips in Asia/Shanghai", () => {
    const normalizedPoints = normalizeDevicePoints(points, "dev-1").points;
    const ai = normalizePointSeries(aiSeries, "point-ai");
    const di = normalizePointSeries(diSeries, "point-di");
    const aiOption = buildPointChartOption(normalizedPoints[0], ai);
    const diOption = buildPointChartOption(normalizedPoints[1], di);
    const firstTs = Date.parse("2026-07-26T01:59:20Z");

    // Short spans render HH:mm, always in Shanghai time.
    expect(aiOption.xAxis.axisLabel.formatter(firstTs, 0)).toBe("09:59");
    const longSeries = normalizePointSeries(
      {
        point_id: "point-ai",
        unit: "%",
        granularity: "5m",
        points: [
          {
            t: "2026-07-24T01:59:20Z",
            v: 81,
            min: null,
            max: null,
            last: null,
            src: null,
          },
          {
            t: "2026-07-26T01:59:20Z",
            v: 82.44,
            min: null,
            max: null,
            last: null,
            src: null,
          },
        ],
      },
      "point-ai",
    );
    const longOption = buildPointChartOption(normalizedPoints[0], longSeries);
    expect(longOption.xAxis.axisLabel.formatter(firstTs, 0)).toBe(
      "07-26 09:59",
    );

    const aiTip = aiOption.tooltip.formatter([
      {
        marker: "",
        seriesName: "实时",
        value: [firstTs, 82.44],
        axisValue: firstTs,
      },
    ]);
    expect(aiTip).toContain("2026-07-26 09:59:20");
    expect(aiTip).toContain("82.44 %");
    const diTip = diOption.tooltip.formatter([
      {
        marker: "",
        seriesName: "聚合",
        value: [firstTs, 1],
        axisValue: firstTs,
      },
    ]);
    expect(diTip).toContain("旁路供电");
    expect(aiOption.tooltip.formatter([])).toBe("");
  });

  it("escapes EMS-sourced text in tooltip HTML", () => {
    const normalizedPoints = normalizeDevicePoints(points, "dev-1").points;
    const hostileDi = {
      ...normalizedPoints[1],
      mapperValues: { 1: '<img src=x onerror="alert(1)">' },
    };
    const hostileAi = {
      ...normalizedPoints[0],
      unit: '"><script>alert(1)</script>',
    };
    const di = normalizePointSeries(diSeries, "point-di");
    const ai = normalizePointSeries(aiSeries, "point-ai");
    const firstTs = Date.parse("2026-07-26T01:59:20Z");

    const diTip = buildPointChartOption(hostileDi, di).tooltip.formatter([
      {
        marker: "<span></span>",
        seriesName: '实时<b onmouseover="alert(1)">',
        value: [firstTs, 1],
        axisValue: firstTs,
      },
    ]);
    expect(diTip).not.toContain("<img");
    expect(diTip).not.toContain("<b ");
    expect(diTip).toContain("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;");
    expect(diTip).toContain("&lt;b onmouseover=&quot;alert(1)&quot;&gt;");
    // The marker span is ECharts-generated chrome and stays raw HTML.
    expect(diTip).toContain("<span></span>");

    const aiTip = buildPointChartOption(hostileAi, ai).tooltip.formatter([
      {
        marker: "",
        seriesName: "实时",
        value: [firstTs, 82.44],
        axisValue: firstTs,
      },
    ]);
    expect(aiTip).not.toContain("<script>");
    expect(aiTip).toContain("&lt;script&gt;");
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
    const normalized = normalizeDevicePoints(points, "dev-1").points;
    const merged = mergeDeviceValues(normalized, {
      status: 0,
      points: [
        { id: "point-ai", v: "84.1", t: 1_785_031_195 },
        { id: "point-di", v: "0", t: 1_785_031_130 },
        { id: "unknown", v: "12", t: 1_785_031_195 },
      ],
    });

    expect(merged.dropped).toBe(0);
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
    store.initialized = true;
    store.seriesError = "测点曲线暂时不可用";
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
    expect(store.initialized).toBe(false);
    expect(store.seriesError).toBe("");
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

  it("routes curve failures to seriesError and keeps them out of snapshots", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useDeviceStore();
    store.stopped = false;
    store.selectedPointId = "point-ai";
    const get = vi
      .spyOn(apiClient, "get")
      .mockRejectedValueOnce(new Error("boom"));

    await store.loadSeries();

    expect(store.seriesError).toBe("测点曲线暂时不可用");
    expect(store.error).toBe("");

    get.mockImplementation((url) =>
      Promise.resolve({
        data: url.endsWith("/points") ? points : device,
      }),
    );
    store.error = "设备快照暂时不可用";
    store.selectedDeviceId = "dev-1";
    await store.refreshSnapshot(store.generation);

    expect(store.error).toBe("");
    expect(store.seriesError).toBe("测点曲线暂时不可用");
    expect(store.droppedInvalidPoints).toBe(0);
  });

  it("counts dropped invalid points from frames and snapshots", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useDeviceStore();
    store.stopped = false;
    store.points = normalizeDevicePoints(points, "dev-1").points;

    store.applyEvent({
      status: 1,
      points: [
        { id: "point-ai", v: "84", t: 1_785_031_195 },
        { id: "point-ao", v: "NaN", t: 1_785_031_195 },
      ],
    });
    expect(store.droppedInvalidPoints).toBe(1);
    expect(store.points[0].realtime.value).toBe("84");

    // Events pre-normalized by the socket layer carry their own count.
    store.applyEvent({
      status: 1,
      dropped: 2,
      points: [{ id: "point-ai", v: "85", t: 1_785_031_200 }],
    });
    expect(store.droppedInvalidPoints).toBe(3);

    vi.spyOn(apiClient, "get").mockImplementation((url) =>
      Promise.resolve({
        data: url.endsWith("/points")
          ? [
              {
                ...points[0],
                realtime: { value: "abc", save_time: "bad" },
              },
            ]
          : device,
      }),
    );
    store.selectedDeviceId = "dev-1";
    await store.refreshSnapshot(store.generation);
    expect(store.droppedInvalidPoints).toBe(4);
    expect(store.points[0].realtime).toBeNull();
  });

  it("appends realtime samples without rewriting the series granularity", () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useDeviceStore();
    store.stopped = false;
    store.points = normalizeDevicePoints(points, "dev-1").points;
    store.selectedPointId = "point-di";
    const now = Date.now();
    store.series = normalizePointSeries(
      {
        point_id: "point-di",
        unit: null,
        granularity: "5m",
        points: [
          {
            t: new Date(now - 10 * 60_000).toISOString(),
            v: 0,
            min: 0,
            max: 0,
            last: 0,
            src: null,
          },
          {
            t: new Date(now - 5 * 60_000).toISOString(),
            v: 1,
            min: 1,
            max: 1,
            last: 1,
            src: null,
          },
        ],
      },
      "point-di",
    );

    store.applyEvent({
      status: 1,
      points: [{ id: "point-di", v: "0", t: Math.floor(now / 1_000) }],
    });

    expect(store.series.granularity).toBe("5m");
    expect(store.series.points.at(-1).src).toBe("realtime");
    expect(store.series.points.at(-1).v).toBe(0);
  });

  it("limits trend selection to eight points and refuses more", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useTrendStore();
    store.stopped = false;
    store.points = Array.from({ length: 10 }, (_, index) => ({
      resource_id: `p${index}`,
      name: `P${index}`,
      realtime: null,
    }));
    store.selectedPointIds = Array.from({ length: 8 }, (_, i) => `p${i}`);

    await store.togglePoint("p8");

    expect(store.selectedPointIds).toHaveLength(8);
    expect(store.selectedPointIds).not.toContain("p8");
    expect(store.error).toContain("8");
  });

  it("loads only newly added trend points and drops removed ones", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useTrendStore();
    store.stopped = false;
    store.points = ["p0", "p1", "p2"].map((id) => ({
      resource_id: id,
      name: id,
      realtime: null,
    }));
    store.selectedPointIds = ["p0", "p1"];
    const cached = {
      point_id: "p0",
      unit: null,
      granularity: "raw",
      points: [],
    };
    store.seriesByPoint = { p0: cached, p1: { ...cached, point_id: "p1" } };
    const get = vi.spyOn(apiClient, "get").mockResolvedValue({
      data: { point_id: "p2", unit: null, granularity: "raw", points: [] },
    });

    await store.togglePoint("p2");

    expect(get).toHaveBeenCalledTimes(1);
    expect(get.mock.calls[0][0]).toBe("/points/p2/values");
    expect(Object.keys(store.seriesByPoint).sort()).toEqual([
      "p0",
      "p1",
      "p2",
    ]);
    expect(store.seriesByPoint.p0).toEqual(cached);

    get.mockClear();
    await store.togglePoint("p0");

    expect(get).not.toHaveBeenCalled();
    expect(store.selectedPointIds).toEqual(["p1", "p2"]);
    expect(store.seriesByPoint.p0).toBeUndefined();
    expect(store.seriesByPoint.p2).toBeDefined();
  });

  it("reports invalid custom trend windows instead of rejecting", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useTrendStore();
    store.stopped = false;
    store.range = "custom";
    store.customStart = "";
    store.customEnd = "";

    await expect(store.loadSeries()).resolves.toBe(false);

    expect(store.loading).toBe(false);
    expect(store.error).toContain("上海时间");
    store.stop();
  });
});

describe("prototype-preserving realtime and trend views", () => {
  it("keeps the three-column realtime hierarchy and never renders an EMS write control", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useDeviceStore();
    store.catalog = [normalizeDeviceDetail(device)];
    store.device = normalizeDeviceDetail(device);
    store.points = normalizeDevicePoints(points, "dev-1").points;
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
    store.points = normalizeDevicePoints(points, "dev-1").points;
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

    const trendChartStub = {
      name: "TrendChart",
      props: ["ariaLabel", "option"],
      template: "<div data-chart>{{ ariaLabel }}</div>",
    };
    const wrapper = mount(TrendView, {
      global: {
        plugins: [pinia, router],
        stubs: {
          TrendChart: trendChartStub,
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

    // 系列调色板按 selectedPointIds 索引取色:chip 圆点、卡大值、
    // 曲线三处同色;未选中的 chip 圆点为中性色。
    const chips = wrapper.findAll(".trend-chips button");
    const aiChip = chips.find((chip) => chip.text().includes("输出负载率"));
    const diChip = chips.find((chip) => chip.text().includes("旁路状态"));
    const aoChip = chips.find((chip) => chip.text().includes("设定温度"));
    expect(aiChip.find("i").attributes("style")).toContain(
      "var(--color-primary)",
    );
    expect(diChip.find("i").attributes("style")).toContain(
      "var(--color-orange)",
    );
    expect(aoChip.find("i").attributes("style")).toContain(
      "var(--color-faint)",
    );
    const values = wrapper.findAll(".trend-card__value");
    expect(values[0].attributes("style")).toContain("var(--color-primary)");
    expect(values[1].attributes("style")).toContain("var(--color-orange)");
    const charts = wrapper.findAllComponents(trendChartStub);
    expect(charts[0].props("option").color).toEqual(["#0f9d8f"]);
    expect(charts[1].props("option").color).toEqual(["#f5701a"]);

    wrapper.unmount();
    expect(stop).toHaveBeenCalledOnce();
  });

  it("keeps the applied trend window until the custom draft is applied", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useTrendStore();
    store.catalog = [normalizeDeviceDetail(device)];
    store.device = normalizeDeviceDetail(device);
    store.points = normalizeDevicePoints(points, "dev-1").points;
    store.selectedPointIds = ["point-ai"];
    store.initialized = true;
    store.range = "24h";
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const apply = vi
      .spyOn(store, "applyCustomRange")
      .mockResolvedValue(true);
    const router = await viewRouter("/trends?device=dev-1");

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

    const customButton = wrapper
      .findAll(".trend-segments button")
      .find((button) => button.text().includes("自定义"));
    await customButton.trigger("click");

    // Opening the editor must not switch the query window.
    expect(store.range).toBe("24h");
    const form = wrapper.get("form.trend-custom");
    const inputs = form.findAll("input");
    expect(inputs[0].element.value).not.toBe("");
    await inputs[0].setValue("2026-07-25T08:00");
    await inputs[1].setValue("2026-07-26T08:00");
    expect(store.range).toBe("24h");
    await form.trigger("submit");

    expect(apply).toHaveBeenCalledWith({
      start: "2026-07-25T08:00",
      end: "2026-07-26T08:00",
    });
    wrapper.unmount();
  });

  it("disables extra point chips once eight points are selected", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useTrendStore();
    store.catalog = [normalizeDeviceDetail(device)];
    store.device = normalizeDeviceDetail(device);
    store.points = normalizeDevicePoints(points, "dev-1").points;
    store.selectedPointIds = [
      "p0",
      "p1",
      "p2",
      "p3",
      "p4",
      "p5",
      "p6",
      "point-ai",
    ];
    store.initialized = true;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const router = await viewRouter("/trends?device=dev-1");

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

    const chips = wrapper.findAll(".trend-chips button");
    const selected = chips.find((chip) =>
      chip.text().includes("输出负载率"),
    );
    const unselected = chips.find((chip) =>
      chip.text().includes("旁路状态"),
    );
    expect(selected.attributes("disabled")).toBeUndefined();
    expect(unselected.attributes("disabled")).toBeDefined();
    expect(wrapper.text()).toContain("最多同时选择 8 个测点");
    wrapper.unmount();
  });
});


describe("api client session guard", () => {
  function rejectWith(status) {
    return async (config) => {
      const error = new Error(status === 401 ? "unauthorized" : "failed");
      error.response = { status };
      error.config = config;
      throw error;
    };
  }

  function captureResponse() {
    return async (config) => ({
      data: {},
      status: 200,
      statusText: "OK",
      headers: {},
      config,
    });
  }

  it("stamps the ambient token only when no explicit Authorization is set", async () => {
    setSessionToken("current.jwt");
    const seen = [];
    const adapter = async (config) => {
      seen.push(config.headers.Authorization);
      return captureResponse()(config);
    };

    await apiClient.get("/devices", { adapter });
    await apiClient.post("/auth/logout", null, {
      headers: { Authorization: "Bearer expiring.jwt" },
      adapter,
    });

    expect(seen).toEqual(["Bearer current.jwt", "Bearer expiring.jwt"]);
  });

  it("expires the session when the 401 was sent under the current token", async () => {
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    setSessionToken("current.jwt");

    await expect(
      apiClient.get("/devices", { adapter: rejectWith(401) }),
    ).rejects.toThrow("unauthorized");

    expect(expired).toHaveBeenCalledOnce();
    expect(getSessionToken()).toBeNull();
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it("keeps the new session when a stale-token request 401s late", async () => {
    const expired = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, expired);
    setSessionToken("old.jwt");
    let sent;
    let rejectRequest;
    const adapter = (config) => {
      sent = config;
      return new Promise((_, reject) => {
        rejectRequest = reject;
      });
    };
    const pending = apiClient.get("/devices", { adapter });
    // The request interceptor stamps the token at send time; hold the
    // response until after the user has re-logged into a new session.
    await flushPromises();
    expect(sent.headers.Authorization).toBe("Bearer old.jwt");
    setSessionToken("new.jwt");
    const error = new Error("unauthorized");
    error.response = { status: 401 };
    error.config = sent;
    rejectRequest(error);

    await expect(pending).rejects.toThrow("unauthorized");

    expect(expired).not.toHaveBeenCalled();
    expect(getSessionToken()).toBe("new.jwt");
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });
});
