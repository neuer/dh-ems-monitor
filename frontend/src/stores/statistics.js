import { defineStore } from "pinia";

import { fetchAlarmStatistics } from "../api/statistics.js";
import { REALTIME_EVENT } from "../api/realtime.js";
import {
  shanghaiInputToIso,
  toShanghaiInput,
} from "./trends.js";


const RANGE_MS = {
  "7d": 7 * 24 * 60 * 60 * 1_000,
  "30d": 30 * 24 * 60 * 60 * 1_000,
};
const MAX_RANGE_MS = 365 * 24 * 60 * 60 * 1_000;
const REALTIME_REFRESH_MS = 300;
const POLL_MS = 30_000;


export const useStatisticsStore = defineStore("statistics", {
  state: () => ({
    stats: null,
    range: "30d",
    customStart: "",
    customEnd: "",
    includeSilenced: false,
    begin: "",
    end: "",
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
  actions: {
    async start() {
      this.stop();
      this.stopped = false;
      const generation = this.generation;
      this.eventHandler = (event) => this.onRealtimeEvent(
        event,
        generation,
      );
      window.addEventListener(REALTIME_EVENT, this.eventHandler);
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
      let range;
      try {
        range = this.rangeWindow();
      } catch {
        if (
          generation === this.generation
          && requestId === this.requestId
          && !this.stopped
        ) {
          this.error = "请输入有效的上海时间";
          this.loading = false;
        }
        return;
      }
      try {
        const result = await fetchAlarmStatistics({
          ...range,
          includeSilenced: this.includeSilenced,
        });
        if (
          generation !== this.generation
          || requestId !== this.requestId
          || this.stopped
        ) {
          return;
        }
        this.stats = result;
        this.begin = range.begin;
        this.end = range.end;
        this.error = "";
      } catch {
        if (
          generation === this.generation
          && requestId === this.requestId
          && !this.stopped
        ) {
          this.error = "告警统计暂时不可用";
        }
      } finally {
        if (
          generation === this.generation
          && requestId === this.requestId
          && !this.stopped
        ) {
          this.loading = false;
        }
      }
    },
    async setPresetRange(range) {
      if (!Object.hasOwn(RANGE_MS, range)) return;
      this.range = range;
      await this.load();
    },
    setDefaultCustomRange(now = Date.now()) {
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
      this.range = "custom";
      await this.load();
      return true;
    },
    rangeWindow(now = Date.now()) {
      if (this.range === "custom") {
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
    async setIncludeSilenced(value) {
      if (typeof value !== "boolean") return;
      this.includeSilenced = value;
      await this.load();
    },
    onRealtimeEvent(event, generation) {
      const message = event?.detail;
      if (
        generation !== this.generation
        || this.stopped
        || message?.ch !== "alarms"
        || !["alarm", "update"].includes(message?.type)
        || typeof message?.data?.guid !== "string"
      ) {
        return;
      }
      window.clearTimeout(this.realtimeTimer);
      this.realtimeTimer = window.setTimeout(() => {
        this.realtimeTimer = null;
        void this.load(generation);
      }, REALTIME_REFRESH_MS);
    },
  },
});
