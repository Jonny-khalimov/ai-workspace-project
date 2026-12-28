import { expect, test, type Page } from "@playwright/test";

import { createWorkerKey, expectInvitedForm, newAccount, open, PASSWORD, reload, signUpNewOrg, submitWorkerSignup } from "./helpers";

/**
 * Invite link + emailed key + the admin's bell. The key is read from the local fake mailbox
 * (Mailpit), as the worker would read it from their inbox.
 */
test.describe.configure({ mode: "serial" });

const GENERIC_SIGNUP_ERROR = "키, 이메일 또는 회사명이 올바르지 않습니다";
const admin = newAccount("boss");
const worker = newAccount("newbie");
let page: Page; // the admin
let guest: Page; // the worker, a separate browser context
let invite = { key: "", link: "" };

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage();
  guest = await (await browser.newContext()).newPage();
  await signUpNewOrg(page, admin);
});

test.afterAll(async () => {
  await guest.context().close();
  await page.close();
});

/** The newest event of one type on the admin's activity page. */
async function newestEvent(type: string) {
  await open(page, "/workspace/activity");
  const item = page.locator(`[data-testid="activity-item"][data-type="${type}"]`).first();
  await expect(item).toBeVisible();
  return item;
}

test("1. adding a member emails the key; the admin sees only that the email was sent", async () => {
  await open(page, "/workspace/teams");
  invite = await createWorkerKey(page, worker.fullName, worker.email);
  await expect(page.locator("body")).not.toContainText(invite.key);
  await expect(page.getByTestId("undelivered-key")).toHaveCount(0);
});

test("2. the invite link shows the company name, read-only; \"wrong company?\" clears it", async () => {
  await open(guest, invite.link);
  await expectInvitedForm(guest, admin.company);
  await guest.getByTestId("wrong-company").click();
  await expect(guest.locator('input[name="company_name"]')).toHaveValue("");
  await expect(guest.locator('input[name="company_name"]')).toBeEditable();
  await expect(guest).toHaveURL(/\/signup\?type=employee$/);
});

test("3. a wrong key: the worker gets the general error, the admin the exact reason", async () => {
  await open(guest, invite.link);
  await expectInvitedForm(guest, admin.company);
  await submitWorkerSignup(guest, worker, { key: "ZZZ-ZZZZ-ZZZZ" });
  await expect(guest.getByTestId("signup-error")).toHaveText(GENERIC_SIGNUP_ERROR);

  const event = await newestEvent("signup_failed");
  await expect(event).toHaveAttribute("data-reason", "key_unknown");
  await expect(event).toContainText("존재하지 않는 키입니다");
  await expect(event).not.toContainText(worker.email); // not a member: masked
});

test("4. the worker signs up with the emailed key; the bell shows \"signed up\" and \"logged in\"", async () => {
  await page.getByTestId("activity-mark-read").click();
  await expect(page.getByTestId("activity-unread")).toHaveCount(0);

  await open(guest, invite.link);
  await expectInvitedForm(guest, admin.company);
  await submitWorkerSignup(guest, worker, { key: invite.key });
  await guest.waitForURL(/\/workspace\/chat/);
  // A member's bell is only for their own meetings: no sign-ups or logins, not even their own.
  await guest.getByTestId("activity-bell").click();
  await expect(guest.getByText("활동이 없습니다.")).toBeVisible();
  await expect(guest.getByTestId("activity-item")).toHaveCount(0);
  await expect(guest.getByTestId("activity-unread")).toHaveCount(0);
  await guest.keyboard.press("Escape");

  await reload(page);
  await expect(page.getByTestId("activity-unread")).toHaveText("2");
  await page.getByTestId("activity-bell").click();
  const latest = page.locator('[data-slot="popover-content"] [data-testid="activity-item"]');
  for (const type of ["member_signed_up", "member_logged_in"]) {
    const item = latest.and(page.locator(`[data-type="${type}"]`)).first();
    await expect(item).toContainText(worker.fullName);
    await expect(item).toHaveAttribute("data-unread", "true");
  }
  await page.keyboard.press("Escape");
});

test("5. logout, then a wrong password: general error for the user, the reason for the admin", async () => {
  await guest.getByTestId("user-menu").click();
  await guest.getByRole("menuitem", { name: "로그아웃" }).click();
  await guest.waitForURL(/\/login/);
  await expect(await newestEvent("member_logged_out")).toContainText(worker.fullName);

  await open(guest, "/login"); // a fresh load: Next.js keeps the hidden sign-up page (same fields) after a soft navigation
  const submit = async (password: string) => {
    await guest.locator('input[name="email"]').fill(worker.email);
    await guest.locator('input[name="password"]').fill(password);
    await guest.locator('button[type="submit"]').click();
  };
  const reported = guest.waitForResponse((r) => r.url().endsWith("/activity/login-failed") && r.request().method() === "POST");
  await submit("wrong-password-1");
  const error = guest.getByTestId("login-error");
  await expect(error).toContainText("로그인하지 못했습니다");
  expect((await reported).status()).toBe(204);

  const event = await newestEvent("login_failed");
  await expect(event).toHaveAttribute("data-reason", "invalid_password");
  await expect(event).toContainText("비밀번호가 틀렸습니다");
  await expect(event).toContainText("브라우저 보고"); // marked: our server could not check it

  await submit(PASSWORD);
  await guest.waitForURL(/\/workspace/);
});

test("6. a new invite link stops the old one; the form falls back to typing the company", async () => {
  await open(page, "/workspace/teams");
  const field = page.getByTestId("invite-link");
  await expect(field).toHaveValue(invite.link);
  await page.getByTestId("invite-regenerate").click();
  await page.getByRole("alertdialog").getByRole("button", { name: "새 링크 만들기" }).click();
  await expect(field).not.toHaveValue(invite.link);

  await guest.context().clearCookies();
  await open(guest, invite.link);
  await expect(guest.getByText("초대 링크가 더 이상 유효하지 않습니다")).toBeVisible();
  await expect(guest.locator('input[name="company_name"]')).toBeEditable();
});
