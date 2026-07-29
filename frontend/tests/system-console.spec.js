import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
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
  fetchAuditLogs,
  fetchSystemHealth,
  normalizeSystemHealth,
  normalizeSystemSettings,
  updateSystemSettings,
} from "../src/api/system.js";
import { useAuthStore } from "../src/stores/auth.js";
import { useExportStore } from "../src/stores/exports.js";
import { useSystemStore } from "../src/stores/system.js";
import AuditLogView from "../src/views/AuditLogView.vue";
import DownloadCenterView from "../src/views/DownloadCenterView.vue";
import SystemSettingsView from "../src/views/SystemSettingsView.vue";
import SystemStatusView from "../src/views/SystemStatusView.vue";


const health = {
  ems_session: {
    online: true,
    connected_since: "2026-07-26T07:00:00Z",
    last_heartbeat_at: "2026-07-26T07:59:55Z",
    heartbeat_streak: 241,
    token_refreshed_at: "2026-07-26T07:00:00Z",
  },
  data_push: {
    last_at: "2026-07-26T07:59:58Z",
    period: 1785052797,
    pages: 4,
    latency_ms: 1000,
    rows_today: 120045,
    stalled: false,
  },
  alarm_push: {
    last_at: "2026-07-26T07:59:50Z",
    today_occur: 14,
    today_recover: 9,
  },
  reconcile: {
    status: "success",
    last_at: "2026-07-26T02:30:04Z",
    fixed: 3,
    trigger: "schedule",
  },
  queue: { backlog: 9, peak_today: 12, rate_per_s: 18.75 },
  storm_active: false,
  selfmon: {
    credentials_ok: true,
    channels_ok: false,
    webhooks_ok: true,
    disk_used_pct: 43.7,
    last_backup_at: "2026-07-26T01:00:00Z",
  },
};

const settingsPayload = {
  ems: {
    base_url: "http://mock-ems:9000",
    username: "admin",
    password_configured: true,
    version: "20170714124155",
    recv_host: "collector",
    recv_port: 8800,
    allowed_sources: ["172.18.0.2"],
    trusted_proxies: [],
  },
  heartbeat: { interval_s: 15, fail_threshold: 2 },
  debounce: { window_min: 5 },
  storm: {
    global_per_min: 50,
    device_per_min: 10,
    summary_interval_min: 5,
  },
  remind: { levels: [1, 2], interval_min: 30 },
  recover_notice: {
    enabled: true,
    levels: [1, 2, 3],
    channels: ["wecom"],
  },
  freshness: { data_stall_alarm_s: 60 },
  backfill: {
    batch_points: 100,
    batch_gap_s: 2,
    init_data_days: 7,
    init_alarm_days: 30,
  },
  reconcile: { daily_at: "02:30" },
  voice: { provider: "none", fallback: "sms" },
  webhook: {
    allowed_cidrs: ["10.0.0.0/8"],
    allowed_ports: [80, 443],
  },
  wecom: {
    mode: "group_robot",
    webhook_configured: true,
  },
  smtp: {
    host: "smtp.internal",
    port: 465,
    user: "dcm",
    password_configured: true,
    from: "dcm@example.com",
  },
  sms: {
    base_url: "http://sms.internal:8080/send",
    app_key: "dcm",
    app_secret_configured: true,
  },
};

const jobs = {
  sync: [
    {
      id: 5,
      trigger: "manual",
      started_at: "2026-07-26T07:58:00Z",
      ended_at: "2026-07-26T07:59:00Z",
      status: "success",
      stats: { added: 1 },
      error: null,
    },
  ],
  backfill: [
    {
      id: 8,
      kind: "data",
      window_start: "2026-07-25T08:00:00Z",
      window_end: "2026-07-26T08:00:00Z",
      status: "running",
      batches_total: 10,
      batches_done: 4,
      trigger: "manual",
      error: null,
      created_at: "2026-07-26T07:57:00Z",
      ended_at: null,
    },
  ],
};

const auditPage = {
  page: 1,
  page_size: 20,
  total: 1,
  items: [
    {
      id: 91,
      created_at: "2026-07-26T08:00:00Z",
      username: "tong",
      action: "config_change",
      object_type: "app_settings",
      object_id: "ems",
      before: { username: "admin", password_enc: "[REDACTED]" },
      after: { username: "operator" },
      client_ip: "192.0.2.8",
    },
  ],
};


beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});


describe("system console transport", () => {
  it("normalizes the complete health contract and rejects token leaks", async () => {
    const get = vi.spyOn(apiClient, "get").mockResolvedValueOnce({
      data: health,
    });

    expect(await fetchSystemHealth()).toEqual(health);
    expect(get).toHaveBeenCalledWith("/system/health");
    expect(() =>
      normalizeSystemHealth({
        ...health,
        ems_session: {
          ...health.ems_session,
          token: "must-not-leak",
        },
      }),
    ).toThrow(/health/i);
    expect(() =>
      normalizeSystemHealth({
        ...health,
        queue: { ...health.queue, backlog: -1 },
      }),
    ).toThrow(/queue|health/i);
  });

  it("keeps EMS credentials write-only and validates audit filters", async () => {
    const put = vi.spyOn(apiClient, "put").mockResolvedValueOnce({
      data: settingsPayload,
    });
    const get = vi.spyOn(apiClient, "get").mockResolvedValueOnce({
      data: auditPage,
    });

    const updated = await updateSystemSettings({
      ems: { username: "operator", password: "new-secret" },
      debounce: { window_min: 8 },
      smtp: { password: "mail-secret" },
    });
    const audits = await fetchAuditLogs({
      username: "tong",
      action: "config_change",
      begin: "2026-07-01T00:00:00Z",
      end: "2026-07-27T00:00:00Z",
      page: 1,
      pageSize: 20,
    });

    expect(updated.ems.password_configured).toBe(true);
    expect(put).toHaveBeenCalledWith("/settings", {
      ems: { username: "operator", password: "new-secret" },
      debounce: { window_min: 8 },
      smtp: { password: "mail-secret" },
    });
    expect(get).toHaveBeenCalledWith("/audit", {
      params: {
        username: "tong",
        action: "config_change",
        begin: "2026-07-01T00:00:00.000Z",
        end: "2026-07-27T00:00:00.000Z",
        page: 1,
        page_size: 20,
      },
    });
    expect(audits.items[0].before.password_enc).toBe("[REDACTED]");
    expect(() =>
      updateSystemSettings({
        ems: { password_enc: "ciphertext" },
      }),
    ).toThrow(/settings/i);
    expect(() =>
      updateSystemSettings({
        sms: { app_secret_enc: "ciphertext" },
      }),
    ).toThrow(/settings/i);
  });

  it("accepts a fresh install before EMS connection values are configured", () => {
    const fresh = structuredClone(settingsPayload);
    fresh.ems = {
      ...fresh.ems,
      base_url: "",
      username: "",
      recv_host: "",
      password_configured: false,
    };

    expect(normalizeSystemSettings(fresh).ems).toEqual(fresh.ems);
  });

  it("applies contract string limits per settings patch field", async () => {
    const put = vi
      .spyOn(apiClient, "put")
      .mockResolvedValue({ data: settingsPayload });

    await updateSystemSettings({
      wecom: { mode: "group_robot", webhook_url: "x".repeat(2_048) },
    });
    await updateSystemSettings({ smtp: { password: "y".repeat(4_096) } });
    await updateSystemSettings({ sms: { app_secret: "z".repeat(4_096) } });

    expect(put).toHaveBeenCalledTimes(3);
    expect(() =>
      updateSystemSettings({
        wecom: { mode: "group_robot", webhook_url: "x".repeat(2_049) },
      }),
    ).toThrow(/webhook_url/i);
    expect(() =>
      updateSystemSettings({ smtp: { password: "y".repeat(4_097) } }),
    ).toThrow(/password/i);
    expect(() =>
      updateSystemSettings({ sms: { app_secret: "z".repeat(4_097) } }),
    ).toThrow(/app_secret/i);
    expect(() =>
      updateSystemSettings({ reconcile: { daily_at: "0".repeat(300) } }),
    ).toThrow(/daily_at/i);
  });

  it("enforces the 128-character contract limit on EMS username/version", async () => {
    const put = vi
      .spyOn(apiClient, "put")
      .mockResolvedValue({ data: settingsPayload });

    await updateSystemSettings({
      ems: { username: "u".repeat(128), version: "v".repeat(128) },
    });

    expect(put).toHaveBeenCalledOnce();
    expect(() =>
      updateSystemSettings({ ems: { username: "u".repeat(129) } }),
    ).toThrow(/username/i);
    expect(() =>
      updateSystemSettings({ ems: { version: "v".repeat(129) } }),
    ).toThrow(/version/i);
    expect(put).toHaveBeenCalledOnce();
  });

  it("rejects out-of-enum and out-of-range patch values the server would refuse", async () => {
    const put = vi
      .spyOn(apiClient, "put")
      .mockResolvedValue({ data: settingsPayload });

    // 契约固定枚举：heartbeat 15/2、batch_points 100、voice none/sms、
    // wecom group_robot 全部原样放行。
    await updateSystemSettings({
      heartbeat: { interval_s: 15, fail_threshold: 2 },
      backfill: { batch_points: 100 },
      voice: { provider: "none", fallback: "sms" },
      wecom: { mode: "group_robot" },
    });
    expect(put).toHaveBeenCalledOnce();

    expect(() =>
      updateSystemSettings({ heartbeat: { interval_s: 10 } }),
    ).toThrow(/interval_s/i);
    expect(() =>
      updateSystemSettings({ heartbeat: { fail_threshold: 3 } }),
    ).toThrow(/fail_threshold/i);
    expect(() =>
      updateSystemSettings({ backfill: { batch_points: 50 } }),
    ).toThrow(/batch_points/i);
    expect(() =>
      updateSystemSettings({ voice: { provider: "sip" } }),
    ).toThrow(/provider/i);
    expect(() =>
      updateSystemSettings({ voice: { fallback: "voice" } }),
    ).toThrow(/fallback/i);
    expect(() =>
      updateSystemSettings({ wecom: { mode: "app" } }),
    ).toThrow(/mode/i);

    // 整数域与数值域：storm/freshness/backfill 边界与整数性。
    expect(() =>
      updateSystemSettings({ storm: { global_per_min: 0 } }),
    ).toThrow(/global_per_min/i);
    expect(() =>
      updateSystemSettings({ storm: { device_per_min: 1.5 } }),
    ).toThrow(/device_per_min/i);
    expect(() =>
      updateSystemSettings({ freshness: { data_stall_alarm_s: 59 } }),
    ).toThrow(/data_stall_alarm_s/i);
    expect(() =>
      updateSystemSettings({ freshness: { data_stall_alarm_s: 3_601 } }),
    ).toThrow(/data_stall_alarm_s/i);
    expect(() =>
      updateSystemSettings({ backfill: { batch_gap_s: 1.5 } }),
    ).toThrow(/batch_gap_s/i);
    expect(() =>
      updateSystemSettings({ backfill: { init_data_days: 8 } }),
    ).toThrow(/init_data_days/i);
    expect(() =>
      updateSystemSettings({ backfill: { init_alarm_days: 0 } }),
    ).toThrow(/init_alarm_days/i);
    expect(() =>
      updateSystemSettings({ debounce: { window_min: 0 } }),
    ).toThrow(/window_min/i);
    expect(put).toHaveBeenCalledOnce();
  });

  it("validates patch array lengths and element enums per the contract", async () => {
    const put = vi
      .spyOn(apiClient, "put")
      .mockResolvedValue({ data: settingsPayload });

    await updateSystemSettings({
      remind: { levels: [1, 2] },
      recover_notice: { levels: [1, 2, 3], channels: ["wecom"] },
      webhook: { allowed_cidrs: ["10.0.0.0/8"], allowed_ports: [443] },
    });
    expect(put).toHaveBeenCalledOnce();

    expect(() =>
      updateSystemSettings({ remind: { levels: [1] } }),
    ).toThrow(/levels/i);
    expect(() =>
      updateSystemSettings({ remind: { levels: [1, 3] } }),
    ).toThrow(/levels/i);
    expect(() =>
      updateSystemSettings({ recover_notice: { levels: [1, 2] } }),
    ).toThrow(/levels/i);
    expect(() =>
      updateSystemSettings({ recover_notice: { levels: [1, 2, 4] } }),
    ).toThrow(/levels/i);
    expect(() =>
      updateSystemSettings({ recover_notice: { channels: [] } }),
    ).toThrow(/channels/i);
    expect(() =>
      updateSystemSettings({ recover_notice: { channels: ["sms"] } }),
    ).toThrow(/channels/i);
    expect(() =>
      updateSystemSettings({ webhook: { allowed_cidrs: [] } }),
    ).toThrow(/allowed_cidrs/i);
    expect(() =>
      updateSystemSettings({ webhook: { allowed_ports: [] } }),
    ).toThrow(/allowed_ports/i);
    expect(() =>
      updateSystemSettings({ webhook: { allowed_ports: [80, 80] } }),
    ).toThrow(/allowed_ports/i);
    expect(() =>
      updateSystemSettings({ webhook: { allowed_ports: [0] } }),
    ).toThrow(/allowed_ports/i);
    expect(() =>
      updateSystemSettings({ webhook: { allowed_ports: [65_536] } }),
    ).toThrow(/allowed_ports/i);
    expect(() =>
      updateSystemSettings({ reconcile: { daily_at: "24:00" } }),
    ).toThrow(/daily_at/i);
    expect(() =>
      updateSystemSettings({ smtp: { from: "ab" } }),
    ).toThrow(/from/i);
    expect(put).toHaveBeenCalledOnce();
  });
});


describe("system status, settings, and audit views", () => {
  it("does not arm status polling after the view leaves during first load", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useSystemStore();
    let finishRefresh;
    vi.spyOn(store, "refreshStatus").mockImplementation(() =>
      new Promise((resolve) => {
        finishRefresh = resolve;
      }));
    const interval = vi.spyOn(window, "setInterval");

    const starting = store.startStatus();
    store.stopStatus();
    finishRefresh();
    await starting;

    expect(interval).not.toHaveBeenCalled();
    expect(store.statusTimer).toBeNull();
  });

  it("renders prototype-faithful health cards and one combined task table", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.user = { username: "tong", role: "admin", display_name: "佟工" };
    const store = useSystemStore();
    store.health = health;
    store.jobs = jobs;
    store.initialized = true;
    store.settings = {
      ...settingsPayload,
      backfill: {
        ...settingsPayload.backfill,
        init_data_days: 5,
        init_alarm_days: 20,
      },
    };
    store.settingsLoaded = true;
    vi.spyOn(store, "startStatus").mockResolvedValue();
    vi.spyOn(store, "stopStatus").mockImplementation(() => {});
    const initialize = vi.spyOn(store, "initialize").mockResolvedValue();

    const wrapper = mount(SystemStatusView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    expect(wrapper.text()).toContain("EMS 会话在线");
    expect(wrapper.text()).toContain("心跳检测");
    expect(wrapper.text()).toContain("120,045");
    expect(wrapper.text()).toContain("队列积压");
    expect(wrapper.text()).toContain("同步与补数任务");
    expect(wrapper.text()).toContain("40%");
    expect(wrapper.text()).not.toContain("must-not-leak");
    expect(wrapper.find("[data-action='manual-sync']").exists()).toBe(true);
    expect(wrapper.findAll("[data-system-job]")).toHaveLength(2);
    await wrapper.get("[data-action='initialize']").trigger("click");
    await flushPromises();
    expect(initialize).toHaveBeenCalledWith({
      alarmDays: 20,
      dataDays: 5,
    });
  });

  it("renders the admin settings form with a blank credential input", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.user = { username: "tong", role: "admin", display_name: "佟工" };
    const store = useSystemStore();
    store.settings = settingsPayload;
    store.settingsLoaded = true;
    vi.spyOn(store, "loadSettings").mockResolvedValue();
    const save = vi.spyOn(store, "saveSettings").mockResolvedValue(
      settingsPayload,
    );

    const wrapper = mount(SystemSettingsView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    const password = wrapper.get("input[name='ems-password']");
    expect(password.attributes("type")).toBe("password");
    expect(password.element.value).toBe("");
    expect(wrapper.get("input[name='wecom-webhook-url']").element.value).toBe("");
    expect(wrapper.get("input[name='smtp-password']").element.value).toBe("");
    expect(wrapper.get("input[name='sms-app-secret']").element.value).toBe("");
    expect(wrapper.text()).toContain("已配置");
    expect(wrapper.text()).toContain("一期只读");
    expect(wrapper.text()).toContain("15 秒 · 连续 2 次失败");
    expect(wrapper.text()).not.toContain("password_enc");
    await wrapper.get("[data-action='save-settings']").trigger("click");
    await flushPromises();
    // 视图逐字段 diff 后部分提交（契约 minProperties 1）：所有输入与当前
    // 设置一致时不发请求，空白密钥输入也不会凭空产生变更。
    expect(save).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain("设置没有变更");
  });

  it("renders server-filtered audit rows without revealing secrets", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.user = { username: "tong", role: "admin", display_name: "佟工" };
    const store = useSystemStore();
    store.audit = auditPage;
    store.auditLoaded = true;
    vi.spyOn(store, "loadAudit").mockResolvedValue();

    const wrapper = mount(AuditLogView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    expect(wrapper.text()).toContain("配置变更");
    expect(wrapper.text()).toContain("app_settings");
    expect(wrapper.text()).toContain("[REDACTED]");
    expect(wrapper.text()).not.toContain("ciphertext");
    expect(wrapper.findAll("[data-audit-row]")).toHaveLength(1);
  });

  it("keeps an invalid audit time range inside the page error boundary", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.user = { username: "tong", role: "admin", display_name: "佟工" };
    const store = useSystemStore();
    store.auditLoaded = true;
    const load = vi.spyOn(store, "loadAudit").mockResolvedValue();
    const wrapper = mount(AuditLogView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    // 挂载即按默认 30 天窗口查询一次，避免沿用上次筛选的陈旧结果。
    expect(load).toHaveBeenCalledTimes(1);

    await wrapper.get("input[type='datetime-local']").setValue("");
    await wrapper.get(".audit-filters button:last-child").trigger("click");
    await flushPromises();

    // 无效范围被拦在页面错误边界内，不再发起新的查询。
    expect(load).toHaveBeenCalledTimes(1);
    expect(wrapper.get("[role='alert']").text()).toContain("有效");
  });

  it("keeps the status hero neutral until the first health payload arrives", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.user = { username: "tong", role: "admin", display_name: "佟工" };
    const store = useSystemStore();
    vi.spyOn(store, "startStatus").mockResolvedValue();
    vi.spyOn(store, "stopStatus").mockImplementation(() => {});
    vi.spyOn(store, "loadSettings").mockResolvedValue();

    const wrapper = mount(SystemStatusView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    expect(wrapper.text()).toContain("状态加载中");
    expect(wrapper.text()).toContain("正在载入系统状态");
    expect(wrapper.text()).not.toContain("EMS 会话离线");

    store.statusError = "系统状态暂不可用";
    await nextTick();
    expect(wrapper.text()).toContain("状态未知");
    expect(wrapper.text()).toContain("系统状态暂不可用，正在自动重试");

    store.health = {
      ...health,
      ems_session: {
        ...health.ems_session,
        online: false,
        connected_since: null,
        token_refreshed_at: null,
      },
    };
    await nextTick();
    expect(wrapper.text()).toContain("EMS 会话离线");

    store.statusError = "";
    store.health = health;
    await nextTick();
    expect(wrapper.text()).toContain("EMS 会话在线");
  });

  it("maps backend operational audit actions and locks pagination while loading", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.user = { username: "tong", role: "admin", display_name: "佟工" };
    const store = useSystemStore();
    const rows = [
      "backfill",
      "initialize",
      "notify_test",
      "webhook_test",
    ].map((action, index) => ({
      id: index + 1,
      created_at: "2026-07-26T08:00:00Z",
      username: "tong",
      action,
      object_type: null,
      object_id: null,
      before: null,
      after: null,
      client_ip: null,
    }));
    store.audit = { page: 1, page_size: 20, total: 4, items: rows };
    store.auditLoaded = true;
    vi.spyOn(store, "loadAudit").mockResolvedValue();

    const wrapper = mount(AuditLogView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    for (const label of [
      "手动补数",
      "首次初始化",
      "渠道测试",
      "Webhook 测试",
    ]) {
      expect(wrapper.text()).toContain(label);
    }
    const options = wrapper
      .find("select")
      .findAll("option")
      .map((option) => option.text());
    expect(options).toEqual(expect.arrayContaining([
      "手动补数",
      "首次初始化",
      "渠道测试",
      "Webhook 测试",
    ]));
    expect(options).not.toContain("通知配置");
    expect(options).not.toContain("Webhook 配置");

    store.audit = {
      page: 2,
      page_size: 1,
      total: 3,
      items: rows.slice(0, 1),
    };
    await nextTick();
    const [previous, next] = wrapper.findAll(".audit-pagination button");
    expect(previous.attributes("disabled")).toBeUndefined();
    expect(next.attributes("disabled")).toBeUndefined();
    store.auditLoading = true;
    await nextTick();
    expect(previous.attributes("disabled")).toBeDefined();
    expect(next.attributes("disabled")).toBeDefined();
  });

  it("trims blank credentials and dedupes webhook ports before saving", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.user = { username: "tong", role: "admin", display_name: "佟工" };
    const store = useSystemStore();
    store.settings = settingsPayload;
    store.settingsLoaded = true;
    vi.spyOn(store, "loadSettings").mockResolvedValue();
    const save = vi
      .spyOn(store, "saveSettings")
      .mockResolvedValue(settingsPayload);

    const wrapper = mount(SystemSettingsView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    await wrapper.get("input[name='ems-password']").setValue("   ");
    await wrapper.get("input[name='smtp-password']").setValue("  \t");
    await wrapper.findAll("textarea").at(-1).setValue("80, 443 443\n8080");
    await wrapper.get("[data-action='save-settings']").trigger("click");
    await flushPromises();

    expect(save).toHaveBeenCalledOnce();
    // 空白密钥裁剪后不提交；逐字段 diff 的部分提交让未变更的 ems/smtp
    // 段整体缺席，只剩去重后的 webhook 端口变更。
    expect(save.mock.calls[0][0]).toEqual({
      webhook: { allowed_ports: [80, 443, 8080] },
    });
  });

  it("rejects invalid webhook ports with a concrete message before saving", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.user = { username: "tong", role: "admin", display_name: "佟工" };
    const store = useSystemStore();
    store.settings = settingsPayload;
    store.settingsLoaded = true;
    vi.spyOn(store, "loadSettings").mockResolvedValue();
    const save = vi
      .spyOn(store, "saveSettings")
      .mockResolvedValue(settingsPayload);

    const wrapper = mount(SystemSettingsView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    const ports = wrapper.findAll("textarea").at(-1);
    await ports.setValue("80, abc");
    await wrapper.get("[data-action='save-settings']").trigger("click");
    await flushPromises();

    expect(save).not.toHaveBeenCalled();
    expect(store.settingsError).toContain("端口");
    expect(wrapper.get("[role='alert']").text()).toContain("1–65535");

    await ports.setValue("   ");
    await wrapper.get("[data-action='save-settings']").trigger("click");
    await flushPromises();

    expect(save).not.toHaveBeenCalled();
    expect(store.settingsError).toContain("至少 1 个");
  });

  it("shows a download placeholder until the first export fetch resolves", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useExportStore();
    vi.spyOn(store, "start").mockImplementation(async () => {
      store.loading = true;
    });
    vi.spyOn(store, "stop").mockImplementation(() => {});

    const wrapper = mount(DownloadCenterView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    expect(wrapper.text()).toContain("正在载入导出任务");
    expect(wrapper.text()).not.toContain("暂无导出任务");

    store.loading = false;
    store.initialized = true;
    await nextTick();
    expect(wrapper.text()).toContain("暂无导出任务");
  });
});
