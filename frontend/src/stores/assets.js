import { defineStore } from "pinia";

import {
  fetchDevices,
  fetchSpaceTree,
  normalizeDevicePage,
} from "../api/assets.js";
import { REALTIME_EVENT } from "../api/realtime.js";

const REALTIME_REFRESH_MS = 300;
const SNAPSHOT_POLL_MS = 30_000;
// 空间树（含 deviceCount）低频刷新：每 10 次设备轮询带一次。
const TREE_REFRESH_TICKS = 10;

export const useAssetsStore = defineStore("assets", {
  state: () => ({
    tree: [],
    selectedSpaceId: null,
    expandedIds: [],
    devices: [],
    summary: {
      devices: 0,
      online: 0,
      offline: 0,
      point_count: 0,
      active_alarms: 0,
    },
    page: 1,
    pageSize: 24,
    total: 0,
    q: "",
    deviceType: "",
    commStatus: null,
    knownDeviceTypes: [],
    initialized: false,
    loading: false,
    filtering: false,
    error: "",
    stopped: true,
    requestGeneration: 0,
    deviceRequestId: 0,
    pollTicks: 0,
    realtimeTimer: null,
    pollTimer: null,
    eventHandler: null,
  }),
  getters: {
    selectedNode(state) {
      return findSpaceNode(state.tree, state.selectedSpaceId);
    },
    pageCount(state) {
      return Math.max(1, Math.ceil(state.total / state.pageSize));
    },
    hasFilters(state) {
      return Boolean(
        state.q || state.deviceType || state.commStatus !== null,
      );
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
        this.pollTicks += 1;
        void this.loadDevices(generation, { silent: true });
        if (this.pollTicks % TREE_REFRESH_TICKS === 0) {
          void this.refreshTree(generation);
        }
      }, SNAPSHOT_POLL_MS);
      if (!this.initialized) {
        await this.load(generation);
      } else {
        await this.loadDevices(generation);
      }
    },
    stop() {
      this.stopped = true;
      this.requestGeneration += 1;
      this.deviceRequestId += 1;
      window.clearTimeout(this.realtimeTimer);
      window.clearInterval(this.pollTimer);
      this.realtimeTimer = null;
      this.pollTimer = null;
      if (this.eventHandler) {
        window.removeEventListener(
          REALTIME_EVENT,
          this.eventHandler,
        );
      }
      this.eventHandler = null;
      this.loading = false;
      this.filtering = false;
      this.pollTicks = 0;
    },
    async load(generation = this.requestGeneration) {
      this.loading = true;
      this.error = "";
      try {
        const tree = await fetchSpaceTree();
        if (generation !== this.requestGeneration || this.stopped) return;
        this.tree = tree;
        if (!findSpaceNode(tree, this.selectedSpaceId)) {
          const initial = firstSelectableNode(tree);
          this.selectedSpaceId = initial?.id ?? null;
          this.expandedIds = initial
            ? ancestorIds(tree, initial.id)
            : [];
        }
        await this.loadDevices(generation);
        if (generation === this.requestGeneration && !this.stopped) {
          this.initialized = true;
        }
      } catch {
        if (generation === this.requestGeneration && !this.stopped) {
          this.error = "资产数据暂时不可用";
        }
      } finally {
        if (generation === this.requestGeneration && !this.stopped) {
          this.loading = false;
        }
      }
    },
    async loadDevices(
      generation = this.requestGeneration,
      { silent = false } = {},
    ) {
      if (generation !== this.requestGeneration || this.stopped) return;
      const requestId = this.deviceRequestId + 1;
      this.deviceRequestId = requestId;
      this.loading = true;
      if (!silent) this.filtering = true;
      try {
        const page = await fetchDevices({
          page: this.page,
          pageSize: this.pageSize,
          spaceId: this.selectedSpaceId,
          q: this.q,
          deviceType: this.deviceType,
          commStatus: this.commStatus,
        });
        if (
          generation !== this.requestGeneration ||
          requestId !== this.deviceRequestId ||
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
          await this.loadDevices(generation, { silent });
          return;
        }
        this.applyDevicePage(page);
        this.error = "";
      } catch {
        if (
          generation === this.requestGeneration &&
          requestId === this.deviceRequestId &&
          !this.stopped
        ) {
          this.error = "设备列表暂时不可用";
        }
      } finally {
        if (
          generation === this.requestGeneration &&
          requestId === this.deviceRequestId &&
          !this.stopped
        ) {
          this.loading = false;
          if (!silent) this.filtering = false;
        }
      }
    },
    async refreshTree(generation = this.requestGeneration) {
      try {
        const tree = await fetchSpaceTree();
        if (generation !== this.requestGeneration || this.stopped) return;
        this.tree = tree;
      } catch {
        // 低频静默刷新失败时保留现有空间树
      }
    },
    applyDevicePage(payload) {
      const page = normalizeDevicePage(payload);
      this.devices = page.items;
      this.summary = page.summary;
      this.total = page.total;
      this.page = page.page;
      this.pageSize = page.page_size;
      const types = new Set(this.knownDeviceTypes);
      for (const device of page.items) {
        if (device.device_type) types.add(device.device_type);
      }
      this.knownDeviceTypes = [...types].sort((left, right) =>
        left.localeCompare(right, "zh-CN"),
      );
    },
    toggleSpace(node) {
      const ids = new Set(this.expandedIds);
      if (ids.has(node.id)) ids.delete(node.id);
      else ids.add(node.id);
      this.expandedIds = [...ids];
    },
    async selectSpace(node) {
      this.selectedSpaceId = node.id;
      this.page = 1;
      this.expandedIds = [
        ...new Set([
          ...this.expandedIds,
          ...ancestorIds(this.tree, node.id),
        ]),
      ];
      await this.loadDevices();
    },
    setFilters({ q, deviceType, commStatus }) {
      this.q = normalizeFilter(q);
      this.deviceType = normalizeFilter(deviceType);
      this.commStatus = normalizeCommStatus(commStatus);
      this.page = 1;
    },
    async applyFilters(filters) {
      this.setFilters(filters);
      await this.loadDevices();
    },
    async resetFilters() {
      this.q = "";
      this.deviceType = "";
      this.commStatus = null;
      this.page = 1;
      await this.loadDevices();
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
      await this.loadDevices();
    },
    onRealtimeEvent(event) {
      const message = event?.detail;
      if (
        message?.ch !== "overview" ||
        message?.type !== "stats" ||
        typeof message?.data?.device?.id !== "string"
      ) {
        return;
      }
      window.clearTimeout(this.realtimeTimer);
      const generation = this.requestGeneration;
      this.realtimeTimer = window.setTimeout(() => {
        void this.loadDevices(generation, { silent: true });
      }, REALTIME_REFRESH_MS);
    },
  },
});

function normalizeFilter(value) {
  return typeof value === "string" ? value.trim() : "";
}

function normalizeCommStatus(value) {
  if (value === 0 || value === "0") return 0;
  if (value === 1 || value === "1") return 1;
  return null;
}

function findSpaceNode(nodes, id) {
  if (id === null) return null;
  for (const node of nodes) {
    if (node.id === id) return node;
    const nested = findSpaceNode(node.children || [], id);
    if (nested) return nested;
  }
  return null;
}

function firstSelectableNode(nodes) {
  const rooms = flattenNodes(nodes).filter(
    (node) => node.spaceType === 5,
  );
  return rooms[0] || flattenNodes(nodes).find(
    (node) => node.children.length === 0,
  ) || null;
}

function flattenNodes(nodes) {
  return nodes.flatMap((node) => [
    node,
    ...flattenNodes(node.children || []),
  ]);
}

function ancestorIds(nodes, targetId, ancestors = []) {
  for (const node of nodes) {
    if (node.id === targetId) return ancestors;
    const found = ancestorIds(
      node.children || [],
      targetId,
      [...ancestors, node.id],
    );
    if (found.length) return found;
  }
  return [];
}
