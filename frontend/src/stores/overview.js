import { defineStore } from "pinia";

import {
  createOverviewSocket,
  fetchOverview,
  mergeOverviewEvents,
  normalizeOverview,
} from "../api/overview.js";
import {
  expireSession,
  getSessionToken,
} from "../api/session.js";
import { publishRealtimeEvent } from "../api/realtime.js";
import { useInterfaceStore } from "./interface.js";

const RECONNECT_MAX_MS = 60_000;
const REFRESH_DELAY_MS = 300;
const SNAPSHOT_POLL_MS = 30_000;

export const useOverviewStore = defineStore("overview", {
  state: () => ({
    snapshot: null,
    loading: false,
    error: "",
    realtime: "disconnected",
    bufferedEvents: [],
    socket: null,
    reconnectTimer: null,
    refreshTimer: null,
    pollTimer: null,
    reconnectDelayMs: 1_000,
    connectionGeneration: 0,
    snapshotSyncGeneration: null,
    stopped: true,
  }),
  getters: {
    activeAlarmCount: (state) =>
      state.snapshot
        ? Object.values(state.snapshot.alarm_by_level).reduce(
            (total, count) => total + count,
            0,
          )
        : 0,
  },
  actions: {
    applySnapshot(payload, bufferedEvents = []) {
      const normalized = normalizeOverview(payload);
      this.snapshot = mergeOverviewEvents(normalized, bufferedEvents);
      this.error = "";
      this.syncInterface();
    },
    async refresh(bufferedEvents = [], generation = null) {
      this.loading = this.snapshot === null;
      try {
        const payload = await fetchOverview();
        if (
          generation !== null &&
          generation !== this.connectionGeneration
        ) {
          return false;
        }
        this.applySnapshot(payload, bufferedEvents);
        return true;
      } catch {
        if (
          generation !== null &&
          generation !== this.connectionGeneration
        ) {
          return false;
        }
        this.error = "概览数据暂时不可用";
        throw new Error("overview refresh failed");
      } finally {
        if (
          generation === null ||
          generation === this.connectionGeneration
        ) {
          this.loading = false;
        }
      }
    },
    async start() {
      const token = getSessionToken();
      this.stop();
      this.stopped = false;
      this.loading = this.snapshot === null;
      this.reconnectDelayMs = 1_000;
      if (!token) {
        this.loading = false;
        this.error = "登录已失效，请重新登录";
        this.realtime = "disconnected";
        this.syncInterface();
        return;
      }
      this.openSocket(token);
    },
    stop() {
      this.stopped = true;
      this.connectionGeneration += 1;
      window.clearTimeout(this.reconnectTimer);
      window.clearTimeout(this.refreshTimer);
      window.clearInterval(this.pollTimer);
      this.reconnectTimer = null;
      this.refreshTimer = null;
      this.pollTimer = null;
      this.snapshotSyncGeneration = null;
      this.bufferedEvents = [];
      const socket = this.socket;
      this.socket = null;
      if (socket) {
        socket.onclose = null;
        socket.close();
      }
      this.realtime = "disconnected";
      this.syncInterface();
    },
    openSocket(token) {
      if (this.stopped) return;
      const generation = this.connectionGeneration + 1;
      this.connectionGeneration = generation;
      this.realtime = "connecting";
      this.loading = this.snapshot === null;
      this.syncInterface();
      try {
        this.socket = createOverviewSocket({
          token,
          onReady: () => {
            void this.snapshotAfterReady(generation);
          },
          onEvent: (event) => this.receiveEvent(event, generation),
          onClose: (event) =>
            this.handleSocketClose(token, generation, event),
        });
      } catch {
        this.scheduleReconnect(token, generation);
      }
    },
    async snapshotAfterReady(generation) {
      if (generation !== this.connectionGeneration || this.stopped) return;
      if (this.snapshotSyncGeneration === generation) return;
      this.snapshotSyncGeneration = generation;
      this.realtime = "syncing";
      const bufferedEvents = [];
      this.bufferedEvents = bufferedEvents;
      this.syncInterface();
      try {
        const applied = await this.refresh(
          bufferedEvents,
          generation,
        );
        if (
          !applied ||
          generation !== this.connectionGeneration ||
          this.stopped
        ) {
          return;
        }
        this.bufferedEvents = [];
        this.realtime = "live";
        this.reconnectDelayMs = 1_000;
        this.syncInterface();
        this.startSnapshotPoll(generation);
        if (bufferedEvents.length > 0) this.scheduleRefresh();
      } catch {
        if (
          generation === this.connectionGeneration &&
          !this.stopped
        ) {
          this.realtime = "stale";
          this.syncInterface();
        }
      } finally {
        if (this.snapshotSyncGeneration === generation) {
          this.snapshotSyncGeneration = null;
        }
      }
    },
    async backgroundRefresh(generation) {
      if (
        generation !== this.connectionGeneration ||
        this.stopped ||
        this.realtime !== "live" ||
        this.snapshotSyncGeneration === generation
      ) {
        return false;
      }
      this.snapshotSyncGeneration = generation;
      const bufferedEvents = [];
      this.bufferedEvents = bufferedEvents;
      try {
        const applied = await this.refresh(
          bufferedEvents,
          generation,
        );
        if (
          !applied ||
          generation !== this.connectionGeneration ||
          this.stopped
        ) {
          return;
        }
        this.bufferedEvents = [];
        this.syncInterface();
        if (bufferedEvents.length > 0) this.scheduleRefresh();
        return true;
      } catch {
        // The WebSocket remains live; expose the snapshot error without
        // incorrectly turning a healthy realtime connection stale.
        return false;
      } finally {
        if (this.snapshotSyncGeneration === generation) {
          this.snapshotSyncGeneration = null;
        }
      }
    },
    async manualRefresh() {
      if (
        !this.stopped &&
        this.realtime === "live"
      ) {
        const refreshed = await this.backgroundRefresh(
          this.connectionGeneration,
        );
        if (!refreshed) throw new Error("overview refresh failed");
        return;
      }
      await this.refresh();
    },
    receiveEvent(event, generation = this.connectionGeneration) {
      if (generation !== this.connectionGeneration || this.stopped) {
        return;
      }
      publishRealtimeEvent(event);
      if (this.snapshotSyncGeneration === generation) {
        this.bufferedEvents.push(event);
        return;
      }
      if (this.snapshot) {
        this.snapshot = mergeOverviewEvents(this.snapshot, [event]);
        // A successful live merge proves the channel is healthy again; do
        // not let a failed snapshot poll linger until the next 30s refresh.
        this.error = "";
        this.syncInterface();
      }
      this.scheduleRefresh();
    },
    scheduleRefresh() {
      window.clearTimeout(this.refreshTimer);
      const generation = this.connectionGeneration;
      this.refreshTimer = window.setTimeout(() => {
        if (this.realtime === "live") {
          void this.backgroundRefresh(generation);
        } else {
          void this.snapshotAfterReady(generation);
        }
      }, REFRESH_DELAY_MS);
    },
    startSnapshotPoll(generation) {
      window.clearInterval(this.pollTimer);
      this.pollTimer = window.setInterval(() => {
        void this.backgroundRefresh(generation);
      }, SNAPSHOT_POLL_MS);
    },
    handleSocketClose(token, generation, event) {
      if (event?.code === 4401) {
        this.stop();
        expireSession();
        return;
      }
      this.scheduleReconnect(token, generation);
    },
    scheduleReconnect(token, generation = this.connectionGeneration) {
      if (
        this.stopped ||
        generation !== this.connectionGeneration
      ) {
        return;
      }
      // Invalidate snapshot work owned by the closed socket before its REST
      // request can complete and incorrectly mark the connection live.
      this.connectionGeneration = generation + 1;
      this.socket = null;
      this.realtime = this.snapshot ? "stale" : "disconnected";
      this.loading = false;
      if (!this.snapshot) {
        this.error = "实时连接中断，正在自动重连";
      }
      window.clearTimeout(this.reconnectTimer);
      window.clearTimeout(this.refreshTimer);
      window.clearInterval(this.pollTimer);
      this.refreshTimer = null;
      this.pollTimer = null;
      this.syncInterface();
      const delay = this.reconnectDelayMs;
      this.reconnectDelayMs = Math.min(delay * 2, RECONNECT_MAX_MS);
      this.reconnectTimer = window.setTimeout(
        () => this.openSocket(token),
        delay,
      );
    },
    syncInterface() {
      const ui = useInterfaceStore();
      const realtimeLive = this.realtime === "live";
      const realtimePending = ["connecting", "syncing"].includes(
        this.realtime,
      );
      if (!this.snapshot) {
        ui.activeAlarmCount = 0;
        ui.connections = realtimePending
          ? [
              {
                key: "平台",
                value: "同步中",
                healthy: true,
                stale: true,
              },
              {
                key: "数据",
                value: "等待快照",
                healthy: true,
                stale: true,
              },
              {
                key: "告警",
                value: "等待快照",
                healthy: true,
                stale: true,
              },
            ]
          : [
              {
                key: "平台",
                value: "实时断流",
                healthy: false,
                stale: true,
              },
              {
                key: "数据",
                value: "断流",
                healthy: false,
                stale: true,
              },
              {
                key: "告警",
                value: "断流",
                healthy: false,
                stale: true,
              },
            ];
        return;
      }
      const link = this.snapshot.link;
      const generatedAt = Date.parse(this.snapshot.generated_at);
      ui.activeAlarmCount = this.activeAlarmCount;
      ui.connections = [
        realtimeLive
          ? { key: "平台", value: "就绪", healthy: true }
          : realtimePending
            ? {
                key: "平台",
                value: "同步中",
                healthy: true,
                stale: true,
              }
            : {
                key: "平台",
                value: "实时断流",
                healthy: false,
                stale: true,
              },
        connection(
          "数据",
          link.last_data_push_at,
          generatedAt,
          link.online,
          realtimeLive,
        ),
        connection(
          "告警",
          link.last_alarm_push_at,
          generatedAt,
          link.online,
          realtimeLive,
        ),
      ];
    },
  },
});

function connection(
  key,
  lastAt,
  generatedAt,
  sessionOnline,
  realtimeLive,
) {
  if (!sessionOnline || !lastAt) {
    return { key, value: "断流", healthy: false, stale: true };
  }
  const lastAtMs = Date.parse(lastAt);
  // 时间戳解析失败时按断流展示，绝不渲染 "NaNs前"。
  if (!Number.isFinite(generatedAt) || !Number.isFinite(lastAtMs)) {
    return { key, value: "断流", healthy: false, stale: true };
  }
  const seconds = Math.max(
    0,
    Math.floor((generatedAt - lastAtMs) / 1_000),
  );
  return {
    key,
    value: `${seconds}s前`,
    healthy: seconds < 60 && realtimeLive,
    stale: seconds >= 60 || !realtimeLive,
  };
}
