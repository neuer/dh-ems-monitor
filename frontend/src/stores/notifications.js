import { defineStore } from "pinia";

import {
  createNotifyGroup,
  deleteNotifyGroup,
  fetchNotificationLogs,
  fetchNotificationTemplate,
  fetchNotifyGroups,
  fetchNotifyMatrix,
  sendNotificationTest,
  updateNotifyGroup,
  updateNotifyMatrix,
} from "../api/notifications.js";


const POLL_MS = 30_000;


export const useNotificationStore = defineStore("notifications", {
  state: () => ({
    matrix: [],
    groups: [],
    preview: null,
    previewLevel: 1,
    configInitialized: false,
    configLoading: false,
    configStopped: true,
    configGeneration: 0,
    configRequestId: 0,
    configTimer: null,
    previewRequestId: 0,
    mutating: false,
    error: "",
    actionError: "",
    lastTest: null,
    logs: [],
    logTotal: 0,
    logPage: 1,
    logPageSize: 10,
    logFilters: {
      channel: null,
      status: null,
      kind: null,
      q: "",
    },
    logInitialized: false,
    logLoading: false,
    logStopped: true,
    logGeneration: 0,
    logRequestId: 0,
    logTimer: null,
    logError: "",
  }),
  actions: {
    async startConfig() {
      this.stopConfig();
      this.configStopped = false;
      const generation = this.configGeneration;
      this.configTimer = window.setInterval(() => {
        void this.loadConfig(generation);
      }, POLL_MS);
      await this.loadConfig(generation);
      if (
        generation === this.configGeneration
        && !this.configStopped
      ) {
        this.configInitialized = true;
      }
    },
    stopConfig() {
      this.configStopped = true;
      this.configGeneration += 1;
      this.configRequestId += 1;
      this.previewRequestId += 1;
      window.clearInterval(this.configTimer);
      this.configTimer = null;
      this.configLoading = false;
      this.mutating = false;
    },
    async loadConfig(generation = this.configGeneration) {
      if (
        generation !== this.configGeneration
        || this.configStopped
      ) {
        return;
      }
      const requestId = this.configRequestId + 1;
      this.configRequestId = requestId;
      this.configLoading = true;
      try {
        const [matrix, groups, preview] = await Promise.all([
          fetchNotifyMatrix(),
          fetchNotifyGroups(),
          fetchNotificationTemplate(this.previewLevel),
        ]);
        if (
          generation !== this.configGeneration
          || requestId !== this.configRequestId
          || this.configStopped
        ) {
          return;
        }
        this.matrix = matrix;
        this.groups = groups;
        this.preview = preview;
        this.error = "";
      } catch {
        if (
          generation === this.configGeneration
          && requestId === this.configRequestId
          && !this.configStopped
        ) {
          this.error = "通知配置暂时不可用";
        }
      } finally {
        if (
          generation === this.configGeneration
          && requestId === this.configRequestId
          && !this.configStopped
        ) {
          this.configLoading = false;
        }
      }
    },
    async setPreviewLevel(level) {
      this.previewLevel = level;
      // 快速连点级别按钮时，旧响应不得覆盖新预览
      const requestId = this.previewRequestId + 1;
      this.previewRequestId = requestId;
      try {
        const preview = await fetchNotificationTemplate(level);
        if (requestId !== this.previewRequestId) return;
        this.preview = preview;
        this.actionError = "";
      } catch {
        if (requestId === this.previewRequestId) {
          this.actionError = "模板预览暂时不可用";
        }
      }
    },
    async saveMatrix(rows) {
      this.mutating = true;
      this.actionError = "";
      let saved;
      try {
        saved = await updateNotifyMatrix(rows);
        this.matrix = saved;
      } catch {
        this.actionError = "保存通知矩阵失败";
        this.mutating = false;
        throw new Error(this.actionError);
      }
      try {
        await this.loadConfig();
        if (this.error) {
          this.actionError = "矩阵已保存，配置刷新失败，请稍后重试";
        }
      } catch {
        this.actionError = "矩阵已保存，配置刷新失败，请稍后重试";
      } finally {
        this.mutating = false;
      }
      return saved;
    },
    async saveGroup(draft, groupId = null) {
      this.mutating = true;
      this.actionError = "";
      let saved;
      try {
        saved = groupId === null
          ? await createNotifyGroup(draft)
          : await updateNotifyGroup(groupId, draft);
      } catch (error) {
        // API 层校验抛 TypeError（带字段信息），透传到界面便于定位
        const fallback = groupId === null
          ? "创建通知组失败"
          : "更新通知组失败";
        this.actionError = error instanceof TypeError && error.message
          ? `${fallback}：${error.message}`
          : fallback;
        this.mutating = false;
        throw new Error(this.actionError, { cause: error });
      }
      const index = this.groups.findIndex((group) => group.id === saved.id);
      if (index < 0) this.groups = [...this.groups, saved];
      else {
        this.groups = this.groups.map((group) =>
          group.id === saved.id ? saved : group,
        );
      }
      try {
        await this.loadConfig();
        if (this.error) {
          this.actionError = "通知组已保存，配置刷新失败，请稍后重试";
        }
      } catch {
        this.actionError = "通知组已保存，配置刷新失败，请稍后重试";
      } finally {
        this.mutating = false;
      }
      return saved;
    },
    async removeGroup(groupId) {
      this.mutating = true;
      this.actionError = "";
      try {
        await deleteNotifyGroup(groupId);
      } catch {
        this.actionError = "删除通知组失败；被矩阵引用的组不能删除";
        this.mutating = false;
        throw new Error(this.actionError);
      }
      this.groups = this.groups.filter((group) => group.id !== groupId);
      try {
        await this.loadConfig();
        if (this.error) {
          this.actionError = "通知组已删除，配置刷新失败，请稍后重试";
        }
      } catch {
        this.actionError = "通知组已删除，配置刷新失败，请稍后重试";
      } finally {
        this.mutating = false;
      }
    },
    async sendTest(payload) {
      this.mutating = true;
      this.actionError = "";
      try {
        this.lastTest = await sendNotificationTest(payload);
        return this.lastTest;
      } catch (error) {
        // API 层校验抛 TypeError（如含链接的文本），透传具体原因
        this.actionError = error instanceof TypeError && error.message
          ? `渠道测试发送失败：${error.message}`
          : "渠道测试发送失败";
        throw new Error(this.actionError, { cause: error });
      } finally {
        this.mutating = false;
      }
    },
    async startLogs() {
      this.stopLogs();
      this.logStopped = false;
      const generation = this.logGeneration;
      this.logTimer = window.setInterval(() => {
        void this.loadLogs(generation);
      }, POLL_MS);
      await this.loadLogs(generation);
      if (
        generation === this.logGeneration
        && !this.logStopped
      ) {
        this.logInitialized = true;
      }
    },
    stopLogs() {
      this.logStopped = true;
      this.logGeneration += 1;
      this.logRequestId += 1;
      window.clearInterval(this.logTimer);
      this.logTimer = null;
      this.logLoading = false;
    },
    async loadLogs(generation = this.logGeneration) {
      if (
        generation !== this.logGeneration
        || this.logStopped
      ) {
        return;
      }
      const requestId = this.logRequestId + 1;
      this.logRequestId = requestId;
      this.logLoading = true;
      try {
        const result = await fetchNotificationLogs({
          ...this.logFilters,
          page: this.logPage,
          pageSize: this.logPageSize,
        });
        if (
          generation !== this.logGeneration
          || requestId !== this.logRequestId
          || this.logStopped
        ) {
          return;
        }
        const lastPage = Math.max(
          1,
          Math.ceil(result.total / result.page_size),
        );
        if (this.logPage > lastPage) {
          this.logPage = lastPage;
          await this.loadLogs(generation);
          return;
        }
        this.logs = result.items;
        this.logTotal = result.total;
        this.logError = "";
      } catch {
        if (
          generation === this.logGeneration
          && requestId === this.logRequestId
          && !this.logStopped
        ) {
          this.logError = "通知记录暂时不可用";
        }
      } finally {
        if (
          generation === this.logGeneration
          && requestId === this.logRequestId
          && !this.logStopped
        ) {
          this.logLoading = false;
        }
      }
    },
    async setLogFilters(filters) {
      this.logFilters = {
        ...this.logFilters,
        ...filters,
      };
      this.logPage = 1;
      await this.loadLogs();
    },
    async setLogPage(page) {
      this.logPage = page;
      await this.loadLogs();
    },
  },
});
