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
  createWebhook,
  fetchWebhookDeliveries,
  fetchWebhooks,
  updateWebhook,
} from "../src/api/webhooks.js";
import { useAuthStore } from "../src/stores/auth.js";
import { useWebhookStore } from "../src/stores/webhooks.js";
import WebhookView from "../src/views/WebhookView.vue";

const endpoint = {
  id: 3,
  name: "运维工单系统",
  url: "https://intranet.example.com/dcm-webhook",
  secret_configured: true,
  enabled: true,
  level_filter: [1, 2, 3, 4, 5],
  event_filter: ["occur", "recover", "ack"],
  fail_count: 0,
  disabled_note: null,
  created_at: "2026-07-26T04:00:00Z",
  updated_at: "2026-07-26T04:00:00Z",
};

const delivery = {
  id: 11,
  endpoint_id: 3,
  alarm_guid: null,
  event: "test",
  status: "sent",
  attempt: 1,
  next_attempt_at: null,
  http_code: 200,
  cost_ms: 38,
  error: null,
  created_at: "2026-07-26T04:00:00Z",
  updated_at: "2026-07-26T04:00:00Z",
};

const createDraft = {
  name: " 运维工单系统 ",
  url: "https://intranet.example.com/dcm-webhook",
  secret: "0123456789abcdef",
  enabled: true,
  level_filter: [2, 1],
  event_filter: ["ack", "occur"],
};

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("webhook transport contract", () => {
  it("normalizes endpoints and sends bounded create payload", async () => {
    const get = vi.spyOn(apiClient, "get")
      .mockResolvedValueOnce({ data: [endpoint] });
    const post = vi.spyOn(apiClient, "post")
      .mockResolvedValueOnce({ data: endpoint });

    const endpoints = await fetchWebhooks();
    expect(endpoints[0].fail_count).toBe(0);
    expect(get).toHaveBeenCalledWith("/webhooks");

    await createWebhook(createDraft);
    expect(post).toHaveBeenCalledWith("/webhooks", {
      name: "运维工单系统",
      url: "https://intranet.example.com/dcm-webhook",
      secret: "0123456789abcdef",
      enabled: true,
      level_filter: [1, 2],
      event_filter: ["ack", "occur"],
    });
  });

  it("sends null secret on update to keep the existing one", async () => {
    const put = vi.spyOn(apiClient, "put")
      .mockResolvedValueOnce({ data: endpoint });

    await updateWebhook(3, {
      name: endpoint.name,
      url: endpoint.url,
      secret: "",
      enabled: false,
      level_filter: endpoint.level_filter,
      event_filter: endpoint.event_filter,
    });
    expect(put).toHaveBeenCalledWith("/webhooks/3", {
      name: endpoint.name,
      url: endpoint.url,
      secret: null,
      enabled: false,
      level_filter: [1, 2, 3, 4, 5],
      event_filter: ["occur", "recover", "ack"],
    });
  });

  it("rejects malformed endpoints, filters and URLs", async () => {
    expect(() => createWebhook({ ...createDraft, url: "ftp://x" })).toThrow(
      /url/i,
    );
    expect(() => createWebhook({ ...createDraft, secret: "short" })).toThrow(
      /secret/i,
    );
    expect(() =>
      createWebhook({ ...createDraft, level_filter: [] }),
    ).toThrow(/level_filter/i);
    expect(() =>
      createWebhook({ ...createDraft, event_filter: ["occur", "occur"] }),
    ).toThrow(/event_filter/i);

    vi.spyOn(apiClient, "get").mockResolvedValueOnce({
      data: [{ ...endpoint, secret_configured: false }],
    });
    await expect(fetchWebhooks()).rejects.toThrow(/secret_configured/i);
  });

  it("accepts lowercase-z timestamps and paginates deliveries", async () => {
    const get = vi.spyOn(apiClient, "get").mockResolvedValueOnce({
      data: {
        total: 1,
        page: 1,
        page_size: 10,
        items: [
          {
            ...delivery,
            created_at: "2026-07-26T04:00:00z",
            updated_at: "2026-07-26T04:00:00z",
          },
        ],
      },
    });

    const page = await fetchWebhookDeliveries({ endpointId: 3, page: 1 });
    expect(page.items[0].status).toBe("sent");
    expect(get).toHaveBeenCalledWith("/webhooks/3/deliveries", {
      params: { page: 1, page_size: 10 },
    });
  });
});

describe("webhook store", () => {
  it("keeps actionError when save succeeds but refresh fails", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useWebhookStore();
    vi.spyOn(apiClient, "post").mockResolvedValueOnce({ data: endpoint });
    vi.spyOn(apiClient, "get").mockRejectedValueOnce(
      new Error("snapshot unavailable"),
    );

    const result = await store.save(createDraft);
    // 归一化结果不含 writeOnly 的 secret_configured
    expect(result).toMatchObject({ id: 3, name: "运维工单系统", enabled: true });
    expect(result.secret_configured).toBeUndefined();
    expect(store.actionError).toContain("端点已保存");
    expect(store.mutating).toBe(false);
  });

  it("surfaces validation detail from the api layer", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useWebhookStore();

    await expect(
      store.save({ ...createDraft, secret: "short" }),
    ).rejects.toThrow(/secret/i);
    expect(store.actionError).toContain("创建 Webhook 端点失败");
    expect(store.actionError).toContain("secret");
  });

  it("toggles an endpoint without resending the secret", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useWebhookStore();
    const put = vi.spyOn(apiClient, "put")
      .mockResolvedValueOnce({ data: { ...endpoint, enabled: false } });
    vi.spyOn(apiClient, "get").mockResolvedValueOnce({ data: [endpoint] });

    await store.toggle(endpoint);
    expect(put.mock.calls[0][1].secret).toBe(null);
    expect(put.mock.calls[0][1].enabled).toBe(false);
  });

  it("loads deliveries with race protection", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useWebhookStore();
    const first = vi.spyOn(apiClient, "get")
      .mockResolvedValueOnce({
        data: { total: 1, page: 1, page_size: 10, items: [delivery] },
      })
      .mockResolvedValueOnce({
        data: { total: 0, page: 2, page_size: 10, items: [] },
      });

    await store.openDeliveries(3);
    expect(store.deliveries).toHaveLength(1);
    await store.setDeliveriesPage(2);
    expect(store.deliveries).toHaveLength(0);
    expect(first).toHaveBeenLastCalledWith("/webhooks/3/deliveries", {
      params: { page: 2, page_size: 10 },
    });
    store.closeDeliveries();
    expect(store.deliveriesEndpointId).toBe(null);
  });
});

describe("webhook view", () => {
  function prepareStore() {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useWebhookStore();
    store.endpoints = [endpoint];
    store.loading = false;
    store.initialized = true;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    return { pinia, store };
  }

  it("keeps viewers out entirely", async () => {
    const { pinia } = prepareStore();
    const auth = useAuthStore();
    auth.user = {
      username: "viewer1",
      display_name: "查看者",
      role: "viewer",
    };

    const wrapper = mount(WebhookView, {
      global: { plugins: [pinia], stubs: { Teleport: true } },
    });
    await flushPromises();

    expect(wrapper.text()).toContain("仅管理员可访问 Webhook 管理");
    expect(wrapper.find("[data-testid='webhook-table']").exists()).toBe(false);
    expect(wrapper.find("[data-testid='webhook-create']").exists()).toBe(false);
  });

  it("renders the endpoint list and editor for admins", async () => {
    const { pinia } = prepareStore();
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };

    const wrapper = mount(WebhookView, {
      global: { plugins: [pinia], stubs: { Teleport: true } },
    });
    await flushPromises();

    expect(wrapper.text()).toContain("运维工单系统");
    expect(wrapper.text()).toContain("https://intranet.example.com/dcm-webhook");
    expect(wrapper.text()).toContain("全部级别");
    expect(wrapper.text()).toContain("0 / 20");
    expect(wrapper.find("[data-testid='webhook-row-actions']").exists()).toBe(true);

    await wrapper.find("[data-testid='webhook-create']").trigger("click");
    expect(wrapper.find("[data-testid='webhook-editor']").exists()).toBe(true);
    expect(wrapper.text()).toContain("HMAC 密钥");
    expect(wrapper.text()).toContain("投递事件");
  });

  it("blocks invalid editor input with a specific message", async () => {
    const { pinia } = prepareStore();
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };

    const wrapper = mount(WebhookView, {
      global: { plugins: [pinia], stubs: { Teleport: true } },
    });
    await flushPromises();
    await wrapper.find("[data-testid='webhook-create']").trigger("click");

    await wrapper.find(".webhook-editor").trigger("submit");
    expect(wrapper.text()).toContain("请填写端点名称");

    await wrapper.find("input[type='text']").setValue("新端点");
    await wrapper.find("input[type='password']").setValue("short");
    await wrapper.find(".webhook-editor").trigger("submit");
    expect(wrapper.text()).toContain("URL 格式无效");

    const urlInput = wrapper.findAll("input[type='text']")[1];
    await urlInput.setValue("ftp://intranet.example.com/hook");
    await wrapper.find(".webhook-editor").trigger("submit");
    expect(wrapper.text()).toContain("URL 仅支持 http:// 或 https:// 协议");
  });

  it("shows the HTTP result only for sent test deliveries", async () => {
    const { pinia, store } = prepareStore();
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };
    vi.spyOn(store, "sendTest").mockResolvedValue(delivery);

    const wrapper = mount(WebhookView, {
      global: { plugins: [pinia], stubs: { Teleport: true } },
    });
    await flushPromises();
    const testButton = wrapper.findAll("button").find(
      (button) => button.text() === "发送测试",
    );
    await testButton.trigger("click");
    await flushPromises();

    const feedback = wrapper.find(".webhook-feedback");
    expect(feedback.text()).toContain("测试事件已投递：HTTP 200 · 38ms");
    expect(feedback.classes()).toContain("webhook-feedback--success");
  });

  it("surfaces the delivery error when the test endpoint is unreachable", async () => {
    const { pinia, store } = prepareStore();
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };
    const sendTest = vi.spyOn(store, "sendTest").mockResolvedValue({
      ...delivery,
      status: "failed",
      http_code: null,
      cost_ms: null,
      error: "连接超时",
    });

    const wrapper = mount(WebhookView, {
      global: { plugins: [pinia], stubs: { Teleport: true } },
    });
    await flushPromises();
    const testButton = wrapper.findAll("button").find(
      (button) => button.text() === "发送测试",
    );
    await testButton.trigger("click");
    await flushPromises();

    const feedback = wrapper.find(".webhook-feedback");
    expect(feedback.text()).toContain("连接超时");
    expect(feedback.text()).not.toContain("测试事件已投递");
    expect(feedback.classes()).toContain("webhook-feedback--error");

    // 无 error 明细时回退到状态说明
    sendTest.mockResolvedValue({
      ...delivery,
      status: "failed",
      http_code: null,
      cost_ms: null,
      error: null,
    });
    await testButton.trigger("click");
    await flushPromises();
    expect(wrapper.find(".webhook-feedback").text()).toContain(
      "投递失败（状态：failed）",
    );
  });
});
