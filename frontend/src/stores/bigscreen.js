import { defineStore } from "pinia";

import { fetchBigscreen } from "../api/bigscreen.js";
import { REALTIME_EVENT } from "../api/realtime.js";


const SNAPSHOT_POLL_MS = 30_000;
const REALTIME_REFRESH_MS = 300;


export const useBigscreenStore = defineStore("bigscreen", {
  state: () => ({
    snapshot: null,
    loading: false,
    error: "",
    stopped: true,
    generation: 0,
    requestId: 0,
    pollTimer: null,
    refreshTimer: null,
    eventHandler: null,
  }),
  actions: {
    async start() {
      this.stop();
      this.stopped = false;
      const generation = this.generation;
      this.eventHandler = (event) => this.onRealtimeEvent(event);
      window.addEventListener(REALTIME_EVENT, this.eventHandler);
      await this.refresh(generation);
      if (generation !== this.generation || this.stopped) return;
      this.pollTimer = window.setInterval(() => {
        void this.refresh(generation);
      }, SNAPSHOT_POLL_MS);
    },
    stop() {
      this.stopped = true;
      this.generation += 1;
      this.requestId += 1;
      window.clearInterval(this.pollTimer);
      window.clearTimeout(this.refreshTimer);
      this.pollTimer = null;
      this.refreshTimer = null;
      if (this.eventHandler) {
        window.removeEventListener(
          REALTIME_EVENT,
          this.eventHandler,
        );
      }
      this.eventHandler = null;
      this.loading = false;
    },
    async refresh(generation = this.generation) {
      if (generation !== this.generation || this.stopped) return false;
      const requestId = this.requestId + 1;
      this.requestId = requestId;
      this.loading = this.snapshot === null;
      try {
        const snapshot = await fetchBigscreen();
        if (
          generation !== this.generation
          || requestId !== this.requestId
          || this.stopped
        ) {
          return false;
        }
        this.snapshot = snapshot;
        this.error = "";
        return true;
      } catch {
        if (
          generation === this.generation
          && requestId === this.requestId
          && !this.stopped
        ) {
          this.error = "大屏热力与指标数据暂时不可用";
        }
        return false;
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
    onRealtimeEvent(event) {
      const message = event?.detail;
      if (
        message?.ch !== "overview"
        || message?.type !== "stats"
        || this.stopped
      ) {
        return;
      }
      window.clearTimeout(this.refreshTimer);
      const generation = this.generation;
      this.refreshTimer = window.setTimeout(() => {
        void this.refresh(generation);
      }, REALTIME_REFRESH_MS);
    },
  },
});
