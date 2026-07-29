import { flushPromises, mount } from "@vue/test-utils";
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
  fetchDevices,
  normalizeDevicePage,
  normalizeSpaceTree,
} from "../src/api/assets.js";
import { apiClient } from "../src/api/client.js";
import { fetchDeviceCatalog } from "../src/api/device.js";
import { publishRealtimeEvent } from "../src/api/realtime.js";
import SpaceTree from "../src/components/base/SpaceTree.vue";
import { useAssetsStore } from "../src/stores/assets.js";
import AssetView, {
  formatInterruptionDuration,
} from "../src/views/AssetView.vue";

const spaces = [
  {
    resource_id: "park-1",
    name: "华东园区",
    space_type: 2,
    device_count: 2,
    children: [
      {
        resource_id: "building-1",
        name: "1号楼",
        space_type: 3,
        device_count: 2,
        children: [
          {
            resource_id: "floor-3",
            name: "3F",
            space_type: 4,
            device_count: 2,
            children: [
              {
                resource_id: "room-301",
                name: "机房301",
                space_type: 5,
                device_count: 2,
                children: [],
              },
            ],
          },
        ],
      },
    ],
  },
];

const devicePage = {
  total: 2,
  page: 1,
  page_size: 24,
  summary: {
    devices: 2,
    online: 1,
    offline: 1,
    point_count: 42,
    active_alarms: 3,
  },
  items: [
    {
      resource_id: "dev-offline",
      name: "2#精密空调",
      device_type: "精密空调",
      parent_id: "room-301",
      location: "project_root/park-1/building-1/floor-3/",
      comm_status: 0,
      data_stale: false,
      comm_since: "2026-07-24T02:25:00Z",
      last_seen: "2026-07-24T02:24:58Z",
      active_alarms: 2,
      point_count: 18,
      is_deleted: false,
    },
    {
      resource_id: "dev-online",
      name: "1#UPS",
      device_type: "UPS",
      parent_id: "room-301",
      location: "project_root/park-1/building-1/floor-3/",
      comm_status: 1,
      data_stale: false,
      comm_since: "2026-07-24T01:00:00Z",
      last_seen: "2026-07-24T02:29:58Z",
      active_alarms: 1,
      point_count: 24,
      is_deleted: false,
    },
  ],
};

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("asset transport contract", () => {
  it("maps all V2.23 space types while retaining the prototype path hierarchy", () => {
    const tree = normalizeSpaceTree([
      ...spaces,
      {
        resource_id: "region-1",
        name: "华东区域",
        space_type: 1,
        device_count: 0,
        children: [
          {
            resource_id: "row-1",
            name: "A列",
            space_type: 6,
            device_count: 0,
            children: [
              {
                resource_id: "rack-1",
                name: "A01",
                space_type: 7,
                device_count: 0,
                children: [],
              },
            ],
          },
        ],
      },
      {
        resource_id: "unknown-1",
        name: "未分类空间",
        space_type: -1,
        device_count: 0,
        children: [],
      },
    ]);

    expect(tree[0].name).toBe("华东园区");
    expect(tree[0].type).toBe("园区");
    expect(tree[0].spaceTypeName).toBe("园区");
    expect(tree[0].children[0].shortType).toBe("栋");
    expect(tree[0].children[0].children[0].shortType).toBe("层");
    expect(
      tree[0].children[0].children[0].children[0].path,
    ).toBe("华东园区 / 1号楼 / 3F / 机房301");
    expect(tree[1].spaceTypeName).toBe("区域");
    expect(tree[1].children[0].spaceTypeName).toBe("机柜列");
    expect(tree[1].children[0].children[0].spaceTypeName).toBe(
      "机柜位",
    );
    expect(tree[2].spaceTypeName).toBe("未知");
  });

  it("rejects inconsistent device summaries and malformed dates", () => {
    expect(normalizeDevicePage(devicePage).summary.offline).toBe(1);
    expect(() =>
      normalizeDevicePage({
        ...devicePage,
        summary: { ...devicePage.summary, online: 2 },
      }),
    ).toThrow(/summary/);
    expect(() =>
      normalizeDevicePage({
        ...devicePage,
        items: [
          { ...devicePage.items[0], comm_since: "not-a-date" },
        ],
      }),
    ).toThrow(/comm_since/);
  });

  it("validates device filter arguments before hitting the wire", async () => {
    const get = vi
      .spyOn(apiClient, "get")
      .mockResolvedValue({ data: devicePage });
    const base = {
      page: 1,
      pageSize: 24,
      spaceId: null,
      q: "",
      deviceType: "",
      commStatus: null,
    };

    await fetchDevices(base);
    expect(get).toHaveBeenCalledOnce();

    await expect(
      fetchDevices({ ...base, page: 0 }),
    ).rejects.toThrow(/page/);
    await expect(
      fetchDevices({ ...base, page: 1.5 }),
    ).rejects.toThrow(/page/);
    await expect(
      fetchDevices({ ...base, pageSize: 0 }),
    ).rejects.toThrow(/page size/);
    await expect(
      fetchDevices({ ...base, pageSize: 201 }),
    ).rejects.toThrow(/page size/);
    await expect(
      fetchDevices({ ...base, commStatus: 2 }),
    ).rejects.toThrow(/comm status/);
    await expect(
      fetchDevices({ ...base, commStatus: "1" }),
    ).rejects.toThrow(/comm status/);
    // 校验失败的调用一律不发请求。
    expect(get).toHaveBeenCalledOnce();
  });

  function catalogDevice(index) {
    return {
      resource_id: `dev-${index}`,
      name: `设备${index}`,
      device_type: "UPS",
      parent_id: "room-301",
      location: null,
      comm_status: 1,
      data_stale: false,
      comm_since: null,
      last_seen: null,
      active_alarms: 0,
      point_count: 1,
      is_deleted: false,
    };
  }

  function catalogPage({ total, page, items }) {
    return {
      total,
      page,
      page_size: 200,
      summary: {
        devices: total,
        online: total,
        offline: 0,
        point_count: items.length,
        active_alarms: 0,
      },
      items,
    };
  }

  it("restarts catalog pagination from page 1 when the total shifts", async () => {
    const firstPage = catalogPage({
      total: 201,
      page: 1,
      items: Array.from({ length: 200 }, (_, index) =>
        catalogDevice(index)),
    });
    // total 在翻页期间 201 → 202：本次尝试作废，从第 1 页重拉。
    const shiftedPage = catalogPage({
      total: 202,
      page: 2,
      items: [catalogDevice(200)],
    });
    const stableFirstPage = catalogPage({
      total: 202,
      page: 1,
      items: Array.from({ length: 200 }, (_, index) =>
        catalogDevice(index)),
    });
    const stableLastPage = catalogPage({
      total: 202,
      page: 2,
      items: [catalogDevice(200), catalogDevice(201)],
    });
    const get = vi
      .spyOn(apiClient, "get")
      .mockResolvedValueOnce({ data: firstPage })
      .mockResolvedValueOnce({ data: shiftedPage })
      .mockResolvedValueOnce({ data: stableFirstPage })
      .mockResolvedValueOnce({ data: stableLastPage });

    const catalog = await fetchDeviceCatalog();

    expect(catalog).toHaveLength(202);
    expect(get).toHaveBeenCalledTimes(4);
    expect(get.mock.calls[2][1].params).toMatchObject({ page: 1 });
    expect(get.mock.calls[3][1].params).toMatchObject({ page: 2 });
  });

  it("gives up after two retries when the catalog keeps shifting", async () => {
    let call = 0;
    const get = vi.spyOn(apiClient, "get").mockImplementation(() => {
      call += 1;
      const attempt = Math.ceil(call / 2);
      const isFirstPage = call % 2 === 1;
      return Promise.resolve({
        data: catalogPage({
          total: 200 + attempt + (isFirstPage ? 0 : 1),
          page: isFirstPage ? 1 : 2,
          items: isFirstPage
            ? Array.from({ length: 200 }, (_, index) =>
                catalogDevice(index))
            : [catalogDevice(200)],
        }),
      });
    });

    await expect(fetchDeviceCatalog()).rejects.toThrow(
      /changed during pagination/,
    );
    // 1 次首试 + 2 次重试，每次 2 页。
    expect(get).toHaveBeenCalledTimes(6);
  });
});

describe("asset store and prototype-preserving view", () => {
  it("allows branch spaces to navigate their complete descendant device scope", async () => {
    const wrapper = mount(SpaceTree, {
      props: {
        nodes: normalizeSpaceTree(spaces),
        expandedIds: [],
        selectBranches: true,
      },
    });

    await wrapper.find("[data-node-id='park-1']").trigger("click");

    expect(wrapper.emitted("toggle")?.[0]?.[0].id).toBe("park-1");
    expect(wrapper.emitted("select")?.[0]?.[0].id).toBe("park-1");
  });

  it("loads the tree first, selects the first room, and forwards all filters", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const get = vi
      .spyOn(apiClient, "get")
      .mockResolvedValueOnce({ data: spaces })
      .mockResolvedValueOnce({ data: devicePage })
      .mockResolvedValueOnce({ data: devicePage });
    const store = useAssetsStore();

    await store.start();

    expect(store.selectedSpaceId).toBe("room-301");
    expect(store.expandedIds).toEqual([
      "park-1",
      "building-1",
      "floor-3",
    ]);
    expect(get.mock.calls[1]).toEqual([
      "/devices",
      {
        params: {
          page: 1,
          page_size: 24,
          space_id: "room-301",
        },
      },
    ]);

    await store.applyFilters({
      q: "  空调  ",
      deviceType: " 精密空调 ",
      commStatus: "0",
    });
    expect(get.mock.calls[2][1].params).toEqual({
      page: 1,
      page_size: 24,
      space_id: "room-301",
      q: "空调",
      device_type: "精密空调",
      comm_status: 0,
    });
    store.stop();
  });

  it("uses the global ready WebSocket event to refresh visible assets", async () => {
    vi.useFakeTimers();
    const pinia = createPinia();
    setActivePinia(pinia);
    vi.spyOn(apiClient, "get")
      .mockResolvedValueOnce({ data: spaces })
      .mockResolvedValue({ data: devicePage });
    const store = useAssetsStore();
    await store.start();
    const loadDevices = vi.spyOn(store, "loadDevices");

    publishRealtimeEvent({
      ch: "overview",
      type: "stats",
      data: {
        device: {
          id: "dev-offline",
          status: 1,
          t: 1_721_900_000,
        },
      },
    });
    await vi.advanceTimersByTimeAsync(300);

    expect(loadDevices).toHaveBeenCalledOnce();
    store.stop();
  });

  it("returns to the last valid page when realtime filtering shrinks the result", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAssetsStore();
    store.stopped = false;
    store.page = 2;
    vi.spyOn(apiClient, "get")
      .mockResolvedValueOnce({
        data: {
          ...devicePage,
          total: 1,
          page: 2,
          summary: {
            ...devicePage.summary,
            devices: 1,
            online: 1,
            offline: 0,
          },
          items: [],
        },
      })
      .mockResolvedValueOnce({
        data: {
          ...devicePage,
          total: 1,
          page: 1,
          summary: {
            ...devicePage.summary,
            devices: 1,
            online: 1,
            offline: 0,
          },
          items: [devicePage.items[1]],
        },
      });

    await store.loadDevices();

    expect(apiClient.get).toHaveBeenCalledTimes(2);
    expect(store.page).toBe(1);
    expect(store.devices).toHaveLength(1);
    store.stop();
  });

  it("applies a validated route communication filter before the first asset load", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAssetsStore();
    store.tree = normalizeSpaceTree(spaces);
    store.selectedSpaceId = "room-301";
    store.initialized = true;
    const statusesAtStart = [];
    vi.spyOn(store, "start").mockImplementation(async () => {
      statusesAtStart.push(store.commStatus);
    });
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        {
          path: "/topology",
          name: "topology",
          component: AssetView,
        },
      ],
    });
    await router.push({
      name: "topology",
      query: { comm_status: "0" },
    });
    await router.isReady();

    const wrapper = mount(AssetView, {
      global: { plugins: [pinia, router] },
    });
    await nextTick();

    expect(statusesAtStart).toEqual([0]);
    expect(wrapper.find("select").element.value).toBe("0");

    wrapper.unmount();
    await router.replace({
      name: "topology",
      query: { comm_status: "invalid" },
    });
    const invalidWrapper = mount(AssetView, {
      global: { plugins: [pinia, router] },
    });
    await nextTick();

    expect(statusesAtStart).toEqual([0, null]);
    expect(invalidWrapper.find("select").element.value).toBe("");

    invalidWrapper.unmount();
  });

  it("shows the selected room summary, filtered cards, and a truthful heat-map empty state", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-07-24T02:30:00Z"));
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAssetsStore();
    store.tree = normalizeSpaceTree(spaces);
    store.selectedSpaceId = "room-301";
    store.expandedIds = ["park-1", "building-1", "floor-3"];
    store.applyDevicePage(devicePage);
    store.initialized = true;
    const start = vi.spyOn(store, "start").mockResolvedValue();
    const stop = vi.spyOn(store, "stop");
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        {
          path: "/topology",
          name: "topology",
          component: AssetView,
        },
        {
          path: "/realtime",
          name: "realtime",
          component: { template: "<div />" },
        },
      ],
    });
    await router.push("/topology");
    await router.isReady();

    const wrapper = mount(AssetView, {
      global: { plugins: [pinia, router] },
    });
    await nextTick();

    expect(start).toHaveBeenCalledOnce();
    expect(wrapper.text()).toContain("空间 / 设备树");
    expect(wrapper.text()).toContain("华东园区 / 1号楼 / 3F");
    expect(wrapper.text()).toContain("机房301");
    expect(wrapper.text()).toContain("设备数量");
    expect(wrapper.text()).toContain("42");
    expect(wrapper.text()).toContain("2#精密空调");
    expect(wrapper.text()).toContain("通信中断 · 5分钟");
    expect(wrapper.find(".asset-device--offline").exists()).toBe(true);
    store.devices[0].data_stale = true;
    await nextTick();
    expect(wrapper.text()).toContain("数据过期 · 5分钟");
    expect(wrapper.text()).toContain("机房冷通道温度热力图");
    expect(wrapper.text()).toContain("暂无可定位的温度数据");
    expect(wrapper.text()).not.toContain("23.4℃");

    await wrapper
      .find("[data-device-id='dev-offline']")
      .trigger("click");
    await nextTick();
    await flushPromises();
    expect(router.currentRoute.value).toMatchObject({
      name: "realtime",
      query: { device: "dev-offline" },
    });

    wrapper.unmount();
    expect(stop).toHaveBeenCalledOnce();
  });

  it("formats outage age without inventing a duration", () => {
    const now = Date.parse("2026-07-24T02:30:00Z");
    expect(
      formatInterruptionDuration("2026-07-24T02:25:00Z", now),
    ).toBe("5分钟");
    expect(
      formatInterruptionDuration("2026-07-22T01:00:00Z", now),
    ).toBe("2天1小时");
    expect(formatInterruptionDuration(null, now)).toBe("时长未知");
  });

  it("re-applies route filters when the query changes without remounting", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAssetsStore();
    store.tree = normalizeSpaceTree(spaces);
    store.selectedSpaceId = "room-301";
    store.initialized = true;
    vi.spyOn(store, "start").mockResolvedValue();
    const loadDevices = vi
      .spyOn(store, "loadDevices")
      .mockResolvedValue();
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        {
          path: "/topology",
          name: "topology",
          component: AssetView,
        },
      ],
    });
    await router.push({ name: "topology", query: { comm_status: "0" } });
    await router.isReady();

    const wrapper = mount(AssetView, {
      global: { plugins: [pinia, router] },
    });
    await nextTick();
    expect(store.commStatus).toBe(0);

    await router.push({
      name: "topology",
      query: { q: "UPS", comm_status: "1" },
    });
    await flushPromises();
    await nextTick();

    expect(store.q).toBe("UPS");
    expect(store.commStatus).toBe(1);
    expect(wrapper.find("select").element.value).toBe("1");
    expect(wrapper.find("input[type='search']").element.value).toBe("UPS");
    expect(loadDevices).toHaveBeenCalled();

    wrapper.unmount();
  });

  it("separates silent background refreshes from user-triggered filtering", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAssetsStore();
    store.stopped = false;
    vi.spyOn(apiClient, "get").mockResolvedValue({ data: devicePage });

    const silent = store.loadDevices(undefined, { silent: true });
    expect(store.loading).toBe(true);
    expect(store.filtering).toBe(false);
    await silent;
    expect(store.loading).toBe(false);

    const user = store.applyFilters({
      q: "UPS",
      deviceType: "",
      commStatus: "",
    });
    expect(store.filtering).toBe(true);
    await user;
    expect(store.filtering).toBe(false);
    store.stop();
  });

  it("refreshes the space tree on every tenth background poll", async () => {
    vi.useFakeTimers();
    const pinia = createPinia();
    setActivePinia(pinia);
    const get = vi
      .spyOn(apiClient, "get")
      .mockImplementation((url) =>
        Promise.resolve({
          data: url === "/spaces/tree" ? spaces : devicePage,
        }),
      );
    const store = useAssetsStore();
    store.initialized = true;
    await store.start();
    get.mockClear();

    await vi.advanceTimersByTimeAsync(9 * 30_000);
    expect(get).toHaveBeenCalledTimes(9);
    expect(get.mock.calls.every(([url]) => url === "/devices")).toBe(true);

    await vi.advanceTimersByTimeAsync(30_000);
    expect(get).toHaveBeenCalledTimes(11);
    expect(
      get.mock.calls.filter(([url]) => url === "/spaces/tree"),
    ).toHaveLength(1);
    store.stop();
  });
});
