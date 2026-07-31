import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const frontendRoot = fileURLToPath(new URL("..", import.meta.url));
const sourceRoot = join(frontendRoot, "src");

function source(path) {
  const target = join(sourceRoot, path);
  assert.equal(existsSync(target), true, `${path} must exist`);
  return readFileSync(target, "utf8");
}

function sourceFiles(directory) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const target = join(directory, entry.name);
    if (entry.isDirectory()) return sourceFiles(target);
    return /\.(?:css|js|vue)$/.test(entry.name) ? [target] : [];
  });
}

test("Vue application wires Pinia, Router, the root component, and shared styles", () => {
  const main = source("main.js");
  assert.match(main, /createPinia/);
  assert.match(main, /router/);
  assert.match(main, /App\.vue/);
  assert.match(main, /styles\/tokens\.css/);
  assert.match(main, /styles\/base\.css/);

  const index = readFileSync(join(frontendRoot, "index.html"), "utf8");
  assert.match(index, /viewport-fit=cover/);

  const vite = readFileSync(join(frontendRoot, "vite.config.js"), "utf8");
  assert.match(vite, /@vitejs\/plugin-vue/);
  assert.match(vite, /plugins:\s*\[vue\(\)\]/);
});

test("repository CI runs frontend contracts before the production build", () => {
  const makefile = readFileSync(join(frontendRoot, "..", "Makefile"), "utf8");
  assert.match(makefile, /frontend-lint:\s*frontend-install/);
  assert.match(makefile, /frontend-test:\s*frontend-install/);
  assert.match(makefile, /npm test --prefix frontend/);
  assert.match(
    makefile,
    /ci:\s*backend-test frontend-lint frontend-test frontend-build/,
  );
});

test("route views are split away from the initial application bundle", () => {
  const router = source("router/index.js");
  assert.match(router, /const FoundationView = \(\) => import\(/);
  assert.match(router, /const BigscreenView = \(\) => import\(/);
  assert.doesNotMatch(router, /^import .*FoundationView/m);
});

test("the lazy ECharts budget remains explicit and bounded", () => {
  const config = readFileSync(join(frontendRoot, "vite.config.js"), "utf8");
  assert.match(config, /chunkSizeWarningLimit:\s*550/);
  assert.doesNotMatch(config, /chunkSizeWarningLimit:\s*(?:[6-9]\d\d|\d{4,})/);
});

test("prototype color, type, radius, shadow, and shell tokens are preserved", () => {
  const tokens = source("styles/tokens.css");
  const expectedTokens = [
    ["--font-sans", '"Barlow", "Noto Sans SC"'],
    ["--font-display", '"Barlow Semi Condensed"'],
    ["--font-mono", '"JetBrains Mono"'],
    ["--color-canvas", "#eef1f5"],
    ["--color-ink", "#16202e"],
    ["--color-sidebar", "#0d1526"],
    ["--color-primary", "#0f9d8f"],
    ["--color-primary-bright", "#28e0c8"],
    ["--color-info", "#2f8fed"],
    ["--color-danger", "#e5322f"],
    ["--color-warning", "#e69a00"],
    ["--color-success", "#37c98f"],
    ["--color-border", "#e4e8ee"],
    ["--radius-control", "8px"],
    ["--radius-card", "14px"],
    ["--shadow-card", "0 1px 3px rgba(20, 32, 50, 0.04)"],
    ["--desktop-sidebar-width", "246px"],
    ["--desktop-header-height", "60px"],
  ];

  for (const [name, value] of expectedTokens) {
    assert.match(tokens, new RegExp(`${name}:\\s*${value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`));
  }
});

test("the prototype foundation is extracted into reusable Vue components", () => {
  const components = [
    "components/base/UiButton.vue",
    "components/base/UiTag.vue",
    "components/base/StatusDot.vue",
    "components/base/UiCard.vue",
    "components/base/DataTable.vue",
    "components/base/FilterChip.vue",
    "components/base/UiModal.vue",
    "components/base/TrendChart.vue",
    "components/base/SpaceTree.vue",
  ];

  for (const component of components) {
    const text = source(component);
    assert.match(text, /<template>/, `${component} must provide a template`);
  }

  assert.match(source("components/base/UiModal.vue"), /role="dialog"/);
  assert.match(source("components/base/TrendChart.vue"), /ResizeObserver/);
  assert.match(source("components/base/SpaceTree.vue"), /aria-expanded/);
});

test("desktop, mobile, and fixed-canvas bigscreen shells keep their layout contracts", () => {
  const desktop = source("components/shell/DesktopShell.vue");
  assert.match(desktop, /var\(--desktop-sidebar-width\)/);
  assert.match(desktop, /var\(--desktop-header-height\)/);

  const mobile = [
    source("components/shell/MobileShell.vue"),
    source("components/shell/navigation.js"),
  ].join("\n");
  for (const label of ["总览", "告警", "实时", "更多"]) {
    assert.match(mobile, new RegExp(label));
  }
  assert.match(mobile, /safe-area-inset-top/);
  assert.match(mobile, /safe-area-inset-bottom/);
  assert.match(mobile, /min-height:\s*44px/);
  assert.match(mobile, /height:\s*100vh;\s*height:\s*100dvh/);
  assert.doesNotMatch(mobile, /min-height:\s*100vh/);

  const bigscreen = source("components/shell/BigscreenShell.vue");
  assert.match(bigscreen, /1920/);
  assert.match(bigscreen, /1080/);
  assert.match(bigscreen, /Math\.min/);
  assert.match(bigscreen, /scale\(/);
  assert.match(bigscreen, /dv-ticker 34s linear infinite/);

  const resolver = source("components/shell/AppShell.vue");
  assert.match(resolver, /max-width:\s*639px/);
  assert.match(resolver, /BigscreenShell/);
  assert.match(resolver, /MobileShell/);
  assert.match(resolver, /DesktopShell/);
});

test("responsive and keyboard foundations are correct from their first render", () => {
  const resolver = source("components/shell/AppShell.vue");
  assert.match(resolver, /const mobileMediaQuery = window\.matchMedia/);
  assert.match(resolver, /ref\(mobileMediaQuery\.matches\)/);

  const modal = source("components/base/UiModal.vue");
  assert.match(modal, /\{\s*immediate:\s*true\s*\}/);
  assert.match(modal, /firstFocusable \|\| panel\.value/);

  const table = source("components/base/DataTable.vue");
  assert.match(table, /interactiveRows/);
  assert.match(table, /:tabindex="interactiveRows \? 0 : undefined"/);
  assert.match(table, /@keydown\.enter=/);
  assert.match(table, /@keydown\.space\.prevent=/);

  const tree = source("components/base/SpaceTree.vue");
  for (const key of ["ArrowDown", "ArrowUp", "ArrowRight", "ArrowLeft", "Home", "End"]) {
    assert.match(tree, new RegExp(key));
  }
  assert.match(tree, /:tabindex=/);
});

test("all visible clocks are fixed to Asia/Shanghai", () => {
  const time = source("utils/time.js");
  assert.match(time, /timeZone:\s*["']Asia\/Shanghai["']/);
  assert.match(source("components/shell/MobileShell.vue"), /formatShanghaiTime/);
  assert.match(source("components/shell/BigscreenShell.vue"), /formatShanghaiDate/);
});

test("mobile route policy and bigscreen connection states remain explicit", () => {
  const resolver = source("components/shell/AppShell.vue");
  assert.match(resolver, /mobileRouteNames/);
  assert.match(resolver, /router\.replace\(\{\s*name:\s*["']more["']/);

  const bigscreen = source("components/shell/BigscreenShell.vue");
  assert.match(bigscreen, /connectionTone\(connection\)/);
  assert.match(bigscreen, /bigscreen-shell__status--danger/);
  assert.match(bigscreen, /bigscreen-shell__status--warning/);
});

test("trend charts expose a textual alternative while their canvas stays decorative", () => {
  const chart = source("components/base/TrendChart.vue");
  assert.match(chart, /LegendComponent/);
  assert.match(chart, /ariaLabel/);
  assert.match(chart, /role="img"/);
  assert.match(chart, /:aria-label=/);
  assert.match(chart, /aria-hidden="true"/);
});

test("mobile more preserves desktop-only handoff entries and their toast feedback", () => {
  const navigation = source("components/shell/navigation.js");
  for (const label of [
    "监控总览",
    "告警中心",
    "实时数据",
    "历史趋势分析",
    "历史告警查询",
    "告警统计分析",
    "下载中心",
    "监控大屏",
    "空间设备拓扑",
    "通知配置",
    "通知记录",
    "系统与连接",
    "系统设置",
    "审计日志",
  ]) {
    assert.match(navigation, new RegExp(label));
  }

  const view = source("views/FoundationView.vue");
  assert.match(view, /showDesktopToast/);
  assert.match(view, /role="status"/);
  assert.match(view, /建议在桌面端使用/);
});

test("read-only phase-one navigation contains no EMS write surface", () => {
  const router = source("router/index.js");
  for (const path of [
    "/",
    "/alarms",
    "/topology",
    "/realtime",
    "/trends",
    "/history",
    "/system",
    "/settings",
    "/audit",
    "/bigscreen",
  ]) {
    assert.match(router, new RegExp(`path:\\s*["']${path.replace("/", "\\/")}["']`));
  }
  assert.doesNotMatch(router, /rules/i);

  const production = sourceFiles(sourceRoot)
    .map((path) => readFileSync(path, "utf8"))
    .join("\n");
  assert.equal(production.includes(["set", "event", "rules"].join("_")), false);
  assert.equal(production.includes(["", "north", "setting"].join("/")), false);
  assert.doesNotMatch(production, /support\.js/);
});
