import { expect, type Page, test } from "@playwright/test";

const total = (page: Page) => page.getByRole("grid", { name: "Sites" }).getAttribute("aria-rowcount");
const loaded = (page: Page) => expect(page.getByRole("grid").getByRole("row").nth(2)).toBeVisible();

test("Sites can be used without a mouse", async ({ page }) => {
  await page.goto("/sites");
  await loaded(page);
  await page.keyboard.press("/");
  await page.keyboard.type("amber-forge");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/q=amber-forge/);
  const grid = page.getByRole("grid", { name: "Sites" });
  await expect(grid).toBeFocused();
  await expect(grid.getByRole("row").nth(1)).toContainText("amber-forge");
  await page.keyboard.press("j");
  await expect(grid).toHaveAttribute("aria-activedescendant", "site-1");
  const name = await page.locator("#site-1 [role=gridcell]").nth(1).innerText();
  await page.keyboard.press("Enter");
  const heading = page.getByRole("complementary", { name: "Site details" }).getByRole("heading", { level: 2 });
  await expect(heading).toHaveText(name);
  await page.keyboard.press("j"); // the panel follows the list
  await expect(heading).not.toHaveText(name);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("complementary", { name: "Site details" })).toHaveCount(0);
  await expect(grid).toBeFocused();
  await page.keyboard.press("x");
  await page.keyboard.press("j");
  await page.keyboard.press("x");
  await expect(page.getByText("2 selected")).toBeVisible();
  // to a button of the selection bar, and press it
  await page.getByRole("button", { name: "Change niche" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toContainText("2 sites");
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await expect(page.getByText("2 selected")).toHaveCount(0);
});

test("filters by keyboard, as chips, in the address", async ({ page }) => {
  await page.goto("/sites");
  await loaded(page);
  await page.getByRole("button", { name: "Filter" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("menuitem", { name: "Label" })).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await page.getByRole("menuitemcheckbox", { name: /Mixed/ }).press("Enter");
  await page.keyboard.press("Escape");
  await expect(page).toHaveURL(/label=mixed/);
  await page.reload();
  await expect(page.getByRole("button", { name: "Remove filter Label: Mixed" })).toBeVisible();
  await expect(page.getByRole("grid").getByRole("row").nth(1)).toContainText("Mixed");
  await page.getByRole("button", { name: "Remove filter Label: Mixed" }).press("Enter");
  await expect(page).not.toHaveURL(/label/);
});

test("Review by keyboard: decide, skip, undo", async ({ page }) => {
  await page.goto("/review");
  const site = page.getByRole("main").getByRole("heading", { level: 2 });
  await expect(site).toBeVisible();
  const first = await site.innerText();
  const saved = page.waitForResponse((r) => r.url().endsWith("/label") && r.ok());
  await page.keyboard.press("1");
  await expect(site).not.toHaveText(first); // at once, before the server answers
  await saved;
  const second = await site.innerText();
  await page.keyboard.press("s");
  await expect(site).not.toHaveText(second);
  await expect(page.getByText("1 skipped")).toBeVisible();
  await page.keyboard.press("z");
  await expect(site).toHaveText(second);
  const undone = page.waitForResponse((r) => r.url().endsWith("/undo") && r.ok());
  await page.keyboard.press("z");
  await expect(site).toHaveText(first);
  await undone;
  // keys do nothing while typing
  await page.keyboard.press("n");
  await page.keyboard.type("1234 sz");
  await expect(page.getByLabel("Note")).toHaveValue("1234 sz");
  await expect(site).toHaveText(first);
});

test("the command menu reaches sites and screens", async ({ page }) => {
  await page.goto("/settings");
  await page.locator("h1").waitFor();
  await page.keyboard.press("Control+k");
  await page.keyboard.type("Runs");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/runs$/);
  await page.keyboard.press("Control+k");
  await page.keyboard.type("markup-in");
  await page.getByRole("option", { name: /markup-in-the-name/ }).click();
  await expect(page.getByRole("complementary", { name: "Site details" })).toContainText("markup-in-the-name.example");
});

test("markup from a crawled page is shown as text and never runs", async ({ page }) => {
  await page.goto("/sites?q=markup-in-the-name");
  await page.locator("#site-0").click();
  const panel = page.getByRole("complementary", { name: "Site details" });
  await expect(panel.getByRole("region", { name: "Evidence" })).toContainText("<script>window.hacked=1</script><img src=x onerror=window.hacked=1>");
  expect(await panel.locator("script, img").count()).toBe(0);
  expect(await page.evaluate(() => (window as unknown as { hacked?: number }).hacked)).toBeUndefined();
  for (const link of await panel.locator("a").all()) {
    expect(await link.getAttribute("href")).toMatch(/^https?:/);
    expect(await link.getAttribute("rel")).toBe("noopener noreferrer");
  }
});

test("very long names do not break any width", async ({ page }) => {
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: 800 });
    await page.goto("/sites?q=very-very");
    await page.locator("#site-0").click();
    await expect(page.getByRole("region", { name: "Evidence" })).toBeVisible();
    // once the panel has arrived: which elements stick out of the window?
    await expect.poll(() => page.evaluate(() => [...document.querySelectorAll("main *")].filter((e) => !e.classList.contains("sr-only") && e.getBoundingClientRect().right > innerWidth + 1).map((e) => `${e.tagName} ${e.className}`.slice(0, 90)))).toEqual([]);
  }
});

test("every state has a face: loading, empty, error, connection lost", async ({ page }) => {
  // loading
  let release = () => {};
  const gate = new Promise<void>((r) => (release = r));
  await page.route("**/api/sites?*", async (route) => { await gate; await route.continue(); });
  await page.goto("/sites");
  await expect(page.locator(".skeleton").first()).toBeVisible();
  release();
  await loaded(page);
  await page.unroute("**/api/sites?*");
  // empty
  await page.goto("/sites?q=there-is-no-such-site");
  await expect(page.getByText("No sites match")).toBeVisible();
  // error, then try again
  await page.route("**/api/runs?*", (route) => route.fulfill({ status: 422, json: { detail: "The database is not reachable." } }));
  await page.goto("/runs");
  await expect(page.getByRole("alert")).toContainText("The database is not reachable.");
  await page.unroute("**/api/runs?*");
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByRole("link", { name: /2026/ }).first()).toBeVisible();
  // connection lost: the data stays, marked as old; then back by itself
  await page.goto("/");
  await expect(page.getByText("Discovered")).toBeVisible();
  await page.route("**/api/events", (route) => route.abort());
  await page.goto("/");
  await expect(page.getByText(/Connection lost\./)).toBeVisible();
  await expect(page.getByText("Discovered")).toBeVisible();
  await page.unroute("**/api/events");
  await expect(page.getByText(/Connection lost\./)).toHaveCount(0, { timeout: 8000 });
});

test("the export is exactly the selection", async ({ page }) => {
  await page.goto("/sites?label=dofollow&pricing=free");
  await loaded(page);
  await page.getByRole("checkbox", { name: "Select all sites in this list" }).click();
  await page.keyboard.press("x"); // take the first one out again
  const count = Number(await total(page)) - 2;
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: /^Export/ }).click();
  const stream = await (await download).createReadStream();
  let text = "";
  for await (const part of stream) text += part;
  const first = await page.locator("#site-0 [role=gridcell]").nth(1).innerText();
  expect(text).not.toContain(`${first},`);
  expect((text.match(/\.example,/g) ?? []).length).toBeGreaterThanOrEqual(count);
  await expect(page.getByRole("button", { name: `Export ${count.toLocaleString("en-US")}` })).toBeVisible();
});

test("the theme can be chosen, stays after a reload, and can follow the system again", async ({ browser, baseURL }) => {
  const context = await browser.newContext({ baseURL, colorScheme: "dark" });
  const page = await context.newPage();
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  const background = () => page.evaluate(() => (document.body ? getComputedStyle(document.body).backgroundColor : ""));
  await page.goto("/settings");
  await expect(page.getByRole("radio", { name: "System" })).toBeChecked();
  const dark = await background();
  // by keyboard, like any group of choices
  await page.getByRole("radio", { name: "System" }).focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("radio", { name: "Light" })).toBeChecked();
  const light = await background();
  expect(light).not.toBe(dark);
  await expect(page.getByText("unsaved change")).toHaveCount(0); // nothing to save
  // the right colours are there before the app itself has started
  await page.route("**/assets/*.js", (route) => route.abort());
  await page.goto("/sites", { waitUntil: "commit" });
  await expect.poll(background).toBe(light);
  await page.unroute("**/assets/*.js");
  await page.goto("/");
  await page.locator("h1").waitFor();
  expect(await background()).toBe(light);
  await page.keyboard.press("Control+k");
  await page.keyboard.type("theme system");
  await page.keyboard.press("Enter");
  expect(await background()).toBe(dark);
  expect(errors.filter((e) => !e.includes("ERR_FAILED"))).toEqual([]); // nothing blocked by the page's policy
  await context.close();
});

test("an imported file is crawled straight away, unless told not to", async ({ page }) => {
  // the demo never crawls: only here does the page believe that it is the real thing
  await page.route("**/api/overview", async (route) => {
    const answer = await route.fetch();
    await route.fulfill({ response: answer, json: { ...(await answer.json()), demo: false } });
  });
  const sent: string[] = [];
  const sample = [{ input: "fresh.com", site: "fresh.com", niche: "", result: "new" }];
  const counts = { total: 1, new: 1, known: 0, blocked: 0, invalid: 0, duplicates: 0, sample };
  await page.route(/\/api\/settings\/seeds\?/, async (route) => {
    sent.push(new URL(route.request().url()).search);
    await route.fulfill({ json: { ...counts, run_id: null, crawling: 0 } });
  });
  const file = { name: "mine.csv", mimeType: "text/csv", buffer: Buffer.from("domain\nfresh.com\n") };
  await page.goto("/settings");
  const box = page.getByRole("checkbox", { name: "Crawl the new sites straight away" });
  await page.getByLabel("CSV file with sites").setInputFiles(file);
  await expect(box).toBeChecked();
  await page.getByRole("button", { name: "Import 1 new site and crawl" }).click();
  await expect(page.getByText("1 site imported")).toBeVisible();
  await page.getByLabel("CSV file with sites").setInputFiles(file);
  await box.click();
  await page.getByRole("button", { name: "Import 1 new site", exact: true }).click();
  await expect.poll(() => sent).toEqual(["?crawl=true", "?crawl=false"]);
  await page.unrouteAll({ behavior: "ignoreErrors" });
});
