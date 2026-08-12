import { defineStore } from "pinia";

import {
  acknowledgeAlarms,
  closeAlarm as submitClose,
  fetchActiveAlarms,
  fetchAlarmDetail,
} from "../api/alarms.js";
import { REALTIME_EVENT } from "../api/realtime.js";
import { quickSilence as submitQuickSilence } from "../api/silences.js";

const REALTIME_REFRESH_MS = 300;
const SNAPSHOT_POLL_MS = 30_000;

export const useAlarmStore = defineStore("alarms", {
  state: () => ({
    items: [],
    total: 0,
    page: 1,
    pageSize: 10,
    levels: [],
    acked: null,
    q: "",
    // 默认按时间倒序（原型表头「时间 ↓」），与历史告警一致
    sort: "time",
    order: "desc",
    counts: emptyCounts(),
    countsError: "",
    selectedGuid: null,
    detail: null,
    initialized: false,
    loading: false,
    detailLoading: false,
    mutating: false,
    error: "",
    actionError: "",
    stopped: true,
    requestGeneration: 0,
    pageRequestId: 0,
    detailRequestId: 0,
    realtimeTimer: null,
    pollTimer: null,
    eventHandler: null,
  }),
  getters: {
    pageCount(state) {
      return Math.max(1, Math.ceil(state.total / state.pageSize));
    },
    selectedAlarm(state) {
      return state.items.find(
        (item) => item.guid === state.selectedGuid,
      ) || state.detail;
    },
  },
  actions: {
    async start() {
      this.stop();
      this.stopped = false;
      const generation = this.requestGeneration;
      this.eventHandler = (event) => this.onRealtimeEvent(event);
      window.addEventListener(REALTIME_EVENT, this.eventHandler);
      this.pollTimer = window.setInterval(() => {
        void this.load(generation);
      }, SNAPSHOT_POLL_MS);
      await this.load(generation);
      if (generation === this.requestGeneration && !this.stopped) {
        this.initialized = true;
      }
    },
    stop() {
      this.stopped = true;
      this.requestGeneration += 1;
      this.pageRequestId += 1;
      this.detailRequestId += 1;
      window.clearTimeout(this.realtimeTimer);
      window.clearInterval(this.pollTimer);
      this.realtimeTimer = null;
      this.pollTimer = null;
      if (this.eventHandler) {
        window.removeEventListener(REALTIME_EVENT, this.eventHandler);
      }
      this.eventHandler = null;
      this.loading = false;
      this.detailLoading = false;
    },
    async load(generation = this.requestGeneration) {
      if (generation !== this.requestGeneration || this.stopped) return;
      const requestId = this.pageRequestId + 1;
      this.pageRequestId = requestId;
      this.loading = true;
      // 当前筛选不含 level/status 条件时，"全部"计数可复用列表响应的
      // total，省掉一个重复的 count 请求。
      const reuseListTotal = this.levels.length === 0 && this.acked === null;
      const pagePromise = fetchActiveAlarms({
        levels: this.levels,
        acked: this.acked,
        q: this.q,
        page: this.page,
        pageSize: this.pageSize,
        sort: this.sort,
        order: this.order,
      });
      try {
        // counts 独立容错：任一计数请求失败只降级计数展示，不阻断列表
        const [page, counts] = await Promise.all([
          pagePromise,
          fetchAlarmCounts(
            this.q,
            reuseListTotal
              ? pagePromise.then((page) => page.total)
              : null,
          ).catch(() => null),
        ]);
        if (
          generation !== this.requestGeneration ||
          requestId !== this.pageRequestId ||
          this.stopped
        ) {
          return;
        }
        const lastPage = Math.max(
          1,
          Math.ceil(page.total / page.page_size),
        );
        if (page.page > lastPage) {
          this.page = lastPage;
          await this.load(generation);
          return;
        }
        this.items = page.items;
        this.total = page.total;
        this.page = page.page;
        this.pageSize = page.page_size;
        if (counts !== null) {
          this.counts = counts;
          this.countsError = "";
        } else {
          // 计数请求失败：保留列表数据，级别/状态计数降级为 "–"
          this.countsError = "级别与状态计数暂时不可用";
        }
        this.error = "";
        if (
          this.selectedGuid &&
          !page.items.some((item) => item.guid === this.selectedGuid)
        ) {
          this.clearSelection();
        }
      } catch {
        if (
          generation === this.requestGeneration &&
          requestId === this.pageRequestId &&
          !this.stopped
        ) {
          this.error = "活动告警暂时不可用";
        }
      } finally {
        if (
          generation === this.requestGeneration &&
          requestId === this.pageRequestId &&
          !this.stopped
        ) {
          this.loading = false;
        }
      }
    },
    async setLevel(level) {
      this.levels = level === null ? [] : [level];
      this.page = 1;
      await this.load();
    },
    async setStatus(acked) {
      this.acked = acked;
      this.page = 1;
      await this.load();
    },
    async setQuery(value) {
      this.q = typeof value === "string" ? value.trim() : "";
      this.page = 1;
      await this.load();
    },
    async setSort(sort) {
      if (this.sort === sort) {
        this.order = this.order === "asc" ? "desc" : "asc";
      } else {
        this.sort = sort;
        this.order = sort === "time" ? "desc" : "asc";
      }
      this.page = 1;
      await this.load();
    },
    async goToPage(page) {
      if (
        !Number.isInteger(page) ||
        page < 1 ||
        page > this.pageCount ||
        page === this.page
      ) {
        return;
      }
      this.page = page;
      await this.load();
    },
    async selectAlarm(guid) {
      if (this.selectedGuid === guid && this.detail) return;
      this.selectedGuid = guid;
      this.detail = null;
      const requestId = this.detailRequestId + 1;
      this.detailRequestId = requestId;
      this.detailLoading = true;
      try {
        const detail = await fetchAlarmDetail(guid);
        if (
          requestId !== this.detailRequestId ||
          this.selectedGuid !== guid ||
          this.stopped
        ) {
          return;
        }
        this.detail = detail;
      } catch {
        if (
          requestId === this.detailRequestId &&
          this.selectedGuid === guid &&
          !this.stopped
        ) {
          this.actionError = "告警详情暂时不可用";
        }
      } finally {
        if (requestId === this.detailRequestId) {
          this.detailLoading = false;
        }
      }
    },
    async refreshDetail() {
      const guid = this.selectedGuid;
      if (!guid) return;
      const requestId = this.detailRequestId + 1;
      this.detailRequestId = requestId;
      try {
        const detail = await fetchAlarmDetail(guid);
        if (
          requestId !== this.detailRequestId ||
          this.selectedGuid !== guid ||
          this.stopped
        ) {
          return;
        }
        this.detail = detail;
      } catch {
        // 实时事件触发的静默刷新失败时保留现有详情，不打断处理
      }
    },
    clearSelection() {
      this.selectedGuid = null;
      this.detail = null;
      this.detailRequestId += 1;
      this.detailLoading = false;
    },
    async acknowledge(guids, note) {
      this.mutating = true;
      this.actionError = "";
      let result;
      try {
        result = await acknowledgeAlarms(guids, note);
      } catch {
        this.actionError = "确认失败，请刷新后重试";
        this.mutating = false;
        throw new Error("alarm acknowledgement failed");
      }
      const selectedGuid = this.selectedGuid;
      try {
        await this.load();
        if (this.error) {
          this.actionError = "确认已提交，列表刷新失败，请稍后重试";
        }
        if (selectedGuid && this.selectedGuid === selectedGuid) {
          try {
            this.detail = await fetchAlarmDetail(selectedGuid);
          } catch {
            this.actionError = "确认已提交，详情刷新失败，请稍后重试";
          }
        }
      } catch {
        this.actionError = "确认已提交，列表刷新失败，请稍后重试";
      } finally {
        this.mutating = false;
      }
      return result.count;
    },
    async close(guid, note) {
      this.mutating = true;
      this.actionError = "";
      let result;
      try {
        result = await submitClose(guid, note);
      } catch {
        this.actionError = "关闭失败，请刷新后重试";
        this.mutating = false;
        throw new Error("alarm close failed");
      }
      this.clearSelection();
      try {
        await this.load();
        if (this.error) {
          this.actionError = "关闭已提交，列表刷新失败，请稍后重试";
        }
      } catch {
        this.actionError = "关闭已提交，列表刷新失败，请稍后重试";
      } finally {
        this.mutating = false;
      }
      return result;
    },
    async quickSilence(pointId, durationMin, reason) {
      this.mutating = true;
      this.actionError = "";
      let result;
      try {
        result = await submitQuickSilence({
          pointId,
          durationMin,
          reason,
        });
      } catch {
        this.actionError = "快速静默失败，请刷新后重试";
        this.mutating = false;
        throw new Error("quick silence failed");
      }
      const selectedGuid = this.selectedGuid;
      try {
        await this.load();
        if (this.error) {
          this.actionError = "静默已提交，列表刷新失败，请稍后重试";
        }
        if (selectedGuid && this.selectedGuid === selectedGuid) {
          try {
            this.detail = await fetchAlarmDetail(selectedGuid);
          } catch {
            this.actionError = "静默已提交，详情刷新失败，请稍后重试";
          }
        }
      } catch {
        this.actionError = "静默已提交，列表刷新失败，请稍后重试";
      } finally {
        this.mutating = false;
      }
      return result;
    },
    onRealtimeEvent(event) {
      const message = event?.detail;
      if (
        message?.ch !== "alarms" ||
        !["alarm", "update"].includes(message?.type) ||
        typeof message?.data?.guid !== "string"
      ) {
        return;
      }
      window.clearTimeout(this.realtimeTimer);
      const generation = this.requestGeneration;
      const eventGuid = message.data.guid;
      this.realtimeTimer = window.setTimeout(() => {
        void this.load(generation);
        // 事件命中已打开详情的告警时，一并刷新时间线/dedup_count
        if (eventGuid === this.selectedGuid) {
          void this.refreshDetail();
        }
      }, REALTIME_REFRESH_MS);
    },
  },
});

// allTotal 为 Promise 时复用列表响应的 total 作为"全部"计数，
// 为 null 时单独发起 count 请求。
async function fetchAlarmCounts(q = "", allTotal = null) {
  const requests = [
    allTotal ?? fetchCount({ q }),
    fetchCount({ q, acked: false }),
    fetchCount({ q, acked: true }),
    ...[1, 2, 3, 4, 5].map(
      (level) => fetchCount({ q, levels: [level] }),
    ),
  ];
  const [all, unacked, acked, ...levels] = await Promise.all(requests);
  return {
    status: { all, unacked, acked },
    level: Object.fromEntries(
      levels.map((count, index) => [index + 1, count]),
    ),
  };
}

async function fetchCount(filters = {}) {
  const page = await fetchActiveAlarms({
    ...filters,
    page: 1,
    pageSize: 1,
  });
  return page.total;
}

function emptyCounts() {
  return {
    status: { all: 0, unacked: 0, acked: 0 },
    level: { 1: 0, 2: 0, 3: 0, 4: 0, 5: 0 },
  };
}
