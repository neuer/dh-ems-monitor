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

import App from "../src/App.vue";
import { apiClient } from "../src/api/client.js";
import { SESSION_EXPIRED_EVENT } from "../src/api/session.js";
import router from "../src/router/index.js";
import { useAuthStore } from "../src/stores/auth.js";

// jsdom does not implement window.scrollTo; the real router's
// scrollBehavior would otherwise log "Not implemented" on every push.
window.scrollTo = () => {};

// Keep the real route table (paths, names, meta.adminOnly) and the real
// beforeEach guard, but swap the lazy view components for stubs so these
// tests never pull the ECharts bundle into jsdom.
for (const record of router.getRoutes()) {
  if (record.name) {
    router.removeRoute(record.name);
    router.addRoute({
      path: record.path,
      name: record.name,
      meta: record.meta,
      component: { template: "<div />" },
    });
  }
}

const viewer = {
  username: "viewer1",
  display_name: "值班员",
  role: "viewer",
};

function mountApp() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const wrapper = mount(App, {
    global: {
      plugins: [pinia],
      stubs: {
        AppShell: { template: "<div data-testid='app-shell' />" },
      },
    },
  });
  return wrapper;
}

beforeEach(() => {
  sessionStorage.clear();
  setActivePinia(createPinia());
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("router access guard", () => {
  it("redirects a viewer away from every admin-only page", async () => {
    const auth = useAuthStore();
    auth.initialized = true;
    auth.user = { ...viewer };

    for (const path of ["/settings", "/audit", "/notification-config", "/webhooks"]) {
      await router.push(path);
      expect(router.currentRoute.value.name).toBe("overview");
      expect(router.currentRoute.value.path).toBe("/");
    }
  });

  it("lets an admin through to the admin-only pages", async () => {
    const auth = useAuthStore();
    auth.initialized = true;
    auth.user = { username: "tong", display_name: "管理员", role: "admin" };

    for (const path of ["/settings", "/audit", "/notification-config", "/webhooks"]) {
      await router.push(path);
      expect(router.currentRoute.value.path).toBe(path);
    }
  });

  it("keeps navigating when the session bootstrap blows up", async () => {
    const auth = useAuthStore();
    auth.initialized = false;
    vi.spyOn(auth, "bootstrap").mockRejectedValue(new Error("network down"));

    await router.push("/alarms");

    expect(router.currentRoute.value.name).toBe("alarms");
  });
});

describe("application session shell", () => {
  it("shows the login screen instead of protected content when anonymous", async () => {
    const wrapper = mountApp();
    await flushPromises();

    expect(useAuthStore().user).toBeNull();
    expect(wrapper.find("[data-testid='app-shell']").exists()).toBe(false);
    expect(wrapper.find("form").exists()).toBe(true);
    expect(wrapper.text()).toContain("平台登录");
    wrapper.unmount();
  });

  it("logs out exactly once when the session-expired event arrives", async () => {
    sessionStorage.setItem("dcm.jwt", "live.jwt");
    vi.spyOn(apiClient, "get").mockResolvedValue({ data: { ...viewer } });
    const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: {} });
    const wrapper = mountApp();
    const auth = useAuthStore();
    const logout = vi.spyOn(auth, "logout");
    await flushPromises();
    expect(auth.user).toMatchObject({ username: "viewer1" });
    expect(wrapper.find("[data-testid='app-shell']").exists()).toBe(true);

    window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
    await flushPromises();

    expect(logout).toHaveBeenCalledOnce();
    expect(post).toHaveBeenCalledWith("/auth/logout", null, {
      headers: { Authorization: "Bearer live.jwt" },
    });
    expect(sessionStorage.getItem("dcm.jwt")).toBeNull();
    expect(auth.user).toBeNull();
    expect(wrapper.find("[data-testid='app-shell']").exists()).toBe(false);
    expect(wrapper.find("form").exists()).toBe(true);
    wrapper.unmount();
  });

  it("does not revoke again when the event arrives after logout", async () => {
    const post = vi.spyOn(apiClient, "post").mockResolvedValue({ data: {} });
    const wrapper = mountApp();
    await flushPromises();
    const auth = useAuthStore();
    const logout = vi.spyOn(auth, "logout");
    expect(auth.user).toBeNull();

    window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
    await flushPromises();

    expect(logout).not.toHaveBeenCalled();
    expect(post).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});
