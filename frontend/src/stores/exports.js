import { defineStore } from "pinia";

import {
  createExportJob,
  downloadExportJob,
  fetchExportJobs,
  isExportExpired,
} from "../api/exports.js";


const POLL_MS = 5_000;


export const useExportStore = defineStore("exports", {
  state: () => ({
    jobs: [],
    initialized: false,
    loading: false,
    creating: false,
    error: "",
    actionError: "",
    stopped: true,
    generation: 0,
    requestId: 0,
    pollTimer: null,
    downloadingId: null,
  }),
  getters: {
    pendingCount(state) {
      return state.jobs.filter(
        (job) => ["queued", "running"].includes(job.status),
      ).length;
    },
    successCount(state) {
      return state.jobs.filter(
        (job) => job.status === "success" && !isExportExpired(job),
      ).length;
    },
    failedCount(state) {
      return state.jobs.filter((job) => job.status === "failed").length;
    },
  },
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
      window.clearInterval(this.pollTimer);
      this.pollTimer = null;
      this.loading = false;
    },
    async load(generation = this.generation) {
      if (generation !== this.generation || this.stopped) return;
      const requestId = ++this.requestId;
      this.loading = true;
      try {
        const jobs = await fetchExportJobs();
        if (
          generation === this.generation
          && requestId === this.requestId
          && !this.stopped
        ) {
          this.jobs = jobs;
          this.error = "";
        }
      } catch {
        if (
          generation === this.generation
          && requestId === this.requestId
          && !this.stopped
        ) {
          this.error = "导出任务暂时不可用";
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
    async create(kind, params) {
      if (this.creating) return null;
      this.creating = true;
      this.actionError = "";
      try {
        const job = await createExportJob({ kind, params });
        this.jobs = [
          job,
          ...this.jobs.filter((item) => item.id !== job.id),
        ].slice(0, 100);
        return job;
      } catch {
        this.actionError = "创建导出任务失败，请稍后重试";
        return null;
      } finally {
        this.creating = false;
      }
    },
    async download(job) {
      this.actionError = "";
      this.downloadingId = job.id;
      try {
        await downloadExportJob(job);
        return true;
      } catch (error) {
        this.actionError = downloadErrorText(error);
        return false;
      } finally {
        this.downloadingId = null;
      }
    },
    clearError() {
      this.actionError = "";
    },
  },
});

function downloadErrorText(error) {
  if (error?.exportReason === "expired") {
    return "导出文件已过期或已被清理，请重新创建导出任务";
  }
  if (error?.exportReason === "pending") {
    return "导出任务尚未完成，请稍后重试";
  }
  return "文件不可用或已过期";
}
