import { defineStore } from "pinia";

import {
  fetchAuditLogs,
  fetchSystemHealth,
  fetchSystemJobs,
  fetchSystemSettings,
  runSystemBackfill,
  runSystemInitialization,
  runSystemSync,
  updateSystemSettings,
} from "../api/system.js";


export const useSystemStore = defineStore("system", {
  state: () => ({
    health: null,
    jobs: { sync: [], backfill: [] },
    initialized: false,
    statusLoading: false,
    statusError: "",
    settings: null,
    settingsLoaded: false,
    settingsLoading: false,
    settingsError: "",
    audit: {
      page: 1,
      page_size: 20,
      total: 0,
      items: [],
    },
    auditLoaded: false,
    auditLoading: false,
    auditError: "",
    actionBusy: false,
    actionError: "",
    statusTimer: null,
    statusGeneration: 0,
    auditRequestId: 0,
  }),
  actions: {
    async refreshStatus(generation = this.statusGeneration) {
      if (this.statusLoading) return;
      this.statusLoading = true;
      try {
        const [health, jobs] = await Promise.all([
          fetchSystemHealth(),
          fetchSystemJobs("all"),
        ]);
        // A response that was in flight across stopStatus() must not
        // overwrite the post-stop state.
        if (generation !== this.statusGeneration) return;
        this.health = health;
        this.jobs = jobs;
        this.statusError = "";
        this.initialized = true;
      } catch {
        if (generation === this.statusGeneration) {
          this.statusError = "系统状态暂不可用";
        }
      } finally {
        if (generation === this.statusGeneration) {
          this.statusLoading = false;
        }
      }
    },
    async startStatus() {
      const generation = this.statusGeneration + 1;
      this.statusGeneration = generation;
      await this.refreshStatus(generation);
      if (
        generation === this.statusGeneration
        && this.statusTimer === null
      ) {
        this.statusTimer = window.setInterval(() => {
          void this.refreshStatus(generation);
        }, 5_000);
      }
    },
    stopStatus() {
      this.statusGeneration += 1;
      if (this.statusTimer !== null) {
        window.clearInterval(this.statusTimer);
        this.statusTimer = null;
      }
      this.statusLoading = false;
    },
    async manualSync() {
      return this.runAction(async () => {
        const result = await runSystemSync();
        await this.refreshStatus();
        return result;
      });
    },
    async initialize(payload) {
      return this.runAction(async () => {
        const result = await runSystemInitialization(payload);
        await this.refreshStatus();
        return result;
      });
    },
    async backfill(payload) {
      return this.runAction(async () => {
        const result = await runSystemBackfill(payload);
        await this.refreshStatus();
        return result;
      });
    },
    async runAction(callback) {
      if (this.actionBusy) throw new Error("system action is busy");
      this.actionBusy = true;
      this.actionError = "";
      try {
        return await callback();
      } catch (error) {
        const detail = error?.response?.data?.detail;
        this.actionError = typeof detail === "string" && detail
          ? `任务提交失败：${detail}`
          : "任务提交失败，请核对参数或稍后重试";
        throw new Error("system action failed", { cause: error });
      } finally {
        this.actionBusy = false;
      }
    },
    async loadSettings() {
      if (this.settingsLoading) return;
      this.settingsLoading = true;
      try {
        this.settings = await fetchSystemSettings();
        this.settingsLoaded = true;
        this.settingsError = "";
      } catch {
        this.settingsError = "系统设置暂不可用";
      } finally {
        this.settingsLoading = false;
      }
    },
    async saveSettings(patch) {
      if (this.settingsLoading) {
        throw new Error("settings request is busy");
      }
      this.settingsLoading = true;
      this.settingsError = "";
      try {
        this.settings = await updateSystemSettings(patch);
        this.settingsLoaded = true;
        return this.settings;
      } catch (error) {
        const detail = error?.response?.data?.detail;
        this.settingsError = typeof detail === "string" && detail
          ? `保存失败：${detail}`
          : "保存失败，请核对设置值";
        throw new Error("settings update failed", { cause: error });
      } finally {
        this.settingsLoading = false;
      }
    },
    async loadAudit(filters = {}) {
      // requestId 递增守卫：并发筛选时旧响应不得覆盖新筛选结果
      const requestId = this.auditRequestId + 1;
      this.auditRequestId = requestId;
      this.auditLoading = true;
      try {
        const audit = await fetchAuditLogs(filters);
        if (requestId !== this.auditRequestId) return;
        this.audit = audit;
        this.auditLoaded = true;
        this.auditError = "";
      } catch {
        if (requestId === this.auditRequestId) {
          this.auditError = "审计日志暂不可用";
        }
      } finally {
        if (requestId === this.auditRequestId) {
          this.auditLoading = false;
        }
      }
    },
  },
});
