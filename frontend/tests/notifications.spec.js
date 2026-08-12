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
  fetchNotificationLogs,
  fetchNotifyMatrix,
  sendNotificationTest,
  updateNotifyMatrix,
} from "../src/api/notifications.js";
import { useAuthStore } from "../src/stores/auth.js";
import { useNotificationStore } from "../src/stores/notifications.js";
import NotificationConfigView from "../src/views/NotificationConfigView.vue";
import NotificationLogView from "../src/views/NotificationLogView.vue";


const matrix = Array.from({ length: 5 }, (_, index) => ({
  level: index + 1,
  voice: index < 2,
  sms: index < 3,
  wecom: true,
  email: index < 4,
  group_id: 1,
}));
const groups = [
  {
    id: 1,
    name: "动环运维组",
    members: [
      {
        id: 7,
        name: "张三",
        phone: "13800138000",
        email: "zhangsan@example.com",
        wecom: "zhangsan",
        enabled: true,
      },
    ],
  },
];
const preview = {
  level: 2,
  alarm: "[动环监控] 2级告警\n位置：园区A/机房301",
  remind: "[动环监控] 2级未确认重复提醒",
  recover: "[动环监控] 2级告警已恢复",
  storm_summary: "[动环监控] 风暴汇总（52 条）",
};
const notification = {
  id: 19,
  alarm_guid: null,
  alarm_content: null,
  kind: "test",
  channel: "wecom",
  receiver: "zhangsan",
  status: "sent",
  attempt: 1,
  next_attempt_at: null,
  sent_at: "2026-07-26T08:00:00Z",
  error: null,
  detail: "fake",
  cost_ms: 1,
  created_at: "2026-07-26T08:00:00Z",
};


beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});


describe("notification transport contract", () => {
  it("normalizes the five-row matrix and sends member-based tests", async () => {
    const get = vi.spyOn(apiClient, "get")
      .mockResolvedValueOnce({ data: matrix });
    const put = vi.spyOn(apiClient, "put")
      .mockResolvedValueOnce({ data: matrix });
    const post = vi.spyOn(apiClient, "post")
      .mockResolvedValueOnce({ data: notification });

    expect(await fetchNotifyMatrix()).toEqual(matrix);
    expect(get).toHaveBeenCalledWith("/notify/matrix");

    await updateNotifyMatrix([...matrix].reverse());
    expect(put).toHaveBeenCalledWith("/notify/matrix", matrix);

    const result = await sendNotificationTest({
      channel: "wecom",
      memberId: 7,
      text: " 动环通知渠道测试 ",
    });
    expect(result.status).toBe("sent");
    expect(post).toHaveBeenCalledWith("/notify/test", {
      channel: "wecom",
      member_id: 7,
      text: "动环通知渠道测试",
    });
    expect(result).not.toHaveProperty("text");
  });

  it("rejects channel test texts containing links with an explicit reason", () => {
    expect(() =>
      sendNotificationTest({
        channel: "wecom",
        memberId: 7,
        text: "详见 http://example.com 报告",
      }),
    ).toThrow(/不得包含链接/u);
  });

  it("keeps log filters server-side and rejects leaked message bodies", async () => {
    const get = vi.spyOn(apiClient, "get").mockResolvedValueOnce({
      data: {
        total: 1,
        page: 2,
        page_size: 10,
        items: [notification],
      },
    });

    const result = await fetchNotificationLogs({
      channel: "wecom",
      status: "sent",
      kind: "test",
      q: " zhang ",
      page: 2,
      pageSize: 10,
    });

    expect(result.items[0].receiver).toBe("zhangsan");
    expect(get).toHaveBeenCalledWith("/notify/logs", {
      params: {
        channel: "wecom",
        status: "sent",
        kind: "test",
        q: "zhang",
        page: 2,
        page_size: 10,
      },
    });

    get.mockResolvedValueOnce({
      data: {
        total: 1,
        page: 1,
        page_size: 10,
        items: [{ ...notification, text: "不应返回的正文" }],
      },
    });
    await expect(
      fetchNotificationLogs({
        channel: null,
        status: null,
        kind: null,
        q: "",
        page: 1,
        pageSize: 10,
      }),
    ).rejects.toThrow(/notification/i);
  });
});


describe("notification configuration and logs views", () => {
  it("keeps viewers out of configuration while logs remain readable", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();
    store.matrix = matrix;
    store.groups = groups;
    store.preview = preview;
    store.configInitialized = true;
    vi.spyOn(store, "startConfig").mockResolvedValue();
    vi.spyOn(store, "stopConfig").mockImplementation(() => {});
    const auth = useAuthStore();
    auth.user = {
      username: "viewer1",
      display_name: "查看者",
      role: "viewer",
    };

    const wrapper = mount(NotificationConfigView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    expect(wrapper.text()).toContain("仅管理员可访问通知配置");
    expect(wrapper.find("[data-testid='notify-matrix']").exists()).toBe(false);
  });

  it("preserves the prototype density for matrix, groups, preview, and test", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();
    store.matrix = matrix;
    store.groups = groups;
    store.preview = preview;
    store.configInitialized = true;
    vi.spyOn(store, "startConfig").mockResolvedValue();
    vi.spyOn(store, "stopConfig").mockImplementation(() => {});
    const saveMatrix = vi.spyOn(store, "saveMatrix").mockResolvedValue(matrix);
    const sendTest = vi.spyOn(store, "sendTest").mockResolvedValue(notification);
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };

    const wrapper = mount(NotificationConfigView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    expect(wrapper.find("[data-testid='notify-matrix']").exists()).toBe(true);
    expect(wrapper.findAll("[data-testid='notify-matrix-row']")).toHaveLength(5);
    expect(wrapper.find("[data-testid='notify-groups']").exists()).toBe(true);
    expect(wrapper.text()).toContain("张三");
    expect(wrapper.find("[data-testid='notify-template-preview']").exists()).toBe(true);
    expect(wrapper.text()).toContain("纯文本");
    expect(wrapper.find("[data-testid='notify-test-send']").exists()).toBe(true);
    expect(wrapper.text()).toContain("语音");
    expect(wrapper.text()).toContain("短信");
    expect(wrapper.text()).toContain("企业微信");
    expect(wrapper.text()).toContain("邮件");

    const urgentVoice = wrapper.get("[aria-label='紧急语音']");
    await urgentVoice.trigger("click");
    expect(urgentVoice.attributes("aria-pressed")).toBe("false");
    const saveButton = wrapper.findAll("button").find(
      (button) => button.text().includes("保存矩阵"),
    );
    await saveButton.trigger("click");
    await flushPromises();
    expect(saveMatrix).toHaveBeenCalledWith([
      { ...matrix[0], voice: false },
      ...matrix.slice(1),
    ]);

    const addGroup = wrapper.findAll("button").find(
      (button) => button.text().includes("新增通知组"),
    );
    await addGroup.trigger("click");
    expect(wrapper.find("[data-testid='notify-group-editor']").exists()).toBe(true);

    await wrapper.get("[data-testid='notify-test-send']").trigger("click");
    await flushPromises();
    expect(sendTest).toHaveBeenCalledWith({
      channel: "wecom",
      memberId: 7,
      text: "动环监控通知渠道测试",
    });
  });

  it("does not report a committed matrix update as failed when refresh fails", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();
    store.configStopped = false;
    vi.spyOn(apiClient, "put").mockResolvedValueOnce({ data: matrix });
    vi.spyOn(apiClient, "get").mockRejectedValue(
      new Error("snapshot unavailable"),
    );

    await expect(store.saveMatrix(matrix)).resolves.toEqual(matrix);
    expect(store.actionError).toContain("矩阵已保存");
    expect(store.mutating).toBe(false);
  });

  it("ignores stale template previews when levels are switched quickly", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();
    const levelOne = { ...preview, level: 1 };
    const levelThree = { ...preview, level: 3 };
    let resolveSlow;
    const slow = new Promise((resolve) => {
      resolveSlow = resolve;
    });
    vi.spyOn(apiClient, "get")
      .mockImplementationOnce(() => slow)
      .mockResolvedValueOnce({ data: levelThree });

    const stale = store.setPreviewLevel(1);
    const fresh = store.setPreviewLevel(3);
    await fresh;
    resolveSlow({ data: levelOne });
    await stale;

    expect(store.previewLevel).toBe(3);
    expect(store.preview.level).toBe(3);
    expect(store.actionError).toBe("");
  });

  it("passes member contact validation details through to the interface", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();

    await expect(
      store.saveGroup({
        name: "动环运维组",
        members: [
          {
            name: "张三",
            phone: "not-a-phone",
            email: null,
            wecom: null,
            enabled: true,
          },
        ],
      }),
    ).rejects.toThrow();

    expect(store.actionError).toContain("创建通知组失败");
    expect(store.actionError).toContain("invalid notification member contact");
    expect(store.mutating).toBe(false);
  });

  it("surfaces the no-link rule instead of a generic test failure", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();

    await expect(
      store.sendTest({
        channel: "wecom",
        memberId: 7,
        text: "详见 http://example.com 报告",
      }),
    ).rejects.toThrow();

    expect(store.actionError).toContain("渠道测试发送失败");
    expect(store.actionError).toContain("不得包含链接");
    expect(store.mutating).toBe(false);
  });

  it("does not overwrite an edited matrix draft when a poll refresh arrives", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();
    store.matrix = matrix;
    store.groups = groups;
    store.preview = preview;
    store.configInitialized = true;
    vi.spyOn(store, "startConfig").mockResolvedValue();
    vi.spyOn(store, "stopConfig").mockImplementation(() => {});
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };

    const wrapper = mount(NotificationConfigView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    const urgentVoice = wrapper.get("[aria-label='紧急语音']");
    await urgentVoice.trigger("click");
    expect(urgentVoice.attributes("aria-pressed")).toBe("false");

    // 模拟 30s 轮询写回新矩阵：未保存的修改不得被冲掉
    store.matrix = matrix.map((row) => ({ ...row, voice: true }));
    await flushPromises();
    expect(urgentVoice.attributes("aria-pressed")).toBe("false");
  });

  it("keeps the matrix save button disabled until the draft is dirty", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();
    store.matrix = matrix;
    store.groups = groups;
    store.preview = preview;
    store.configInitialized = true;
    vi.spyOn(store, "startConfig").mockResolvedValue();
    vi.spyOn(store, "stopConfig").mockImplementation(() => {});
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };

    const wrapper = mount(NotificationConfigView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();

    const saveButton = wrapper.findAll("button").find(
      (button) => button.text().includes("保存矩阵"),
    );
    expect(saveButton.attributes("disabled")).toBeDefined();

    await wrapper.get("[aria-label='紧急语音']").trigger("click");
    expect(saveButton.attributes("disabled")).toBeUndefined();
  });

  async function mountGroupEditor(pinia, store, { mutating = false } = {}) {
    store.matrix = matrix;
    store.groups = groups;
    store.preview = preview;
    store.configInitialized = true;
    store.mutating = mutating;
    vi.spyOn(store, "startConfig").mockResolvedValue();
    vi.spyOn(store, "stopConfig").mockImplementation(() => {});
    const auth = useAuthStore();
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };
    const wrapper = mount(NotificationConfigView, {
      global: {
        plugins: [pinia],
        stubs: { Teleport: true },
      },
    });
    await flushPromises();
    const addGroup = wrapper.findAll("button").find(
      (button) => button.text().includes("新增通知组"),
    );
    await addGroup.trigger("click");
    return wrapper;
  }

  it("pinpoints the offending member and field on contact validation", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();
    const saveGroup = vi.spyOn(store, "saveGroup");

    const wrapper = await mountGroupEditor(pinia, store);
    const editor = wrapper.find("[data-testid='notify-group-editor']");
    expect(editor.exists()).toBe(true);

    await editor.find("input").setValue("动环运维组");
    await editor.find("input[placeholder='姓名']").setValue("张三");
    await editor.find("input[type='tel']").setValue("not-a-phone");
    const submit = wrapper.findAll("button").find(
      (button) => button.text().includes("保存通知组"),
    );
    await submit.trigger("click");
    await flushPromises();

    expect(saveGroup).not.toHaveBeenCalled();
    expect(wrapper.find(".group-editor__error").text()).toContain(
      "第 1 位成员的手机号格式不正确",
    );

    // 第二位成员的邮箱出错时同样按序号指明
    await editor.find("input[type='tel']").setValue("13800138000");
    const addMember = wrapper.findAll("button").find(
      (button) => button.text().includes("添加成员"),
    );
    await addMember.trigger("click");
    const members = wrapper.findAll(".group-editor__member");
    expect(members).toHaveLength(2);
    await members[1].find("input[placeholder='姓名']").setValue("李四");
    await members[1].find("input[type='email']").setValue("not-an-email");
    await submit.trigger("click");
    await flushPromises();

    expect(saveGroup).not.toHaveBeenCalled();
    expect(wrapper.find(".group-editor__error").text()).toContain(
      "第 2 位成员的邮箱格式不正确",
    );
  });

  it("locks the group editor while a mutation is in flight", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();

    const wrapper = await mountGroupEditor(pinia, store, { mutating: true });

    const save = wrapper.findAll("button").find(
      (button) => button.text().includes("保存通知组"),
    );
    const cancel = wrapper.findAll("button").find(
      (button) => button.text() === "取消",
    );
    expect(save.attributes("disabled")).toBeDefined();
    expect(cancel.attributes("disabled")).toBeDefined();
  });

  it("disables adding members at the 100-member cap", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();
    const bigGroup = {
      id: 9,
      name: "全员组",
      members: Array.from({ length: 100 }, (_, index) => ({
        id: index + 1,
        name: `成员${index + 1}`,
        phone: `138${String(index).padStart(8, "0")}`,
        email: null,
        wecom: null,
        enabled: true,
      })),
    };

    const wrapper = await mountGroupEditor(pinia, store);
    // 关掉新增弹窗，改为编辑 100 人满员的通知组
    const cancel = wrapper.findAll("button").find(
      (button) => button.text() === "取消",
    );
    await cancel.trigger("click");
    store.groups = [bigGroup];
    await flushPromises();
    const edit = wrapper.findAll("button").find(
      (button) => button.text() === "编辑",
    );
    await edit.trigger("click");

    const editor = wrapper.find("[data-testid='notify-group-editor']");
    expect(editor.findAll(".group-editor__member")).toHaveLength(100);
    const addMember = wrapper.findAll("button").find(
      (button) => button.text().includes("添加成员"),
    );
    expect(addMember.attributes("disabled")).toBeDefined();
    expect(editor.text()).toContain("已达 100 位成员上限");
  });

  it("offers a retry on log errors and binds the configured page size", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();
    store.logs = [];
    // total=0 时整条分页不渲染，这里给非零总数以断言页大小文案
    store.logTotal = 25;
    store.logError = "通知记录暂时不可用";
    store.logPageSize = 20;
    store.logInitialized = true;
    vi.spyOn(store, "startLogs").mockResolvedValue();
    vi.spyOn(store, "stopLogs").mockImplementation(() => {});
    const loadLogs = vi.spyOn(store, "loadLogs").mockResolvedValue();

    const wrapper = mount(NotificationLogView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    expect(wrapper.text()).toContain("通知记录暂时不可用");
    expect(wrapper.text()).toContain("每页 20 条");
    const retry = wrapper.findAll("button").find(
      (button) => button.text() === "重试",
    );
    expect(retry).toBeTruthy();
    await retry.trigger("click");
    expect(loadLogs).toHaveBeenCalledOnce();

    store.logError = "";
    store.logLoading = true;
    await flushPromises();
    expect(wrapper.text()).toContain("正在加载通知流水…");
  });

  it("renders viewer-visible delivery records without message snapshots", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useNotificationStore();
    store.logs = [notification];
    store.logTotal = 1;
    store.logInitialized = true;
    vi.spyOn(store, "startLogs").mockResolvedValue();
    vi.spyOn(store, "stopLogs").mockImplementation(() => {});
    const setLogFilters = vi.spyOn(store, "setLogFilters").mockResolvedValue();

    const wrapper = mount(NotificationLogView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    expect(wrapper.find("[data-testid='notification-log-filters']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='notification-log-table']").exists()).toBe(true);
    expect(wrapper.text()).toContain("zhangsan");
    expect(wrapper.text()).toContain("已发送");
    expect(wrapper.text()).not.toContain("不应返回的正文");

    const failed = wrapper.findAll("button").find(
      (button) => button.text() === "失败",
    );
    await failed.trigger("click");
    expect(setLogFilters).toHaveBeenCalledWith({ status: "failed" });
  });
});
