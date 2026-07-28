import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { defineComponent, nextTick } from "vue";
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

import UiModal from "../src/components/base/UiModal.vue";
import DataTable from "../src/components/base/DataTable.vue";
import SpaceTree from "../src/components/base/SpaceTree.vue";
import AppShell from "../src/components/shell/AppShell.vue";
import BigscreenShell from "../src/components/shell/BigscreenShell.vue";
import { useInterfaceStore } from "../src/stores/interface.js";
import { useOverviewStore } from "../src/stores/overview.js";
import {
  formatShanghaiDate,
  formatShanghaiTime,
} from "../src/utils/time.js";

const StubView = defineComponent({
  name: "StubView",
  template: "<div data-testid=\"route-view\" />",
});

function installMatchMedia(initialMatches) {
  let matches = initialMatches;
  const listeners = new Set();
  const mediaQuery = {
    media: "(max-width: 639px)",
    get matches() {
      return matches;
    },
    addEventListener: (_event, listener) => listeners.add(listener),
    removeEventListener: (_event, listener) => listeners.delete(listener),
  };
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    value: vi.fn(() => mediaQuery),
  });
  return {
    setMatches(value) {
      matches = value;
      for (const listener of listeners) listener({ matches: value });
    },
  };
}

function testRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "overview", component: StubView, meta: { title: "总览" } },
      { path: "/more", name: "more", component: StubView, meta: { title: "更多" } },
      { path: "/topology", name: "topology", component: StubView, meta: { title: "拓扑" } },
      { path: "/system", name: "system", component: StubView, meta: { title: "系统" } },
      {
        path: "/bigscreen",
        name: "bigscreen",
        component: StubView,
        meta: { title: "大屏", shell: "bigscreen" },
      },
    ],
  });
}

async function mountShellAt({ path, mobile }) {
  const media = installMatchMedia(mobile);
  const router = testRouter();
  const pinia = createPinia();
  setActivePinia(pinia);
  const overview = useOverviewStore();
  const start = vi.spyOn(overview, "start").mockResolvedValue();
  const stop = vi.spyOn(overview, "stop");
  await router.push(path);
  await router.isReady();
  const wrapper = mount(AppShell, {
    global: {
      plugins: [pinia, router],
      stubs: {
        BigscreenShell: { template: "<div data-shell=\"bigscreen\"><slot /></div>" },
        DesktopShell: { template: "<div data-shell=\"desktop\"><slot /></div>" },
        MobileShell: { template: "<div data-shell=\"mobile\"><slot /></div>" },
      },
    },
  });
  await nextTick();
  await new Promise((resolve) => window.setTimeout(resolve, 0));
  await nextTick();
  return { media, overview, router, start, stop, wrapper };
}

beforeEach(() => {
  document.body.innerHTML = "";
  vi.stubGlobal(
    "ResizeObserver",
    class ResizeObserver {
      observe() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("responsive shell routing", () => {
  it("does not override the browser's initial mobile URL while Router is starting", async () => {
    installMatchMedia(true);
    const router = testRouter();
    const pinia = createPinia();
    setActivePinia(pinia);
    vi.spyOn(useOverviewStore(), "start").mockResolvedValue();
    const wrapper = mount(AppShell, {
      global: {
        plugins: [pinia, router],
        stubs: {
          BigscreenShell: { template: "<div data-shell=\"bigscreen\"><slot /></div>" },
          DesktopShell: { template: "<div data-shell=\"desktop\"><slot /></div>" },
          MobileShell: { template: "<div data-shell=\"mobile\"><slot /></div>" },
        },
      },
    });

    await router.isReady();
    await nextTick();
    expect(router.currentRoute.value.name).toBe("overview");
    wrapper.unmount();
  });

  it("keeps the global realtime connection alive across normal route changes", async () => {
    const { overview, router, start, stop, wrapper } =
      await mountShellAt({ path: "/", mobile: false });
    overview.realtime = "live";

    expect(start).toHaveBeenCalledOnce();
    await router.push("/topology");
    await nextTick();

    expect(router.currentRoute.value.name).toBe("topology");
    expect(stop).not.toHaveBeenCalled();
    expect(overview.realtime).toBe("live");

    wrapper.unmount();
    expect(stop).toHaveBeenCalledOnce();
  });

  it("redirects a desktop-only route to More on the initial 639px render", async () => {
    const { router, wrapper } = await mountShellAt({ path: "/topology", mobile: true });
    expect(router.currentRoute.value.name).toBe("more");
    expect(wrapper.find("[data-shell='mobile']").exists()).toBe(true);
    wrapper.unmount();
  });

  it("keeps desktop-only routes at 640px and redirects when the viewport becomes mobile", async () => {
    const { media, router, wrapper } = await mountShellAt({ path: "/system", mobile: false });
    expect(router.currentRoute.value.name).toBe("system");
    expect(wrapper.find("[data-shell='desktop']").exists()).toBe(true);

    media.setMatches(true);
    await nextTick();
    await new Promise((resolve) => window.setTimeout(resolve, 0));
    expect(router.currentRoute.value.name).toBe("more");
    expect(wrapper.find("[data-shell='mobile']").exists()).toBe(true);
    wrapper.unmount();
  });

  it("redirects the fixed-canvas bigscreen route to the mobile home on small viewports", async () => {
    const { router, wrapper } = await mountShellAt({ path: "/bigscreen", mobile: true });
    expect(router.currentRoute.value.name).toBe("overview");
    expect(wrapper.find("[data-shell='mobile']").exists()).toBe(true);
    expect(wrapper.find("[data-shell='bigscreen']").exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("modal keyboard lifecycle", () => {
  it("focuses the first control on initial open, traps both Tab directions, and restores focus", async () => {
    const opener = document.createElement("button");
    document.body.append(opener);
    opener.focus();

    const wrapper = mount(UiModal, {
      props: { open: true, title: "测试弹层" },
      slots: {
        default: "<button data-testid=\"body-action\">正文操作</button>",
        footer: "<button data-testid=\"last-action\">最后操作</button>",
      },
    });
    await nextTick();
    await nextTick();

    const close = document.querySelector(".ui-modal__close");
    const last = document.querySelector("[data-testid='last-action']");
    expect(document.activeElement).toBe(close);

    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", shiftKey: true }));
    expect(document.activeElement).toBe(last);

    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab" }));
    expect(document.activeElement).toBe(close);

    await wrapper.setProps({ open: false });
    await nextTick();
    expect(document.activeElement).toBe(opener);
    wrapper.unmount();
  });
});

describe("keyboard interaction contracts", () => {
  it("only makes table rows focusable and actionable when explicitly enabled", async () => {
    const columns = [{ key: "name", label: "名称" }];
    const rows = [{ id: "row-1", name: "第一行" }];
    const wrapper = mount(DataTable, { props: { columns, rows } });
    const passiveRow = wrapper.find("tbody tr");

    expect(passiveRow.attributes("tabindex")).toBeUndefined();
    await passiveRow.trigger("click");
    expect(wrapper.emitted("row-click")).toBeUndefined();

    await wrapper.setProps({ interactiveRows: true });
    const interactiveRow = wrapper.find("tbody tr");
    expect(interactiveRow.attributes("tabindex")).toBe("0");
    await interactiveRow.trigger("keydown", { key: "Enter" });
    expect(wrapper.emitted("row-click")).toHaveLength(1);
    wrapper.unmount();
  });

  it("uses one roving tab stop and supports APG tree navigation keys", async () => {
    const wrapper = mount(SpaceTree, {
      attachTo: document.body,
      props: {
        nodes: [
          {
            id: "root",
            name: "园区",
            children: [{ id: "room", name: "机房" }],
          },
        ],
        expandedIds: new Set(["root"]),
        selectedId: "root",
      },
    });
    const rootItem = wrapper.find("[data-node-id='root']");
    const roomItem = wrapper.find("[data-node-id='room']");

    expect(wrapper.findAll("[role='treeitem']").filter((item) => item.attributes("tabindex") === "0"))
      .toHaveLength(1);
    rootItem.element.focus();
    await rootItem.trigger("keydown", { key: "ArrowDown" });
    expect(document.activeElement).toBe(roomItem.element);

    await roomItem.trigger("keydown", { key: "Home" });
    expect(document.activeElement).toBe(rootItem.element);

    await rootItem.trigger("keydown", { key: "End" });
    expect(document.activeElement).toBe(roomItem.element);

    await roomItem.trigger("keydown", { key: "ArrowLeft" });
    expect(document.activeElement).toBe(rootItem.element);

    await rootItem.trigger("keydown", { key: "ArrowRight" });
    expect(document.activeElement).toBe(roomItem.element);
    wrapper.unmount();
  });

  it("keeps branch focus and expansion separate from leaf selection", async () => {
    const wrapper = mount(SpaceTree, {
      attachTo: document.body,
      props: {
        nodes: [
          {
            id: "root",
            name: "园区",
            children: [{ id: "room", name: "机房" }],
          },
        ],
        expandedIds: new Set(["root"]),
        selectedId: "room",
      },
    });
    const rootItem = wrapper.find("[data-node-id='root']");

    rootItem.element.focus();
    await rootItem.trigger("click");
    expect(wrapper.emitted("select")).toBeUndefined();
    expect(wrapper.emitted("toggle")).toHaveLength(1);
    wrapper.unmount();
  });
});

describe("timezone and bigscreen connection semantics", () => {
  it("formats visible time and date in Asia/Shanghai across a UTC day boundary", () => {
    const instant = new Date("2026-07-23T16:05:06Z");
    expect(formatShanghaiTime(instant)).toBe("00:05");
    expect(formatShanghaiTime(instant, true)).toBe("00:05:06");
    expect(formatShanghaiDate(instant)).toBe("2026-07-24 周五");
  });

  it("renders healthy, stale, and disconnected bigscreen connections distinctly", async () => {
    const router = testRouter();
    await router.push("/bigscreen");
    await router.isReady();
    const pinia = createPinia();
    setActivePinia(pinia);
    const store = useInterfaceStore();
    store.connections = [
      { key: "平台", value: "正常", healthy: true },
      { key: "数据", value: "陈旧", healthy: true, stale: true },
      { key: "告警", value: "断流", healthy: false, stale: true },
    ];

    const wrapper = mount(BigscreenShell, {
      global: { plugins: [pinia, router] },
    });
    const dots = wrapper.findAll(".bigscreen-shell__status");
    expect(dots[0].classes()).toContain("bigscreen-shell__status--success");
    expect(dots[1].classes()).toContain("bigscreen-shell__status--warning");
    expect(dots[2].classes()).toContain("bigscreen-shell__status--danger");
    wrapper.unmount();
  });
});
