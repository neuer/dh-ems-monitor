import { defineStore } from "pinia";

import { fetchAlarmHistory } from "../api/alarms.js";
import { REALTIME_EVENT } from "../api/realtime.js";
import {
  shanghaiInputToIso,
  toShanghaiInput,
} from "./trends.js";

const RANGE_MS = {
  "24h": 24 * 60 * 60 * 1_000,
  "7d": 7 * 24 * 60 * 60 * 1_000,
  "30d": 30 * 24 * 60 * 60 * 1_000,
};
const MAX_RANGE_MS = 365 * 24 * 60 * 60 * 1_000;
const REALTIME_REFRESH_MS = 300;
const SNAPSHOT_POLL_MS = 30_000;

export const useHistoryStore = defineStore("history", {
  state: () => ({
    items: [],
    total: 0,
    page: 1,
    pageSize: 10,
    range: "30d",
    customStart: "",
    customEnd: "",
    routedBegin: null,
    routedEnd: null,
    levels: [],
    types: [],
    recovered: null,
    acked: null,
    includeSilenced: true,
    q: "",
    sort: "time",
    order: "desc",
    initialized: false,
    loading: false,
    error: "",
    stopped: true,
    generation: 0,
    requestId: 0,
    realtimeTimer: null,
    pollTimer: null,
    eventHandler: null,
  }),
  getters: {
    pageCount(state) {
      return Math.max(1, Math.ceil(state.total / state.pageSize));
    },
    hasFilters(state) {
      return Boolean(
        state.levels.length ||
        state.types.length ||
        state.recovered !== null ||
        state.acked !== null ||
        !state.includeSilenced ||
        state.q,
      );
    },
  },
  actions: {
    async start() {
      this.stop();
      this.stopped = false;
      const generation = this.generation;
      this.eventHandler = (event) => this.onRealtimeEvent(event);
      window.addEventListener(REALTIME_EVENT, this.eventHandler);
      this.pollTimer = window.setInterval(() => {
        void this.load(generation);
      }, SNAPSHOT_POLL_MS);
      await this.load(generation);
      if (generation === this.generation && !this.stopped) {
        this.initialized = true;
      }
    },
    stop() {
      this.stopped = true;
      this.generation += 1;
      this.requestId += 1;
      window.clearTimeout(this.realtimeTimer);
      window.clearInterval(this.pollTimer);
      this.realtimeTimer = null;
      this.pollTimer = null;
      if (this.eventHandler) {
        window.removeEventListener(REALTIME_EVENT, this.eventHandler);
      }
      this.eventHandler = null;
      this.loading = false;
    },
    async load(generation = this.generation) {
      if (generation !== this.generation || this.stopped) return;
      const requestId = this.requestId + 1;
      this.requestId = requestId;
      this.loading = true;
      try {
        const window = this.rangeWindow();
        const result = await fetchAlarmHistory({
          ...window,
          levels: this.levels,
          types: this.types,
          recovered: this.recovered,
          acked: this.acked,
          includeSilenced: this.includeSilenced,
          q: this.q,
          page: this.page,
          pageSize: this.pageSize,
          sort: this.sort,
          order: this.order,
        });
        if (
          generation !== this.generation ||
          requestId !== this.requestId ||
          this.stopped
        ) {
          return;
        }
        const lastPage = Math.max(
          1,
          Math.ceil(result.total / result.page_size),
        );
        if (result.page > lastPage) {
          this.page = lastPage;
          await this.load(generation);
          return;
        }
        this.items = result.items;
        this.total = result.total;
        this.page = result.page;
        this.pageSize = result.page_size;
        this.error = "";
      } catch {
        if (
          generation === this.generation &&
          requestId === this.requestId &&
          !this.stopped
        ) {
          this.error = "历史告警暂时不可用";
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
    async setPresetRange(range) {
      if (!Object.hasOwn(RANGE_MS, range)) return;
      this.range = range;
      this.routedBegin = null;
      this.routedEnd = null;
      this.page = 1;
      await this.load();
    },
    setDefaultCustomRange(now = Date.now()) {
      this.routedBegin = null;
      this.routedEnd = null;
      this.customEnd = toShanghaiInput(now);
      this.customStart = toShanghaiInput(now - RANGE_MS["30d"]);
    },
    async applyCustomRange({ start, end }) {
      let begin;
      let finish;
      try {
        begin = shanghaiInputToIso(start);
        finish = shanghaiInputToIso(end);
      } catch {
        this.error = "请输入有效的上海时间";
        return false;
      }
      const span = Date.parse(finish) - Date.parse(begin);
      if (span <= 0 || span > MAX_RANGE_MS) {
        this.error = "自定义时间范围需大于 0 且不超过 365 天";
        return false;
      }
      this.customStart = start;
      this.customEnd = end;
      this.routedBegin = null;
      this.routedEnd = null;
      this.range = "custom";
      this.page = 1;
      await this.load();
      return true;
    },
    rangeWindow(now = Date.now()) {
      if (this.range === "custom") {
        if (this.routedBegin !== null && this.routedEnd !== null) {
          return {
            begin: this.routedBegin,
            end: this.routedEnd,
          };
        }
        return {
          begin: shanghaiInputToIso(this.customStart),
          end: shanghaiInputToIso(this.customEnd),
        };
      }
      const end = new Date(now + 1_000);
      return {
        begin: new Date(
          end.getTime() - RANGE_MS[this.range],
        ).toISOString(),
        end: end.toISOString(),
      };
    },
    applyRouteQuery(query) {
      if (
        query === null
        || typeof query !== "object"
        || Array.isArray(query)
      ) {
        return false;
      }
      const q = typeof query.q === "string" ? query.q.trim() : "";
      const begin = typeof query.begin === "string" ? query.begin : "";
      const end = typeof query.end === "string" ? query.end : "";
      const include = query.include_silenced;
      const beginTime = Date.parse(begin);
      const endTime = Date.parse(end);
      if (
        !q
        || q.length > 256
        || !/(?:Z|[+-]\d{2}:\d{2})$/u.test(begin)
        || !/(?:Z|[+-]\d{2}:\d{2})$/u.test(end)
        || !Number.isFinite(beginTime)
        || !Number.isFinite(endTime)
        || endTime <= beginTime
        || endTime - beginTime > MAX_RANGE_MS
        || !["true", "false"].includes(include)
      ) {
        return false;
      }
      this.q = q;
      this.range = "custom";
      this.customStart = toShanghaiInput(beginTime);
      this.customEnd = toShanghaiInput(endTime);
      this.routedBegin = new Date(beginTime).toISOString();
      this.routedEnd = new Date(endTime).toISOString();
      this.includeSilenced = include === "true";
      this.page = 1;
      return true;
    },
    async setLevels(levels) {
      this.levels = uniqueSorted(levels);
      this.page = 1;
      await this.load();
    },
    async toggleLevel(level) {
      await this.setLevels(toggleValue(this.levels, level));
    },
    async setTypes(types) {
      this.types = uniqueSorted(types);
      this.page = 1;
      await this.load();
    },
    async toggleType(eventType) {
      await this.setTypes(toggleValue(this.types, eventType));
    },
    async setRecovered(value) {
      this.recovered = value;
      this.page = 1;
      await this.load();
    },
    async setAcked(value) {
      this.acked = value;
      this.page = 1;
      await this.load();
    },
    async setIncludeSilenced(value) {
      this.includeSilenced = value;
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
    async resetFilters() {
      this.levels = [];
      this.types = [];
      this.recovered = null;
      this.acked = null;
      this.includeSilenced = true;
      this.q = "";
      this.sort = "time";
      this.order = "desc";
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
      const generation = this.generation;
      this.realtimeTimer = window.setTimeout(() => {
        void this.load(generation);
      }, REALTIME_REFRESH_MS);
    },
  },
});

function toggleValue(values, value) {
  return values.includes(value)
    ? values.filter((item) => item !== value)
    : [...values, value];
}

function uniqueSorted(values) {
  return [...new Set(values)].sort((left, right) => left - right);
}
