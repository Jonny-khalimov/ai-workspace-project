import { expect, test, type Page } from "@playwright/test";

import { createWorkerKey, expectEmptyWorkerForm, expectInvitedForm, newAccount, open, reload, RULES_DOCX, signUpNewOrg, submitWorkerSignup } from "./helpers";

/**
 * One admin's journey through the workspace, in order (later steps need the uploaded document).
 * The API runs with LLM_MODE=fake: answers are deterministic and no API key is needed.
 */
test.describe.configure({ mode: "serial" });

const admin = newAccount("admin");
const member = newAccount("member"); // joins in step 6, is added to a second team in step 9
let page: Page;

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage();
});

test.afterAll(async () => {
  await page.close();
});

test("1. \"Register a company\" creates a new organization and lands on chat with the empty state", async () => {
  await signUpNewOrg(page, admin);
  await expect(page.getByTestId("empty-documents")).toBeVisible();
  await expect(page.getByTestId("chat-input")).toBeDisabled();
});

test("2. upload the 취업규칙 DOCX and wait until it is ready and fully indexed", async () => {
  await open(page, "/workspace/documents");
  // The empty list is rendered by client code after its fetch: the page is hydrated, so the file
  // input's change handler is attached (choosing a file earlier would do nothing).
  await expect(page.getByTestId("documents-empty")).toBeVisible();
  await page.getByTestId("upload-input").setInputFiles(RULES_DOCX);

  const row = page.getByTestId("document-row").first();
  // First the upload itself must finish (a reload now would cancel it): the row appears, and the
  // list polls while the document is processing.
  await expect(row).toHaveAttribute("data-status", "ready", { timeout: 60_000 });
  // The AI index (embeddings) finishes a moment later and the list stops polling at "ready", so
  // reload until the row says "fully indexed". No fixed sleeps: retry until it passes.
  await expect(async () => {
    await reload(page);
    await expect(row).toHaveAttribute("data-status", "ready", { timeout: 2_000 });
    await expect(row).toHaveAttribute("data-embedding", "done", { timeout: 2_000 });
  }).toPass({ timeout: 90_000, intervals: [1_000, 2_000, 3_000] });
});

test("3. a question gets a streamed answer with a citation that opens the document at the chunk", async () => {
  await open(page, "/workspace/chat");
  await expect(page.getByTestId("empty-chat")).toBeVisible();
  await page.getByTestId("chat-input").fill("연차는 며칠이에요?");
  await page.getByTestId("chat-send").click();

  const answer = page.getByTestId("assistant-message").last();
  await expect(answer).toHaveAttribute("data-status", "complete", { timeout: 30_000 });
  await expect(answer).toContainText("문서에 따르면");
  const chip = answer.getByTestId("citation-chip").first();
  await expect(chip).toBeVisible();

  await chip.click();
  await page.waitForURL(/\/workspace\/documents\/[0-9a-f-]+\?.*chunk=/);
  const chunkId = new URL(page.url()).searchParams.get("chunk");
  const focused = page.locator('[data-testid="chunk-card"][aria-current="true"]');
  await expect(focused).toBeVisible();
  await expect(focused).toHaveAttribute("data-chunk-id", chunkId ?? "");
});

test("4. a question the documents cannot answer gets the 'not found' message", async () => {
  await open(page, "/workspace/chat");
  await page.getByTestId("chat-input").fill("화성 탐사 로켓의 연료는 무엇인가요?");
  await page.getByTestId("chat-send").click();

  const answer = page.getByTestId("assistant-message").last();
  await expect(answer).toHaveAttribute("data-status", "not_found", { timeout: 30_000 });
  await expect(answer).toContainText("찾을 수 없습니다");
});

test("5. the admin dashboard loads with its KPI cards", async () => {
  await open(page, "/workspace/admin");
  await expect(page.getByTestId("kpi-card")).toHaveCount(8);
});

const GENERIC_ERROR = "키, 이메일 또는 회사명이 올바르지 않습니다";

test("6. the invite link fills in the company; the worker types the emailed key and joins the SAME organization", async ({ browser }) => {
  await open(page, "/workspace/teams");
  const { key, link } = await createWorkerKey(page, member.fullName, member.email);

  // A separate browser context = a different person (no shared cookies).
  const context = await browser.newContext();
  const guest = await context.newPage();
  try {
    await open(guest, link);
    await expectInvitedForm(guest, admin.company);
    await submitWorkerSignup(guest, member, { key });
    await guest.waitForURL(/\/workspace\/chat/);

    await guest.getByTestId("user-menu").click();
    await expect(guest.getByTestId("user-org")).toContainText(admin.company);
    await expect(guest.getByTestId("user-org")).toContainText("멤버");
    await guest.keyboard.press("Escape");
    // A member doesn't see Team management (and the page itself refuses).
    await expect(guest.locator('a[href="/workspace/teams"]')).toHaveCount(0);
    await open(guest, "/workspace/teams");
    await expect(guest.getByText("관리자만 이 페이지를 볼 수 있습니다.")).toBeVisible();
  } finally {
    await context.close();
  }

  // The admin sees the new member and the key as used.
  await reload(page);
  await expect(page.getByText(member.email).first()).toBeVisible();
  await expect(page.locator(`[data-testid="worker-key-row"][data-email="${member.email}"]`)).toHaveAttribute("data-status", "used");
});

test("7. \"Join as an employee\" by typing the key: a wrong email gets the generic error, the right one joins", async ({ browser }) => {
  const worker = newAccount("worker");
  await open(page, "/workspace/teams");
  const { key } = await createWorkerKey(page, worker.fullName, worker.email);

  const context = await browser.newContext();
  const guest = await context.newPage();
  try {
    await open(guest, "/signup");
    await guest.getByTestId("signup-type-worker").click();
    // Lower case, no dashes and "㈜" in front of the company name are all accepted.
    const typedKey = key.toLowerCase().replaceAll("-", "");
    await submitWorkerSignup(guest, { ...worker, email: `wrong-${worker.email}` }, { company: `㈜ ${admin.company}`, key: typedKey });
    await expect(guest.getByTestId("signup-error")).toHaveText(GENERIC_ERROR);

    await submitWorkerSignup(guest, worker, { company: admin.company, key });
    await guest.waitForURL(/\/workspace\/chat/);
    await guest.getByTestId("user-menu").click();
    await expect(guest.getByTestId("user-org")).toContainText(admin.company);
  } finally {
    await context.close();
  }
});

test("8. a revoked key gets the same generic error", async ({ browser }) => {
  const late = newAccount("late");
  await open(page, "/workspace/teams");
  const { key, link } = await createWorkerKey(page, late.fullName, late.email);
  const row = page.locator(`[data-testid="worker-key-row"][data-email="${late.email}"]`);
  await row.getByRole("button", { name: "취소" }).click();
  await expect(row).toHaveAttribute("data-status", "revoked");

  const context = await browser.newContext();
  const guest = await context.newPage();
  try {
    await open(guest, link);
    await expectInvitedForm(guest, admin.company);
    await submitWorkerSignup(guest, late, { key });
    await expect(guest.getByTestId("signup-error")).toHaveText(GENERIC_ERROR);
    await expect(guest).toHaveURL(/\/signup/);
  } finally {
    await context.close();
  }
});

test("9. Team management: the admin adds the member to a second team (\"Add to team\")", async () => {
  // This is a PUT request from the browser: it would have caught the CORS bug where the API
  // allowed GET/POST/PATCH/DELETE but not PUT (the browser blocked the request, the API saw only
  // a failed OPTIONS preflight).
  const teamName = `E2E 2팀 ${Date.now().toString(36)}`;
  await open(page, "/workspace/teams");
  await page.getByLabel("새 팀 이름").fill(teamName);
  await page.getByRole("button", { name: "팀 만들기" }).click();
  await expect(page.getByRole("button", { name: `이름 바꾸기: ${teamName}` })).toBeVisible();

  const row = page.locator(`[data-testid="member-row"][data-email="${member.email}"]`);
  await expect(row.getByText(teamName, { exact: true })).toHaveCount(0);
  await row.getByRole("button", { name: "팀에 추가" }).click();
  // A request blocked by CORS never gets a response: fail after 10 s instead of the test timeout.
  const added = page.waitForResponse((r) => r.request().method() === "PUT" && r.url().includes("/members/"), {
    timeout: 10_000,
  });
  await page.getByRole("menuitem", { name: teamName }).click();
  expect((await added).status()).toBe(204);
  await expect(page.getByText("팀에 추가했습니다")).toBeVisible();

  // Saved on the server, not only shown: still there after a reload.
  await reload(page);
  await expect(row.getByText(teamName, { exact: true })).toBeVisible();
  await expect(row.getByRole("button", { name: `${teamName}에서 빼기` })).toBeVisible();
});

test("10. an old /invite/<key> link redirects to the empty employee form, without the key", async ({ browser }) => {
  const token = "OLD-INVT-KEY9";
  const context = await browser.newContext();
  const guest = await context.newPage();
  const sent: string[] = [];
  guest.on("request", (r) => sent.push(`${r.url()} ${r.headers()["referer"] ?? ""}`));
  try {
    await open(guest, `/invite/${token}?company=Leak`);
    await expect(guest).toHaveURL(/\/signup\?type=employee$/);
    await expectEmptyWorkerForm(guest);
    // Only the very first request (the old URL the person opened) contains the key: nothing after
    // the redirect does (no URL, no Referer header), so no page or API call can log it.
    expect(sent.slice(1).filter((line) => line.includes(token) || line.includes("Leak"))).toEqual([]);
  } finally {
    await context.close();
  }
});
