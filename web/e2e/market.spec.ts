import { expect, type Page, test } from "@playwright/test";

const list = (page: Page) => page.getByRole("list", { name: "Marketplace sites" });
const cards = (page: Page) => list(page).getByRole("article");

// Tests run side by side on the same demo data: each one that changes something has its own sites.
const sitesOf = async (page: Page, query: string) => {
  await page.goto(`/marketplace?${query}`);
  await expect(cards(page).first()).toBeVisible();
};

test("filters narrow the list, stand in the address and can be removed", async ({ page }) => {
  await sitesOf(page, "");
  const all = await page.getByRole("button", { name: /^Export/ }).innerText();
  const filters = page.getByRole("region", { name: "Filters" });
  await filters.getByRole("checkbox", { name: "Dofollow" }).click();
  await filters.getByRole("checkbox", { name: "Free" }).click();
  await expect(page).toHaveURL(/label=dofollow/);
  await expect(page).toHaveURL(/pricing=free/);
  await expect(page.getByRole("button", { name: /^Export/ })).not.toHaveText(all);
  for (const card of (await cards(page).all()).slice(0, 5)) {
    await expect(card).toContainText("Free");
    await expect(card).toContainText("Dofollow");
  }
  await page.reload();
  await expect(filters.getByRole("checkbox", { name: "Dofollow" })).toBeChecked();
  await page.getByRole("button", { name: "Clear all" }).click();
  await expect(page.getByRole("button", { name: /^Export/ })).toHaveText(all);
});

test("sorting, pages and search", async ({ page }) => {
  await sitesOf(page, "");
  await page.getByRole("button", { name: /Change the order/ }).click();
  await page.getByRole("menuitem", { name: "Domain, A to Z" }).click();
  await expect(page).toHaveURL(/sort=domain.asc/);
  await expect(cards(page).first()).toContainText("a-very-");
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(page.getByText(/^26 to 50 of/)).toBeVisible();
  await page.getByLabel("Search the marketplace").fill("markup-in-the-name");
  await expect(cards(page)).toHaveCount(1); // and back on the first page
  await expect(page).not.toHaveURL(/page=/);
  await page.getByLabel("Search the marketplace").fill("no such site at all");
  await expect(page.getByText("No sites match")).toBeVisible();
});

test("numbers: short on the card, whole in the tip, as limits and in order", async ({ page }) => {
  await sitesOf(page, "sort=traffic.desc");
  const first = cards(page).first();
  const traffic = first.getByRole("definition").filter({ hasText: /^[\d.]+K$/ }).first();
  await expect(traffic).toHaveAttribute("title", /^\d{1,3}(,\d{3})+$/);
  await first.getByText("Link rank").hover();
  await expect(page.getByRole("tooltip")).toContainText("not the DR of Ahrefs");
  const filters = page.getByRole("region", { name: "Filters" });
  await filters.getByLabel("Spam score, at most").fill("8");
  await filters.getByLabel("Link rank, at least").fill("70");
  await expect(page).toHaveURL(/max_spam=8/);
  await expect(page).toHaveURL(/min_rank=70/);
  await expect(page.getByRole("button", { name: "Remove filter Spam score: at most 8%" })).toBeVisible();
  const rank = async () => Number(await first.getByRole("region", { name: "Authority" }).getByRole("definition").first().innerText());
  await expect.poll(rank).toBeGreaterThanOrEqual(70);
  await filters.getByLabel("Link rank, at least").fill("900");
  await expect(filters.getByRole("alert")).toHaveText("A whole number from 0 to 100.");
  await expect(page).toHaveURL(/min_rank=70/); // the last sensible value stays
  await page.getByRole("button", { name: "Clear all" }).click();
  await expect(filters.getByLabel("Spam score, at most")).toHaveValue("");
  await filters.getByRole("button", { name: "About these numbers" }).click();
  await expect(page.getByRole("dialog")).toContainText("Lower is better");
});

test("shortlist, category by hand, exclude and undo", async ({ page }) => {
  await sitesOf(page, "q=amber-pixel-lab");
  const name = await cards(page).first().getByRole("heading", { level: 2 }).innerText();
  await page.goto(`/marketplace?q=${name}`);
  const card = page.getByRole("article", { name });
  await card.getByRole("button", { name: "Add to the shortlist" }).click();
  await expect(card.getByRole("button", { name: "Take off the shortlist" })).toBeVisible();
  await page.getByRole("button", { name: "Shortlist", exact: true }).click();
  await expect(page).toHaveURL(/shortlisted=true/);
  await expect(card).toBeVisible();
  await card.getByRole("button", { name: /Change the category/ }).click();
  await page.getByRole("menuitem", { name: "Travel" }).click();
  await expect(card.getByRole("button", { name: /Change the category/ })).toHaveText("Travel");
  await card.getByRole("button", { name: "Take off the shortlist" }).click();
  await expect(card).toHaveCount(0);
  await page.getByRole("button", { name: "All sites" }).click();
  await card.getByRole("button", { name: "Exclude this site" }).click();
  await expect(card).toHaveCount(0);
  await page.getByRole("button", { name: "Excluded", exact: true }).click();
  await card.getByRole("button", { name: "Include again" }).click();
  await expect(card).toHaveCount(0);
  await page.getByRole("button", { name: "All sites" }).click();
  await expect(card).toBeVisible();
});

test("the details open by keyboard and close again", async ({ page }) => {
  await sitesOf(page, "q=cedar-orbit");
  const first = cards(page).first();
  const name = await first.getByRole("heading", { level: 2 }).innerText();
  await first.getByRole("heading", { level: 2 }).getByRole("button").focus();
  await page.keyboard.press("Enter");
  const panel = page.getByRole("complementary", { name: "Site details" });
  await expect(panel.getByRole("heading", { level: 2 })).toHaveText(name);
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
});

test("next to the details no word on a card is torn apart", async ({ page }) => {
  await sitesOf(page, "label=dofollow&pricing=sponsored");
  await cards(page).first().getByRole("heading", { level: 2 }).getByRole("button").click();
  await expect(page.getByRole("complementary", { name: "Site details" })).toBeVisible();
  for (const width of [1440, 1280, 1024, 390]) {
    await page.setViewportSize({ width, height: 900 });
    const word = cards(page).nth(1).getByText("Dofollow", { exact: true });
    await expect.poll(async () => (await word.boundingBox())?.height ?? 0, { message: `${width} px` }).toBeLessThan(30);
  }
});

test("markup from a crawled page stays text, and long names fit every width", async ({ page }) => {
  await sitesOf(page, "q=markup-in-the-name");
  await expect(cards(page).first()).toContainText("<script>window.hacked=1</script>");
  expect(await list(page).locator("script, img").count()).toBe(0);
  expect(await page.evaluate(() => (window as unknown as { hacked?: number }).hacked)).toBeUndefined();
  for (const width of [1440, 1024, 390]) {
    await page.setViewportSize({ width, height: 800 });
    await sitesOf(page, "q=very-very");
    await expect.poll(() => page.evaluate(() => [...document.querySelectorAll("main *")].filter((e) => !e.classList.contains("sr-only") && e.getBoundingClientRect().right > innerWidth + 1).map((e) => `${e.tagName} ${e.className}`.slice(0, 90)))).toEqual([]);
  }
  await page.getByRole("button", { name: "Filters", exact: true }).click(); // folded away on a phone
  await expect(page.getByRole("region", { name: "Filters" })).toBeVisible();
});

test("the filters stay in place while the sites scroll", async ({ page }) => {
  await page.setViewportSize({ width: 1389, height: 665 });
  await page.goto("/marketplace");
  const filters = page.getByRole("region", { name: "Filters" });
  const list = page.getByRole("list", { name: "Marketplace sites" });
  await list.waitFor();
  const top = async (of: typeof list) => Math.round((await of.boundingBox())?.y ?? NaN);
  const [filtersTop, listTop] = [await top(filters), await top(list)];
  await page.mouse.move(900, 400);
  await page.mouse.wheel(0, 1500);
  await expect.poll(() => top(list)).toBeLessThan(listTop - 1000);
  expect(await top(filters)).toBe(filtersTop);
  await expect(filters.getByRole("checkbox", { name: "Dofollow", exact: true })).toBeInViewport();

  // the lower filters are reached by scrolling the panel itself; the sites stay where they are
  const before = await top(list);
  await page.mouse.move(150, 400);
  await page.mouse.wheel(0, 3000);
  const last = filters.getByRole("checkbox").last();
  await expect(last).toBeInViewport({ ratio: 1 });
  expect(await top(list)).toBe(before);
  await last.click();
  await expect(page).toHaveURL(/has=form/);

  // a small window has no room beside the list: there the filters unfold above it
  await page.setViewportSize({ width: 800, height: 900 });
  await page.getByRole("button", { name: "Filters" }).click();
  await page.mouse.move(400, 600);
  await page.mouse.wheel(0, 5000);
  await expect.poll(() => top(filters)).toBeLessThan(0);
});
