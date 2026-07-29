import { defineStore } from "pinia";

import {
  authenticate,
  fetchCurrentUser,
  revokeSession,
} from "../api/auth.js";
import {
  clearSessionToken,
  getSessionToken,
  setSessionToken,
  takeExpiringToken,
} from "../api/session.js";

import { resetDomainStores } from "./reset.js";

// In-flight guards shared across store instances so App.vue and the router
// guard cannot double-fire bootstrap/logout for the same session.
let bootstrapPromise = null;
let logoutPromise = null;

export const useAuthStore = defineStore("auth", {
  state: () => ({
    initialized: false,
    busy: false,
    user: null,
    error: "",
  }),
  actions: {
    async bootstrap() {
      if (!bootstrapPromise) {
        bootstrapPromise = (async () => {
          const token = getSessionToken();
          if (!token) {
            this.initialized = true;
            return;
          }
          try {
            this.user = await fetchCurrentUser();
          } catch (error) {
            // Only a 401 proves the session is gone; transient failures
            // (network, 5xx) must keep the token for the next retry.
            if (error?.response?.status === 401) {
              clearSessionToken();
              this.user = null;
            }
          } finally {
            this.initialized = true;
          }
        })().finally(() => {
          bootstrapPromise = null;
        });
      }
      await bootstrapPromise;
    },
    async retryBootstrap() {
      // 登录页"有 token 但 user 为空"（bootstrap 遇瞬时 5xx/网络失败）
      // 时静默重试一次；并发重入由 bootstrap 的单例 Promise 吸收。
      if (!this.initialized || this.user || !getSessionToken()) {
        return;
      }
      await this.bootstrap();
    },
    async login(username, password) {
      this.busy = true;
      this.error = "";
      try {
        const result = await authenticate(username, password);
        setSessionToken(result.token);
        this.user = result.user;
      } catch {
        this.error = "用户名或密码错误，或认证服务暂不可用";
        throw new Error("authentication failed");
      } finally {
        this.busy = false;
        this.initialized = true;
      }
    },
    async logout() {
      if (!logoutPromise) {
        logoutPromise = (async () => {
          const token = getSessionToken() || takeExpiringToken();
          await revokeSession(token);
          clearSessionToken();
          this.user = null;
          this.error = "";
          resetDomainStores();
        })().finally(() => {
          logoutPromise = null;
        });
      }
      await logoutPromise;
    },
  },
});
