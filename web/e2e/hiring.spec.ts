import { readFileSync } from "node:fs";

import { expect, test, type Page } from "@playwright/test";

import { CAREER_FILES, createWorkerKey, newAccount, open, reload, signUpNewOrg, submitWorkerSignup } from "./helpers";

/** Feature 5 (LLM_MODE=fake): the HR tool. One company, one admin, one member. */
test.describe.configure({ mode: "serial" });

const admin = newAccount("hr");
const member = newAccount("hr-member");
const NAMES = ["홍길동", "김가상", "이견본"];
let page: Page;
let guest: Page;

test.beforeAll(async ({ browser }) => {
  page = await (await browser.newContext()).newPage();
  guest = await (await browser.newContext()).newPage();
});
test.afterAll(async () => {
  await page.context().close();
  await guest.context().close();
});

test("1. an opening: the AI suggests criteria, a person changes the weights", async () => {
  await signUpNewOrg(page, admin);
  await open(page, "/workspace/hiring");
  await expect(page.getByTestId("hiring-empty")).toBeVisible();
  await expect(page.getByTestId("human-banner")).toContainText("최종 판단은 담당자가 합니다");
  await page.getByTestId("legal-notes").locator("summary").click();
  await expect(page.getByTestId("legal-note").first().locator("a").first()).toHaveAttribute("href", /^https:\/\/www\.law\.go\.kr\//);

  await page.getByTestId("new-opening").click();
  await page.getByTestId("opening-description").fill(readFileSync(CAREER_FILES.postingText, "utf8"));
  await page.getByTestId("suggest-criteria").click();
  await expect(page.getByTestId("criterion").first()).toBeVisible();
  await expect(page.getByTestId("opening-title")).not.toHaveValue("");
  await page.getByTestId("criterion-weight").first().fill("3");

  // A protected attribute can't become a criterion.
  const text = page.getByTestId("criterion-text").first();
  const original = await text.inputValue();
  await text.fill("30대 남성 우대");
  await page.getByTestId("opening-save").click();
  await expect(page.getByTestId("opening-error")).toContainText("평가 기준으로 쓸 수 없습니다");
  await text.fill(original);
  await page.getByTestId("opening-save").click();
  await expect(page.getByTestId("opening")).toHaveAttribute("data-status", "open");
});

test("2. three resumes at once: a ranking by score with evidence, and no names", async () => {
  await page.getByTestId("resumes-file").setInputFiles([CAREER_FILES.ai, CAREER_FILES.frontend, CAREER_FILES.backend]);
  await expect(page.getByTestId("resume-item")).toHaveCount(3);
  await page.getByTestId("resume-links").last().fill("https://github.com/sample-gildong");
  await expect(page.getByTestId("upload-resumes")).toBeDisabled(); // consent first
  await page.getByTestId("hiring-consent").click();
  await page.getByTestId("upload-resumes").click();
  await expect(page.getByTestId("upload-result")).toContainText("3명");

  const rows = page.getByTestId("applicant-row");
  await expect(rows).toHaveCount(3);
  for (let i = 0; i < 3; i++) await expect(rows.nth(i)).toHaveAttribute("data-status", "ready", { timeout: 60_000 });
  const totals = (await rows.evaluateAll((all) => all.map((row) => row.getAttribute("data-total")))).map(Number);
  expect(totals).toEqual([...totals].sort((a, b) => b - a));
  expect(totals[0]).toBeGreaterThan(totals[2]);
  await expect(rows.first()).toContainText("지원자 3"); // the backend resume, uploaded last

  await page.getByTestId("show-evidence").first().click();
  await expect(page.getByTestId("applicant-evidence").getByTestId("evidence").first()).toContainText("이력서");
  const all = await page.getByTestId("ranking").innerText();
  for (const name of NAMES) expect(all).not.toContain(name);
});

test("3. the applicant page: blind, portfolio, questions last, name only on request", async () => {
  await page.getByTestId("applicant-link").first().click();
  const applicant = page.getByTestId("applicant"); // Next keeps the page before in the document, hidden
  await expect(applicant).toHaveAttribute("data-status", "ready");
  await expect(applicant.getByTestId("human-banner")).toContainText("AI 평가는 참고용이며");
  await expect(applicant.getByTestId("ai-label")).toContainText("생성형 AI");
  await expect(applicant.getByTestId("applicant-summary")).toBeVisible();
  await expect(applicant.getByTestId("portfolio-project").first()).toBeVisible();
  expect(await applicant.evaluate((el) => el.lastElementChild?.getAttribute("data-testid"))).toBe("questions-section");
  const text = await applicant.innerText();
  for (const secret of [...NAMES, "서울가상대학교", "sample-gildong", "gildong@example.com"]) expect(text).not.toContain(secret);

  await page.getByTestId("reveal").click();
  await page.getByTestId("reveal-confirm").click();
  await expect(page.getByTestId("identity")).toContainText("홍길동");
  await expect(page.getByTestId("identity")).toContainText("gildong@example.com");

  const download = page.waitForEvent("download");
  await page.getByTestId("applicant-pdf").click();
  expect((await download).suggestedFilename()).toMatch(/\.pdf$/);

  // Leaving the page ends it: the name is hidden again, and a second look would be logged again.
  await applicant.getByRole("link").first().click();
  await expect(page.getByTestId("opening")).toBeVisible();
  await page.goBack();
  await expect(applicant).toBeVisible();
  await expect(page.getByTestId("identity")).toHaveCount(0);
});

test("4. new criteria: score again; the activity log names everything; the uploader is notified", async () => {
  await open(page, "/workspace/hiring");
  await page.getByTestId("opening-row").getByRole("link").click();
  const opening = page.getByTestId("opening"); // the list before it stays in the document, hidden
  await opening.getByTestId("edit-criteria").locator("summary").click();
  await page.getByTestId("opening-portfolio").fill("20");
  await page.getByTestId("opening-save").click();
  await page.getByTestId("rescore").click();
  await expect(page.getByTestId("needs-rescore")).toHaveCount(0);
  for (let i = 0; i < 3; i++) await expect(page.getByTestId("applicant-row").nth(i)).toHaveAttribute("data-status", "ready", { timeout: 60_000 });

  await opening.getByTestId("audit-log").locator("summary").click();
  for (const action of ["uploaded", "viewed", "revealed", "exported", "criteria_changed", "rescored"]) {
    await expect(opening.locator(`[data-testid="audit-row"][data-action="${action}"]`).first()).toBeVisible();
  }
  await open(page, "/workspace/activity");
  await expect(page.locator('[data-testid="activity-item"][data-type="applicants_processed"]').first().getByRole("link")).toBeVisible();
});

test("5. a member can't open it until the admin gives the permission", async () => {
  await open(page, "/workspace/teams");
  const { key, link } = await createWorkerKey(page, member.fullName, member.email);
  await open(guest, link);
  await submitWorkerSignup(guest, member, { key });
  await guest.waitForURL(/\/workspace\/chat/);
  await expect(guest.locator('a[href^="/workspace/hiring"]')).toHaveCount(0);
  await open(guest, "/workspace/hiring");
  await expect(guest.getByTestId("hiring-denied")).toBeVisible();
  await expect(guest.getByTestId("opening-row")).toHaveCount(0);

  await reload(page);
  await page.locator(`[data-testid="member-row"][data-email="${member.email}"]`).getByTestId("member-hiring").click();
  await expect(page.getByText("채용 권한을 바꿨습니다")).toBeVisible();
  await reload(guest);
  await expect(guest.getByTestId("opening-row")).toHaveCount(1);
  await expect(guest.getByTestId("audit-log")).toHaveCount(0); // admins only
});

test("6. closing sets the deletion date; deleting removes everything", async () => {
  await open(page, "/workspace/hiring");
  await page.getByTestId("opening-row").getByRole("link").click();
  await page.getByTestId("close-opening").click();
  await page.getByTestId("close-opening-confirm").click();
  await expect(page.getByTestId("opening")).toHaveAttribute("data-status", "closed");
  await expect(page.getByTestId("opening")).toContainText(/\d{4}-\d{2}-\d{2}에 자동으로 삭제됩니다/);
  await expect(page.getByTestId("upload-card")).toHaveCount(0);

  await page.getByTestId("delete-opening").click();
  await page.getByTestId("delete-opening-confirm").click();
  await expect(page.getByTestId("hiring-empty")).toBeVisible();
});
