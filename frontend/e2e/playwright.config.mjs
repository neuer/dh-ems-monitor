import { defineConfig } from "@playwright/test";

const baseURL =
  process.env.E2E_FRONTEND_URL || "http://127.0.0.1:35173";

export default defineConfig({
  testDir: ".",
  testMatch: "a14.spec.mjs",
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
    browserName: "chromium",
    colorScheme: "light",
    locale: "zh-CN",
    timezoneId: "Asia/Shanghai",
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "desktop-1440x900",
      grep: /@desktop/,
      use: { viewport: { width: 1440, height: 900 } },
    },
    {
      name: "mobile-393x852",
      grep: /@mobile/,
      use: {
        viewport: { width: 393, height: 852 },
        hasTouch: true,
        isMobile: true,
      },
    },
    {
      name: "mobile-430x932",
      grep: /@mobile/,
      use: {
        viewport: { width: 430, height: 932 },
        hasTouch: true,
        isMobile: true,
      },
    },
    {
      name: "bigscreen-1920x1080",
      grep: /@bigscreen/,
      use: { viewport: { width: 1920, height: 1080 } },
    },
    {
      name: "bigscreen-1280x720",
      grep: /@bigscreen/,
      use: { viewport: { width: 1280, height: 720 } },
    },
  ],
});
