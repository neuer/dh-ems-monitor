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

export const useAuthStore = defineStore("auth", {
  state: () => ({
    initialized: false,
    busy: false,
    user: null,
    error: "",
  }),
  actions: {
    async bootstrap() {
      const token = getSessionToken();
      if (!token) {
        this.initialized = true;
        return;
      }
      try {
        this.user = await fetchCurrentUser();
      } catch {
        clearSessionToken();
        this.user = null;
      } finally {
        this.initialized = true;
      }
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
      const token = getSessionToken() || takeExpiringToken();
      await revokeSession(token);
      clearSessionToken();
      this.user = null;
      this.error = "";
    },
  },
});
