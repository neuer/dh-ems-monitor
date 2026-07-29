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
  acknowledgeAlarms,
  closeAlarm,
  fetchActiveAlarms,
  fetchAlarmHistory,
  normalizeAlarmDetail,
  normalizeAlarmPage,
} from "../src/api/alarms.js";
import { apiClient } from "../src/api/client.js";
import { publishRealtimeEvent } from "../src/api/realtime.js";
import { useAlarmStore } from "../src/stores/alarms.js";
import { useAuthStore } from "../src/stores/auth.js";
import AlarmView from "../src/views/AlarmView.vue";

const alarm = {
  guid: "alarm-1",
  resource_id: "point-1",
  resource_kind: "point",
  occurred: true,
  level: 1,
  event_type: 2,
  content: "回风温度过高",
  snapshot: "28.6℃",
  event_time: "2026-07-26T02:00:00Z",
  event_location: "园区/1号楼/机房301",
  event_source: "1#精密空调/回风温度",
  masked: false,
  silenced: false,
  storm_merged: false,
  dedup_count: 1,
  dedup_parent_guid: null,
  last_occur_at: "2026-07-26T02:00:00Z",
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
};

const silencedAlarm = {
  ...alarm,
  guid: "alarm-2",
  level: 3,
  content: "回风温度波动",
  silenced: true,
  acked: true,
  ack_by: "tong",
  ack_time: "2026-07-26T02:02:00Z",
  ack_note: "现场复核",
};

const page = {
  total: 2,
  page: 1,
  page_size: 10,
  items: [alarm, silencedAlarm],
};

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("active alarm transport contract", () => {
  it("normalizes complete active rows and rejects lifecycle contradictions", () => {
    expect(normalizeAlarmPage(page).items[0].guid).toBe("alarm-1");
    expect(
      normalizeAlarmPage({
        total: 1,
        page: 1,
        page_size: 10,
        items: [{ ...alarm, event_type: null, content: null }],
      }).items[0].event_type,
    ).toBeNull();
    expect(() =>
      normalizeAlarmPage({
        ...page,
        items: [{ ...alarm, recovered: true }],
      }),
    ).toThrow(/active/i);
    expect(() =>
      normalizeAlarmPage({
        ...page,
        items: [{ ...alarm, level: 6 }],
      }),
    ).toThrow(/level/i);
    expect(() =>
      normalizeAlarmDetail({
        ...alarm,
        timeline: [
          {
            ts: "not-a-date",
            kind: "occur",
            detail: "告警产生",
          },
        ],
      }),
    ).toThrow(/timeline/i);
  });

  it("forwards server-side filters, sorting, pagination, and bounded ack notes", async () => {
    const get = vi.spyOn(apiClient, "get")
      .mockResolvedValueOnce({ data: page });
    const post = vi.spyOn(apiClient, "post")
      .mockResolvedValueOnce({ data: { ok: true, count: 2 } })
      .mockResolvedValueOnce({ data: { ok: true } });

    await fetchActiveAlarms({
      levels: [3, 1],
      acked: false,
      q: " 过高报警 ",
      page: 2,
      pageSize: 10,
      sort: "time",
      order: "asc",
    });
    expect(get).toHaveBeenCalledWith("/alarms/active", {
      params: {
        levels: "1,3",
        acked: false,
        q: "过高报警",
        page: 2,
        page_size: 10,
        sort: "time",
        order: "asc",
      },
    });

    await acknowledgeAlarms(["alarm-2", "alarm-1", "alarm-2"], " 已检查 ");
    expect(post).toHaveBeenCalledWith("/alarms/ack", {
      guids: ["alarm-2", "alarm-1"],
      note: "已检查",
    });
    expect(() =>
      acknowledgeAlarms(["alarm-1"], "x".repeat(4_097)),
    ).toThrow(/note/i);

    await expect(
      closeAlarm("alarm/1", " 现场确认无恢复报文 "),
    ).resolves.toEqual({ ok: true });
    expect(post).toHaveBeenLastCalledWith(
      "/alarms/alarm%2F1/close",
      { note: "现场确认无恢复报文" },
    );
    expect(() => closeAlarm("alarm-1", "x")).toThrow(/note/i);
  });

  it("accepts lowercase z timezone suffixes on history windows", async () => {
    const get = vi.spyOn(apiClient, "get")
      .mockResolvedValueOnce({ data: page });

    await expect(
      fetchAlarmHistory({
        begin: "2026-07-26T00:00:00z",
        end: "2026-07-27T00:00:00z",
      }),
    ).resolves.toBeTruthy();
    expect(get).toHaveBeenCalledWith("/alarms", {
      params: expect.objectContaining({
        begin: "2026-07-26T00:00:00z",
        end: "2026-07-27T00:00:00z",
      }),
    });
  });
});

describe("active alarm state and prototype-preserving view", () => {
  it("resets pagination and applies mobile search to rows and filter totals", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const get = vi.spyOn(apiClient, "get").mockImplementation(
      (_path, options) => Promise.resolve({
        data: options.params.page_size === 1
          ? {
              total: 1,
              page: 1,
              page_size: 1,
              items: [alarm],
            }
          : page,
      }),
    );
    const store = useAlarmStore();
    store.stopped = false;
    store.page = 3;

    await store.setQuery("  过高报警  ");

    expect(store.q).toBe("过高报警");
    expect(store.page).toBe(1);
    expect(store.pageSize).toBe(10);
    const requests = get.mock.calls.map(([, options]) => options.params);
    const listRequests = requests.filter(({ page_size }) => page_size !== 1);
    const countRequests = requests.filter(({ page_size }) => page_size === 1);
    // Exactly one page fetch; every other request is a count refresh.
    expect(listRequests).toEqual([
      expect.objectContaining({ page: 1, page_size: 10 }),
    ]);
    // 无 level/status 筛选时"全部"计数复用列表 total，不再单独请求
    expect(countRequests).toHaveLength(7);
    expect(
      countRequests.filter(
        ({ acked, levels }) => acked === undefined && levels === undefined,
      ),
    ).toHaveLength(0);
    expect(
      countRequests.filter(({ acked }) => acked === false),
    ).toHaveLength(1);
    expect(
      countRequests.filter(({ acked }) => acked === true),
    ).toHaveLength(1);
    expect(
      countRequests
        .filter(({ levels }) => levels !== undefined)
        .map(({ levels }) => levels)
        .sort(),
    ).toEqual(["1", "2", "3", "4", "5"]);
    expect(
      get.mock.calls.every(([, options]) =>
        options.params.q === "过高报警"
      ),
    ).toBe(true);
    store.stop();
  });

  it("debounces mobile search and clears without issuing a duplicate request", async () => {
    vi.useFakeTimers();
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAlarmStore();
    store.stopped = false;
    store.loading = false;
    store.items = [alarm];
    store.total = 1;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const setQuery = vi.spyOn(store, "setQuery").mockResolvedValue();
    const auth = useAuthStore();
    auth.user = {
      username: "viewer1",
      display_name: "值班员",
      role: "viewer",
    };
    const wrapper = mount(AlarmView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    const input = wrapper.find("[data-testid='alarm-mobile-search']");

    await input.setValue("过高报警");
    await vi.advanceTimersByTimeAsync(299);
    expect(setQuery).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(setQuery).toHaveBeenCalledOnce();
    expect(setQuery).toHaveBeenLastCalledWith("过高报警");

    await input.setValue("故障");
    await wrapper.find("[aria-label='清空告警搜索']").trigger("click");
    expect(setQuery).toHaveBeenCalledTimes(2);
    expect(setQuery).toHaveBeenLastCalledWith("");
    await vi.advanceTimersByTimeAsync(300);
    expect(setQuery).toHaveBeenCalledTimes(2);
  });

  it("uses server totals for filters and reconciles alarm WebSocket updates", async () => {
    vi.useFakeTimers();
    const pinia = createPinia();
    setActivePinia(pinia);
    const get = vi.spyOn(apiClient, "get")
      .mockImplementation((_path, options) => {
        const params = options?.params || {};
        if (params.page_size === 1) {
          const total = params.acked === false
            ? 1
            : params.acked === true
              ? 1
              : params.levels
                ? Number(params.levels)
                : 2;
          return Promise.resolve({
            data: {
              total,
              page: 1,
              page_size: 1,
              items: total ? [alarm] : [],
            },
          });
        }
        return Promise.resolve({ data: page });
      });
    const store = useAlarmStore();

    await store.start();
    expect(store.total).toBe(2);
    expect(store.counts.status).toEqual({
      all: 2,
      unacked: 1,
      acked: 1,
    });
    expect(store.counts.level).toEqual({
      1: 1,
      2: 2,
      3: 3,
      4: 4,
      5: 5,
    });

    publishRealtimeEvent({
      ch: "alarms",
      type: "update",
      data: { ...alarm, acked: true },
    });
    await vi.advanceTimersByTimeAsync(300);
    // start 与 WS 对账各触发一轮刷新；无 level/status 筛选时"全部"
    // 计数复用列表 total，每轮恰为 1 列表请求 + 7 计数请求
    const requests = get.mock.calls.map(([, options]) => options.params);
    const listRequests = requests.filter(({ page_size }) => page_size !== 1);
    const countRequests = requests.filter(({ page_size }) => page_size === 1);
    expect(listRequests).toHaveLength(2);
    expect(countRequests).toHaveLength(14);
    expect(
      countRequests.filter(
        ({ acked, levels }) => acked === undefined && levels === undefined,
      ),
    ).toHaveLength(0);
    expect(
      countRequests.filter(({ acked }) => acked === false),
    ).toHaveLength(2);
    expect(
      countRequests.filter(({ acked }) => acked === true),
    ).toHaveLength(2);
    expect(
      countRequests
        .filter(({ levels }) => levels !== undefined)
        .map(({ levels }) => levels)
        .sort(),
    ).toEqual(["1", "1", "2", "2", "3", "3", "4", "4", "5", "5"]);
    store.stop();
  });

  it("does not report a committed acknowledgement as failed when detail refresh fails", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAlarmStore();
    store.stopped = false;
    store.selectedGuid = "alarm-1";
    vi.spyOn(apiClient, "post").mockResolvedValueOnce({
      data: { ok: true, count: 1 },
    });
    vi.spyOn(apiClient, "get").mockImplementation((path) => {
      if (path === "/alarms/alarm-1") {
        return Promise.reject(new Error("detail unavailable"));
      }
      return Promise.resolve({ data: page });
    });

    await expect(
      store.acknowledge(["alarm-1"], "已检查"),
    ).resolves.toBe(1);
    expect(store.actionError).toContain("确认已提交");
    store.stop();
  });

  it("does not report a committed close as failed when list refresh fails", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAlarmStore();
    store.stopped = false;
    store.selectedGuid = "alarm-1";
    store.detail = { ...alarm, timeline: [] };
    vi.spyOn(apiClient, "post").mockResolvedValueOnce({
      data: { ok: true },
    });
    vi.spyOn(apiClient, "get").mockRejectedValue(
      new Error("list unavailable"),
    );

    await expect(
      store.close("alarm-1", "现场确认无恢复报文"),
    ).resolves.toEqual({ ok: true });
    expect(store.actionError).toContain("关闭已提交");
    expect(store.selectedGuid).toBeNull();
    store.stop();
  });

  it("keeps the list usable and degrades counts when count requests fail", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    vi.spyOn(apiClient, "get").mockImplementation((_path, options) => {
      if (options?.params?.page_size === 1) {
        return Promise.reject(new Error("counts unavailable"));
      }
      return Promise.resolve({ data: page });
    });
    const store = useAlarmStore();
    store.stopped = false;

    await store.load();

    expect(store.items).toHaveLength(2);
    expect(store.total).toBe(2);
    expect(store.error).toBe("");
    expect(store.countsError).toContain("计数");
    store.stop();
  });

  it("refreshes the open detail when a realtime event hits the selected alarm", async () => {
    vi.useFakeTimers();
    const pinia = createPinia();
    setActivePinia(pinia);
    const detail = { ...alarm, timeline: [] };
    const get = vi.spyOn(apiClient, "get").mockImplementation(
      (path, options) => {
        if (path === "/alarms/alarm-1") {
          return Promise.resolve({ data: detail });
        }
        if (options?.params?.page_size === 1) {
          return Promise.resolve({
            data: { total: 1, page: 1, page_size: 1, items: [alarm] },
          });
        }
        return Promise.resolve({ data: page });
      },
    );
    const store = useAlarmStore();
    await store.start();
    store.selectedGuid = "alarm-1";
    store.detail = detail;

    publishRealtimeEvent({
      ch: "alarms",
      type: "update",
      data: { ...alarm, dedup_count: 2 },
    });
    await vi.advanceTimersByTimeAsync(300);
    expect(get).toHaveBeenCalledWith("/alarms/alarm-1");

    get.mockClear();
    publishRealtimeEvent({
      ch: "alarms",
      type: "update",
      data: { ...silencedAlarm },
    });
    await vi.advanceTimersByTimeAsync(300);
    expect(get).not.toHaveBeenCalledWith("/alarms/alarm-2");
    store.stop();
  });

  it("preserves the desktop alarm hierarchy and hides local actions from viewers", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAlarmStore();
    store.stopped = false;
    store.loading = false;
    store.items = [alarm, silencedAlarm];
    store.total = 2;
    store.counts = {
      status: { all: 2, unacked: 1, acked: 1 },
      level: { 1: 1, 2: 0, 3: 1, 4: 0, 5: 0 },
    };
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const auth = useAuthStore();
    auth.user = {
      username: "viewer1",
      display_name: "值班员",
      role: "viewer",
    };

    const wrapper = mount(AlarmView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    expect(wrapper.find("[data-testid='alarm-level-filters']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='alarm-status-filters']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='alarm-table']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='alarm-detail']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='alarm-batch-ack']").exists()).toBe(false);
    expect(wrapper.find("[data-testid='alarm-row-actions']").exists()).toBe(false);
    expect(wrapper.find("[data-alarm-guid='alarm-2']").classes()).toContain(
      "alarm-row--silenced",
    );
  });

  it("supports admin selection, acknowledgement, and real quick silence", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAlarmStore();
    store.stopped = false;
    store.loading = false;
    store.items = [alarm, silencedAlarm];
    store.total = 2;
    store.counts = {
      status: { all: 2, unacked: 1, acked: 1 },
      level: { 1: 1, 2: 0, 3: 1, 4: 0, 5: 0 },
    };
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    vi.spyOn(store, "acknowledge").mockResolvedValue(1);
    vi.spyOn(store, "quickSilence").mockResolvedValue({
      rule: {},
      affected_alarm_count: 1,
    });
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };

    const wrapper = mount(AlarmView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    expect(wrapper.find("[data-testid='alarm-batch-ack']").attributes("disabled")).toBeDefined();
    const checkboxes = wrapper.findAll("input[type='checkbox']");
    await checkboxes[1].setValue(true);
    expect(wrapper.find("[data-testid='alarm-batch-ack']").attributes("disabled")).toBeUndefined();

    await wrapper.find("[data-testid='alarm-row-actions']").trigger("click");
    expect(wrapper.text()).toContain("确认告警");
    expect(wrapper.text()).toContain("快速静默");
    const quick = wrapper.find("[data-testid='quick-silence']");
    expect(quick.attributes("disabled")).toBeUndefined();
    await quick.trigger("click");
    expect(wrapper.text()).toContain("30 分钟");
    expect(wrapper.text()).toContain("2 小时");
    expect(wrapper.text()).toContain("8 小时");
    expect(wrapper.text()).toContain("24 小时");
    expect(wrapper.text()).toContain("必填原因");
  });

  it("renders the full-screen mobile alarm sheet with only local audited actions", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAlarmStore();
    store.stopped = false;
    store.loading = false;
    store.items = [alarm];
    store.total = 1;
    store.selectedGuid = alarm.guid;
    store.detail = {
      ...alarm,
      timeline: [
        {
          ts: alarm.event_time,
          kind: "occur",
          detail: "告警产生",
        },
      ],
    };
    store.counts = {
      status: { all: 1, unacked: 1, acked: 0 },
      level: { 1: 1, 2: 0, 3: 0, 4: 0, 5: 0 },
    };
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };

    const wrapper = mount(AlarmView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    const search = wrapper.find("[data-testid='alarm-mobile-search']");
    expect(search.exists()).toBe(true);
    expect(search.attributes("placeholder")).toContain("设备");
    expect(search.attributes("placeholder")).toContain("类型");
    const sheet = wrapper.find("[data-testid='alarm-mobile-sheet']");
    expect(sheet.exists()).toBe(true);
    expect(sheet.attributes("data-edge-swipe")).toBe("46:92");
    expect(sheet.text()).toContain("ALARM DETAIL");
    expect(sheet.text()).toContain("平台确认");
    expect(sheet.text()).toContain("人工关闭");
    expect(sheet.text()).toContain("快速静默");
    expect(sheet.text()).not.toContain("EMS 受理");
    expect(sheet.text()).not.toContain("EMS 确认");
    expect(sheet.text()).not.toContain("控制量");

    const clearSelection = vi.spyOn(store, "clearSelection");
    vi.spyOn(
      sheet.element,
      "getBoundingClientRect",
    ).mockReturnValue({ left: 0 });
    await sheet.trigger("touchstart", {
      touches: [{ clientX: 20, clientY: 300 }],
    });
    await sheet.trigger("touchmove", {
      touches: [{ clientX: 130, clientY: 304 }],
    });
    await sheet.trigger("touchend");
    expect(clearSelection).toHaveBeenCalledOnce();
  });

  it("keeps the mobile detail sheet read-only for viewers", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAlarmStore();
    store.stopped = false;
    store.loading = false;
    store.items = [alarm];
    store.total = 1;
    store.selectedGuid = alarm.guid;
    store.detail = { ...alarm, timeline: [] };
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const auth = useAuthStore();
    auth.user = {
      username: "viewer1",
      display_name: "值班员",
      role: "viewer",
    };

    const wrapper = mount(AlarmView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    const sheet = wrapper.find("[data-testid='alarm-mobile-sheet']");
    expect(sheet.exists()).toBe(true);
    expect(sheet.find(".alarm-mobile-sheet__actions").exists()).toBe(false);
    expect(sheet.text()).not.toContain("平台确认");
    expect(sheet.text()).not.toContain("人工关闭");
    expect(sheet.text()).not.toContain("快速静默");
  });

  it("consumes overview deep links: guid selects the alarm, level maps to the filter", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAlarmStore();
    store.stopped = false;
    store.loading = false;
    store.items = [alarm, silencedAlarm];
    store.total = 2;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const selectAlarm = vi.spyOn(store, "selectAlarm").mockResolvedValue();
    const setLevel = vi.spyOn(store, "setLevel").mockResolvedValue();
    const auth = useAuthStore();
    auth.user = {
      username: "viewer1",
      display_name: "值班员",
      role: "viewer",
    };
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: "/alarms", name: "alarms", component: AlarmView }],
    });
    await router.push("/alarms?guid=alarm-2");
    await router.isReady();

    const wrapper = mount(AlarmView, {
      global: {
        plugins: [pinia, router],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    expect(selectAlarm).toHaveBeenCalledWith("alarm-2");
    expect(setLevel).not.toHaveBeenCalled();

    await router.push("/alarms?level=3");
    await flushPromises();
    expect(setLevel).toHaveBeenCalledTimes(1);
    expect(setLevel).toHaveBeenLastCalledWith(3);

    // 非法 level 忽略，不触发额外筛选请求
    await router.push("/alarms?level=9");
    await flushPromises();
    expect(setLevel).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("shows acknowledgement failures inside the ack modal", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useAlarmStore();
    store.stopped = false;
    store.loading = false;
    store.items = [alarm];
    store.total = 1;
    store.counts = {
      status: { all: 1, unacked: 1, acked: 0 },
      level: { 1: 1, 2: 0, 3: 0, 4: 0, 5: 0 },
    };
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    vi.spyOn(store, "acknowledge").mockImplementation(() => {
      store.actionError = "确认失败，请刷新后重试";
      return Promise.reject(new Error("ack failed"));
    });
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };

    const wrapper = mount(AlarmView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    await wrapper.find("[data-testid='alarm-row-actions']").trigger("click");
    const ackItem = wrapper
      .findAll(".alarm-actions__menu button")
      .find((button) => button.text().includes("确认告警"));
    await ackItem.trigger("click");
    const confirm = wrapper
      .findAll("button")
      .find((button) => button.text() === "确认");
    await confirm.trigger("click");
    await flushPromises();

    const alert = wrapper.find(".quick-silence-error[role='alert']");
    expect(alert.exists()).toBe(true);
    expect(alert.text()).toContain("确认失败");
    // 弹窗保持打开，错误展示在弹窗内
    expect(wrapper.text()).toContain("确认告警");
    wrapper.unmount();
  });
});
