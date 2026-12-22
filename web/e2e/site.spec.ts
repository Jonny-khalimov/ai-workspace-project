import { expect, test, type Page } from "@playwright/test";

import { open } from "./helpers";

/**
 * The public header, footer, theme and language switches, as a visitor uses them (no login).
 * Desktop (1440 px: full nav) and phone (390 px: the menu sheet).
 */

// Next keeps the previous page mounted but HIDDEN after a client-side navigation (instant Back),
// so headings are found by role: hidden elements are not in the accessibility tree.
const PUBLIC_PAGES = ["/", "/career", "/lease", "/login", "/signup", "/privacy"];
const isDark = (page: Page) => page.evaluate(() => document.documentElement.classList.contains("dark"));
const heroBackground = (page: Page) => page.locator("header").first().evaluate((el) => getComputedStyle(el).backgroundColor);

test.describe("desktop", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("every public page has the header, and the logo goes home", async ({ page }) => {
    for (const path of PUBLIC_PAGES.slice(1)) {
      await open(page, path);
      await expect(page.getByTestId("site-home")).toBeVisible();
      await page.getByTestId("site-home").click();
      await expect(page).toHaveURL("/");
    }
  });

  test("header links open the right pages", async ({ page }) => {
    const links: [string, RegExp][] = [
      ["nav-career", /\/career$/],
      ["nav-lease", /\/lease$/],
      ["nav-workspace", /\/login$/], // logged out: the workspace item asks for a login
      ["header-login", /\/login$/],
      ["header-signup", /\/signup$/],
    ];
    for (const [id, url] of links) {
      await open(page, "/");
      await page.getByTestId(id).click();
      await expect(page).toHaveURL(url);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    }
  });

  test("the current page is marked in the nav", async ({ page }) => {
    await open(page, "/lease");
    await expect(page.getByTestId("nav-lease")).toHaveAttribute("aria-current", "page");
    await expect(page.getByTestId("nav-career")).not.toHaveAttribute("aria-current", "page");
  });

  test("footer links", async ({ page }) => {
    await open(page, "/");
    const footer = page.locator("footer");
    await expect(footer.locator('a[href^="https://github.com/"]')).toHaveAttribute("target", "_blank");
    await footer.locator('a[href="/privacy"]').click();
    await expect(page).toHaveURL(/\/privacy$/);
    await expect(page.getByRole("heading", { level: 1 })).toContainText("개인정보 처리방침");
  });

  test("no recruiter section on the landing page, and every product has a preview", async ({ page }) => {
    await open(page, "/");
    await expect(page.getByText("채용 담당자분들께")).toHaveCount(0);
    for (const product of ["documents", "meetings", "lease", "career", "hiring"]) {
      await expect(page.getByTestId(`preview-${product}`)).toBeVisible();
    }
    await expect(page.getByText("화면 미리보기 준비 중")).toHaveCount(0);
  });

  test("theme toggle: light and dark visibly change every public page, and the choice is kept", async ({ page }) => {
    await open(page, "/");
    const toggle = page.getByTestId("theme-toggle");
    await toggle.locator('[data-value="light"]').click();
    expect(await isDark(page)).toBe(false);
    const lightHero = await heroBackground(page);
    await toggle.locator('[data-value="dark"]').click();
    expect(await isDark(page)).toBe(true);
    expect(await heroBackground(page)).not.toBe(lightHero); // the landing hero follows the theme

    for (const path of PUBLIC_PAGES) {
      await open(page, path);
      expect(await isDark(page)).toBe(true); // remembered, and set before the first paint
      const dark = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
      await page.getByTestId("theme-toggle").locator('[data-value="light"]').click();
      const light = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
      expect(light, path).not.toBe(dark);
      await page.getByTestId("theme-toggle").locator('[data-value="dark"]').click();
    }
  });

  test("the 'start for free' button is readable in light and dark", async ({ page }) => {
    await open(page, "/");
    for (const theme of ["light", "dark"]) {
      await page.getByTestId("theme-toggle").locator(`[data-value="${theme}"]`).click();
      const button = page.getByTestId("header-signup");
      const [color, background] = await button.evaluate((el) => [getComputedStyle(el).color, getComputedStyle(el).backgroundColor]);
      expect(color, theme).not.toBe(background);
      await expect(button).toBeVisible();
    }
  });

  test("language toggle switches the page to English and back, and is kept between pages", async ({ page }) => {
    // After a client-side navigation the previous page stays in the DOM, hidden: use the visible button.
    const language = page.getByTestId("site-language").filter({ visible: true });
    await open(page, "/");
    await language.click();
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await expect(page.getByTestId("nav-career")).toContainText("Resume");
    await page.getByTestId("nav-lease").click();
    await expect(page).toHaveURL(/\/lease$/);
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    await expect(page.getByRole("heading", { level: 1 })).not.toContainText("계약");
    await language.click();
    await expect(page.locator("html")).toHaveAttribute("lang", "ko");
  });
});

test.describe("phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });

  test("the menu button opens a sheet with every link; Escape closes it and focus goes back", async ({ page }) => {
    await open(page, "/");
    await expect(page.getByTestId("nav-career")).toBeHidden(); // the desktop nav is folded away
    const menuButton = page.getByTestId("site-menu");
    await menuButton.click();
    const sheet = page.getByTestId("site-menu-sheet");
    await expect(sheet).toBeVisible();
    for (const id of ["menu-nav-career", "menu-nav-lease", "menu-nav-workspace", "menu-login", "menu-signup"]) {
      await expect(sheet.getByTestId(id)).toBeVisible();
    }
    await expect(sheet.getByTestId("theme-toggle")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(sheet).toBeHidden();
    await expect(menuButton).toBeFocused();
  });

  test("each menu link opens its page and closes the sheet", async ({ page }) => {
    const links: [string, RegExp][] = [
      ["menu-nav-career", /\/career$/],
      ["menu-nav-lease", /\/lease$/],
      ["menu-nav-workspace", /\/login$/],
      ["menu-login", /\/login$/],
      ["menu-signup", /\/signup$/],
    ];
    for (const [id, url] of links) {
      await open(page, "/");
      await page.getByTestId("site-menu").click();
      await page.getByTestId(id).click();
      await expect(page).toHaveURL(url);
      await expect(page.getByTestId("site-menu-sheet")).toBeHidden();
    }
  });

  test("theme toggle inside the menu", async ({ page }) => {
    await open(page, "/");
    await page.getByTestId("site-menu").click();
    await page.getByTestId("site-menu-sheet").getByTestId("theme-toggle").locator('[data-value="dark"]').click();
    expect(await isDark(page)).toBe(true);
    await page.getByTestId("site-menu-sheet").getByTestId("theme-toggle").locator('[data-value="light"]').click();
    expect(await isDark(page)).toBe(false);
  });

  test("the language button stays visible on a phone", async ({ page }) => {
    await open(page, "/career");
    await page.getByTestId("site-language").click();
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
  });
});
