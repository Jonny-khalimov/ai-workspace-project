import { expect, test, type Page } from "@playwright/test";

import { RULES_DOCX, newAccount, signUpNewOrg, submitSignup } from "./helpers";

/**
 * One admin's journey through the workspace, in order (later steps need the uploaded document).
 * The API runs with LLM_MODE=fake: answers are deterministic and no API key is needed.
 */
test.describe.configure({ mode: "serial" });

const admin = newAccount("admin");
let page: Page;

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage();
});

test.afterAll(async () => {
  await page.close();
});

test("1. sign up with a new organization lands on chat with the empty state", async () => {
  await signUpNewOrg(page, admin);
  await expect(page.getByTestId("empty-documents")).toBeVisible();
  await expect(page.getByTestId("chat-input")).toBeDisabled();
});

test("2. upload the 취업규칙 DOCX and wait until it is ready and fully indexed", async () => {
  await page.goto("/workspace/documents");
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
    await page.reload();
    await expect(row).toHaveAttribute("data-status", "ready", { timeout: 2_000 });
    await expect(row).toHaveAttribute("data-embedding", "done", { timeout: 2_000 });
  }).toPass({ timeout: 90_000, intervals: [1_000, 2_000, 3_000] });
});

test("3. a question gets a streamed answer with a citation that opens the document at the chunk", async () => {
  await page.goto("/workspace/chat");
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
  await page.goto("/workspace/chat");
  await page.getByTestId("chat-input").fill("화성 탐사 로켓의 연료는 무엇인가요?");
  await page.getByTestId("chat-send").click();

  const answer = page.getByTestId("assistant-message").last();
  await expect(answer).toHaveAttribute("data-status", "not_found", { timeout: 30_000 });
  await expect(answer).toContainText("찾을 수 없습니다");
});

test("5. the admin dashboard loads with its KPI cards", async () => {
  await page.goto("/workspace/admin");
  await expect(page.getByTestId("kpi-card")).toHaveCount(8);
});

test("6. an invite link lets a second person join the SAME organization", async ({ browser }) => {
  await page.goto("/workspace/teams");
  await page.getByTestId("create-invite").click();
  const link = await page.getByTestId("invite-link").inputValue();
  expect(link).toMatch(/\/invite\/[^/]+$/);

  // A separate browser context = a different person (no shared cookies).
  const context = await browser.newContext();
  const guest = await context.newPage();
  const member = newAccount("member");
  try {
    await guest.goto(link);
    await guest.getByTestId("invite-signup").click();
    await guest.waitForURL(/\/signup\?invite=/);
    await submitSignup(guest, member, { invite: true });

    await guest.getByTestId("user-menu").click();
    await expect(guest.getByTestId("user-org")).toContainText(admin.company);
    await expect(guest.getByTestId("user-org")).toContainText("멤버");
  } finally {
    await context.close();
  }

  // The admin sees the new member in their own organization.
  await page.reload();
  await expect(page.getByText(member.email)).toBeVisible();
});
