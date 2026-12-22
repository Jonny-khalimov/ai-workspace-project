import { expect, test, type Page } from "@playwright/test";

import { CAREER_FILES, newAccount, open, signUpNewOrg } from "./helpers";

/**
 * When the API can't be reached, every page must say so in plain words (translated, with a Retry
 * button) and never show the browser's raw "TypeError: Failed to fetch", a crash or a blank page.
 * The browser's requests to the API are refused here, exactly like a stopped server; the API itself
 * keeps running for the other tests.
 */
test.describe.configure({ mode: "serial" });

const API = /^http:\/\/(localhost|127\.0\.0\.1):8000\//;
const FRIENDLY_KO = "서버에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.";
const FRIENDLY_EN = "We can't reach the server. Please try again in a moment.";
const RAW = /Failed to fetch|TypeError|NetworkError|Load failed|HTTP \d{3}/;

const stopApi = (page: Page) => page.route(API, (route) => route.abort("connectionrefused"));
const startApi = (page: Page) => page.unroute(API);
// The app keeps a hidden copy of some parts (the previous page, the phone drawer): use the visible one.
const userMenu = (page: Page) => page.getByTestId("user-menu").filter({ visible: true });

/** The page shows the friendly message, no raw error, and is not blank. */
async function expectFriendly(page: Page, message = FRIENDLY_KO): Promise<void> {
  await expect(page.getByTestId("error-state").first()).toContainText(message);
  await expect(page.locator("body")).not.toContainText(RAW);
  expect(((await page.locator("main").first().textContent()) ?? "").trim().length).toBeGreaterThan(20);
}

const user = newAccount("apidown");
let page: Page;

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage();
  await signUpNewOrg(page, user); // with the API up: signing up uses it
});

test.afterAll(async () => {
  await page.close();
});

const PAGES: [string, string][] = [
  ["chat", "/workspace/chat"],
  ["documents", "/workspace/documents"],
  ["meetings", "/workspace/meetings"],
  ["hiring", "/workspace/hiring"],
  ["teams", "/workspace/teams"],
  ["admin", "/workspace/admin"],
  ["activity", "/workspace/activity"],
];

test("1. every workspace page shows the friendly error while the API is down", async () => {
  await stopApi(page);
  const errors: string[] = [];
  page.on("pageerror", (err) => errors.push(err.message)); // an uncaught error = a crash
  for (const [name, path] of PAGES) {
    await test.step(name, async () => {
      await open(page, path);
      await expectFriendly(page);
    });
  }
  // The sidebar still works while the API is down.
  await page.getByTestId("side-documents").filter({ visible: true }).click(); // desktop sidebar (the phone drawer has a copy)
  await expect(page).toHaveURL(/\/workspace\/documents/);
  await expectFriendly(page);
  expect(errors).toEqual([]);
});

test("2. search shows it when the search fails", async () => {
  await open(page, "/workspace/search");
  await page.getByRole("textbox", { name: "검색어" }).fill("연차");
  await page.locator('form[role="search"] button[type="submit"]').filter({ visible: true }).click();
  await expectFriendly(page);
});

test("3. Retry loads the page once the API is back", async () => {
  await open(page, "/workspace/documents");
  await expectFriendly(page);
  await startApi(page);
  await page.getByTestId("error-retry").filter({ visible: true }).first().click();
  await expect(page.getByTestId("error-state")).toHaveCount(0);
  await expect(page.getByTestId("documents-empty")).toBeVisible();
});

test("4. in English the message is in English", async () => {
  await stopApi(page);
  await open(page, "/workspace/meetings");
  await expectFriendly(page);
  await userMenu(page).click();
  await page.getByTestId("language-en").click();
  await page.keyboard.press("Escape"); // the menu stays open after a choice
  await page.getByTestId("error-retry").filter({ visible: true }).first().click();
  await expectFriendly(page, FRIENDLY_EN);
  // back to Korean for the other tests
  await userMenu(page).click();
  await page.getByTestId("language-ko").click();
  await page.keyboard.press("Escape");
  await startApi(page);
});

test("5. the public career check says so when the API is down (no login)", async ({ browser }) => {
  const visitor = await browser.newPage();
  await stopApi(visitor);
  await open(visitor, "/career");
  await expect(visitor.getByTestId("career-todo")).toBeVisible();
  await visitor.waitForLoadState("networkidle");
  await visitor.getByTestId("resume-file").setInputFiles(CAREER_FILES.backend);
  await visitor.getByTestId("posting-file").setInputFiles(CAREER_FILES.postingPicture);
  await visitor.getByTestId("career-consent").click();
  await visitor.getByTestId("career-submit").click();
  await expect(visitor.getByTestId("career-error")).toContainText(FRIENDLY_KO);
  await expect(visitor.locator("body")).not.toContainText(RAW);
  await visitor.close();
});

test("6. public pages that need no API still work while it is down", async ({ browser }) => {
  const visitor = await browser.newPage();
  await stopApi(visitor);
  for (const path of ["/", "/lease", "/login", "/signup", "/privacy"]) {
    await open(visitor, path);
    await expect(visitor.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(visitor.locator("body")).not.toContainText(RAW);
  }
  await visitor.close();
});
