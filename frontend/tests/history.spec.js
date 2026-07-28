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

import {
  fetchAlarmHistory,
  normalizeAlarmPage,
} from "../src/api/alarms.js";
import { apiClient } from "../src/api/client.js";
import { useExportStore } from "../src/stores/exports.js";
import { useHistoryStore } from "../src/stores/history.js";
import HistoryView from "../src/views/HistoryView.vue";

const alarm = {
  guid: "history-1",
  resource_id: "point-1",
  resource_kind: "point",
  occurred: true,
  level: 2,
  event_type: 21,
  content: "旁路输出异常",
  snapshot: null,
  event_time: "2026-07-25T02:00:00Z",
  event_location: "园区/1号楼/电力室",
  event_source: "电力室/UPS-01",
  masked: false,
  silenced: false,
  storm_merged: false,
  dedup_count: 1,
  dedup_parent_guid: null,
  last_occur_at: "2026-07-25T02:00:00Z",
  recovered: true,
  recover_time: "2026-07-25T02:10:00Z",
  recover_source: "ems",
  acked: true,
  ack_by: "tong",
  ack_time: "2026-07-25T02:05:00Z",
  ack_note: "现场确认",
  manual_closed: false,
  closed_by: null,
  closed_time: null,
  closed_note: null,
  remind_count: 0,
  ems_accept_time: null,
  ems_confirm_time: null,
};

const page = {
  total: 1,
  page: 1,
  page_size: 10,
  items: [alarm],
};

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("history alarm transport contract", () => {
  it("accepts recovered history rows and forwards the complete server query", async () => {
    expect(normalizeAlarmPage(page, { active: false }).items[0].recovered).toBe(
      true,
    );
    const get = vi.spyOn(apiClient, "get").mockResolvedValueOnce({ data: page });

    await fetchAlarmHistory({
      begin: "2026-07-01T00:00:00Z",
      end: "2026-07-26T00:00:00Z",
      levels: [5, 2],
      types: [21, 2],
      recovered: true,
      acked: false,
      includeSilenced: false,
      q: " UPS-01 ",
      page: 2,
      pageSize: 10,
      sort: "level",
      order: "desc",
    });

    expect(get).toHaveBeenCalledWith("/alarms", {
      params: {
        begin: "2026-07-01T00:00:00Z",
        end: "2026-07-26T00:00:00Z",
        levels: "2,5",
        types: "2,21",
        recovered: true,
        acked: false,
        include_silenced: false,
        q: "UPS-01",
        page: 2,
        page_size: 10,
        sort: "level",
        order: "desc",
      },
    });
  });

  it("rejects invalid windows, unsupported sorting, and oversized filters", () => {
    expect(() =>
      fetchAlarmHistory({
        begin: "2026-07-26T00:00:00Z",
        end: "2026-07-25T00:00:00Z",
      }),
    ).toThrow(/window/i);
    expect(() =>
      fetchAlarmHistory({
        begin: "2026-07-01T00:00:00Z",
        end: "2026-07-26T00:00:00Z",
        sort: "status",
      }),
    ).toThrow(/sort/i);
    expect(() =>
      fetchAlarmHistory({
        begin: "2026-07-01T00:00:00Z",
        end: "2026-07-26T00:00:00Z",
        types: [32_768],
      }),
    ).toThrow(/types/i);
  });
});

describe("history state and prototype-preserving view", () => {
  it("uses Shanghai presets, resets pagination on filters, and keeps ten rows per page", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    vi.spyOn(apiClient, "get").mockResolvedValue({ data: page });
    const store = useHistoryStore();
    store.stopped = false;
    store.page = 3;

    await store.setLevels([2, 5]);
    expect(store.page).toBe(1);
    expect(store.pageSize).toBe(10);
    const window = store.rangeWindow(
      Date.parse("2026-07-26T03:00:00Z"),
    );
    expect(window).toEqual({
      begin: "2026-06-26T03:00:01.000Z",
      end: "2026-07-26T03:00:01.000Z",
    });
    expect(apiClient.get).toHaveBeenCalledWith(
      "/alarms",
      expect.objectContaining({
        params: expect.objectContaining({
          levels: "2,5",
          page_size: 10,
        }),
      }),
    );
    store.stop();
  });

  it("renders the handoff filters, history table, and live export entry", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useHistoryStore();
    const exportStore = useExportStore();
    store.stopped = false;
    store.items = [alarm];
    store.total = 1;
    store.loading = false;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/history", component: HistoryView },
        {
          path: "/downloads",
          name: "downloads",
          component: { template: "<div>downloads</div>" },
        },
      ],
    });
    await router.push("/history");
    await router.isReady();

    const wrapper = mount(HistoryView, {
      global: { plugins: [pinia, router] },
    });
    await flushPromises();

    expect(wrapper.find("[data-testid='history-time-filter']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='history-level-filter']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='history-type-filter']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='history-state-filter']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='history-table']").exists()).toBe(true);
    const query = wrapper.find("input[aria-label='搜索历史告警']");
    expect(query.attributes("placeholder")).toContain("路径");
    expect(query.attributes("placeholder")).toContain("类型");
    expect(query.attributes("placeholder")).toContain("来源");
    expect(wrapper.text()).toContain("旁路输出异常");
    expect(wrapper.text()).toContain("已恢复");
    expect(wrapper.text()).toContain("已确认");
    expect(wrapper.text()).toContain("错误数据");
    expect(wrapper.text()).toContain("停止采集");
    const exportButton = wrapper.find("[data-testid='history-export']");
    expect(exportButton.exists()).toBe(true);
    expect(exportButton.attributes("disabled")).toBeUndefined();
    expect(exportButton.attributes("title")).toContain("当前筛选");
    const createExport = vi.spyOn(exportStore, "create").mockResolvedValue({
      id: 41,
    });
    await exportButton.trigger("click");
    await flushPromises();
    expect(createExport).toHaveBeenCalledWith(
      "alarm_list",
      expect.objectContaining({
        levels: [],
        types: [],
        include_silenced: true,
        sort: "time",
        order: "desc",
      }),
    );
    expect(router.currentRoute.value.name).toBe("downloads");
  });

  it("keeps the applied history window until the custom draft is applied", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useHistoryStore();
    store.stopped = false;
    store.range = "30d";
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const apply = vi
      .spyOn(store, "applyCustomRange")
      .mockResolvedValue(true);
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/history", component: HistoryView }],
    });
    await router.push("/history");
    await router.isReady();

    const wrapper = mount(HistoryView, {
      global: { plugins: [pinia, router] },
    });
    await flushPromises();

    const customButton = wrapper
      .findAll(".history-segments button")
      .find((button) => button.text().includes("自定义"));
    await customButton.trigger("click");

    // Opening the editor must not switch the query window.
    expect(store.range).toBe("30d");
    const form = wrapper.get("form.history-custom");
    const inputs = form.findAll("input");
    await inputs[0].setValue("2026-07-20T08:00");
    await inputs[1].setValue("2026-07-25T08:00");
    expect(store.range).toBe("30d");
    await form.trigger("submit");

    expect(apply).toHaveBeenCalledWith({
      start: "2026-07-20T08:00",
      end: "2026-07-25T08:00",
    });
    wrapper.unmount();
  });

  it("clears the shared export action error when the view unmounts", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useHistoryStore();
    const exportStore = useExportStore();
    store.stopped = false;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/history", component: HistoryView }],
    });
    await router.push("/history");
    await router.isReady();

    const wrapper = mount(HistoryView, {
      global: { plugins: [pinia, router] },
    });
    await flushPromises();
    exportStore.actionError = "文件不可用或已过期";

    wrapper.unmount();

    expect(exportStore.actionError).toBe("");
  });
});
