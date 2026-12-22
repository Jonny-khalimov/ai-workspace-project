import { readFileSync } from "node:fs";

import { expect, test, type Page } from "@playwright/test";

import { CAREER_FILES, newAccount, open, signUpNewOrg } from "./helpers";

/** Feature 5 (LLM_MODE=fake): the public career page on a phone, without a login. */
test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });

const SECTIONS = ["match-section", "gaps-section", "improvements-section", "letter-section", "portfolio-section", "questions-section"];

async function openCareer(page: Page): Promise<void> {
  await open(page, "/career");
  await expect(page.getByTestId("career-todo")).toBeVisible();
  await page.waitForLoadState("networkidle");
}

/** The top edge of each section on the page. */
const tops = (page: Page, ids: string[]) =>
  page.evaluate((all) => all.map((id) => document.querySelector(`[data-testid="${id}"]`)!.getBoundingClientRect().top + window.scrollY), ids);

test("resume + screenshot of a posting: the report in the right order, English, a question, PDF", async ({ page }) => {
  await openCareer(page);
  await expect(page.getByTestId("career-submit")).toBeDisabled();
  await page.getByTestId("resume-file").setInputFiles(CAREER_FILES.backend);
  await page.getByTestId("posting-file").setInputFiles(CAREER_FILES.postingPicture);
  await page.getByTestId("letter-file").setInputFiles(CAREER_FILES.letter);
  await page.getByTestId("career-links").fill("https://github.com/sample-gildong https://portfolio.sample-dev.test");
  await page.getByTestId("portfolio-file").setInputFiles(CAREER_FILES.design);
  await expect(page.getByTestId("career-submit")).toBeDisabled(); // no consent yet
  await page.getByTestId("career-consent").click();
  await page.getByTestId("career-submit").click();
  await expect(page.getByTestId("career-report")).toBeVisible({ timeout: 60_000 });

  // The order of the sections; the interview questions are the last thing of the report.
  const order = await tops(page, SECTIONS);
  expect(order).toEqual([...order].sort((a, b) => a - b));
  expect(await page.getByTestId("career-report").evaluate((el) => el.lastElementChild?.getAttribute("data-testid"))).toBe("questions-section");

  // The score, its calculation and the evidence.
  expect(Number(await page.getByTestId("match-total").textContent())).toBeGreaterThan(80);
  await expect(page.locator('[data-testid="match-component"][data-component="required"]')).toBeVisible();
  await expect(page.locator('[data-testid="requirement"][data-status="met"]').first().getByTestId("evidence")).toContainText("이력서");
  await expect(page.getByTestId("letter-item")).toHaveCount(4);
  await expect(page.getByTestId("letter-count").first()).toContainText("공백 제외");

  // The portfolio: cards, scores and the list of things to do first.
  expect(await page.getByTestId("portfolio-project").count()).toBeGreaterThanOrEqual(4); // 2 repos, 1 site, 1 PDF
  await expect(page.getByTestId("portfolio-project").first().getByTestId("rubric-score")).toHaveCount(6);
  expect(await page.getByTestId("recommendations").locator("li").count()).toBeGreaterThanOrEqual(3);
  await expect(page.getByTestId("portfolio-coverage")).toBeVisible();

  const questions = await page.getByTestId("question").count();
  expect(questions).toBeGreaterThanOrEqual(10);
  expect(questions).toBeLessThanOrEqual(15);

  // Nothing personal comes back, and the page does not scroll sideways.
  await page.getByTestId("resume-lines").locator("summary").click();
  await expect(page.getByTestId("removed")).toContainText("이름");
  const text = await page.getByTestId("career-report").innerText();
  for (const secret of ["홍길동", "010-1234-5678", "gildong@example.com", "949915"]) expect(text).not.toContain(secret);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

  // English without a new request.
  let requests = 0;
  page.on("request", (r) => (requests += r.url().includes(":8000/career/") ? 1 : 0));
  await page.getByTestId("site-language").click();
  await expect(page.getByTestId("match-section")).toContainText("Match score");
  await expect(page.getByTestId("question").first().locator("summary")).toContainText(/[A-Za-z]{4,}/);
  expect(requests).toBe(0);

  await page.getByTestId("ask-input").fill("What should I fix first?");
  await page.getByTestId("ask-send").click();
  await expect(page.getByTestId("ask-answer")).toBeVisible();

  const download = page.waitForEvent("download");
  await page.getByTestId("download-pdf").click();
  expect((await download).suggestedFilename()).toMatch(/^career-report-.*\.pdf$/);
});

test("logged in: the report can be saved as a private document", async ({ page }) => {
  await signUpNewOrg(page, newAccount("career"));
  await openCareer(page);
  await page.getByTestId("resume-file").setInputFiles(CAREER_FILES.frontend);
  await page.getByTestId("posting-text").fill(readFileSync(CAREER_FILES.postingText, "utf8"));
  await page.getByTestId("career-consent").click();
  await page.getByTestId("career-submit").click();
  await expect(page.getByTestId("gap").first()).toBeVisible({ timeout: 60_000 }); // a frontend resume for a backend job
  await expect(page.getByTestId("letter-section")).toHaveCount(0);
  await page.getByTestId("career-save").click();
  await expect(page.getByTestId("career-saved")).toBeVisible();

  await open(page, "/workspace/documents");
  await page.getByTestId("scope-private").click();
  await expect(page.getByTestId("document-row")).toHaveCount(1);
  await expect(page.getByTestId("document-row")).toHaveAttribute("data-status", "ready", { timeout: 60_000 });
});
