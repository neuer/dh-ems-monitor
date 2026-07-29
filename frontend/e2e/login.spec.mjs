import { expect, test } from "@playwright/test";

// 真实浏览器登录流程（不走截图基线）。dev 账号与 a14 同源：
// MOCK_AD_USERS=tong:admin:devpass,viewer1:viewer:devpass（DEV-SPEC §3）。

test("@desktop wrong password shows an error and stays on the login form", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.locator(".login-view")).toBeVisible();

  await page.locator('input[name="username"]').fill("viewer1");
  await page.locator('input[name="password"]').fill("wrong-pass");
  await page.getByRole("button", { name: "登录平台" }).click();

  await expect(page.locator(".login-view__error")).toContainText(
    "用户名或密码错误",
  );
  await expect(page.locator(".login-view")).toBeVisible();
  await expect(page.locator(".desktop-shell")).toHaveCount(0);
});

test("@desktop valid dev credentials land in the desktop shell", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.locator(".login-view")).toBeVisible();

  await page.locator('input[name="username"]').fill("viewer1");
  await page.locator('input[name="password"]').fill("devpass");
  await page.getByRole("button", { name: "登录平台" }).click();

  await expect(page.locator(".desktop-shell")).toBeVisible();
  await expect(page.locator(".login-view")).toHaveCount(0);
});
