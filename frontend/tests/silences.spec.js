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

import { apiClient } from "../src/api/client.js";
import {
  createSilenceRule,
  fetchSilenceRules,
  quickSilence,
} from "../src/api/silences.js";
import { useAuthStore } from "../src/stores/auth.js";
import { useSilenceStore } from "../src/stores/silences.js";
import SilenceView from "../src/views/SilenceView.vue";

const rule = {
  id: 7,
  scope_type: "point",
  scope_id: "point-1",
  scope_name: "1#UPS / 输出负载率",
  include_children: false,
  window_type: "once",
  once_start: "2026-07-26T04:00:00Z",
  once_end: "2026-07-26T06:00:00Z",
  daily_start: null,
  daily_end: null,
  weekdays: null,
  levels: [1, 2],
  reason: "计划检修",
  quick: true,
  enabled: true,
  active_now: true,
  created_by: "tong",
  created_at: "2026-07-26T04:00:00Z",
  updated_by: "tong",
  updated_at: "2026-07-26T04:00:00Z",
};

const draft = {
  scope_type: "point",
  scope_id: "point-1",
  include_children: false,
  window_type: "once",
  once_start: "2026-07-26T04:00:00Z",
  once_end: "2026-07-26T06:00:00Z",
  daily_start: null,
  daily_end: null,
  weekdays: null,
  levels: [2, 1],
  reason: " 计划检修 ",
  enabled: true,
};

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("silence transport contract", () => {
  it("normalizes list rows and sends bounded rule definitions", async () => {
    const get = vi.spyOn(apiClient, "get")
      .mockResolvedValueOnce({ data: [rule] });
    const post = vi.spyOn(apiClient, "post")
      .mockResolvedValueOnce({ data: rule });

    const rules = await fetchSilenceRules("all");
    expect(rules[0].active_now).toBe(true);
    expect(get).toHaveBeenCalledWith("/silences", {
      params: { state: "all" },
    });

    await createSilenceRule(draft);
    expect(post).toHaveBeenCalledWith("/silences", {
      ...draft,
      levels: [1, 2],
      reason: "计划检修",
    });
  });

  it("accepts only quick-silence presets and a required reason", async () => {
    const post = vi.spyOn(apiClient, "post").mockResolvedValueOnce({
      data: { rule, affected_alarm_count: 1 },
    });

    const result = await quickSilence({
      pointId: "point-1",
      durationMin: 120,
      reason: " UPS 检修 ",
    });
    expect(result.affected_alarm_count).toBe(1);
    expect(post).toHaveBeenCalledWith("/silences/quick", {
      point_id: "point-1",
      duration_min: 120,
      reason: "UPS 检修",
    });
    expect(() =>
      quickSilence({
        pointId: "point-1",
        durationMin: 60,
        reason: "错误档位",
      }),
    ).toThrow(/duration/i);
    expect(() =>
      quickSilence({
        pointId: "point-1",
        durationMin: 120,
        reason: " ",
      }),
    ).toThrow(/reason/i);
  });
});

describe("silence rules state and same-language view", () => {
  it("does not report a committed rule creation as failed when refresh fails", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useSilenceStore();
    store.stopped = false;
    vi.spyOn(apiClient, "post").mockResolvedValueOnce({ data: rule });
    vi.spyOn(apiClient, "get").mockRejectedValueOnce(
      new Error("snapshot unavailable"),
    );

    await expect(store.save(draft)).resolves.toEqual(rule);
    expect(store.actionError).toContain("规则已保存");
    expect(store.mutating).toBe(false);
  });

  it("loads state filters and keeps viewers read-only", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useSilenceStore();
    store.rules = [rule];
    store.loading = false;
    store.initialized = true;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const auth = useAuthStore();
    auth.user = {
      username: "viewer1",
      display_name: "查看者",
      role: "viewer",
    };

    const wrapper = mount(SilenceView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    expect(wrapper.find("[data-testid='silence-state-filters']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='silence-table']").exists()).toBe(true);
    expect(wrapper.text()).toContain("1#UPS / 输出负载率");
    expect(wrapper.text()).toContain("计划检修");
    expect(wrapper.text()).toContain("快速静默");
    expect(wrapper.find("[data-testid='silence-create']").exists()).toBe(false);
    expect(wrapper.find("[data-testid='silence-row-actions']").exists()).toBe(false);
  });

  it("shows admin CRUD controls and all three schedule shapes", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useSilenceStore();
    store.rules = [rule];
    store.loading = false;
    store.initialized = true;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    vi.spyOn(store, "searchScopes").mockResolvedValue();
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };

    const wrapper = mount(SilenceView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    await wrapper.find("[data-testid='silence-create']").trigger("click");
    expect(wrapper.find("[data-testid='silence-editor']").exists()).toBe(true);
    expect(wrapper.text()).toContain("一次性");
    expect(wrapper.text()).toContain("每日");
    expect(wrapper.text()).toContain("每周");
    expect(wrapper.text()).toContain("允许跨零点");
    expect(wrapper.text()).toContain("必填原因");
    expect(wrapper.find("[data-testid='silence-row-actions']").exists()).toBe(true);
  });
});
