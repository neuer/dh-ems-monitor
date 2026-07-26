import { createRequire } from "node:module";

const require = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
);
const { chromium } = require("@playwright/test");

const baseURL = process.env.PROD_VERIFY_URL;
if (!baseURL) {
  throw new Error("PROD_VERIFY_URL is required");
}

const origin = new URL(baseURL).origin;
const externalRequests = [];
const browser = await chromium.launch();
try {
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    locale: "zh-CN",
  });
  const page = await context.newPage();
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) {
      externalRequests.push(url.href);
      await route.abort("blockedbyclient");
      return;
    }
    await route.continue();
  });

  await page.goto(baseURL, { waitUntil: "networkidle" });
  await page.getByText("平台登录").waitFor();

  const result = await page.evaluate(async () => {
    const probes = [
      ['400 16px "Barlow"', "DCIM"],
      ['700 16px "Barlow"', "DCIM"],
      ['500 16px "Barlow Semi Condensed"', "12345"],
      ['600 16px "Barlow Semi Condensed"', "12345"],
      ['400 16px "JetBrains Mono"', "12:34:56"],
      ['600 16px "JetBrains Mono"', "12:34:56"],
      ['400 16px "Noto Sans SC"', "动环监控"],
      ['500 16px "Noto Sans SC"', "动环监控"],
      ['700 16px "Noto Sans SC"', "动环监控"],
    ];
    const loaded = [];
    for (const [font, sample] of probes) {
      await document.fonts.load(font, sample);
      loaded.push({ font, loaded: document.fonts.check(font, sample) });
    }
    await document.fonts.ready;
    return {
      loaded,
      bodyFamily: getComputedStyle(document.body).fontFamily,
      fontStatus: document.fonts.status,
    };
  });

  if (externalRequests.length > 0) {
    throw new Error(
      `external requests detected: ${externalRequests.join(", ")}`,
    );
  }
  const missing = result.loaded.filter((item) => !item.loaded);
  if (missing.length > 0 || result.fontStatus !== "loaded") {
    throw new Error(`font load failed: ${JSON.stringify(result)}`);
  }
  if (
    result.bodyFamily !== '"Barlow", "Noto Sans SC"' &&
    result.bodyFamily !== "Barlow, \"Noto Sans SC\""
  ) {
    throw new Error(`unexpected body font family: ${result.bodyFamily}`);
  }
  process.stdout.write(
    `offline fonts verified: ${result.loaded.length} probes\n`,
  );
} finally {
  await browser.close();
}
