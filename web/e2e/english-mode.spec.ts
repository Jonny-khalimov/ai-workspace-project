import { readFile } from "node:fs/promises";

import { expect, test, type Page } from "@playwright/test";

import { newAccount, open, reload, RULES_DOCX, signUpNewOrg, uploadAndWaitReady } from "./helpers";

/**
 * Feature 2 (LLM_MODE=fake): English answer mode for a foreign worker and document translation.
 */
test.describe.configure({ mode: "serial" });

const user = newAccount("english");
const DISCLAIMER = "Machine translation for reference only. The Korean original is legally binding.";
let page: Page;

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage();
  await signUpNewOrg(page, user);
  await open(page, "/workspace/documents");
  await uploadAndWaitReady(page, RULES_DOCX);
});

test.afterAll(async () => {
  await page.close();
});

test("1. English answer mode: a Korean question gets an English answer with a Korean citation", async () => {
  await open(page, "/workspace/chat");
  await page.getByTestId("user-menu").click();
  await Promise.all([
    page.waitForResponse((r) => r.url().endsWith("/me/preferences") && r.ok()),
    page.getByTestId("answer-language-en").click(),
  ]);
  await page.keyboard.press("Escape");
  // Saved per user: still selected after a reload.
  await reload(page);
  await page.getByTestId("user-menu").click();
  await expect(page.getByTestId("answer-language-en").locator("svg").first()).toHaveClass(/opacity-100/);
  await page.keyboard.press("Escape");

  await page.getByTestId("chat-input").fill("연차는 며칠이에요?");
  await page.getByTestId("chat-send").click();
  const answer = page.getByTestId("assistant-message").last();
  await expect(answer).toHaveAttribute("data-status", "complete", { timeout: 30_000 });
  await expect(answer).toContainText("According to the documents");

  // The citation points at the Korean original; its card adds an English translation.
  const chip = answer.getByTestId("citation-chip").first();
  await chip.hover();
  const translated = page.getByTestId("citation-translation");
  await expect(translated).toBeVisible();
  await expect(translated).toContainText("[EN]"); // the fake translator's marker
});

test("2. translate the 취업규칙 to English: side-by-side view with article labels", async () => {
  await open(page, "/workspace/documents");
  await page.getByTestId("document-row").first().getByRole("link").first().click();
  await page.waitForURL(/\/workspace\/documents\/[0-9a-f-]+/);
  await page.getByTestId("translate-button").click();

  await expect(page.getByTestId("translation-estimate")).toBeVisible();
  await page.getByTestId("translation-start").click();

  const view = page.getByTestId("translation-view");
  await expect(view).toBeVisible();
  await expect(page.getByTestId("translation-status")).toBeVisible({ timeout: 60_000 }); // finished
  await expect(page.getByTestId("translation-disclaimer")).toContainText(DISCLAIMER);
  const rows = page.getByTestId("side-by-side").getByTestId("translation-row");
  expect(await rows.count()).toBeGreaterThan(3);
  await expect(page.getByTestId("side-by-side")).toContainText(/Article \d+ \(제\d+조\)/);
  await expect(page.locator('[data-testid="translation-row"][data-status="failed"]')).toHaveCount(0);
});

test("3. the translation downloads as DOCX and Markdown with the disclaimer", async () => {
  const [docx] = await Promise.all([
    page.waitForEvent("download"),
    page.getByTestId("translation-download-docx").click(),
  ]);
  expect(docx.suggestedFilename()).toMatch(/\(English\)\.docx$/);
  const docxBytes = await readFile((await docx.path()) ?? "");
  expect(docxBytes.subarray(0, 2).toString()).toBe("PK"); // a real .docx (zip)

  const [md] = await Promise.all([page.waitForEvent("download"), page.getByTestId("translation-download-md").click()]);
  expect(md.suggestedFilename()).toMatch(/\(English\)\.md$/);
  const text = await readFile((await md.path()) ?? "", "utf-8");
  expect(text).toContain(DISCLAIMER);
  expect(text).toMatch(/Article \d+ \(제\d+조\)/);
});
