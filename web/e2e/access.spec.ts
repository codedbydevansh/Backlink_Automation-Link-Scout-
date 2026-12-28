import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

const ready = (page: Page) => expect(page.locator("[aria-busy=true]")).toHaveCount(0);
const VIEWS: Record<string, (page: Page) => Promise<void>> = {
  Overview: async (page) => { await page.goto("/"); },
  Sites: async (page) => { await page.goto("/sites"); },
  "Sites, panel": async (page) => { await page.goto("/sites?label=dofollow"); await page.locator("#site-2").click(); await page.getByRole("region", { name: "Contacts" }).waitFor(); },
  "Sites, filter menu": async (page) => { await page.goto("/sites"); await page.getByRole("button", { name: "Filter" }).click(); await page.getByRole("menuitem", { name: "Label" }).press("ArrowRight"); },
  "Sites, filter menu while it loads": async (page) => { await page.route("**/api/sites/facets", () => {}); await page.goto("/sites"); await page.getByRole("button", { name: "Filter" }).click(); await page.getByRole("menuitem", { name: "Label" }).press("ArrowRight"); await page.getByText("Loading…").waitFor(); },
  "Sites, selection": async (page) => { await page.goto("/sites"); await page.getByRole("checkbox", { name: "Select all sites in this list" }).click(); },
  Marketplace: async (page) => { await page.goto("/marketplace"); await page.getByRole("list", { name: "Marketplace sites" }).waitFor(); },
  "Marketplace, filtered, with details": async (page) => { await page.goto("/marketplace?label=dofollow&pricing=free"); await page.getByRole("list", { name: "Marketplace sites" }).getByRole("heading").first().getByRole("button").click(); await page.getByRole("region", { name: "Contacts" }).waitFor(); },
  Review: async (page) => { await page.goto("/review"); await page.getByText("What its links show").waitFor(); },
  Runs: async (page) => { await page.goto("/runs"); },
  Run: async (page) => { await page.goto("/runs/demo-run-6"); await page.getByText("Site finished").first().waitFor(); },
  Settings: async (page) => { await page.goto("/settings"); await page.getByLabel("Your name").fill("Somebody else"); },
  "Command menu": async (page) => { await page.goto("/"); await page.locator("h1").waitFor(); await page.keyboard.press("Control+k"); await page.getByRole("dialog").waitFor(); },
  Shortcuts: async (page) => { await page.goto("/"); await page.locator("h1").waitFor(); await page.keyboard.press("?"); await page.getByRole("dialog").waitFor(); },
};

for (const colorScheme of ["dark", "light"] as const) {
  for (const [name, open] of Object.entries(VIEWS)) {
    test(`no serious accessibility problem: ${name}, ${colorScheme}`, async ({ browser, baseURL }) => {
      // reduced motion: colours are measured at rest, not in the middle of a fade
      const context = await browser.newContext({ baseURL, colorScheme, reducedMotion: "reduce" });
      const page = await context.newPage();
      await open(page);
      await ready(page);
      const { violations } = await new AxeBuilder({ page }).analyze();
      const bad = violations.filter((v) => v.impact === "serious" || v.impact === "critical");
      expect(bad.map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => `${n.target} ${n.any[0]?.message ?? ""}`).join(" | ")}`)).toEqual([]);
      await context.close();
    });
  }
}
