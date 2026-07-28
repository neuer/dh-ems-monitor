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
  SESSION_EXPIRED_EVENT,
  expireSession,
  getSessionToken,
  takeExpiringToken,
} from "../src/api/session.js";
import { useAlarmStore } from "../src/stores/alarms.js";
import { useAuthStore } from "../src/stores/auth.js";
import { useInterfaceStore } from "../src/stores/interface.js";

// Custom axios adapters receive no AxiosError wrapping, so attach `config`
// manually to mirror what real 401 responses carry.
function rejectWith(status, url) {
  return async () => {
    const error = new Error(status === 401 ? "unauthorized" : "failed");
    error.response = { status };
    error.config = { url };
    throw error;
  };
}

function watchExpired() {
  const expired = vi.fn();
  window.addEventListener(SESSION_EXPIRED_EVENT, expired);
  return expired;
}

beforeEach(() => {
  sessionStorage.clear();
  setActivePinia(createPinia());
});

afterEach(() => {
  vi.restoreAllMocks();
  window.removeEventListener(SESSION_EXPIRED_EVENT, watchExpired);
});

describe("401 interceptor boundaries", () => {
  it("does not expire the session on login/logout 401s", async () => {
    const expired = watchExpired();
    const post = vi.spyOn(apiClient, "post");

    await expect(
      apiClient.post(
        "/auth/login",
        { username: "viewer1", password: "wrong" },
        { adapter: rejectWith(401, "/auth/login") },
      ),
    ).rejects.toThrow("unauthorized");
    await expect(
      apiClient.post("/auth/logout", null, {
        adapter: rejectWith(401, "/auth/logout"),
      }),
    ).rejects.toThrow("unauthorized");

    expect(expired).not.toHaveBeenCalled();
    // The only requests are the two calls above: no logout is triggered.
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls.map(([url]) => url)).toEqual([
      "/auth/login",
      "/auth/logout",
    ]);
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it("expires once on a plain 401 and ignores repeats after logout consumed the token", async () => {
    const expired = watchExpired();
    sessionStorage.setItem("dcm.jwt", "stale.jwt");

    await expect(
      apiClient.get("/overview", { adapter: rejectWith(401, "/overview") }),
    ).rejects.toThrow("unauthorized");

    expect(expired).toHaveBeenCalledTimes(1);
    expect(getSessionToken()).toBeNull();
    expect(sessionStorage.getItem("dcm.jwt.expiring")).toBe("stale.jwt");

    // logout() consumes the expiring token (#46); later 401s are noise.
    expect(takeExpiringToken()).toBe("stale.jwt");
    await expect(
      apiClient.get("/overview", { adapter: rejectWith(401, "/overview") }),
    ).rejects.toThrow("unauthorized");

    expect(expired).toHaveBeenCalledTimes(1);
    window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
  });

  it("keeps the first expiring token when another expiry lands before logout", () => {
    sessionStorage.setItem("dcm.jwt.expiring", "first.jwt");
    sessionStorage.setItem("dcm.jwt", "second.jwt");

    expireSession();

    expect(sessionStorage.getItem("dcm.jwt.expiring")).toBe("first.jwt");
    expect(getSessionToken()).toBeNull();
  });
});

describe("logout", () => {
  it("coalesces concurrent calls into one request and resets domain stores", async () => {
    const auth = useAuthStore();
    sessionStorage.setItem("dcm.jwt", "live.jwt");
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };
    auth.error = "陈旧错误";

    const alarms = useAlarmStore();
    alarms.q = "回风温度";
    alarms.total = 42;
    alarms.initialized = true;
    const ui = useInterfaceStore();
    ui.activeAlarmCount = 9;
    ui.connections = [{ key: "平台", value: "断流", healthy: false }];

    let release;
    const post = vi.spyOn(apiClient, "post").mockImplementation(
      () =>
        new Promise((resolve) => {
          release = () => resolve({ data: { status: true } });
        }),
    );

    const first = auth.logout();
    const second = auth.logout();
    release();
    await Promise.all([first, second]);

    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][0]).toBe("/auth/logout");
    expect(post.mock.calls[0][2].headers.Authorization).toBe(
      "Bearer live.jwt",
    );
    expect(getSessionToken()).toBeNull();
    expect(auth.user).toBeNull();
    expect(auth.error).toBe("");

    expect(alarms.q).toBe("");
    expect(alarms.total).toBe(0);
    expect(alarms.initialized).toBe(false);
    expect(ui.activeAlarmCount).toBe(0);
    expect(ui.connections[0].value).toBe("就绪");
  });

  it("sends no revoke request when there is no token at all", async () => {
    const post = vi.spyOn(apiClient, "post");
    const auth = useAuthStore();

    await auth.logout();

    expect(post).not.toHaveBeenCalled();
  });
});

describe("bootstrap", () => {
  it("keeps the token on 500 and network failures", async () => {
    const auth = useAuthStore();
    sessionStorage.setItem("dcm.jwt", "persist.jwt");
    const get = vi.spyOn(apiClient, "get");

    get.mockRejectedValueOnce(
      Object.assign(new Error("server error"), {
        response: { status: 500 },
        config: { url: "/auth/me" },
      }),
    );
    await auth.bootstrap();
    expect(getSessionToken()).toBe("persist.jwt");
    expect(auth.user).toBeNull();
    expect(auth.initialized).toBe(true);

    auth.initialized = false;
    get.mockRejectedValueOnce(new Error("network down"));
    await auth.bootstrap();
    expect(getSessionToken()).toBe("persist.jwt");
    expect(auth.initialized).toBe(true);
  });

  it("clears the token only on a 401", async () => {
    const auth = useAuthStore();
    sessionStorage.setItem("dcm.jwt", "expired.jwt");
    auth.user = {
      username: "tong",
      display_name: "管理员",
      role: "admin",
    };
    vi.spyOn(apiClient, "get").mockRejectedValueOnce(
      Object.assign(new Error("unauthorized"), {
        response: { status: 401 },
        config: { url: "/auth/me" },
      }),
    );

    await auth.bootstrap();

    expect(getSessionToken()).toBeNull();
    expect(auth.user).toBeNull();
    expect(auth.initialized).toBe(true);
  });

  it("dedupes concurrent bootstrap calls into one /auth/me request", async () => {
    const auth = useAuthStore();
    sessionStorage.setItem("dcm.jwt", "valid.jwt");
    let release;
    const get = vi.spyOn(apiClient, "get").mockImplementation(
      () =>
        new Promise((resolve) => {
          release = () =>
            resolve({
              data: {
                username: "tong",
                display_name: "管理员",
                role: "admin",
              },
            });
        }),
    );

    // Simulates App.vue onMounted racing the router beforeEach guard.
    const first = auth.bootstrap();
    const second = auth.bootstrap();
    release();
    await Promise.all([first, second]);

    expect(get).toHaveBeenCalledTimes(1);
    expect(get.mock.calls[0][0]).toBe("/auth/me");
    expect(auth.user.username).toBe("tong");
    expect(auth.initialized).toBe(true);
  });
});
