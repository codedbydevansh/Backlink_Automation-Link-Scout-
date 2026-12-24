import { expect, test } from "@playwright/test";

test.describe.configure({ mode: "serial" });

// The limits are for a normal computer. GitHub's machines have a few slow processors and no graphics
// card, so there only a real breakdown fails: a page that needs five times as long.
const SLACK = process.env.CI ? 5 : 1;

test("10,000 sites: a filter answers within 300 ms", async ({ page }) => {
  await page.goto("/sites");
  await expect(page.locator("#site-0")).toBeVisible();
  const times: number[] = [];
  for (const [view, sign] of [["Dofollow, free, has email", "Free"], ["Failed", "Failed"], ["Dofollow with a contact email", "Dofollow"]] as const) {
    await page.getByRole("button", { name: "Views" }).click();
    const item = page.getByRole("menuitem", { name: view, exact: true });
    await item.waitFor();
    times.push(
      await item.evaluate(async (el, word) => {
        const grid = document.querySelector("[role=grid]") as HTMLElement;
        const before = grid.getAttribute("aria-rowcount");
        const start = performance.now();
        (el as HTMLElement).click();
        while (grid.getAttribute("aria-rowcount") === before || !document.querySelector("#site-0")?.textContent?.includes(word)) {
          if (performance.now() - start > 5000) throw new Error("no answer in 5 s");
          await new Promise(requestAnimationFrame);
        }
        return performance.now() - start;
      }, sign),
    );
  }
  console.log("filter to new rows on screen, ms:", times.map(Math.round).join(", "));
  expect(Math.max(...times)).toBeLessThan(300 * SLACK);
});

test("10,000 sites: scrolling stays smooth", async ({ page }) => {
  await page.goto("/sites");
  await expect(page.locator("#site-0")).toBeVisible();
  const frames = await page.getByRole("grid").evaluate(async (grid) => {
    const gaps: number[] = [];
    let last = performance.now();
    const end = last + 4000;
    while (last < end) {
      grid.scrollTop += 240; // about 14,000 px a second
      await new Promise(requestAnimationFrame);
      const now = performance.now();
      gaps.push(now - last);
      last = now;
    }
    gaps.sort((a, b) => a - b);
    return { count: gaps.length, p95: gaps[Math.floor(gaps.length * 0.95)] ?? 0, worst: gaps.at(-1) ?? 0, rows: grid.querySelectorAll("[role=row]").length };
  });
  console.log("scrolling:", JSON.stringify(frames));
  expect(frames.p95).toBeLessThan(34 * SLACK); // no more than one dropped frame
  expect(frames.rows).toBeLessThan(80); // only what is visible is on the page
  await page.keyboard.press("End");
  await expect(page.locator("#site-9999")).toBeVisible();
});
