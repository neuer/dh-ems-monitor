import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick, reactive } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";

import {
  createOverviewSocket,
  mergeOverviewEvents,
  normalizeOverview,
} from "../src/api/overview.js";
import { apiClient } from "../src/api/client.js";
import DesktopShell from "../src/components/shell/DesktopShell.vue";
import { desktopNavigation } from "../src/components/shell/navigation.js";
import { useAuthStore } from "../src/stores/auth.js";
import { useInterfaceStore } from "../src/stores/interface.js";
import { useOverviewStore } from "../src/stores/overview.js";
import OverviewView from "../src/views/OverviewView.vue";

const snapshot = {
  generated_at: "2026-07-24T02:30:00+00:00",
  alarm_by_level: { 1: 2, 2: 3, 3: 1, 4: 0, 5: 1 },
  devices: {
    total: 256,
    online: 252,
    offline: 4,
    offline_list: ["2#UPS", "3#精密空调"],
  },
  subsystems: [
    {
      name: "供配电",
      en: "POWER",
      abbr: "PWR",
      health: 98,
      devices: 80,
      online: 78,
      active_alarms: 2,
    },
    {
      name: "制冷暖通",
      en: "HVAC",
      abbr: "HVAC",
      health: 94,
      devices: 60,
      online: 58,
      active_alarms: 3,
    },
    {
      name: "环境动力",
      en: "ENVIRONMENT",
      abbr: "ENV",
      health: 100,
      devices: 50,
      online: 50,
      active_alarms: 0,
    },
    {
      name: "消防",
      en: "FIRE",
      abbr: "FIRE",
      health: 100,
      devices: 30,
      online: 30,
      active_alarms: 1,
    },
    {
      name: "安防",
      en: "SECURITY",
      abbr: "SEC",
      health: 100,
      devices: 36,
      online: 36,
      active_alarms: 1,
    },
  ],
  link: {
    online: true,
    connected_since: "2026-07-23T23:30:00+00:00",
    last_data_push_at: "2026-07-24T02:29:52+00:00",
    last_alarm_push_at: "2026-07-24T02:29:42+00:00",
    queue_backlog: 7,
  },
  recent_alarms: [
    {
      guid: "alarm-1",
      level: 1,
      event_source: "1#精密空调",
      event_location: "华东园区/1号楼/机房301",
      content: "回风温度过高",
      snapshot: "28.6",
      event_time: "2026-07-24T02:29:00+00:00",
      recovered: false,
      acked: false,
      manual_closed: false,
    },
  ],
  trend_24h: Array.from({ length: 24 }, (_, index) => ({
    ts: 1_721_800_000 + index * 3_600,
    1: index % 3,
    2: 0,
    3: 0,
    4: 0,
    5: 0,
    total: index % 3,
  })),
};

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("overview transport contract", () => {
  it("normalizes a complete bounded snapshot and rejects malformed data", () => {
    const normalized = normalizeOverview(snapshot);
    expect(normalized.subsystems).toHaveLength(5);
    expect(normalized.trend_24h).toHaveLength(24);
    expect(normalized.alarm_by_level["1"]).toBe(2);

    expect(() =>
      normalizeOverview({
        ...snapshot,
        trend_24h: snapshot.trend_24h.slice(1),
      }),
    ).toThrow(/trend_24h/);
    expect(() =>
      normalizeOverview({
        ...snapshot,
        devices: { ...snapshot.devices, online: 300 },
      }),
    ).toThrow(/devices/);
  });

  it("authenticates in the first frame, subscribes without URL credentials, and dispatches events", () => {
    class FakeSocket {
      static instances = [];

      constructor(url) {
        this.url = url;
        this.sent = [];
        FakeSocket.instances.push(this);
      }

      send(value) {
        this.sent.push(JSON.parse(value));
      }

      close() {}
    }

    const onReady = vi.fn();
    const onEvent = vi.fn();
    createOverviewSocket({
      token: "secret.jwt",
      onReady,
      onEvent,
      WebSocketImpl: FakeSocket,
      location: { protocol: "http:", host: "monitor.test" },
    });
    const socket = FakeSocket.instances[0];
    expect(socket.url).toBe("ws://monitor.test/api/v1/ws");
    expect(socket.url).not.toContain("secret.jwt");

    socket.onopen();
    expect(socket.sent).toEqual([
      { token: "secret.jwt" },
      { sub: ["overview", "alarms"] },
    ]);
    socket.onmessage({
      data: JSON.stringify({
        type: "ready",
        sub: ["overview", "alarms"],
      }),
    });
    socket.onmessage({
      data: JSON.stringify({
        ch: "alarms",
        type: "alarm",
        data: snapshot.recent_alarms[0],
      }),
    });
    expect(onReady).toHaveBeenCalledOnce();
    expect(onEvent).toHaveBeenCalledOnce();
  });

  it("merges only newer buffered alarm lifecycle events after the REST snapshot", () => {
    const newer = {
      ...snapshot.recent_alarms[0],
      content: "已更新",
      acked: true,
      ack_time: "2026-07-24T02:31:00+00:00",
    };
    const older = {
      ...snapshot.recent_alarms[0],
      content: "旧事件",
      event_time: "2026-07-24T02:20:00+00:00",
    };
    const merged = mergeOverviewEvents(snapshot, [
      { ch: "alarms", type: "update", data: newer },
      { ch: "alarms", type: "alarm", data: older },
    ]);

    expect(merged.recent_alarms[0].content).toBe("已更新");
    expect(merged.recent_alarms[0].acked).toBe(true);
  });

  it("merges lifecycle events from the reactive Pinia snapshot", () => {
    const reactiveSnapshot = reactive(structuredClone(snapshot));
    const updated = {
      ...snapshot.recent_alarms[0],
      acked: true,
      ack_by: "tong",
      ack_time: "2026-07-24T02:31:00+00:00",
    };

    expect(() =>
      mergeOverviewEvents(reactiveSnapshot, [
        { ch: "alarms", type: "update", data: updated },
      ]),
    ).not.toThrow();
  });

  it("drops update events for unknown guids but accepts new alarms", () => {
    const ghost = {
      guid: "ghost-1",
      level: 2,
      content: "幽灵更新",
      event_time: "2026-07-24T02:32:00+00:00",
      acked: true,
      ack_time: "2026-07-24T02:32:00+00:00",
    };
    const dropped = mergeOverviewEvents(snapshot, [
      { ch: "alarms", type: "update", data: ghost },
    ]);
    expect(dropped.recent_alarms).toHaveLength(1);
    expect(
      dropped.recent_alarms.some((alarm) => alarm.guid === "ghost-1"),
    ).toBe(false);

    const fresh = mergeOverviewEvents(snapshot, [
      { ch: "alarms", type: "alarm", data: ghost },
    ]);
    expect(fresh.recent_alarms[0].guid).toBe("ghost-1");
    expect(fresh.recent_alarms).toHaveLength(2);
  });
});

describe("overview state and prototype-preserving view", () => {
  it("keeps the JWT in session storage and exposes only a generic login error", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    vi.spyOn(apiClient, "post").mockResolvedValueOnce({
      data: {
        token: "issued.jwt",
        user: {
          username: "viewer1",
          display_name: "值班员",
          role: "viewer",
        },
      },
    });

    await auth.login("viewer1", "not-retained");
    expect(sessionStorage.getItem("dcm.jwt")).toBe("issued.jwt");
    expect(auth.user.display_name).toBe("值班员");

    vi.spyOn(apiClient, "post").mockRejectedValueOnce(
      new Error("LDAP bind details"),
    );
    await expect(auth.login("viewer1", "wrong")).rejects.toThrow(
      "authentication failed",
    );
    expect(auth.error).toBe("用户名或密码错误，或认证服务暂不可用");
    expect(auth.error).not.toContain("LDAP");
  });

  it("expires the browser session on REST 401 and WebSocket 4401", async () => {
    const expired = vi.fn();
    window.addEventListener("dcm:session-expired", expired);
    sessionStorage.setItem("dcm.jwt", "expired.jwt");

    await expect(
      apiClient.get("/expired", {
        adapter: async () => {
          const error = new Error("unauthorized");
          error.response = { status: 401 };
          throw error;
        },
      }),
    ).rejects.toThrow("unauthorized");
    expect(sessionStorage.getItem("dcm.jwt")).toBeNull();

    sessionStorage.setItem("dcm.jwt", "expired-again.jwt");
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    overview.stopped = false;
    overview.connectionGeneration = 1;
    overview.handleSocketClose(
      "expired-again.jwt",
      1,
      { code: 4401 },
    );

    expect(overview.stopped).toBe(true);
    expect(sessionStorage.getItem("dcm.jwt")).toBeNull();
    expect(expired).toHaveBeenCalledTimes(2);
    window.removeEventListener("dcm:session-expired", expired);
  });

  it("updates shell badges and connection semantics from the real snapshot", () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    const ui = useInterfaceStore();

    overview.applySnapshot(snapshot);

    expect(overview.activeAlarmCount).toBe(7);
    expect(ui.activeAlarmCount).toBe(7);
    expect(ui.connections.map(({ key }) => key)).toEqual([
      "平台",
      "数据",
      "告警",
    ]);
    expect(ui.connections[1].value).toBe("8s前");
    expect(ui.connections[2].value).toBe("18s前");

    overview.realtime = "stale";
    overview.syncInterface();
    expect(ui.connections[0]).toMatchObject({
      value: "实时断流",
      healthy: false,
      stale: true,
    });
  });

  it("shows a stalled link instead of NaN when a push timestamp fails to parse", () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    const ui = useInterfaceStore();
    overview.applySnapshot(snapshot);
    overview.realtime = "live";
    overview.snapshot = {
      ...overview.snapshot,
      link: {
        ...overview.snapshot.link,
        last_data_push_at: "not-a-time",
      },
    };

    overview.syncInterface();

    expect(ui.connections[1]).toMatchObject({
      value: "断流",
      healthy: false,
      stale: true,
    });
    expect(ui.connections[1].value).not.toContain("NaN");
    // The parseable alarm push timestamp still renders its age.
    expect(ui.connections[2].value).toBe("18s前");
  });

  it("does not let a stale socket snapshot mark a newer connection live", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    let release;
    vi.spyOn(apiClient, "get").mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = () => resolve({ data: snapshot });
        }),
    );
    overview.connectionGeneration = 1;
    overview.stopped = false;

    const pending = overview.snapshotAfterReady(1);
    overview.connectionGeneration = 2;
    overview.realtime = "connecting";
    release();
    await pending;

    expect(overview.snapshot).toBeNull();
    expect(overview.realtime).toBe("connecting");
  });

  it("invalidates an in-flight snapshot when its WebSocket disconnects", async () => {
    vi.useFakeTimers();
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    let release;
    vi.spyOn(apiClient, "get").mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = () => resolve({ data: snapshot });
        }),
    );
    overview.applySnapshot(snapshot);
    overview.connectionGeneration = 1;
    overview.stopped = false;

    const pending = overview.snapshotAfterReady(1);
    overview.scheduleReconnect("valid.jwt", 1);
    release();
    await pending;

    expect(overview.connectionGeneration).toBeGreaterThan(1);
    expect(overview.realtime).toBe("stale");
    overview.stop();
  });

  it("follows a buffered aggregate event with another consistent snapshot", async () => {
    vi.useFakeTimers();
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    overview.connectionGeneration = 1;
    overview.stopped = false;
    overview.realtime = "live";
    let release;
    const get = vi
      .spyOn(apiClient, "get")
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            release = () => resolve({ data: snapshot });
          }),
      )
      .mockResolvedValue({ data: snapshot });

    const pending = overview.snapshotAfterReady(1);
    overview.receiveEvent(
      {
        ch: "overview",
        type: "stats",
        data: { device: { id: "ups-2", status: 0, t: 1_721_900_000 } },
      },
      1,
    );
    release();
    await pending;
    await vi.advanceTimersByTimeAsync(300);

    expect(get).toHaveBeenCalledTimes(2);
    overview.stop();
    vi.useRealTimers();
  });

  it("keeps the live indicator stable during a background snapshot poll", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    let release;
    vi.spyOn(apiClient, "get").mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = () => resolve({ data: snapshot });
        }),
    );
    overview.applySnapshot(snapshot);
    overview.connectionGeneration = 1;
    overview.stopped = false;
    overview.realtime = "live";

    const pending = overview.backgroundRefresh(1);
    expect(overview.realtime).toBe("live");
    release();
    await pending;

    expect(overview.realtime).toBe("live");
  });

  it("clears a lingering snapshot error once a live event merges", () => {
    vi.useFakeTimers();
    const pinia = createPinia();
    setActivePinia(pinia);
    const overview = useOverviewStore();
    overview.applySnapshot(snapshot);
    overview.connectionGeneration = 1;
    overview.stopped = false;
    overview.realtime = "live";
    overview.error = "概览数据暂时不可用";

    overview.receiveEvent(
      {
        ch: "alarms",
        type: "update",
        data: {
          ...snapshot.recent_alarms[0],
          acked: true,
          ack_time: "2026-07-24T02:31:00+00:00",
        },
      },
      1,
    );

    expect(overview.error).toBe("");
    expect(overview.snapshot.recent_alarms[0].acked).toBe(true);
    overview.stop();
  });

  it("renders the 24h alarm trend without smoothing integer counts", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    useOverviewStore().applySnapshot(snapshot);
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", name: "overview", component: OverviewView },
        { path: "/alarms", name: "alarms", component: { template: "<div />" } },
        { path: "/trends", name: "trends", component: { template: "<div />" } },
      ],
    });
    await router.push("/");
    await router.isReady();

    const overview = useOverviewStore();
    vi.spyOn(overview, "start").mockResolvedValue();
    const TrendChartStub = {
      name: "TrendChart",
      props: ["option"],
      template: "<div data-testid=\"trend-chart\" />",
    };
    const wrapper = mount(OverviewView, {
      global: {
        plugins: [pinia, router],
        stubs: {
          TrendChart: TrendChartStub,
        },
      },
    });
    await nextTick();

    const option = wrapper.findComponent(TrendChartStub).props("option");
    expect(option.series).toHaveLength(5);
    expect(option.series.every((series) => series.smooth === false)).toBe(
      true,
    );
    wrapper.unmount();
  });

  it("binds the desktop profile and logout to the authenticated session", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const auth = useAuthStore();
    auth.initialized = true;
    auth.user = {
      username: "viewer1",
      display_name: "值班员",
      role: "viewer",
    };
    const overview = useOverviewStore();
    const stop = vi.spyOn(overview, "stop");
    const logout = vi.spyOn(auth, "logout").mockResolvedValue();
    // Register every named route the desktop navigation renders so the
    // shell keeps resolving RouterLinks when navigation.js grows entries.
    const router = createRouter({
      history: createMemoryHistory(),
      routes: desktopNavigation
        .flatMap((group) => group.items)
        .map((item) => ({
          path: item.name === "overview" ? "/" : `/${item.name}`,
          name: item.name,
          component: { template: "<div />" },
          ...(item.name === "overview"
            ? { meta: { title: "运行概览", titleEn: "OVERVIEW" } }
            : {}),
        })),
    });
    await router.push("/");
    await router.isReady();

    const wrapper = mount(DesktopShell, {
      global: {
        plugins: [pinia, router],
        stubs: {
          RouterLink: { template: "<a><slot /></a>" },
        },
      },
      slots: { default: "<div />" },
    });

    expect(wrapper.find(".desktop-shell__avatar").text()).toBe("值");
    expect(wrapper.find(".desktop-shell__profile-copy").text()).toContain(
      "值班员",
    );
    expect(wrapper.find(".desktop-shell__profile-meta").text()).toContain(
      "viewer1 · 查看者 · 一期只读",
    );
    await wrapper.find("[aria-label='退出登录']").trigger("click");
    expect(stop).toHaveBeenCalledOnce();
    expect(logout).toHaveBeenCalledOnce();
    wrapper.unmount();
  });

  it("renders the desktop and mobile overview structure without fake point or PUE values", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    useOverviewStore().applySnapshot(snapshot);
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", name: "overview", component: OverviewView },
        { path: "/alarms", name: "alarms", component: { template: "<div />" } },
        { path: "/trends", name: "trends", component: { template: "<div />" } },
      ],
    });
    await router.push("/");
    await router.isReady();

    const overview = useOverviewStore();
    const start = vi.spyOn(overview, "start").mockResolvedValue();
    const stop = vi.spyOn(overview, "stop");
    const wrapper = mount(OverviewView, {
      global: {
        plugins: [pinia, router],
        stubs: {
          TrendChart: { template: "<div data-testid=\"trend-chart\" />" },
        },
      },
    });
    await nextTick();

    expect(start).not.toHaveBeenCalled();
    expect(wrapper.text()).toContain("子系统健康度");
    expect(wrapper.text()).toContain("活动告警分布");
    expect(wrapper.text()).toContain("最新告警");
    expect(wrapper.text()).toContain("关键趋势 · 近 24h");
    expect(wrapper.text()).toContain("回风温度过高");
    expect(wrapper.findAll("[data-subsystem]")).toHaveLength(10);
    expect(wrapper.find(".overview-mobile__hero").exists()).toBe(true);
    // 移动端 KPI 与桌面同 5 卡(2-2-1),首卡"活动告警"红卡可点进告警中心
    const mobileKpis = wrapper.findAll(".overview-mobile__kpi");
    expect(mobileKpis).toHaveLength(5);
    expect(mobileKpis[0].text()).toContain("活动告警");
    expect(mobileKpis[0].element.tagName).toBe("BUTTON");
    expect(
      wrapper
        .findAll(".overview-kpi")
        .filter((item) => item.element.tagName === "BUTTON"),
    ).toHaveLength(2);
    expect(wrapper.text()).not.toContain("PUE");
    expect(wrapper.text()).not.toContain("在线测点");
    wrapper.unmount();
    expect(stop).not.toHaveBeenCalled();
  });
});
