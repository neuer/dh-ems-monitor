import { createPinia, setActivePinia } from "pinia";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";

import { apiClient } from "../src/api/client.js";
import { REALTIME_EVENT } from "../src/api/realtime.js";
import { setSessionToken } from "../src/api/session.js";
import { useBigscreenStore } from "../src/stores/bigscreen.js";
import { useDeviceStore } from "../src/stores/device.js";
import { useOverviewStore } from "../src/stores/overview.js";
import { resetDomainStores } from "../src/stores/reset.js";
import { useSystemStore } from "../src/stores/system.js";
import { useWebhookStore } from "../src/stores/webhooks.js";

// FakeSocket mirrors the ready/auth frame flow of api/*.js create*Socket
// helpers so stores can be driven through their real start paths.
class FakeSocket {
  static instances = [];

  constructor(url) {
    this.url = url;
    this.sent = [];
    this.close = vi.fn();
    FakeSocket.instances.push(this);
  }

  send(value) {
    this.sent.push(JSON.parse(value));
  }

  open() {
    this.onopen();
  }

  receive(message) {
    this.onmessage({ data: JSON.stringify(message) });
  }
}

const overviewSnapshot = {
  generated_at: "2026-07-26T08:00:00Z",
  alarm_by_level: { 1: 0, 2: 0, 3: 0, 4: 0, 5: 0 },
  devices: { total: 1, online: 1, offline: 0, offline_list: [] },
  subsystems: [
    { name: "供配电", en: "POWER", abbr: "PWR", health: 100, devices: 1, online: 1, active_alarms: 0 },
    { name: "制冷暖通", en: "HVAC", abbr: "HVAC", health: 100, devices: 0, online: 0, active_alarms: 0 },
    { name: "环境动力", en: "ENVIRONMENT", abbr: "ENV", health: 100, devices: 0, online: 0, active_alarms: 0 },
    { name: "消防", en: "FIRE", abbr: "FIRE", health: 100, devices: 0, online: 0, active_alarms: 0 },
    { name: "安防", en: "SECURITY", abbr: "SEC", health: 100, devices: 0, online: 0, active_alarms: 0 },
  ],
  link: {
    online: true,
    connected_since: "2026-07-26T07:00:00Z",
    last_data_push_at: "2026-07-26T07:59:55Z",
    last_alarm_push_at: "2026-07-26T07:59:50Z",
    queue_backlog: 0,
  },
  recent_alarms: [],
  trend_24h: Array.from({ length: 24 }, (_, index) => ({
    ts: 1_785_000_000 + index * 3_600,
    1: 0,
    2: 0,
    3: 0,
    4: 0,
    5: 0,
    total: 0,
  })),
};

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
  active_alarms: 0,
  point_count: 1,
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
    event_rules: [],
    filter: "filter=DefFilter;max=100;min=0;times=2",
    parent_id: "dev-1",
    realtime: {
      value: "82.44",
      save_time: "2026-07-26T01:59:50Z",
    },
  },
];

const devicePage = {
  total: 1,
  page: 1,
  page_size: 200,
  summary: {
    devices: 1,
    online: 1,
    offline: 0,
    point_count: 1,
    active_alarms: 0,
  },
  items: [device],
};

const health = {
  ems_session: {
    online: true,
    connected_since: "2026-07-26T07:00:00Z",
    last_heartbeat_at: "2026-07-26T07:59:55Z",
    heartbeat_streak: 241,
    token_refreshed_at: "2026-07-26T07:00:00Z",
  },
  data_push: {
    last_at: "2026-07-26T07:59:58Z",
    period: 1785052797,
    pages: 4,
    latency_ms: 1000,
    rows_today: 120045,
    stalled: false,
  },
  alarm_push: {
    last_at: "2026-07-26T07:59:50Z",
    today_occur: 14,
    today_recover: 9,
  },
  reconcile: {
    status: "success",
    last_at: "2026-07-26T02:30:04Z",
    fixed: 3,
    trigger: "schedule",
  },
  queue: { backlog: 9, peak_today: 12, rate_per_s: 18.75 },
  storm_active: false,
  selfmon: {
    credentials_ok: true,
    channels_ok: false,
    webhooks_ok: true,
    disk_used_pct: 43.7,
    last_backup_at: "2026-07-26T01:00:00Z",
  },
};

const jobs = { sync: [], backfill: [] };

beforeEach(() => {
  sessionStorage.clear();
  setActivePinia(createPinia());
  FakeSocket.instances = [];
  vi.useFakeTimers();
  vi.stubGlobal("WebSocket", FakeSocket);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("resetDomainStores resource teardown", () => {
  it("is idempotent on stores that were never started", () => {
    expect(() => resetDomainStores()).not.toThrow();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("clears the 5s system status poll and ignores in-flight responses", async () => {
    const system = useSystemStore();
    const resolvers = [];
    vi.spyOn(apiClient, "get").mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvers.push(resolve);
        }),
    );

    const generation = system.statusGeneration;
    const pending = system.refreshStatus(generation);
    resetDomainStores();
    for (const resolve of resolvers.splice(0)) {
      resolve({ data: health });
    }
    await pending;

    // The response landed after stopStatus(): it must not overwrite the
    // post-reset state.
    expect(system.health).toBeNull();
    expect(system.statusLoading).toBe(false);

    vi.spyOn(apiClient, "get").mockImplementation((url) =>
      Promise.resolve({
        data: url === "/system/health" ? health : jobs,
      }),
    );
    await system.startStatus();
    expect(system.health).not.toBeNull();
    expect(system.statusTimer).not.toBeNull();
    expect(vi.getTimerCount()).toBe(1);

    resetDomainStores();
    expect(system.statusTimer).toBeNull();
    expect(system.health).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("removes the bigscreen realtime listener and snapshot poll", async () => {
    const metric = { value: null, save_time: null, stale: true, samples: 0 };
    vi.spyOn(apiClient, "get").mockResolvedValue({
      data: {
        generated_at: "2026-07-26T08:00:00Z",
        room: null,
        heatmap: [],
        kpis: {
          pue: metric,
          it_load: metric,
          cold_aisle_temp: metric,
          ups_load: metric,
        },
      },
    });
    const bigscreen = useBigscreenStore();
    await bigscreen.start();
    expect(bigscreen.snapshot).not.toBeNull();
    expect(bigscreen.pollTimer).not.toBeNull();
    expect(bigscreen.eventHandler).not.toBeNull();

    const removeListener = vi.spyOn(window, "removeEventListener");
    resetDomainStores();

    expect(removeListener).toHaveBeenCalledWith(
      REALTIME_EVENT,
      expect.any(Function),
    );
    expect(bigscreen.eventHandler).toBeNull();
    expect(bigscreen.pollTimer).toBeNull();
    expect(bigscreen.snapshot).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("closes the overview socket and clears its timers on reset", async () => {
    setSessionToken("test.jwt");
    vi.spyOn(apiClient, "get").mockResolvedValue({
      data: overviewSnapshot,
    });
    const overview = useOverviewStore();
    await overview.start();
    const socket = FakeSocket.instances[0];
    socket.open();
    socket.receive({ type: "ready", sub: ["overview", "alarms"] });
    await vi.advanceTimersByTimeAsync(0);
    expect(overview.realtime).toBe("live");
    expect(overview.pollTimer).not.toBeNull();

    resetDomainStores();

    expect(socket.close).toHaveBeenCalledOnce();
    expect(socket.onclose).toBeNull();
    expect(overview.socket).toBeNull();
    expect(overview.pollTimer).toBeNull();
    expect(overview.snapshot).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("closes the device socket and clears its poll on reset", async () => {
    setSessionToken("test.jwt");
    vi.spyOn(apiClient, "get").mockImplementation((url) => {
      if (url === "/devices") {
        return Promise.resolve({ data: devicePage });
      }
      if (url.endsWith("/points")) {
        return Promise.resolve({ data: points });
      }
      return Promise.resolve({ data: device });
    });
    const deviceStore = useDeviceStore();
    await deviceStore.start({ deviceId: "dev-1" });
    const socket = FakeSocket.instances[0];
    socket.open();
    socket.receive({ type: "ready", sub: ["device:dev-1"] });
    await vi.advanceTimersByTimeAsync(0);
    expect(deviceStore.realtime).toBe("live");
    expect(deviceStore.pollTimer).not.toBeNull();

    resetDomainStores();

    expect(socket.close).toHaveBeenCalledOnce();
    expect(deviceStore.socket).toBeNull();
    expect(deviceStore.pollTimer).toBeNull();
    expect(deviceStore.device).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("resets webhook endpoints and deliveries state", () => {
    const webhooks = useWebhookStore();
    webhooks.endpoints = [
      {
        id: 1,
        name: "ops",
        url: "https://hooks.example.com/ops",
        enabled: true,
        level_filter: [1],
        event_filter: [],
      },
    ];
    webhooks.deliveriesEndpointId = 1;
    webhooks.deliveries = [{ id: 9 }];
    webhooks.deliveriesTotal = 1;
    webhooks.initialized = true;
    webhooks.testingId = 1;

    resetDomainStores();

    expect(webhooks.endpoints).toEqual([]);
    expect(webhooks.deliveriesEndpointId).toBeNull();
    expect(webhooks.deliveries).toEqual([]);
    expect(webhooks.deliveriesTotal).toBe(0);
    expect(webhooks.initialized).toBe(false);
    expect(webhooks.testingId).toBeNull();
  });
});
