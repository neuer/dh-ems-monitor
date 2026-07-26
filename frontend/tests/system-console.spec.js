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
  fetchAuditLogs,
  fetchSystemHealth,
  normalizeSystemHealth,
  normalizeSystemSettings,
  updateSystemSettings,
} from "../src/api/system.js";
import { useAuthStore } from "../src/stores/auth.js";
import { useSystemStore } from "../src/stores/system.js";
import AuditLogView from "../src/views/AuditLogView.vue";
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
    expect(save).toHaveBeenCalledOnce();
    expect(save.mock.calls[0][0].ems).not.toHaveProperty("password");
    expect(save.mock.calls[0][0].smtp).not.toHaveProperty("password");
    expect(save.mock.calls[0][0].sms).not.toHaveProperty("app_secret");
    expect(save.mock.calls[0][0]).not.toHaveProperty("wecom");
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

    await wrapper.get("input[type='datetime-local']").setValue("");
    await wrapper.get(".audit-filters button:last-child").trigger("click");
    await flushPromises();

    expect(load).not.toHaveBeenCalled();
    expect(wrapper.get("[role='alert']").text()).toContain("有效");
  });
});
