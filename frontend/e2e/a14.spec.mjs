import { expect, test } from "@playwright/test";

const FORBIDDEN_EMS_WRITES = [
  ["set", "event", "rules"].join("_"),
  ["", "north", "setting"].join("/"),
];

const STABLE_SCREENSHOT_CSS = `
  *, *::before, *::after {
    animation: none !important;
    caret-color: transparent !important;
    transition: none !important;
  }
  .mobile-shell__clock,
  .bigscreen-shell__clock,
  [class*="collection-time"],
  [class*="point-time"],
  [class*="bigscreen"][class*="time"] {
    visibility: hidden !important;
  }
  .bigscreen-shell__connections strong,
  .bigscreen-shell__ticker-track,
  .bigscreen-foundation__alarms article > strong,
  .bigscreen-foundation__alarms article > p,
  .bigscreen-foundation__alarms article > footer,
  .bigscreen-foundation__alarms article time,
  .bigscreen-foundation__kpis article strong,
  .trend-card__value,
  .trend-card__stats {
    visibility: hidden !important;
  }
`;

async function navigateStable(page, path) {
  await page.goto(path);
  await page.addStyleTag({ content: STABLE_SCREENSHOT_CSS });
}

async function authenticate(page, request, username = "viewer1") {
  const response = await request.post("/api/v1/auth/login", {
    data: { username, password: "devpass" },
  });
  expect(response.status()).toBe(200);
  const body = await response.json();
  await page.goto("/");
  await page.evaluate((token) => {
    window.sessionStorage.setItem("dcm.jwt", token);
  }, body.token);
  await navigateStable(page, "/");
}

function rejectEmsWrites(page) {
  const observed = [];
  page.on("request", (request) => {
    const url = request.url();
    if (FORBIDDEN_EMS_WRITES.some((entry) => url.includes(entry))) {
      observed.push(`${request.method()} ${url}`);
    }
  });
  return observed;
}

async function assertNoOverflow(page) {
  const overflow = await page.evaluate(() => ({
    document: document.documentElement.scrollWidth -
      document.documentElement.clientWidth,
    body: document.body.scrollWidth - document.body.clientWidth,
  }));
  expect(overflow.document).toBeLessThanOrEqual(1);
  expect(overflow.body).toBeLessThanOrEqual(1);
}

async function dispatchTouches(locator, type, touches) {
  await locator.evaluate(
    (element, payload) => {
      const event = new Event(payload.type, {
        bubbles: true,
        cancelable: true,
      });
      Object.defineProperty(event, "touches", {
        value: payload.touches,
      });
      element.dispatchEvent(event);
    },
    { type, touches },
  );
}

test("@desktop desktop handoff routes keep the dense shell and visual baseline", async ({
  page,
  request,
}) => {
  const forbidden = rejectEmsWrites(page);
  await authenticate(page, request, "tong");
  await expect(page.locator(".desktop-shell")).toBeVisible();
  await expect(page.locator(".mobile-shell")).toHaveCount(0);
  const sidebar = page.locator(".desktop-shell__sidebar");
  await expect(sidebar).toBeVisible();
  expect(Math.round((await sidebar.boundingBox()).width)).toBe(246);

  const routes = [
    ["overview", "/"],
    ["topology", "/topology"],
    ["realtime", "/realtime"],
    ["trends", "/trends"],
    ["alarms", "/alarms"],
    ["history", "/history"],
    ["statistics", "/statistics"],
    ["downloads", "/downloads"],
    ["silences", "/silences"],
    ["notification-config", "/notification-config"],
    ["notification-logs", "/notification-logs"],
    ["system", "/system"],
    ["settings", "/settings"],
    ["audit", "/audit"],
  ];
  for (const [name, path] of routes) {
    await navigateStable(page, path);
    await expect(page.locator(".desktop-shell")).toBeVisible();
    if (name === "alarms") {
      await expect(page.locator(".alarm-row").first()).toBeVisible({
        timeout: 30_000,
      });
    }
    if (name === "trends") {
      // 掩码定位器必须命中已渲染的图表，否则图表未就绪时掩码落空、
      // 截图是否遮蔽取决于时序。
      await expect(page.locator(".trend-chart canvas").first())
        .toBeVisible({ timeout: 30_000 });
    }
    await assertNoOverflow(page);
    // 趋势页 canvas 曲线/时间轴/阈值标注是 mock 时变数据（DEC-049 非确定
    // 内容），掩码处理；卡片结构、筛选与配色仍受基线保护。
    await expect(page).toHaveScreenshot(`${name}.png`, {
      fullPage: false,
      ...(name === "trends"
        ? { mask: [page.locator(".trend-chart")] }
        : {}),
    });
  }
  // webhooks 为本期新增路由，像素基线待下次 A14 基线刷新时固化；
  // 先覆盖 shell 渲染、横向溢出与 EMS 写守卫。
  await navigateStable(page, "/webhooks");
  await expect(page.locator(".desktop-shell")).toBeVisible();
  await assertNoOverflow(page);
  expect(forbidden).toEqual([]);
});

test("@mobile both prototype viewports cover six screens and gestures", async ({
  page,
  request,
}, testInfo) => {
  const forbidden = rejectEmsWrites(page);
  await authenticate(page, request);
  await expect(page.locator(".mobile-shell")).toBeVisible();
  await expect(page.locator(".desktop-shell")).toHaveCount(0);
  await expect(page.locator(".mobile-shell__tabs a")).toHaveCount(4);
  await assertNoOverflow(page);

  const routes = [
    ["overview", "/"],
    ["alarms", "/alarms"],
    ["realtime", "/realtime"],
    ["trends", "/trends"],
    ["history", "/history"],
    ["more", "/more"],
  ];
  for (const [name, path] of routes) {
    await navigateStable(page, path);
    await expect(page.locator(".mobile-shell")).toBeVisible();
    if (name === "alarms") {
      await expect(page.locator(".alarm-row").first()).toBeVisible({
        timeout: 30_000,
      });
    }
    if (name === "trends") {
      // 掩码定位器必须命中已渲染的图表，否则图表未就绪时掩码落空、
      // 截图是否遮蔽取决于时序。
      await expect(page.locator(".trend-chart canvas").first())
        .toBeVisible({ timeout: 30_000 });
    }
    await assertNoOverflow(page);
    // 趋势页 canvas 曲线/时间轴/阈值标注是 mock 时变数据（DEC-049 非确定
    // 内容），掩码处理；卡片结构、筛选与配色仍受基线保护。
    await expect(page).toHaveScreenshot(`${name}.png`, {
      fullPage: false,
      ...(name === "trends"
        ? { mask: [page.locator(".trend-chart")] }
        : {}),
    });
  }

  await navigateStable(page, "/alarms");
  const search = page.getByTestId("alarm-mobile-search");
  await search.fill("E2E");
  await expect(search).toHaveValue("E2E");

  await navigateStable(page, "/realtime");
  const pointRows = page.locator(".point-row");
  await expect(pointRows).not.toHaveCount(0);
  await pointRows.first().click();
  const detail = page.locator(".point-detail--open");
  await expect(detail).toBeVisible();
  await dispatchTouches(detail, "touchstart", [
    { clientX: 12, clientY: 320 },
  ]);
  await dispatchTouches(detail, "touchmove", [
    { clientX: 130, clientY: 322 },
  ]);
  await dispatchTouches(detail, "touchend", []);
  await expect(page.locator(".point-detail--open")).toHaveCount(0);

  const content = page.locator(".mobile-shell__content");
  await content.evaluate((element) => {
    element.scrollTop = 0;
  });
  await expect.poll(() => content.evaluate((element) => element.scrollTop))
    .toBe(0);
  await dispatchTouches(content, "touchstart", [
    { clientX: 120, clientY: 100 },
  ]);
  await dispatchTouches(content, "touchmove", [
    { clientX: 122, clientY: 276 },
  ]);
  await expect(page.locator(".mobile-shell__pull")).toContainText(
    "释放刷新",
  );
  await dispatchTouches(content, "touchend", []);
  await expect(page.locator(".mobile-shell__toast")).toBeVisible();

  await navigateStable(page, "/trends");
  const chart = page.locator(".trend-chart canvas");
  await expect(chart).not.toHaveCount(0);
  const touchAction = await chart.first().evaluate(
    (element) => getComputedStyle(element.parentElement).touchAction,
  );
  expect(["pan-y", "auto"]).toContain(touchAction);
  expect(testInfo.project.use.viewport.width).toBeGreaterThanOrEqual(393);
  expect(forbidden).toEqual([]);
});

test("@bigscreen fixed 1920x1080 canvas only scales and stays read-only", async ({
  page,
  request,
}, testInfo) => {
  const forbidden = rejectEmsWrites(page);
  await authenticate(page, request);
  await navigateStable(page, "/bigscreen");
  const canvas = page.locator(".bigscreen-shell__canvas");
  await expect(canvas).toBeVisible();
  const geometry = await canvas.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      width: style.width,
      height: style.height,
      transform: element.style.transform,
    };
  });
  expect(geometry.width).toBe("1920px");
  expect(geometry.height).toBe("1080px");
  const expectedScale = Math.min(
    testInfo.project.use.viewport.width / 1920,
    testInfo.project.use.viewport.height / 1080,
  );
  const scaleMatch = geometry.transform.match(/scale\(([^)]+)\)/);
  expect(scaleMatch).not.toBeNull();
  expect(Number(scaleMatch[1])).toBeCloseTo(expectedScale, 5);
  await expect(page.getByTestId("heat-cell")).toHaveCount(60);
  await expect(
    page.getByText("确认", { exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByText("静默", { exact: true }),
  ).toHaveCount(0);
  // 热力格数值来自 mock-ems 的时变曲线（相位噪声随采集时刻漂移），
  // 颜色无法靠固定数据确定性化；用掩码遮住热力区，保留其余版面的配色回归。
  await expect(page).toHaveScreenshot("bigscreen.png", {
    fullPage: false,
    mask: [page.getByTestId("heat-cell")],
  });
  expect(forbidden).toEqual([]);
});
