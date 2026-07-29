import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import {
  createMemoryHistory,
  createRouter,
} from "vue-router";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";

import { apiClient } from "../src/api/client.js";
import App from "../src/App.vue";
import { useAuthStore } from "../src/stores/auth.js";
import LoginView from "../src/views/LoginView.vue";

const viewer = {
  username: "viewer1",
  display_name: "值班员",
  role: "viewer",
};

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

function mountLogin() {
  const pinia = createPinia();
  setActivePinia(pinia);
  return mount(LoginView, { global: { plugins: [pinia] } });
}

describe("login view and session entry", () => {
  it("shows the generic store error when submitting an empty form", async () => {
    const wrapper = mountLogin();
    const post = vi
      .spyOn(apiClient, "post")
      .mockRejectedValue(new Error("credentials required"));

    await wrapper.find("form").trigger("submit");
    await flushPromises();

    expect(post).toHaveBeenCalledWith("/auth/login", {
      username: "",
      password: "",
    });
    const error = wrapper.find(".login-view__error");
    expect(error.attributes("role")).toBe("alert");
    expect(error.text()).toBe("用户名或密码错误，或认证服务暂不可用");
    wrapper.unmount();
  });

  it("shows the generic error and clears only the password on a rejected login", async () => {
    const wrapper = mountLogin();
    vi.spyOn(apiClient, "post").mockRejectedValue(
      Object.assign(new Error("LDAP bind details"), {
        response: { status: 401 },
      }),
    );
    await wrapper.find("input[name='username']").setValue("viewer1");
    await wrapper.find("input[name='password']").setValue("wrong-pass");

    await wrapper.find("form").trigger("submit");
    await flushPromises();

    const error = wrapper.find(".login-view__error");
    expect(error.text()).toBe("用户名或密码错误，或认证服务暂不可用");
    expect(error.text()).not.toContain("LDAP");
    expect(wrapper.find("input[name='password']").element.value).toBe("");
    expect(wrapper.find("input[name='username']").element.value).toBe(
      "viewer1",
    );
    wrapper.unmount();
  });

  it("blocks the submit button while authentication is in flight", async () => {
    const wrapper = mountLogin();
    let release;
    vi.spyOn(apiClient, "post").mockImplementation(
      () =>
        new Promise((resolve) => {
          release = () =>
            resolve({ data: { token: "issued.jwt", user: viewer } });
        }),
    );
    await wrapper.find("input[name='username']").setValue("viewer1");
    await wrapper.find("input[name='password']").setValue("devpass");

    const submitted = wrapper.find("form").trigger("submit");
    await nextTick();
    const busyButton = wrapper.find("button[type='submit']");
    expect(busyButton.attributes("disabled")).toBeDefined();
    expect(busyButton.text()).toBe("正在验证…");

    release();
    await submitted;
    await flushPromises();
    const button = wrapper.find("button[type='submit']");
    expect(button.attributes("disabled")).toBeUndefined();
    expect(button.text()).toBe("登录平台");
    expect(wrapper.find(".login-view__error").exists()).toBe(false);
    wrapper.unmount();
  });

  it("switches from the login screen to the application shell on success", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    vi.spyOn(apiClient, "post").mockResolvedValue({
      data: { token: "issued.jwt", user: viewer },
    });
    const wrapper = mount(App, {
      global: {
        plugins: [pinia],
        stubs: {
          AppShell: { template: "<div data-testid='app-shell' />" },
        },
      },
    });
    await flushPromises();
    expect(wrapper.find("form").exists()).toBe(true);
    expect(wrapper.find("[data-testid='app-shell']").exists()).toBe(false);

    await wrapper.find("input[name='username']").setValue("viewer1");
    await wrapper.find("input[name='password']").setValue("devpass");
    await wrapper.find("form").trigger("submit");
    await flushPromises();

    const auth = useAuthStore();
    expect(auth.user).toMatchObject({ username: "viewer1", role: "viewer" });
    expect(sessionStorage.getItem("dcm.jwt")).toBe("issued.jwt");
    expect(wrapper.find("[data-testid='app-shell']").exists()).toBe(true);
    expect(wrapper.find("form").exists()).toBe(false);
    wrapper.unmount();
  });

  it("replaces the route with overview after a successful login", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", name: "overview", component: { template: "<div />" } },
        {
          path: "/audit",
          name: "audit",
          component: { template: "<div />" },
          meta: { adminOnly: true },
        },
      ],
    });
    // 登出后 URL 可能停在 adminOnly 页；登录成功必须回到 overview 重放守卫。
    await router.push("/audit");
    await router.isReady();
    vi.spyOn(apiClient, "post").mockResolvedValue({
      data: { token: "issued.jwt", user: viewer },
    });
    const wrapper = mount(LoginView, {
      global: { plugins: [pinia, router] },
    });

    await wrapper.find("input[name='username']").setValue("viewer1");
    await wrapper.find("input[name='password']").setValue("devpass");
    await wrapper.find("form").trigger("submit");
    await flushPromises();

    expect(router.currentRoute.value.name).toBe("overview");
    expect(router.currentRoute.value.path).toBe("/");
    wrapper.unmount();
  });

  it("offers a manual session retry when bootstrap left a pending token", async () => {
    sessionStorage.setItem("dcm.jwt", "pending.jwt");
    const wrapper = mountLogin();
    const auth = useAuthStore();
    auth.initialized = true;
    auth.user = null;
    auth.retryBootstrap = vi.fn().mockResolvedValue();
    await nextTick();

    const retry = wrapper.get("[data-action='retry-bootstrap']");
    expect(retry.text()).toContain("重试");
    await retry.trigger("click");
    await flushPromises();

    expect(auth.retryBootstrap).toHaveBeenCalledOnce();
    expect(wrapper.find("form").exists()).toBe(true);
    wrapper.unmount();
  });

  it("hides the session retry entry when no token is pending", async () => {
    const wrapper = mountLogin();
    const auth = useAuthStore();
    auth.initialized = true;
    auth.user = null;
    await nextTick();

    expect(wrapper.find("[data-action='retry-bootstrap']").exists()).toBe(
      false,
    );
    wrapper.unmount();
  });
});
