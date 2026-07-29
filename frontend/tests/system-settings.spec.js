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
import { useAuthStore } from "../src/stores/auth.js";
import { useSystemStore } from "../src/stores/system.js";
import SystemSettingsView from "../src/views/SystemSettingsView.vue";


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


beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});


function mountSettings(settings = settingsPayload) {
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.user = { username: "tong", role: "admin", display_name: "佟工" };
  const store = useSystemStore();
  store.settings = structuredClone(settings);
  store.settingsLoaded = true;
  vi.spyOn(store, "loadSettings").mockResolvedValue();
  const wrapper = mount(SystemSettingsView, {
    global: { plugins: [pinia] },
  });
  return { wrapper, store };
}

function fieldInput(wrapper, label) {
  const field = wrapper
    .findAll(".settings-field")
    .find((node) => node.text().includes(label));
  expect(field, `settings field containing ${label}`).toBeTruthy();
  return field.find("input");
}

async function save(wrapper) {
  await wrapper.get("[data-action='save-settings']").trigger("click");
  await flushPromises();
}


describe("system settings diff saving", () => {
  it("submits only the fields that differ from the loaded settings", async () => {
    const { wrapper, store } = mountSettings();
    const saveSettings = vi
      .spyOn(store, "saveSettings")
      .mockResolvedValue(store.settings);
    await flushPromises();

    await fieldInput(wrapper, "防抖窗口").setValue("8");
    await save(wrapper);

    expect(saveSettings).toHaveBeenCalledOnce();
    // 关键断言：patch 只含变更字段，ems 块整体缺席。
    expect(saveSettings.mock.calls[0][0]).toEqual({
      debounce: { window_min: 8 },
    });
    wrapper.unmount();
  });

  it("saves other blocks when EMS connection is not configured yet", async () => {
    const fresh = structuredClone(settingsPayload);
    fresh.ems = {
      ...fresh.ems,
      base_url: "",
      username: "",
      recv_host: "",
      password_configured: false,
    };
    const { wrapper, store } = mountSettings(fresh);
    const saveSettings = vi
      .spyOn(store, "saveSettings")
      .mockResolvedValue(store.settings);
    await flushPromises();

    await fieldInput(wrapper, "数据断流告警").setValue("120");
    await save(wrapper);

    expect(saveSettings).toHaveBeenCalledOnce();
    expect(saveSettings.mock.calls[0][0]).toEqual({
      freshness: { data_stall_alarm_s: 120 },
    });
    expect(wrapper.get(".settings-actions [role='status']").text())
      .toContain("系统设置已保存");
    wrapper.unmount();
  });

  it("diffs EMS fields individually instead of resubmitting the whole block", async () => {
    const fresh = structuredClone(settingsPayload);
    fresh.ems = {
      ...fresh.ems,
      base_url: "",
      username: "",
      recv_host: "",
      password_configured: false,
    };
    const { wrapper, store } = mountSettings(fresh);
    const saveSettings = vi
      .spyOn(store, "saveSettings")
      .mockResolvedValue(store.settings);
    await flushPromises();

    await wrapper
      .get("input[name='ems-base-url']")
      .setValue("http://192.0.2.10:8080");
    await save(wrapper);

    expect(saveSettings).toHaveBeenCalledOnce();
    expect(saveSettings.mock.calls[0][0]).toEqual({
      ems: { base_url: "http://192.0.2.10:8080" },
    });
    wrapper.unmount();
  });

  it("submits a secret on its own and keeps blank secrets out of the patch", async () => {
    const { wrapper, store } = mountSettings();
    const saveSettings = vi
      .spyOn(store, "saveSettings")
      .mockResolvedValue(store.settings);
    await flushPromises();

    await wrapper.get("input[name='ems-password']").setValue("new-secret");
    await save(wrapper);

    expect(saveSettings).toHaveBeenCalledOnce();
    expect(saveSettings.mock.calls[0][0]).toEqual({
      ems: { password: "new-secret" },
    });
    wrapper.unmount();
  });

  it("keeps cleared smtp/sms fields out of the patch (contract forbids empty strings)", async () => {
    const { wrapper, store } = mountSettings();
    const saveSettings = vi
      .spyOn(store, "saveSettings")
      .mockResolvedValue(store.settings);
    await flushPromises();

    // openapi.yaml SystemSettingsPatch：smtp/sms 文本字段 minLength 1、无 null
    // 约定——清空无法停用渠道，空值按“保留现状”省略。
    await wrapper.get("input[name='smtp-host']").setValue("");
    await wrapper.get("input[name='smtp-user']").setValue("");
    await wrapper.get("input[name='smtp-from']").setValue("");
    await wrapper.get("input[name='sms-base-url']").setValue("");
    await wrapper.get("input[name='sms-app-key']").setValue("");
    expect(wrapper.text()).toContain("需停用请联系后端支持");

    await fieldInput(wrapper, "防抖窗口").setValue("9");
    await save(wrapper);

    expect(saveSettings).toHaveBeenCalledOnce();
    expect(saveSettings.mock.calls[0][0]).toEqual({
      debounce: { window_min: 9 },
    });
    wrapper.unmount();
  });

  it("does not call the store when nothing changed", async () => {
    const { wrapper, store } = mountSettings();
    const saveSettings = vi
      .spyOn(store, "saveSettings")
      .mockResolvedValue(store.settings);
    await flushPromises();

    await save(wrapper);

    expect(saveSettings).not.toHaveBeenCalled();
    expect(wrapper.get(".settings-actions [role='status']").text())
      .toBe("设置没有变更，无需保存");
    wrapper.unmount();
  });

  it("surfaces the server error detail instead of the generic fallback", async () => {
    const { wrapper, store } = mountSettings();
    // 走真实 store + api 层：saveSettings 的 catch 会把
    // err.response?.data?.detail 拼进 settingsError，视图原样展示。
    vi.spyOn(apiClient, "put").mockRejectedValue(
      Object.assign(new Error("unprocessable"), {
        response: {
          status: 422,
          data: { detail: "debounce.window_min 应小于等于 1440" },
        },
      }),
    );
    await flushPromises();

    await fieldInput(wrapper, "防抖窗口").setValue("9");
    await save(wrapper);

    const feedback = wrapper.get(".settings-actions [role='status']").text();
    expect(feedback).toContain("debounce.window_min 应小于等于 1440");
    expect(feedback).not.toBe("保存失败，请核对设置值");
    wrapper.unmount();
  });
});
