import { defineStore } from "pinia";

import {
  createWebhook,
  deleteWebhook,
  fetchWebhookDeliveries,
  fetchWebhooks,
  testWebhook,
  updateWebhook,
} from "../api/webhooks.js";

export const useWebhookStore = defineStore("webhooks", {
  state: () => ({
    endpoints: [],
    initialized: false,
    loading: false,
    mutating: false,
    error: "",
    actionError: "",
    requestId: 0,
    // 投递流水（按端点展开查看）
    deliveriesEndpointId: null,
    deliveries: [],
    deliveriesTotal: 0,
    deliveriesPage: 1,
    deliveriesPageSize: 10,
    deliveriesLoading: false,
    deliveriesError: "",
    deliveriesRequestId: 0,
    testingId: null,
  }),
  actions: {
    async start() {
      await this.load();
      this.initialized = true;
    },
    stop() {
      this.requestId += 1;
      this.deliveriesRequestId += 1;
      this.loading = false;
      this.mutating = false;
      this.deliveriesLoading = false;
    },
    async load() {
      const requestId = this.requestId + 1;
      this.requestId = requestId;
      this.loading = true;
      try {
        const endpoints = await fetchWebhooks();
        if (requestId !== this.requestId) return;
        this.endpoints = endpoints;
        this.error = "";
      } catch {
        if (requestId === this.requestId) {
          this.error = "Webhook 端点暂时不可用";
        }
      } finally {
        if (requestId === this.requestId) {
          this.loading = false;
        }
      }
    },
    async save(draft, endpointId = null) {
      this.mutating = true;
      this.actionError = "";
      let result;
      try {
        result = endpointId === null
          ? await createWebhook(draft)
          : await updateWebhook(endpointId, draft);
      } catch (cause) {
        this.actionError = cause instanceof TypeError
          ? `${endpointId === null ? "创建" : "更新"} Webhook 端点失败：${cause.message}`
          : endpointId === null
            ? "创建 Webhook 端点失败"
            : "更新 Webhook 端点失败";
        this.mutating = false;
        throw new Error(this.actionError, { cause });
      }
      try {
        await this.load();
        if (this.error) {
          this.actionError = "端点已保存，列表刷新失败，请稍后重试";
        }
      } catch {
        this.actionError = "端点已保存，列表刷新失败，请稍后重试";
      } finally {
        this.mutating = false;
      }
      return result;
    },
    async toggle(endpoint) {
      return this.save(
        {
          name: endpoint.name,
          url: endpoint.url,
          secret: null,
          enabled: !endpoint.enabled,
          level_filter: endpoint.level_filter,
          event_filter: endpoint.event_filter,
        },
        endpoint.id,
      );
    },
    async remove(endpointId) {
      this.mutating = true;
      this.actionError = "";
      try {
        await deleteWebhook(endpointId);
      } catch {
        this.actionError = "删除 Webhook 端点失败";
        this.mutating = false;
        throw new Error(this.actionError);
      }
      try {
        await this.load();
        if (this.error) {
          this.actionError = "端点已删除，列表刷新失败，请稍后重试";
        }
      } catch {
        this.actionError = "端点已删除，列表刷新失败，请稍后重试";
      } finally {
        this.mutating = false;
      }
    },
    async sendTest(endpointId) {
      integerGuard(endpointId);
      this.testingId = endpointId;
      this.actionError = "";
      try {
        return await testWebhook(endpointId);
      } catch {
        this.actionError = "测试事件发送失败";
        throw new Error(this.actionError);
      } finally {
        this.testingId = null;
      }
    },
    async openDeliveries(endpointId) {
      integerGuard(endpointId);
      this.deliveriesEndpointId = endpointId;
      this.deliveriesPage = 1;
      await this.loadDeliveries();
    },
    closeDeliveries() {
      this.deliveriesEndpointId = null;
      this.deliveries = [];
      this.deliveriesError = "";
      this.deliveriesRequestId += 1;
    },
    async setDeliveriesPage(page) {
      this.deliveriesPage = page;
      await this.loadDeliveries();
    },
    async loadDeliveries() {
      if (this.deliveriesEndpointId === null) return;
      const requestId = this.deliveriesRequestId + 1;
      this.deliveriesRequestId = requestId;
      this.deliveriesLoading = true;
      try {
        const result = await fetchWebhookDeliveries({
          endpointId: this.deliveriesEndpointId,
          page: this.deliveriesPage,
          pageSize: this.deliveriesPageSize,
        });
        if (requestId !== this.deliveriesRequestId) return;
        this.deliveries = result.items;
        this.deliveriesTotal = result.total;
        this.deliveriesPage = result.page;
        this.deliveriesError = "";
      } catch {
        if (requestId === this.deliveriesRequestId) {
          this.deliveriesError = "投递流水暂时不可用";
        }
      } finally {
        if (requestId === this.deliveriesRequestId) {
          this.deliveriesLoading = false;
        }
      }
    },
  },
});

function integerGuard(value) {
  if (!Number.isInteger(value) || value < 1) {
    throw new TypeError("invalid endpoint id");
  }
}
