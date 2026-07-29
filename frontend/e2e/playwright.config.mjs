// 独立运行 `npm run test:e2e` 前需先起完整栈（数据库、后端、前端）；
// 推荐入口是仓库根的 `make e2e`，由 tests/e2e/run.sh 编排 compose 后调用本配置。
import { defineConfig } from "@playwright/test";

const baseURL =
  process.env.E2E_FRONTEND_URL || "http://127.0.0.1:35173";
const optionalEdgeProject = process.env.E2E_EDGE_CHANNEL === "1"
  ? [
      {
        name: "desktop-edge-1440x900",
        grep: /@desktop/,
        use: {
          browserName: "chromium",
          channel: "msedge",
          viewport: { width: 1440, height: 900 },
        },
      },
    ]
  : [];

export default defineConfig({
  testDir: ".",
  testMatch: "*.spec.mjs",
  forbidOnly: !!process.env.CI,
  outputDir: "../../tmp/playwright-results",
  snapshotPathTemplate:
    "{testDir}/__screenshots__/{projectName}/{arg}{ext}",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 90_000,
  expect: {
    timeout: 15_000,
    toHaveScreenshot: {
      animations: "disabled",
      maxDiffPixelRatio: 0.01,
    },
  },
  use: {
    baseURL,
    colorScheme: "light",
    locale: "zh-CN",
    timezoneId: "Asia/Shanghai",
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "desktop-1440x900",
      grep: /@desktop/,
      use: {
        browserName: "chromium",
        viewport: { width: 1440, height: 900 },
      },
    },
    {
      name: "desktop-1366x768",
      grep: /@desktop/,
      use: {
        browserName: "chromium",
        viewport: { width: 1366, height: 768 },
      },
    },
    {
      name: "mobile-393x852",
      grep: /@mobile/,
      use: {
        browserName: "chromium",
        viewport: { width: 393, height: 852 },
        hasTouch: true,
        isMobile: true,
      },
    },
    {
      name: "mobile-430x932",
      grep: /@mobile/,
      use: {
        browserName: "chromium",
        viewport: { width: 430, height: 932 },
        hasTouch: true,
        isMobile: true,
      },
    },
    {
      name: "mobile-webkit-393x852",
      grep: /@mobile/,
      use: {
        browserName: "webkit",
        viewport: { width: 393, height: 852 },
        hasTouch: true,
        isMobile: true,
      },
    },
    {
      name: "bigscreen-1920x1080",
      grep: /@bigscreen/,
      use: {
        browserName: "chromium",
        viewport: { width: 1920, height: 1080 },
      },
    },
    {
      name: "bigscreen-1280x720",
      grep: /@bigscreen/,
      use: {
        browserName: "chromium",
        viewport: { width: 1280, height: 720 },
      },
    },
    ...optionalEdgeProject,
  ],
});
