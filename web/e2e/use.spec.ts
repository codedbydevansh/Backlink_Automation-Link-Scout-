import { expect, type Page, test } from "@playwright/test";

const total = (page: Page) => page.getByRole("grid", { name: "Sites" }).getAttribute("aria-rowcount");
const loaded = (page: Page) => expect(page.getByRole("grid").getByRole("row").nth(2)).toBeVisible();

/** The demo never crawls and never buys. Lets the page believe that it is the real thing. */
async function notDemo(page: Page) {
  await page.route("**/api/events", (route) => route.abort()); // it would say "demo" again
  await page.route("**/api/overview", async (route) => {
    const answer = await route.fetch();
    await route.fulfill({ response: answer, json: { ...(await answer.json()), demo: false } });
  });
}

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
  await notDemo(page);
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

test("numbers are bought only after a look at the price", async ({ page }) => {
  // made-up answers: the demo has no search provider, and no test may spend money
  const state = { available: true, sites: 3, cost_usd: 0.1212, working: false, waiting_usd: null, message: null as string | null, spent_usd: 0, failed: false };
  const sent: unknown[] = [];
  await page.route(/\/api\/numbers/, async (route) => {
    if (route.request().method() === "POST") {
      sent.push(route.request().postDataJSON());
      Object.assign(state, { working: true });
      setTimeout(() => Object.assign(state, { working: false, sites: 0, message: "Numbers for 3 sites.", spent_usd: 0.1212 }), 1000);
    }
    await route.fulfill({ status: 200, json: state });
  });
  await page.goto("/marketplace");
  const get = page.getByRole("button", { name: "Get numbers for 3 sites" });
  await get.click();
  const dialog = page.getByRole("dialog", { name: "Get numbers for 3 sites?" });
  await expect(dialog).toContainText("$0.121");
  await dialog.getByRole("button", { name: "Later" }).click();
  expect(sent).toEqual([]);
  await get.click();
  await dialog.getByRole("button", { name: "Pay $0.121 and get them" }).click();
  await expect(page.getByRole("button", { name: "Getting numbers…" })).toBeDisabled();
  await expect(page.getByRole("button", { name: /^Get(ting)? numbers/ })).toHaveCount(0); // done: nothing left to buy
  expect(sent).toEqual([{ run_id: null, max_cost_usd: 0.1212 }]);

  Object.assign(state, { sites: 3, message: null, spent_usd: 0 });
  const { runs } = await (await page.request.get("/api/runs")).json();
  await page.goto(`/runs/${runs[0].run_id}`);
  const section = page.getByRole("region", { name: "Traffic, backlinks and spam score" });
  await expect(section).toContainText("3 sites of this run have no numbers yet");
  await section.getByRole("button", { name: "Get numbers for 3 sites" }).click();
  await dialog.getByRole("button", { name: /^Pay/ }).click();
  await expect(section).toContainText("Numbers for 3 sites. $0.121 spent.");
  expect(sent[1]).toEqual({ run_id: runs[0].run_id, max_cost_usd: 0.1212 });
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("an import can ask for numbers after the crawl, never by itself", async ({ page }) => {
  await notDemo(page);
  const sent: (string | null)[] = [];
  const sample = [{ input: "fresh.com", site: "fresh.com", niche: "", result: "new" }];
  const counts = { total: 1, new: 1, known: 0, blocked: 0, invalid: 0, duplicates: 0, sample, run_id: null, crawling: 0, numbers_usd: 0.1 };
  await page.route(/\/api\/settings\/seeds/, async (route) => {
    const url = new URL(route.request().url());
    if (!url.pathname.endsWith("preview")) sent.push(url.searchParams.get("numbers_max_usd"));
    await route.fulfill({ json: counts });
  });
  const file = { name: "mine.csv", mimeType: "text/csv", buffer: Buffer.from("domain\nfresh.com\n") };
  await page.goto("/settings");
  const box = page.getByRole("checkbox", { name: "Then get traffic, backlinks and spam score" });
  const go = page.getByRole("button", { name: "Import 1 new site and crawl" });
  await page.getByLabel("CSV file with sites").setInputFiles(file);
  await expect(box).not.toBeChecked();
  await go.click();
  await expect.poll(() => sent).toEqual([null]);
  await page.getByLabel("CSV file with sites").setInputFiles(file);
  await box.click();
  await expect(page.getByText(/Costs at most \$0\.100/)).toBeVisible();
  await go.click();
  await expect.poll(() => sent).toEqual([null, "0.1"]);
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("the numbers of a site stand in Sites too", async ({ page }) => {
  const { rows } = await (await page.request.get("/api/market?sort=traffic&limit=1")).json();
  const site = rows[0];
  await page.setViewportSize({ width: 1440, height: 900 }); // on a narrow page these columns leave first
  await page.goto(`/sites?q=${site.domain}`);
  const row = page.getByRole("row", { name: new RegExp(site.domain) });
  await expect(page.getByRole("columnheader", { name: "Traffic" })).toBeVisible();
  await expect(row.getByTitle(site.traffic.toLocaleString("en-US"), { exact: true })).toBeVisible();
  await row.getByText(site.domain).click();
  const part = page.getByRole("complementary", { name: "Site details" }).getByRole("region", { name: "Traffic, backlinks and spam score" });
  await expect(part).toContainText(`Link rank${site.link_rank}`);
  await expect(part).toContainText(`Spam score${site.spam_score}%`);
});

test("the menu is a strip of icons that opens over the page", async ({ page, browser }) => {
  await page.goto("/marketplace");
  const menu = page.locator("aside").filter({ has: page.getByRole("navigation", { name: "Main" }) });
  const main = page.locator("#main");
  const width = async (of: typeof menu) => Math.round((await of.boundingBox())?.width ?? 0);
  const label = menu.getByText("Marketplace", { exact: true });
  await page.mouse.move(900, 500);
  await expect.poll(() => width(menu)).toBe(56);
  await expect(label).toHaveCSS("opacity", "0");
  const room = await width(main);
  await menu.hover();
  await expect.poll(() => width(menu)).toBe(232);
  await expect(label).toHaveCSS("opacity", "1");
  expect(await width(main)).toBe(room); // the page behind does not move
  await menu.getByRole("link", { name: "Runs" }).click();
  await expect(page).toHaveURL(/\/runs$/);
  await page.mouse.move(900, 500);
  await expect.poll(() => width(menu)).toBe(56); // also after a click in it

  await page.reload();
  await expect(page.locator("h1")).toBeVisible();
  await page.keyboard.press("Tab"); // "Skip to content"
  await page.keyboard.press("Tab");
  await expect.poll(() => width(menu)).toBe(232);

  // a finger cannot hover: a tablet keeps the whole menu, a phone its button
  const touch = await browser.newContext({ hasTouch: true, isMobile: true, viewport: { width: 1024, height: 768 } });
  const tablet = await touch.newPage();
  await tablet.goto(new URL("/runs", page.url()).href);
  await expect(tablet.getByRole("link", { name: "Marketplace" })).toBeVisible();
  expect(Math.round((await tablet.locator("aside").first().boundingBox())?.width ?? 0)).toBe(232);
  await tablet.setViewportSize({ width: 390, height: 800 });
  await expect(tablet.getByRole("link", { name: "Marketplace" })).toBeHidden();
  await tablet.getByRole("button", { name: "Open menu" }).click();
  await tablet.getByRole("link", { name: "Marketplace" }).click();
  await expect(tablet).toHaveURL(/\/marketplace$/);
  await touch.close();
});
