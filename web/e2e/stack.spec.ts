import { expect, test } from "@playwright/test";

/** The real stack: forking workers, PostgreSQL, Redis, fake sites. No search provider at all. */
test("start, pause, resume and stop a run", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Start run" }).first().click();
  const dialog = page.getByRole("dialog", { name: "Start run" });
  await dialog.getByLabel("Search pages per query").fill("0");
  await expect(dialog.getByText("Sites already waiting").locator("..")).toContainText("10");
  await expect(dialog.getByText("Searches this will use").locator("..")).toContainText("0");
  const start = dialog.getByRole("button", { name: "Start run" });
  await expect(start).toBeEnabled();
  await start.dblclick(); // one run, not two
  await expect(page).toHaveURL(/\/runs\/.+/);
  const header = page.locator("header");
  await expect(header.getByText("Running")).toBeVisible();
  await expect(page.getByRole("log")).toContainText("Homepage", { timeout: 30_000 });

  await page.getByRole("button", { name: "Pause" }).click();
  await expect(page.getByRole("button", { name: "Pausing…" })).toBeDisabled();
  await expect(header.getByText("Paused")).toBeVisible({ timeout: 60_000 });
  const heading = page.getByRole("heading", { level: 1 });
  const atPause = await heading.innerText();
  expect(atPause).toMatch(/^\d of 10 sites$/);
  await page.waitForTimeout(4000); // nobody works while paused
  expect(await heading.innerText()).toBe(atPause);

  await page.getByRole("button", { name: "Resume" }).click();
  await expect(header.getByText("Running")).toBeVisible();
  await page.goto("/");
  await expect(page.getByText("Crawling now:")).toBeVisible({ timeout: 20_000 });

  await page.getByRole("button", { name: "Stop" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Stop run" }).click();
  await expect(page.getByRole("region", { name: "Last run" }).getByText("Stopped")).toBeVisible({ timeout: 30_000 });

  const runs = await (await page.request.get("/api/runs")).json();
  expect(runs.total).toBe(1);
  expect(runs.runs[0]).toMatchObject({ status: "stopped", searches_used: 0, cost_usd: 0 });
  expect(runs.runs[0].finished).toBeLessThan(10);
});
