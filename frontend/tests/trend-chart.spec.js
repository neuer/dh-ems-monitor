import { mount } from "@vue/test-utils";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";

// echarts 替身：TrendChart 只走 init/use 与实例方法，断言都在这个桩对象上。
const echartsStub = vi.hoisted(() => {
  const chart = {
    setOption: vi.fn(),
    showLoading: vi.fn(),
    hideLoading: vi.fn(),
    resize: vi.fn(),
    dispose: vi.fn(),
  };
  return {
    chart,
    init: vi.fn(() => chart),
    use: vi.fn(),
  };
});

vi.mock("echarts/core", () => ({
  init: echartsStub.init,
  use: echartsStub.use,
}));
vi.mock("echarts/charts", () => ({ BarChart: {}, LineChart: {} }));
vi.mock("echarts/components", () => ({
  GridComponent: {},
  LegendComponent: {},
  MarkLineComponent: {},
  TooltipComponent: {},
}));
vi.mock("echarts/renderers", () => ({ CanvasRenderer: {} }));

import TrendChart from "../src/components/base/TrendChart.vue";

let resizeCallback = null;

function mountChart(props = {}) {
  return mount(TrendChart, {
    props: {
      option: { series: [{ type: "line", data: [1, 2] }] },
      ariaLabel: "负载趋势",
      ...props,
    },
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  resizeCallback = null;
  vi.stubGlobal(
    "ResizeObserver",
    class ResizeObserver {
      constructor(callback) {
        resizeCallback = callback;
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("TrendChart echarts lifecycle", () => {
  it("applies the option on mount and disposes the chart on unmount", () => {
    const option = { series: [{ type: "line", data: [1, 2] }] };
    const wrapper = mountChart({ option });

    expect(echartsStub.init).toHaveBeenCalledOnce();
    expect(echartsStub.chart.setOption).toHaveBeenCalledWith(option, {
      notMerge: true,
      lazyUpdate: false,
    });

    wrapper.unmount();
    expect(echartsStub.chart.dispose).toHaveBeenCalledOnce();
  });

  it("resizes only when the observer reports a non-zero box", () => {
    const wrapper = mountChart();

    resizeCallback([{ contentRect: { width: 0, height: 0 } }]);
    expect(echartsStub.chart.resize).not.toHaveBeenCalled();

    resizeCallback([{ contentRect: { width: 640, height: 320 } }]);
    expect(echartsStub.chart.resize).toHaveBeenCalledOnce();
    wrapper.unmount();
  });

  it("re-applies the option when props.option changes", async () => {
    const wrapper = mountChart();
    const next = { series: [{ type: "line", data: [3, 4] }] };

    await wrapper.setProps({ option: next });

    expect(echartsStub.chart.setOption).toHaveBeenCalledTimes(2);
    expect(echartsStub.chart.setOption).toHaveBeenLastCalledWith(next, {
      notMerge: true,
      lazyUpdate: false,
    });
    wrapper.unmount();
  });

  it("does not flash the loading mask when mounted without loading", () => {
    const wrapper = mountChart({ loading: false });

    expect(echartsStub.chart.showLoading).not.toHaveBeenCalled();
    expect(echartsStub.chart.hideLoading).not.toHaveBeenCalled();
    wrapper.unmount();
  });

  it("shows the mask on mount when loading and toggles it with the prop", async () => {
    const wrapper = mountChart({ loading: true });

    expect(echartsStub.chart.showLoading).toHaveBeenCalledOnce();
    expect(echartsStub.chart.showLoading).toHaveBeenCalledWith(
      expect.objectContaining({
        text: "加载中",
        color: "#0f9d8f",
        textColor: "#64708a",
        maskColor: "transparent",
      }),
    );
    expect(echartsStub.chart.hideLoading).not.toHaveBeenCalled();

    await wrapper.setProps({ loading: false });
    expect(echartsStub.chart.hideLoading).toHaveBeenCalledOnce();

    await wrapper.setProps({ loading: true });
    expect(echartsStub.chart.showLoading).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it("keeps the empty overlay hidden while loading", async () => {
    const wrapper = mountChart({ empty: true, loading: true });

    expect(wrapper.find(".trend-chart__empty").exists()).toBe(false);

    await wrapper.setProps({ loading: false });
    expect(wrapper.find(".trend-chart__empty").exists()).toBe(true);
    wrapper.unmount();
  });
});
