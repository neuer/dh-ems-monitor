import { defineStore } from "pinia";

import {
  fetchDeviceCatalog,
  fetchDeviceSnapshot,
  fetchPointSeries,
} from "../api/device.js";

const PRESET_RANGES = {
  "24h": 24 * 60 * 60 * 1_000,
  "7d": 7 * 24 * 60 * 60 * 1_000,
  "30d": 30 * 24 * 60 * 60 * 1_000,
};
const MAX_CUSTOM_RANGE_MS = 365 * 24 * 60 * 60 * 1_000;
export const MAX_SELECTED_POINTS = 8;

export const useTrendStore = defineStore("trends", {
  state: () => ({
    catalog: [],
    device: null,
    points: [],
    selectedDeviceId: null,
    selectedPointIds: [],
    seriesByPoint: {},
    range: "24h",
    customStart: "",
    customEnd: "",
    loading: false,
    error: "",
    initialized: false,
    stopped: true,
    generation: 0,
    requestId: 0,
  }),
  actions: {
    async start({ deviceId = null, pointId = null } = {}) {
      this.stop();
      this.stopped = false;
      this.loading = true;
      this.error = "";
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
        if (!selected) {
          this.loading = false;
          this.initialized = true;
          return;
        }
        await this.loadDevice(selected.resource_id, {
          pointId,
          generation,
        });
      } catch {
        if (generation === this.generation && !this.stopped) {
          this.loading = false;
          this.error = "历史趋势暂时不可用";
        }
      }
    },
    stop() {
      this.stopped = true;
      this.generation += 1;
      this.requestId += 1;
      this.loading = false;
    },
    async loadDevice(
      deviceId,
      { pointId = null, generation = this.generation } = {},
    ) {
      this.loading = true;
      try {
        const snapshot = await fetchDeviceSnapshot(deviceId);
        if (generation !== this.generation || this.stopped) return;
        this.selectedDeviceId = deviceId;
        this.device = snapshot.device;
        this.points = snapshot.points;
        const requested = snapshot.points.find(
          (point) => point.resource_id === pointId,
        );
        this.selectedPointIds = requested
          ? [requested.resource_id]
          : snapshot.points
              .filter((point) => point.realtime !== null)
              .slice(0, 3)
              .map((point) => point.resource_id);
        this.seriesByPoint = {};
        await this.loadSeries(generation);
        if (generation === this.generation && !this.stopped) {
          this.initialized = true;
          this.error = "";
        }
      } catch {
        if (generation === this.generation && !this.stopped) {
          this.error = "历史趋势暂时不可用";
        }
      } finally {
        if (generation === this.generation && !this.stopped) {
          this.loading = false;
        }
      }
    },
    async selectDevice(deviceId) {
      if (
        deviceId === this.selectedDeviceId ||
        !this.catalog.some(
          (device) => device.resource_id === deviceId,
        )
      ) {
        return;
      }
      this.generation += 1;
      const generation = this.generation;
      this.seriesByPoint = {};
      await this.loadDevice(deviceId, { generation });
    },
    async togglePoint(pointId) {
      if (
        !this.points.some(
          (point) => point.resource_id === pointId,
        )
      ) {
        return;
      }
      if (this.selectedPointIds.includes(pointId)) {
        this.selectedPointIds = this.selectedPointIds.filter(
          (id) => id !== pointId,
        );
        // Deselecting only drops the cached series; no refetch is needed.
        const remaining = { ...this.seriesByPoint };
        delete remaining[pointId];
        this.seriesByPoint = remaining;
        return;
      }
      if (this.selectedPointIds.length >= MAX_SELECTED_POINTS) {
        this.error = `最多同时选择 ${MAX_SELECTED_POINTS} 个测点`;
        return;
      }
      this.selectedPointIds = [...this.selectedPointIds, pointId];
      await this.loadSeries();
    },
    async setPresetRange(range) {
      if (!Object.hasOwn(PRESET_RANGES, range)) return;
      this.range = range;
      this.seriesByPoint = {};
      await this.loadSeries();
    },
    async applyCustomRange({ start, end }) {
      let startIso;
      let endIso;
      try {
        startIso = shanghaiInputToIso(start);
        endIso = shanghaiInputToIso(end);
      } catch {
        this.error = "请输入有效的上海时间";
        return false;
      }
      const span = Date.parse(endIso) - Date.parse(startIso);
      if (span <= 0 || span > MAX_CUSTOM_RANGE_MS) {
        this.error = "自定义时间范围需大于 0 且不超过 365 天";
        return false;
      }
      this.customStart = start;
      this.customEnd = end;
      this.range = "custom";
      this.seriesByPoint = {};
      await this.loadSeries();
      return true;
    },
    async loadSeries(generation = this.generation) {
      if (
        generation !== this.generation ||
        this.stopped
      ) {
        return false;
      }
      const requestId = this.requestId + 1;
      this.requestId = requestId;
      let window;
      try {
        window = this.rangeWindow();
      } catch {
        if (
          generation === this.generation &&
          requestId === this.requestId &&
          !this.stopped
        ) {
          this.error = "请输入有效的上海时间";
        }
        return false;
      }
      // Incremental: only fetch series for selected points that are not
      // cached yet. Callers that change the window (preset/custom/refresh/
      // device switch) clear seriesByPoint first to force a full refetch.
      const missing = this.selectedPointIds.filter(
        (pointId) => !this.seriesByPoint[pointId],
      );
      this.loading = true;
      try {
        const entries = await Promise.all(
          missing.map(async (pointId) => [
            pointId,
            await fetchPointSeries({
              pointId,
              start: window.start,
              end: window.end,
              granularity: "auto",
            }),
          ]),
        );
        if (
          generation === this.generation &&
          requestId === this.requestId &&
          !this.stopped
        ) {
          const selected = new Set(this.selectedPointIds);
          this.seriesByPoint = Object.fromEntries(
            Object.entries({
              ...this.seriesByPoint,
              ...Object.fromEntries(entries),
            }).filter(([pointId]) => selected.has(pointId)),
          );
          this.error = "";
          return true;
        }
        return false;
      } catch {
        if (
          generation === this.generation &&
          requestId === this.requestId &&
          !this.stopped
        ) {
          this.error = "历史趋势暂时不可用";
        }
        return false;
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
    async refresh() {
      if (!this.selectedDeviceId || this.stopped) return;
      const generation = this.generation;
      const selected = new Set(this.selectedPointIds);
      this.loading = true;
      try {
        const snapshot = await fetchDeviceSnapshot(
          this.selectedDeviceId,
        );
        if (generation !== this.generation || this.stopped) return;
        this.device = snapshot.device;
        this.points = snapshot.points;
        this.selectedPointIds = snapshot.points
          .filter((point) => selected.has(point.resource_id))
          .map((point) => point.resource_id);
        this.seriesByPoint = {};
        const refreshed = await this.loadSeries(generation);
        if (!refreshed) throw new Error("trend refresh failed");
      } catch {
        if (generation === this.generation && !this.stopped) {
          this.error = "历史趋势暂时不可用";
        }
        throw new Error("trend refresh failed");
      } finally {
        if (generation === this.generation && !this.stopped) {
          this.loading = false;
        }
      }
    },
    rangeWindow(now = Date.now()) {
      if (this.range === "custom") {
        return {
          start: shanghaiInputToIso(this.customStart),
          end: shanghaiInputToIso(this.customEnd),
        };
      }
      const duration = PRESET_RANGES[this.range];
      const end = new Date(now + 1_000);
      return {
        start: new Date(end.getTime() - duration).toISOString(),
        end: end.toISOString(),
      };
    },
    setDefaultCustomRange(now = Date.now()) {
      this.customEnd = toShanghaiInput(now);
      this.customStart = toShanghaiInput(
        now - PRESET_RANGES["24h"],
      );
    },
  },
});

export function shanghaiInputToIso(value) {
  if (typeof value !== "string") {
    throw new TypeError("invalid Shanghai datetime");
  }
  const match =
    /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(value);
  if (!match) throw new TypeError("invalid Shanghai datetime");
  const [, year, month, day, hour, minute] = match;
  const timestamp =
    Date.UTC(
      Number(year),
      Number(month) - 1,
      Number(day),
      Number(hour),
      Number(minute),
    ) -
    8 * 60 * 60 * 1_000;
  if (!Number.isFinite(timestamp) || toShanghaiInput(timestamp) !== value) {
    throw new TypeError("invalid Shanghai datetime");
  }
  return new Date(timestamp).toISOString();
}

export function toShanghaiInput(value) {
  const timestamp =
    value instanceof Date ? value.getTime() : Number(value);
  if (!Number.isFinite(timestamp)) {
    throw new TypeError("invalid timestamp");
  }
  return new Date(timestamp + 8 * 60 * 60 * 1_000)
    .toISOString()
    .slice(0, 16);
}
