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

import { useAuthStore } from "../src/stores/auth.js";
import { useSystemStore } from "../src/stores/system.js";
import AuditLogView from "../src/views/AuditLogView.vue";

const row = {
  id: 41,
  created_at: "2026-07-26T04:00:00Z",
  username: "tong",
  client_ip: "10.0.0.8",
  action: "login",
  object_type: null,
  object_id: null,
  before: null,
  after: null,
};

function prepare() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useSystemStore();
  store.audit = { page: 1, page_size: 20, total: 1, items: [row] };
  const loadAudit = vi.spyOn(store, "loadAudit").mockResolvedValue();
  const auth = useAuthStore();
  auth.user = {
    username: "tong",
    display_name: "管理员",
    role: "admin",
  };
  return { pinia, store, loadAudit };
}

function mountView(pinia) {
  return mount(AuditLogView, {
    global: { plugins: [pinia] },
  });
}

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("audit log view", () => {
  it("re-queries with the reset default filters on every visit", async () => {
    const { pinia, store, loadAudit } = prepare();
    // 模拟重访：store 里已有上次查询完成的数据，但视图 filters 已重置
    store.auditLoaded = true;

    mountView(pinia);
    await flushPromises();

    expect(loadAudit).toHaveBeenCalledOnce();
    expect(loadAudit).toHaveBeenCalledWith({
      username: "",
      action: "",
      begin: expect.any(String),
      end: expect.any(String),
      page: 1,
      pageSize: 20,
    });
  });

  it("converts Shanghai wall-clock filters to UTC ISO instants", async () => {
    const { pinia, loadAudit } = prepare();

    const wrapper = mountView(pinia);
    await flushPromises();

    const inputs = wrapper.findAll("input[type='datetime-local']");
    await inputs[0].setValue("2026-07-01T00:00");
    await inputs[1].setValue("2026-07-02T00:00");
    const query = wrapper.findAll("button").find(
      (button) => button.text() === "查询",
    );
    await query.trigger("click");
    await flushPromises();

    // 上海墙钟 2026-07-01 00:00 / 2026-07-02 00:00 → UTC 前一日的 16:00
    expect(loadAudit).toHaveBeenLastCalledWith({
      username: "",
      action: "",
      begin: "2026-06-30T16:00:00.000Z",
      end: "2026-07-01T16:00:00.000Z",
      page: 1,
      pageSize: 20,
    });
  });

  it("rejects an inverted window with a specific error", async () => {
    const { pinia, store, loadAudit } = prepare();

    const wrapper = mountView(pinia);
    await flushPromises();
    loadAudit.mockClear();

    const inputs = wrapper.findAll("input[type='datetime-local']");
    await inputs[0].setValue("2026-07-02T00:00");
    await inputs[1].setValue("2026-07-01T00:00");
    const query = wrapper.findAll("button").find(
      (button) => button.text() === "查询",
    );
    await query.trigger("click");
    await flushPromises();

    expect(loadAudit).not.toHaveBeenCalled();
    expect(store.auditError).toContain("结束晚于开始");
  });

  it("renders action labels from the same map as the filter options", async () => {
    const { pinia, store } = prepare();
    store.audit.items = [
      row,
      { ...row, id: 42, action: "custom_future_op" },
    ];

    const wrapper = mountView(pinia);
    await flushPromises();

    // ACTIONS 去重后：行内 actionName 与筛选下拉共用同一份映射
    const option = wrapper.find("select option[value='login']");
    const firstRowBadge = wrapper.find("[data-audit-row] .audit-table__row b");
    expect(option.text()).toBe("登录");
    expect(firstRowBadge.text()).toBe(option.text());
    // 未收录的 action 原样兜底展示
    expect(wrapper.text()).toContain("custom_future_op");
  });

  it("shows a loading placeholder instead of an empty state on first load", async () => {
    const { pinia, store } = prepare();
    store.audit = { page: 1, page_size: 20, total: 0, items: [] };
    store.auditLoading = true;

    const wrapper = mountView(pinia);
    await flushPromises();

    expect(wrapper.text()).toContain("正在加载审计记录…");
    expect(wrapper.text()).not.toContain("暂无审计记录");
  });

  it("keeps viewers out entirely", async () => {
    const { pinia, loadAudit } = prepare();
    const auth = useAuthStore();
    auth.user = {
      username: "viewer1",
      display_name: "查看者",
      role: "viewer",
    };

    const wrapper = mountView(pinia);
    await flushPromises();

    expect(wrapper.text()).toContain("仅管理员可访问审计日志");
    expect(loadAudit).not.toHaveBeenCalled();
  });
});
