import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import {
  createMemoryHistory,
  createRouter,
} from "vue-router";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";

import { apiClient } from "../src/api/client.js";
import {
  createExportJob,
  downloadExportJob,
  fetchExportJobs,
  normalizeExportJob,
} from "../src/api/exports.js";
import { useExportStore } from "../src/stores/exports.js";
import { useTrendStore } from "../src/stores/trends.js";
import DownloadCenterView from "../src/views/DownloadCenterView.vue";
import TrendView from "../src/views/TrendView.vue";


const job = {
  id: 41,
  kind: "alarm_list",
  params: {
    from: "2026-07-01T00:00:00Z",
    to: "2026-07-26T00:00:00Z",
    levels: [1, 2],
    types: [],
    recovered: null,
    acked: null,
    include_silenced: true,
    q: null,
    sort: "time",
    order: "desc",
  },
  status: "success",
  row_count: 128,
  error: null,
  created_at: "2026-07-26T08:00:00Z",
  expires_at: "2099-08-02T08:00:00Z",
};


beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});


describe("export transport contract", () => {
  it("creates strict background jobs and normalizes the private task list", async () => {
    const post = vi.spyOn(apiClient, "post").mockResolvedValueOnce({
      data: { ...job, status: "queued", row_count: null, expires_at: null },
    });
    const get = vi.spyOn(apiClient, "get").mockResolvedValueOnce({
      data: [job],
    });

    const created = await createExportJob({
      kind: "alarm_list",
      params: job.params,
    });
    const listed = await fetchExportJobs();

    expect(created.status).toBe("queued");
    expect(listed).toEqual([job]);
    expect(post).toHaveBeenCalledWith("/exports", {
      kind: "alarm_list",
      params: job.params,
    });
    expect(get).toHaveBeenCalledWith("/exports");
  });

  it("rejects response field leaks and inconsistent lifecycle states", () => {
    expect(() =>
      normalizeExportJob({ ...job, file_path: "/secret/job.xlsx" }),
    ).toThrow(/export/i);
    expect(() =>
      normalizeExportJob({
        ...job,
        status: "queued",
        row_count: 1,
        expires_at: null,
      }),
    ).toThrow(/export/i);
    expect(() =>
      normalizeExportJob({
        ...job,
        expires_at: "2026-07-25T08:00:00Z",
      }),
    ).toThrow(/export/i);
  });

  it("accepts lowercase z timezone suffixes", () => {
    expect(() =>
      normalizeExportJob({
        ...job,
        created_at: "2026-07-26T08:00:00z",
        expires_at: "2099-08-02T08:00:00z",
      }),
    ).not.toThrow();
  });

  function blobError(status, detail) {
    const error = new Error(`Request failed with status code ${status}`);
    error.response = {
      status,
      data: new Blob([JSON.stringify({ detail })], {
        type: "application/json",
      }),
    };
    return error;
  }

  it("parses blob error bodies and tags 404/409 download failures", async () => {
    const get = vi.spyOn(apiClient, "get");
    get.mockRejectedValueOnce(blobError(404, "export file expired"));
    await expect(downloadExportJob(job)).rejects.toMatchObject({
      message: "export file expired",
      exportReason: "expired",
    });

    get.mockRejectedValueOnce(blobError(409, "export not finished"));
    await expect(downloadExportJob(job)).rejects.toMatchObject({
      message: "export not finished",
      exportReason: "pending",
    });

    get.mockRejectedValueOnce(new Error("network down"));
    await expect(downloadExportJob(job)).rejects.toMatchObject({
      exportReason: "failed",
    });
  });

  it("maps download failures to distinct store messages", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useExportStore();
    const get = vi.spyOn(apiClient, "get");

    get.mockRejectedValueOnce(blobError(404, "gone"));
    await expect(store.download(job)).resolves.toBe(false);
    expect(store.actionError).toContain("过期");

    get.mockRejectedValueOnce(blobError(409, "not ready"));
    await expect(store.download(job)).resolves.toBe(false);
    expect(store.actionError).toContain("尚未完成");

    get.mockRejectedValueOnce(new Error("network down"));
    await expect(store.download(job)).resolves.toBe(false);
    expect(store.actionError).toBe("文件不可用或已过期");

    store.clearError();
    expect(store.actionError).toBe("");
  });

  it("revokes the object URL only after a one-second grace period", async () => {
    vi.useFakeTimers();
    vi.spyOn(apiClient, "get").mockResolvedValueOnce({
      data: new Blob(["xlsx"]),
      headers: {
        "content-disposition": "attachment; filename*=UTF-8''report.xlsx",
      },
    });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(
      () => {},
    );
    const originalCreate = URL.createObjectURL;
    const originalRevoke = URL.revokeObjectURL;
    URL.createObjectURL = vi.fn(() => "blob:mock");
    URL.revokeObjectURL = vi.fn();
    try {
      await downloadExportJob(job);
      expect(URL.revokeObjectURL).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(999);
      expect(URL.revokeObjectURL).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(1);
      expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mock");
    } finally {
      URL.createObjectURL = originalCreate;
      URL.revokeObjectURL = originalRevoke;
    }
  });
});


describe("download center view and task entry points", () => {
  it("renders the prototype-density task table and only enables live files", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useExportStore();
    store.jobs = [
      job,
      {
        ...job,
        id: 42,
        kind: "point_data",
        params: {
          point_ids: ["point-a"],
          start: "2026-07-25T00:00:00Z",
          end: "2026-07-26T00:00:00Z",
          granularity: "raw",
        },
        status: "running",
        row_count: null,
        expires_at: null,
      },
      {
        ...job,
        id: 43,
        status: "failed",
        row_count: null,
        error: "row_limit_exceeded",
        expires_at: null,
      },
    ];
    store.initialized = true;
    vi.spyOn(store, "start").mockResolvedValue();
    vi.spyOn(store, "stop").mockImplementation(() => {});
    const download = vi.spyOn(store, "download").mockResolvedValue();

    const wrapper = mount(DownloadCenterView, {
      global: { plugins: [pinia] },
    });
    await flushPromises();

    expect(wrapper.find("[data-testid='export-summary']").exists()).toBe(true);
    expect(wrapper.find("[data-testid='export-table']").exists()).toBe(true);
    expect(wrapper.text()).toContain("告警列表");
    expect(wrapper.text()).toContain("测点数据");
    expect(wrapper.text()).toContain("超过行数上限");
    const buttons = wrapper.findAll("[data-testid='export-download']");
    expect(buttons).toHaveLength(3);
    expect(buttons[0].attributes("disabled")).toBeUndefined();
    expect(buttons[1].attributes("disabled")).toBeDefined();
    expect(buttons[2].attributes("disabled")).toBeDefined();
    await buttons[0].trigger("click");
    expect(download).toHaveBeenCalledWith(job);
  });

  it("keeps the download center in desktop navigation and mobile More", async () => {
    const routes = (await import("../src/router/index.js")).default
      .getRoutes();
    expect(routes.some((route) => route.name === "downloads")).toBe(true);
    const { desktopNavigation, moreNavigation } = await import(
      "../src/components/shell/navigation.js"
    );
    expect(
      desktopNavigation.flatMap((section) => section.items)
        .some((item) => item.name === "downloads"),
    ).toBe(true);
    expect(
      moreNavigation.find((item) => item.name === "downloads")?.desktop,
    ).toBe(true);
  });

  it("queues the selected trend points with the exact visible window", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const trend = useTrendStore();
    trend.stopped = false;
    trend.initialized = true;
    trend.device = { resource_id: "device-a", name: "UPS-01" };
    trend.points = [
      {
        resource_id: "point-a",
        name: "输出电压",
        spot_type: 1,
        unit: "V",
        realtime: null,
      },
    ];
    trend.selectedPointIds = ["point-a"];
    vi.spyOn(trend, "start").mockResolvedValue();
    vi.spyOn(trend, "stop").mockImplementation(() => {});
    vi.spyOn(trend, "rangeWindow").mockReturnValue({
      start: "2026-07-25T00:00:00Z",
      end: "2026-07-26T00:00:00Z",
    });
    const exports = useExportStore();
    const create = vi.spyOn(exports, "create").mockResolvedValue({ id: 44 });
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/trends", name: "trends", component: TrendView },
        {
          path: "/downloads",
          name: "downloads",
          component: { template: "<div>downloads</div>" },
        },
      ],
    });
    await router.push("/trends");
    await router.isReady();
    const wrapper = mount(TrendView, {
      global: {
        plugins: [pinia, router],
        stubs: {
          TrendChart: true,
          StatusDot: true,
        },
      },
    });
    await flushPromises();

    await wrapper.get("[data-testid='trend-export']").trigger("click");
    await flushPromises();

    expect(create).toHaveBeenCalledWith("point_data", {
      point_ids: ["point-a"],
      start: "2026-07-25T00:00:00Z",
      end: "2026-07-26T00:00:00Z",
      granularity: "auto",
    });
    expect(router.currentRoute.value.name).toBe("downloads");
  });

  it("clears the shared export action error when the trend view unmounts", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const trend = useTrendStore();
    trend.stopped = false;
    trend.initialized = true;
    trend.device = { resource_id: "device-a", name: "UPS-01" };
    trend.points = [
      {
        resource_id: "point-a",
        name: "输出电压",
        spot_type: 1,
        unit: "V",
        realtime: null,
      },
    ];
    trend.selectedPointIds = ["point-a"];
    vi.spyOn(trend, "start").mockResolvedValue();
    vi.spyOn(trend, "stop").mockImplementation(() => {});
    const exports = useExportStore();
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/trends", name: "trends", component: TrendView },
      ],
    });
    await router.push("/trends");
    await router.isReady();
    const wrapper = mount(TrendView, {
      global: {
        plugins: [pinia, router],
        stubs: {
          TrendChart: true,
          StatusDot: true,
        },
      },
    });
    await flushPromises();
    exports.actionError = "创建导出任务失败，请稍后重试";

    wrapper.unmount();

    expect(exports.actionError).toBe("");
  });
});
