import { defineStore } from "pinia";

import {
  createSilenceRule,
  deleteSilenceRule,
  fetchSilenceRules,
  fetchSilenceScopeOptions,
  silenceRuleDraft,
  updateSilenceRule,
} from "../api/silences.js";

const POLL_MS = 30_000;

export const useSilenceStore = defineStore("silences", {
  state: () => ({
    rules: [],
    stateFilter: "active",
    scopeOptions: [],
    initialized: false,
    loading: false,
    mutating: false,
    error: "",
    actionError: "",
    stopped: true,
    generation: 0,
    requestId: 0,
    scopeRequestId: 0,
    pollTimer: null,
  }),
  actions: {
    async start() {
      this.stop();
      this.stopped = false;
      const generation = this.generation;
      this.pollTimer = window.setInterval(() => {
        void this.load(generation);
      }, POLL_MS);
      await this.load(generation);
      if (generation === this.generation && !this.stopped) {
        this.initialized = true;
      }
    },
    stop() {
      this.stopped = true;
      this.generation += 1;
      this.requestId += 1;
      this.scopeRequestId += 1;
      window.clearInterval(this.pollTimer);
      this.pollTimer = null;
      this.loading = false;
      this.mutating = false;
    },
    async load(generation = this.generation) {
      if (generation !== this.generation || this.stopped) return;
      const requestId = this.requestId + 1;
      this.requestId = requestId;
      this.loading = true;
      try {
        const rules = await fetchSilenceRules(this.stateFilter);
        if (
          generation !== this.generation ||
          requestId !== this.requestId ||
          this.stopped
        ) {
          return;
        }
        this.rules = rules;
        this.error = "";
      } catch {
        if (
          generation === this.generation &&
          requestId === this.requestId &&
          !this.stopped
        ) {
          this.error = "静默规则暂时不可用";
        }
      } finally {
        if (
          generation === this.generation &&
          requestId === this.requestId &&
          !this.stopped
        ) {
          this.loading = false;
        }
      }
    },
    async setStateFilter(state) {
      this.stateFilter = state;
      await this.load();
    },
    async searchScopes(scopeType, q = "") {
      const requestId = this.scopeRequestId + 1;
      this.scopeRequestId = requestId;
      try {
        const options = await fetchSilenceScopeOptions({
          scopeType,
          q,
          limit: 20,
        });
        if (requestId === this.scopeRequestId) {
          this.scopeOptions = options;
        }
      } catch {
        if (requestId === this.scopeRequestId) {
          this.scopeOptions = [];
          this.actionError = "对象搜索暂时不可用";
        }
      }
    },
    async save(draft, ruleId = null) {
      this.mutating = true;
      this.actionError = "";
      let result;
      try {
        result = ruleId === null
          ? await createSilenceRule(draft)
          : await updateSilenceRule(ruleId, draft);
      } catch {
        this.actionError = ruleId === null
          ? "创建静默规则失败"
          : "更新静默规则失败";
        this.mutating = false;
        throw new Error(this.actionError);
      }
      try {
        await this.load();
        if (this.error) {
          this.actionError = "规则已保存，列表刷新失败，请稍后重试";
        }
      } catch {
        this.actionError = "规则已保存，列表刷新失败，请稍后重试";
      } finally {
        this.mutating = false;
      }
      return result;
    },
    async toggle(rule) {
      return this.save(
        {
          ...silenceRuleDraft(rule),
          enabled: !rule.enabled,
        },
        rule.id,
      );
    },
    async remove(ruleId) {
      this.mutating = true;
      this.actionError = "";
      try {
        await deleteSilenceRule(ruleId);
      } catch {
        this.actionError = "删除静默规则失败";
        this.mutating = false;
        throw new Error(this.actionError);
      }
      try {
        await this.load();
        if (this.error) {
          this.actionError = "规则已删除，列表刷新失败，请稍后重试";
        }
      } catch {
        this.actionError = "规则已删除，列表刷新失败，请稍后重试";
      } finally {
        this.mutating = false;
      }
    },
  },
});
