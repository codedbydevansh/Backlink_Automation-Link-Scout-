import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

const PASSWORD = "only-for-tests"; // of the demo server that is started for this test

test("sign in, stay signed in, sign out", async ({ page }) => {
  await page.goto("/sites?label=dofollow");
  await expect(page).toHaveTitle("Sign in · Synapse Link Scout");
  await expect(page.getByRole("navigation")).toHaveCount(0); // nothing of the dashboard yet
  await expect(page.getByLabel("Password", { exact: true })).toBeFocused();
  await page.keyboard.type("wrong");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("alert")).toHaveText("That password is not right.");
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByRole("button", { name: "Show password" }).click();
  await expect(page.getByLabel("Password", { exact: true })).toHaveAttribute("type", "text");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("grid", { name: "Sites" })).toBeVisible(); // the page that was asked for
  await expect(page).toHaveURL(/label=dofollow/);
  await page.reload();
  await expect(page.getByRole("img", { name: "Synapse Link Scout" })).toBeVisible();
  await expect(page.getByRole("grid", { name: "Sites" })).toBeVisible();

  await page.goto("/settings");
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  expect((await page.request.get("/api/sites")).status()).toBe(401);
});

test("a login that ended leads back to the login page", async ({ page, context }) => {
  await page.goto("/");
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  await context.clearCookies(); // also what a restart of the server does
  await page.getByRole("link", { name: "Runs" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible({ timeout: 10_000 });
});

for (const colorScheme of ["dark", "light"] as const) {
  test(`no serious accessibility problem on the login page, ${colorScheme}`, async ({ browser, baseURL }) => {
    const context = await browser.newContext({ baseURL, colorScheme, reducedMotion: "reduce" });
    const page = await context.newPage();
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 844 });
      await page.goto("/");
      await page.getByLabel("Password", { exact: true }).fill("x");
      const { violations } = await new AxeBuilder({ page }).analyze();
      expect(violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(" | ")}`)).toEqual([]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
    }
    await context.close();
  });
}
