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

  async function mountAdminEditor(pinia, store) {
    store.rules = [rule];
    store.loading = false;
    store.initialized = true;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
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
    const edit = wrapper.findAll("button").find(
      (button) => button.text() === "编辑",
    );
    await edit.trigger("click");
    return wrapper;
  }

  it("opens the editor with stored once-window times when editing a rule", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useSilenceStore();

    const wrapper = await mountAdminEditor(pinia, store);

    const editor = wrapper.find("[data-testid='silence-editor']");
    expect(editor.exists()).toBe(true);
    const inputs = editor.findAll("input[type='datetime-local']");
    expect(inputs).toHaveLength(2);
    // 04:00Z / 06:00Z 按 Asia/Shanghai 填入编辑器
    expect(inputs[0].element.value).toBe("2026-07-26T12:00");
    expect(inputs[1].element.value).toBe("2026-07-26T14:00");
  });

  it("rejects an inverted once window before calling the API", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useSilenceStore();
    const save = vi.spyOn(store, "save");

    const wrapper = await mountAdminEditor(pinia, store);
    const editor = wrapper.find("[data-testid='silence-editor']");
    const inputs = editor.findAll("input[type='datetime-local']");
    await inputs[1].setValue("2026-07-26T10:00");
    const submit = wrapper.findAll("button").find(
      (button) => button.text().includes("保存规则"),
    );
    await submit.trigger("click");
    await flushPromises();

    expect(save).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain("结束时间必须晚于开始时间");
  });

  it("shows the refresh failure instead of a success message after saving", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useSilenceStore();
    vi.spyOn(store, "save").mockImplementation(async () => {
      store.actionError = "规则已保存，列表刷新失败，请稍后重试";
      return rule;
    });

    const wrapper = await mountAdminEditor(pinia, store);
    const submit = wrapper.findAll("button").find(
      (button) => button.text().includes("保存规则"),
    );
    await submit.trigger("click");
    await flushPromises();

    expect(wrapper.text()).toContain("规则已保存，列表刷新失败，请稍后重试");
    expect(wrapper.text()).not.toContain("已更新静默规则 #7");
    // 部分失败按警示而非成功样式展示
    expect(wrapper.find(".silence-feedback--warning").exists()).toBe(true);
  });

  it("surfaces scope search failures inside the editor modal", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useSilenceStore();
    store.rules = [rule];
    store.loading = false;
    store.initialized = true;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    // 对象搜索失败：store 清空选项并写 actionError（页面反馈条被弹窗遮住）
    vi.spyOn(store, "searchScopes").mockImplementation(async () => {
      store.scopeOptions = [];
      store.actionError = "对象搜索暂时不可用";
    });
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
    await flushPromises();

    const editor = wrapper.find("[data-testid='silence-editor']");
    expect(editor.exists()).toBe(true);
    expect(editor.text()).toContain("对象搜索暂时不可用");
  });

  it("prioritizes a fresh actionError over stale success feedback", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useSilenceStore();
    vi.spyOn(store, "save").mockResolvedValue(rule);

    const wrapper = await mountAdminEditor(pinia, store);
    const submit = wrapper.findAll("button").find(
      (button) => button.text().includes("保存规则"),
    );
    await submit.trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("已更新静默规则 #7");

    // 随后的删除失败必须盖掉旧的成功文案，而不是被其遮蔽
    vi.spyOn(store, "remove").mockImplementation(async () => {
      store.actionError = "删除静默规则失败";
      throw new Error("删除静默规则失败");
    });
    const remove = wrapper.findAll("button").find(
      (button) => button.text() === "删除",
    );
    await remove.trigger("click");
    await flushPromises();
    // 原生 confirm 已改为 UiModal 确认弹层：确认前不得触发删除
    expect(store.remove).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain("删除后该规则立即退出通知降噪");
    await wrapper
      .find("[data-testid='silence-remove-confirm']")
      .trigger("click");
    await flushPromises();

    const feedback = wrapper.find(".silence-feedback");
    expect(feedback.text()).toContain("删除静默规则失败");
    expect(feedback.text()).not.toContain("已更新静默规则 #7");
    expect(feedback.classes()).toContain("silence-feedback--error");
  });
});
