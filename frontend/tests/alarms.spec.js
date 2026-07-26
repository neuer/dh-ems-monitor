import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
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
  fetchActiveAlarms,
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
      .mockResolvedValueOnce({ data: { ok: true, count: 2 } });

    await fetchActiveAlarms({
      levels: [3, 1],
      acked: false,
      page: 2,
      pageSize: 10,
      sort: "time",
      order: "asc",
    });
    expect(get).toHaveBeenCalledWith("/alarms/active", {
      params: {
        levels: "1,3",
        acked: false,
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
  });
});

describe("active alarm state and prototype-preserving view", () => {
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
    expect(get.mock.calls.length).toBeGreaterThan(8);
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
});
