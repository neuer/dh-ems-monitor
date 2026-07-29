import { defineStore } from "pinia";

import {
  createDeviceSocket,
  fetchDeviceCatalog,
  fetchDeviceSnapshot,
  fetchPointSeries,
  mergeDeviceValues,
} from "../api/device.js";
import {
  expireSession,
  getSessionToken,
} from "../api/session.js";

const RECONNECT_MAX_MS = 60_000;
const SNAPSHOT_POLL_MS = 30_000;
const RANGE_MS = {
  "1h": 60 * 60 * 1_000,
  "6h": 6 * 60 * 60 * 1_000,
  "24h": 24 * 60 * 60 * 1_000,
};

export const useDeviceStore = defineStore("device-detail", {
  state: () => ({
    catalog: [],
    device: null,
    points: [],
    selectedDeviceId: null,
    selectedPointId: null,
    series: null,
    range: "1h",
    loading: false,
    seriesLoading: false,
    error: "",
    seriesError: "",
    droppedInvalidPoints: 0,
    realtime: "disconnected",
    initialized: false,
    stopped: true,
    socket: null,
    reconnectTimer: null,
    pollTimer: null,
    reconnectDelayMs: 1_000,
    generation: 0,
    seriesRequestId: 0,
    snapshotSync: false,
    bufferedEvents: [],
  }),
  getters: {
    selectedPoint(state) {
      return (
        state.points.find(
          (point) => point.resource_id === state.selectedPointId,
        ) || null
      );
    },
  },
  actions: {
    async start({ deviceId = null, pointId = null } = {}) {
      const token = getSessionToken();
      this.stop();
      this.stopped = false;
      this.loading = true;
      this.error = "";
      this.seriesError = "";
      if (!token) {
        this.loading = false;
        this.error = "登录已失效，请重新登录";
        return;
      }
      const generation = this.generation;
      try {
        const catalog = await fetchDeviceCatalog();
        if (generation !== this.generation || this.stopped) return;
        this.catalog = catalog;
        const selected =
          catalog.find((item) => item.resource_id === deviceId) ||
          catalog.find(
            (item) => item.resource_id === this.selectedDeviceId,
          ) ||
          catalog[0] ||
          null;
        this.selectedDeviceId = selected?.resource_id ?? null;
        this.selectedPointId = pointId;
        if (!selected) {
          this.device = null;
          this.points = [];
          this.series = null;
          this.initialized = true;
          this.loading = false;
          return;
        }
        this.openSocket(token, generation, pointId);
      } catch {
        if (generation === this.generation && !this.stopped) {
          this.loading = false;
          this.error = "设备实时数据暂时不可用";
        }
      }
    },
    stop() {
      this.stopped = true;
      this.generation += 1;
      this.seriesRequestId += 1;
      window.clearTimeout(this.reconnectTimer);
      window.clearInterval(this.pollTimer);
      this.reconnectTimer = null;
      this.pollTimer = null;
      this.snapshotSync = false;
      this.bufferedEvents = [];
      const socket = this.socket;
      this.socket = null;
      if (socket) {
        socket.onclose = null;
        socket.close();
      }
      this.loading = false;
      this.seriesLoading = false;
      this.realtime = "disconnected";
    },
    openSocket(token, generation, pointHint = this.selectedPointId) {
      if (
        this.stopped ||
        generation !== this.generation ||
        !this.selectedDeviceId
      ) {
        return;
      }
      this.realtime = "connecting";
      try {
        this.socket = createDeviceSocket({
          token,
          deviceId: this.selectedDeviceId,
          onReady: () => {
            void this.snapshotAfterReady(generation, pointHint, token);
          },
          onEvent: (event) => this.receiveEvent(event, generation),
          onClose: (event) =>
            this.handleSocketClose(token, generation, event),
        });
      } catch {
        this.scheduleReconnect(token, generation);
      }
    },
    async snapshotAfterReady(generation, pointHint, token) {
      if (
        generation !== this.generation ||
        this.stopped ||
        this.snapshotSync
      ) {
        return;
      }
      this.snapshotSync = true;
      this.realtime = "syncing";
      const buffered = [];
      this.bufferedEvents = buffered;
      try {
        const snapshot = await fetchDeviceSnapshot(
          this.selectedDeviceId,
        );
        if (generation !== this.generation || this.stopped) return;
        this.device = snapshot.device;
        this.points = snapshot.points;
        this.droppedInvalidPoints += snapshot.droppedInvalidPoints;
        this.selectedPointId =
          snapshot.points.some(
            (point) => point.resource_id === pointHint,
          )
            ? pointHint
            : null;
        this.series = null;
        if (this.selectedPointId) {
          await this.loadSeries(generation);
        }
        if (generation !== this.generation || this.stopped) return;
        for (const event of buffered) this.applyEvent(event);
        this.bufferedEvents = [];
        this.initialized = true;
        this.loading = false;
        // Only snapshot-class errors are cleared here; a curve failure is
        // reported through seriesError and must survive the snapshot sync.
        this.error = "";
        this.realtime = "live";
        this.reconnectDelayMs = 1_000;
        this.startPoll(generation);
      } catch {
        if (generation === this.generation && !this.stopped) {
          this.loading = false;
          this.error = "设备实时数据暂时不可用";
          // 初始快照失败与断线走同一条退避重连路径，否则轮询不会启动、
          // WS 事件无处落，页面永久卡死。
          this.snapshotSync = false;
          const socket = this.socket;
          this.socket = null;
          if (socket) {
            socket.onclose = null;
            socket.close();
          }
          this.scheduleReconnect(token, generation);
        }
      } finally {
        if (generation === this.generation) {
          this.snapshotSync = false;
        }
      }
    },
    receiveEvent(event, generation = this.generation) {
      if (generation !== this.generation || this.stopped) return;
      if (this.snapshotSync) {
        this.bufferedEvents.push(event);
        return;
      }
      this.applyEvent(event);
    },
    applyEvent(event) {
      const merged = mergeDeviceValues(this.points, event);
      this.points = merged.points;
      this.droppedInvalidPoints += merged.dropped;
      if (this.device) {
        this.device = {
          ...this.device,
          comm_status: merged.status,
          data_stale: false,
          last_seen: latestEventTime(event) || this.device.last_seen,
        };
      }
      this.appendSelectedSample(event);
    },
    appendSelectedSample(event) {
      if (
        !this.series ||
        this.series.point_id !== this.selectedPointId
      ) {
        return;
      }
      const update = event.points.find(
        (point) => point.id === this.selectedPointId,
      );
      if (!update) return;
      const timestamp = update.t * 1_000;
      const value = Number(update.v);
      const samples = this.series.points;
      const last = samples.at(-1);
      if (!Number.isFinite(value) || (last && timestamp < last.timestamp)) {
        return;
      }
      const sample = {
        t: new Date(timestamp).toISOString(),
        timestamp,
        v: value,
        min: null,
        max: null,
        last: null,
        src: "realtime",
      };
      const next =
        last?.timestamp === timestamp
          ? [...samples.slice(0, -1), sample]
          : [...samples, sample];
      const cutoff = Date.now() - RANGE_MS[this.range];
      this.series = {
        ...this.series,
        points: next
          .filter((item) => item.timestamp >= cutoff)
          .slice(-10_000),
      };
    },
    async switchDevice(deviceId) {
      if (
        !this.catalog.some(
          (device) => device.resource_id === deviceId,
        ) ||
        deviceId === this.selectedDeviceId
      ) {
        return;
      }
      const token = getSessionToken();
      if (!token) {
        expireSession();
        return;
      }
      const socket = this.socket;
      if (socket) {
        socket.onclose = null;
        socket.close();
      }
      this.socket = null;
      window.clearTimeout(this.reconnectTimer);
      window.clearInterval(this.pollTimer);
      this.reconnectTimer = null;
      this.pollTimer = null;
      this.generation += 1;
      this.seriesRequestId += 1;
      const generation = this.generation;
      this.snapshotSync = false;
      this.bufferedEvents = [];
      this.reconnectDelayMs = 1_000;
      this.selectedDeviceId = deviceId;
      this.selectedPointId = null;
      this.device = null;
      this.points = [];
      this.series = null;
      this.loading = true;
      this.error = "";
      this.seriesError = "";
      // The new device has not synced yet; without this reset a reconnect
      // would be misreported as "stale" instead of "disconnected".
      this.initialized = false;
      this.openSocket(token, generation, null);
    },
    async selectPoint(pointId) {
      if (
        pointId !== null &&
        !this.points.some((point) => point.resource_id === pointId)
      ) {
        return;
      }
      this.selectedPointId = pointId;
      this.series = null;
      if (pointId) await this.loadSeries();
    },
    async setRange(range) {
      if (!Object.hasOwn(RANGE_MS, range) || range === this.range) {
        return;
      }
      this.range = range;
      if (this.selectedPointId) await this.loadSeries();
    },
    async loadSeries(generation = this.generation) {
      if (
        !this.selectedPointId ||
        generation !== this.generation ||
        this.stopped
      ) {
        return;
      }
      const requestId = this.seriesRequestId + 1;
      this.seriesRequestId = requestId;
      this.seriesLoading = true;
      const end = new Date(Date.now() + 1_000);
      const start = new Date(end.getTime() - RANGE_MS[this.range]);
      try {
        const series = await fetchPointSeries({
          pointId: this.selectedPointId,
          start: start.toISOString(),
          end: end.toISOString(),
          granularity: "auto",
        });
        if (
          generation === this.generation &&
          requestId === this.seriesRequestId &&
          !this.stopped
        ) {
          this.series = series;
          this.seriesError = "";
        }
      } catch {
        if (
          generation === this.generation &&
          requestId === this.seriesRequestId &&
          !this.stopped
        ) {
          this.seriesError = "测点曲线暂时不可用";
        }
      } finally {
        if (
          generation === this.generation &&
          requestId === this.seriesRequestId &&
          !this.stopped
        ) {
          this.seriesLoading = false;
        }
      }
    },
    startPoll(generation) {
      window.clearInterval(this.pollTimer);
      this.pollTimer = window.setInterval(() => {
        void this.refreshSnapshot(generation);
      }, SNAPSHOT_POLL_MS);
    },
    async refreshSnapshot(generation) {
      if (
        generation !== this.generation ||
        this.stopped ||
        this.snapshotSync ||
        !this.selectedDeviceId
      ) {
        return false;
      }
      this.snapshotSync = true;
      const buffered = [];
      this.bufferedEvents = buffered;
      try {
        const snapshot = await fetchDeviceSnapshot(
          this.selectedDeviceId,
        );
        if (generation !== this.generation || this.stopped) return false;
        this.device = snapshot.device;
        this.points = snapshot.points;
        this.droppedInvalidPoints += snapshot.droppedInvalidPoints;
        // 与初次同步路径一致：选中测点从快照消失时清掉选中与曲线。
        if (
          this.selectedPointId &&
          !snapshot.points.some(
            (point) => point.resource_id === this.selectedPointId,
          )
        ) {
          this.selectedPointId = null;
          this.series = null;
          this.seriesRequestId += 1;
        }
        for (const event of buffered) this.applyEvent(event);
        this.bufferedEvents = [];
        this.error = "";
        return true;
      } catch {
        if (generation === this.generation && !this.stopped) {
          this.error = "设备快照暂时不可用";
        }
        return false;
      } finally {
        if (generation === this.generation) {
          this.snapshotSync = false;
        }
      }
    },
    handleSocketClose(token, generation, event) {
      if (event?.code === 4401) {
        this.stop();
        expireSession();
        return;
      }
      this.scheduleReconnect(token, generation);
    },
    scheduleReconnect(token, generation) {
      if (
        this.stopped ||
        generation !== this.generation
      ) {
        return;
      }
      this.generation += 1;
      const nextGeneration = this.generation;
      this.socket = null;
      this.realtime = this.initialized ? "stale" : "disconnected";
      this.loading = false;
      window.clearTimeout(this.reconnectTimer);
      window.clearInterval(this.pollTimer);
      const delay = this.reconnectDelayMs;
      this.reconnectDelayMs = Math.min(
        delay * 2,
        RECONNECT_MAX_MS,
      );
      this.reconnectTimer = window.setTimeout(() => {
        this.openSocket(token, nextGeneration, this.selectedPointId);
      }, delay);
    },
  },
});

function latestEventTime(event) {
  const timestamp = Math.max(
    0,
    ...event.points.map((point) => point.t),
  );
  return timestamp
    ? new Date(timestamp * 1_000)
        .toISOString()
        .replace(".000Z", "Z")
    : null;
}
