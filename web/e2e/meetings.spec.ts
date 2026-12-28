import { expect, test, type Page } from "@playwright/test";

import { MEETING_WAV, newAccount, open, reload, RULES_DOCX, signUpNewOrg, waitUntilStreamed } from "./helpers";

/**
 * Feature 3 (LLM_MODE=fake): recording -> transcript -> minutes -> chat citation with a time.
 * The API needs ffmpeg (CI installs it; the API's Docker image contains it).
 */
test.describe.configure({ mode: "serial" });
// A fake microphone (a beeping tone) and no permission question, for the recorder test.
test.use({ launchOptions: { args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"] } });

const user = newAccount("meeting");
const MEETING_DATE = "2026-12-10"; // a Thursday
let page: Page;
let meetingUrl = "";

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage();
  await signUpNewOrg(page, user);
});

test.afterAll(async () => {
  await page.close();
});

async function openForm(title: string): Promise<void> {
  await open(page, "/workspace/meetings");
  await page.getByTestId("new-meeting").click();
  await page.waitForURL(/\/workspace\/meetings\/new/);
  await waitUntilStreamed(page); // the link does a full page load (microphone permission)
  await page.getByTestId("meeting-title").fill(title);
  await page.getByTestId("meeting-date").fill(MEETING_DATE);
}

async function waitUntilReady(): Promise<void> {
  await page.waitForURL(/\/workspace\/meetings\/[0-9a-f-]{36}/);
  await expect(page.getByTestId("meeting-status")).toHaveAttribute("data-status", "ready", { timeout: 60_000 });
}

const audio = () =>
  page.getByTestId("meeting-audio").evaluate((el: HTMLAudioElement) => ({ time: el.currentTime, paused: el.paused, duration: el.duration }));

test("1. the microphone is allowed only on the recorder page", async () => {
  const policy = async (path: string) => (await open(page, path))?.headers()["permissions-policy"];
  expect(await policy("/workspace/meetings")).toContain("microphone=()");
  expect(await policy("/workspace/meetings/new")).toContain("microphone=(self)");
});

test("2. no upload without the consent of all participants, and no wrong file types", async () => {
  await openForm("12월 마케팅 회의");
  await expect(page.getByTestId("meeting-file")).toBeDisabled();
  await expect(page.getByTestId("meeting-submit")).toBeDisabled();

  await page.getByTestId("meeting-consent").click();
  await page.getByTestId("meeting-file").setInputFiles(RULES_DOCX);
  await expect(page.getByTestId("meeting-error")).toBeVisible();
  await expect(page.getByTestId("meeting-submit")).toBeDisabled();
});

test("2b. a colleague typed before the member list has loaded still becomes a member", async () => {
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route("**/agent/recipients", async (route) => {
    await held;
    await route.continue();
  });
  await openForm("느린 멤버 목록");
  await page.getByTestId("participant-input").fill(user.fullName);
  await page.getByTestId("participant-input").press("Enter");
  await expect(page.getByTestId("participant")).toHaveText(/외부/); // not known yet
  release();
  await expect(page.getByTestId("participant")).toHaveText(/멤버/);
  await page.unroute("**/agent/recipients");

  // Back to the form that the next test fills in.
  await openForm("12월 마케팅 회의");
  await page.getByTestId("meeting-consent").click();
});

test("3. upload -> processing -> minutes with decisions and action items", async () => {
  await page.getByTestId("participant-input").fill(user.fullName); // a member
  await page.getByTestId("participant-input").press("Enter");
  await page.getByTestId("participant-input").fill("김민수"); // a guest
  await page.getByTestId("participant-input").press("Enter");
  await expect(page.getByTestId("participant")).toHaveText([/멤버/, /외부/]);

  // The recording goes straight to Storage with the signed URL, never through our API.
  const uploads: string[] = [];
  page.on("request", (r) => r.method() === "PUT" && uploads.push(new URL(r.url()).pathname));
  await page.getByTestId("meeting-file").setInputFiles(MEETING_WAV);
  await page.getByTestId("meeting-submit").click();
  await waitUntilReady();
  meetingUrl = page.url();
  expect(uploads).toHaveLength(1);
  expect(uploads[0]).toMatch(/^\/storage\/v1\/object\/upload\/sign\/meetings\//);

  await expect(page.getByTestId("transcript-line")).toHaveCount(8);
  await expect(page.getByTestId("speaker-chip")).toHaveText(["화자 1", "화자 2"]);
  await expect(page.getByTestId("decisions")).toContainText("1월 15일");
  const actions = page.getByTestId("action-item");
  await expect(actions).toHaveCount(2);
  await expect(actions.nth(0)).toContainText("김민수");
  await expect(actions.nth(0)).toContainText("12월 18일"); // "다음 주 금요일", said on Thursday 12/10
  await expect(actions.nth(1)).toContainText("12월 11일"); // "내일"
});

test("4. a click on a transcript line plays the recording from there", async () => {
  const line = page.getByTestId("transcript-line").nth(5); // 0:32
  await line.click();
  await expect(line).toHaveAttribute("data-current", "true");
  await expect.poll(async () => (await audio()).time).toBeGreaterThanOrEqual(32.5);
  expect((await audio()).paused).toBe(false);
  // The highlight follows the audio: the next line starts at 40.5 s.
  await page.getByTestId("meeting-audio").evaluate((el: HTMLAudioElement) => void (el.currentTime = 41));
  await expect(page.getByTestId("transcript-line").nth(6)).toHaveAttribute("data-current", "true");
  await page.getByTestId("meeting-audio").evaluate((el: HTMLAudioElement) => el.pause());
});

test("5. rename a speaker, tick off a task, save a new version of the minutes", async () => {
  await page.getByTestId("speaker-chip").first().click();
  await page.getByTestId("speaker-name").fill("박지훈");
  await page.getByTestId("speaker-save").click();
  await expect(page.getByTestId("speaker-chip")).toHaveText(["박지훈", "화자 2"]);
  await expect(page.getByTestId("transcript")).toContainText("박지훈");

  await page.getByTestId("action-item").first().getByRole("checkbox").click();
  await expect(page.getByTestId("action-item").first()).toHaveAttribute("data-status", "done");

  // An owner known only by voice shows a warning until somebody confirms it. (The fake meeting names
  // every owner, so one answer of the API is changed; the confirmation itself is real.)
  const detail = /:8000\/meetings\/[0-9a-f-]{36}$/; // the API, not the page with the same path
  await page.route(detail, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    body.action_items[1].owner_confirmed = false;
    await route.fulfill({ response, json: body });
  });
  await reload(page);
  const guessed = page.getByTestId("action-item").nth(1);
  await expect(guessed.getByTestId("action-check-owner")).toHaveText("확인 필요");
  await page.unroute(detail);
  await guessed.getByTestId("action-check-owner").click();
  await expect(page.getByTestId("action-check-owner")).toHaveCount(0);
  await expect(guessed).toContainText("이서연");

  const before = Number(await page.getByTestId("minutes").getAttribute("data-version"));
  await page.getByTestId("minutes-edit").click();
  await page.getByTestId("minutes-overview").fill("직접 고친 개요입니다.");
  await page.getByTestId("minutes-save").click();
  await expect(page.getByTestId("minutes")).toHaveAttribute("data-version", String(before + 1));

  await reload(page);
  await expect(page.getByTestId("minutes")).toContainText("직접 고친 개요입니다.");
  await expect(page.getByTestId("action-item").first()).toHaveAttribute("data-status", "done");
});

test("6. Word download, and an email that is sent only after approval", async () => {
  const [docx] = await Promise.all([page.waitForEvent("download"), page.getByTestId("meeting-docx").click()]);
  expect(docx.suggestedFilename()).toMatch(/\.docx$/);

  await page.getByTestId("meeting-email").click();
  const dialog = page.getByTestId("prepared-action");
  await expect(dialog).toContainText(user.email); // the only participant who is a member
  await dialog.getByRole("button", { name: "보내기", exact: true }).click();
  await expect(dialog).toContainText(/보냈습니다|보냄|전송/, { timeout: 30_000 });
  await page.keyboard.press("Escape");
});

test("7. chat about the meeting cites it with a time, and the citation opens the recording there", async () => {
  // Each edit above puts the meeting into the search index again, a few seconds later.
  await expect(async () => {
    await open(page, meetingUrl);
    await page.getByTestId("meeting-ask").click({ timeout: 2_000 });
    await page.waitForURL(/\/workspace\/chat\?.*doc=/);
    await page.getByTestId("chat-input").fill("광고 예산은 얼마로 결정했나요?");
    await page.getByTestId("chat-send").click();
    const answer = page.getByTestId("assistant-message").last();
    await expect(answer).toHaveAttribute("data-status", "complete", { timeout: 20_000 });
    await expect(answer).toContainText(/회의 12\/10 · \d+:\d\d/, { timeout: 2_000 });
  }).toPass({ timeout: 70_000 });

  // More than a second after the first visit a new audio link differs from the first one. The page is
  // still in memory, so a second link would reload the player and lose the position.
  await page.waitForTimeout(1_500);
  await page.getByTestId("assistant-message").last().getByRole("link", { name: /회의 12\/10 · \d+:\d\d/ }).last().click();
  await page.waitForURL(/\/workspace\/meetings\/[0-9a-f-]+\?.*t=\d+/);
  const start = Number(new URL(page.url()).searchParams.get("t"));
  await expect.poll(async () => (await audio()).time).toBeGreaterThanOrEqual(start);
  await page.waitForTimeout(1_000);
  expect((await audio()).time).toBeGreaterThanOrEqual(start); // and it stays there
});

test("8. record in the browser with pause, then the same processing", async () => {
  await openForm("브라우저 녹음");
  await page.getByTestId("source-record").click();
  await expect(page.getByTestId("record-start")).toBeDisabled(); // no consent, no recording
  await page.getByTestId("meeting-consent").click();
  await page.getByTestId("record-start").click();

  const active = page.getByTestId("recording-active");
  await expect(active).toHaveAttribute("data-state", "recording");
  await expect(active).toContainText("녹음 중");
  await expect(page.getByRole("timer")).toHaveText("0:03", { timeout: 10_000 });
  await page.getByTestId("record-pause").click();
  await expect(active).toHaveAttribute("data-state", "paused");
  const paused = await page.getByRole("timer").textContent();
  await page.waitForTimeout(1_500);
  await expect(page.getByRole("timer")).toHaveText(paused ?? ""); // pauses don't count
  await page.getByTestId("record-pause").click();
  await page.waitForTimeout(1_000);
  await page.getByTestId("record-stop").click();
  await expect(page.getByTestId("recording-ready")).toBeVisible();

  await page.getByTestId("meeting-submit").click();
  await waitUntilReady();
  // A browser recording has no length in the file: the player must still find it (and be able to seek).
  await expect.poll(async () => (await audio()).duration).toBeLessThan(30);
});

test("9. delete the meeting", async () => {
  await open(page, meetingUrl);
  await page.getByTestId("meeting-delete").click();
  await page.getByTestId("meeting-delete-confirm").click();
  await page.waitForURL(/\/workspace\/meetings(\?|$)/);
  await expect(page.getByTestId("meeting-row")).toHaveCount(1); // only the browser recording is left
});
