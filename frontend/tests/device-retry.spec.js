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
import { setSessionToken } from "../src/api/session.js";
import { useDeviceStore } from "../src/stores/device.js";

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

beforeEach(() => {
  sessionStorage.clear();
  setActivePinia(createPinia());
  FakeSocket.instances = [];
  vi.useFakeTimers();
  vi.stubGlobal("WebSocket", FakeSocket);
  setSessionToken("test.jwt");
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("device snapshot recovery", () => {
  it("reconnects with backoff after the initial snapshot fetch fails", async () => {
    let snapshotCalls = 0;
    vi.spyOn(apiClient, "get").mockImplementation((url) => {
      if (url === "/devices") {
        return Promise.resolve({ data: devicePage });
      }
      if (url.endsWith("/points")) {
        snapshotCalls += 1;
        return snapshotCalls === 1
          ? Promise.reject(new Error("snapshot unavailable"))
          : Promise.resolve({ data: points });
      }
      return Promise.resolve({ data: device });
    });
    const store = useDeviceStore();
    await store.start({ deviceId: "dev-1" });

    const first = FakeSocket.instances[0];
    first.open();
    first.receive({ type: "ready", sub: ["device:dev-1"] });
    await vi.advanceTimersByTimeAsync(0);

    // The failed initial snapshot must enter the same backoff reconnect
    // path as a dropped socket instead of stalling the page forever.
    expect(store.error).toBe("设备实时数据暂时不可用");
    expect(store.initialized).toBe(false);
    expect(store.realtime).toBe("disconnected");
    expect(store.snapshotSync).toBe(false);
    expect(first.close).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(1);

    await vi.advanceTimersByTimeAsync(1_000);
    const second = FakeSocket.instances[1];
    expect(second).toBeDefined();
    second.open();
    second.receive({ type: "ready", sub: ["device:dev-1"] });
    await vi.advanceTimersByTimeAsync(0);

    expect(store.error).toBe("");
    expect(store.initialized).toBe(true);
    expect(store.realtime).toBe("live");
    expect(store.device?.resource_id).toBe("dev-1");
    expect(store.points).toHaveLength(1);
    expect(store.pollTimer).not.toBeNull();
    store.stop();
  });
});

describe("refreshSnapshot boolean contract", () => {
  it("resolves true on success and false on failure without throwing", async () => {
    const store = useDeviceStore();
    store.stopped = false;
    store.selectedDeviceId = "dev-1";
    const get = vi.spyOn(apiClient, "get").mockImplementation((url) =>
      Promise.resolve({
        data: url.endsWith("/points") ? points : device,
      }),
    );

    await expect(
      store.refreshSnapshot(store.generation),
    ).resolves.toBe(true);
    expect(store.error).toBe("");
    expect(store.device?.resource_id).toBe("dev-1");

    get.mockRejectedValue(new Error("snapshot unavailable"));
    await expect(
      store.refreshSnapshot(store.generation),
    ).resolves.toBe(false);
    expect(store.error).toBe("设备快照暂时不可用");

    store.stop();
    await expect(
      store.refreshSnapshot(store.generation),
    ).resolves.toBe(false);
  });

  it("drops the selection and series when the point leaves the snapshot", async () => {
    const store = useDeviceStore();
    store.stopped = false;
    store.selectedDeviceId = "dev-1";
    store.selectedPointId = "point-ai";
    store.series = { point_id: "point-ai", points: [] };
    vi.spyOn(apiClient, "get").mockImplementation((url) =>
      Promise.resolve({
        data: url.endsWith("/points")
          ? [
              {
                ...points[0],
                resource_id: "point-other",
                parent_id: "dev-1",
              },
            ]
          : device,
      }),
    );

    await expect(
      store.refreshSnapshot(store.generation),
    ).resolves.toBe(true);
    expect(store.selectedPointId).toBeNull();
    expect(store.series).toBeNull();
    store.stop();
  });
});
