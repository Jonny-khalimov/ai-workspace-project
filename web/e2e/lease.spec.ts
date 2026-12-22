import { expect, test, type Page } from "@playwright/test";

import { LEASE_FILES, newAccount, open, signUpNewOrg } from "./helpers";

/**
 * Feature 4 (LLM_MODE=fake): the public lease checker on a phone, without a login.
 * The fake vision model returns the risky sample for 2+ pages and the safe one for a single page.
 */
test.use({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });

/** Open /lease when the page is interactive (the test stub of the bot check runs after hydration). */
async function openLease(page: Page): Promise<void> {
  await open(page, "/lease");
  await expect(page.getByTestId("lease-todo")).toBeVisible();
  await page.waitForLoadState("networkidle");
}

/** Walk through the editor: every page must be looked at before the upload is possible. */
async function finishEditor(page: Page, pages: number): Promise<void> {
  for (let i = 0; i < pages; i++) await page.getByTestId("redact-next").click();
  await expect(page.getByTestId("redact-dialog")).toBeHidden();
}

async function dragBox(page: Page): Promise<void> {
  const area = await page.getByTestId("redact-area").boundingBox();
  if (!area) throw new Error("no page to draw on");
  await page.mouse.move(area.x + area.width * 0.2, area.y + area.height * 0.2);
  await page.mouse.down();
  await page.mouse.move(area.x + area.width * 0.5, area.y + area.height * 0.25, { steps: 5 });
  await page.mouse.move(area.x + area.width * 0.8, area.y + area.height * 0.3, { steps: 5 });
  await page.mouse.up();
}

/** Keep a copy of the upload form (Playwright cannot read file uploads from the request itself). */
const recordUpload = (page: Page) =>
  page.addInitScript(() => {
    const original = window.fetch;
    window.fetch = (input, init) => {
      if (String(input).endsWith("/lease/extract")) (window as unknown as { sent: FormData }).sent = init?.body as FormData;
      return original(input, init);
    };
  });

/** What was uploaded: names, real types, and how bright page 1 is inside and outside the box. */
const inspectUpload = (page: Page) =>
  page.evaluate(async () => {
    const form = (window as unknown as { sent: FormData }).sent;
    const files = [...form.getAll("pages"), ...form.getAll("registry")] as File[];
    const starts = await Promise.all(files.map(async (f) => [...new Uint8Array(await f.slice(0, 3).arrayBuffer())].join()));
    const image = await createImageBitmap(files[0]);
    const canvas = document.createElement("canvas");
    canvas.width = image.width;
    canvas.height = image.height;
    const context = canvas.getContext("2d")!;
    context.drawImage(image, 0, 0);
    const brightest = (x0: number, y0: number, x1: number, y1: number) => {
      const [x, y] = [Math.round(x0 * image.width), Math.round(y0 * image.height)];
      const pixels = context.getImageData(x, y, Math.round((x1 - x0) * image.width), Math.round((y1 - y0) * image.height)).data;
      return pixels.reduce((max, v, i) => (i % 4 === 3 ? max : Math.max(max, v)), 0);
    };
    return { names: files.map((f) => f.name), starts, inside: brightest(0.25, 0.22, 0.75, 0.28), outside: brightest(0.05, 0.6, 0.95, 0.9) };
  });

test("risky contract: redact, consent, confirm, report, English, question, PDF", async ({ page }) => {
  await recordUpload(page);
  await openLease(page);
  await expect(page.getByTestId("lease-disclaimer")).toContainText("법률 자문이 아닙니다");
  await expect(page.getByTestId("lease-submit")).toBeDisabled();

  // A wrong file type is refused in the browser.
  await page.getByTestId("contract-files").setInputFiles({ name: "x.jpg", mimeType: "image/jpeg", buffer: Buffer.from("not an image") });
  await expect(page.getByTestId("contract-error")).toBeVisible();

  // The editor opens by itself. Draw a box on page 1, look at page 2.
  await page.getByTestId("contract-files").setInputFiles([LEASE_FILES.riskyPage1, LEASE_FILES.riskyPage2]);
  await expect(page.getByTestId("redact-dialog")).toBeVisible();
  await dragBox(page);
  await expect(page.getByTestId("redact-area").getByTestId("redaction-box")).toHaveCount(1);
  await page.getByTestId("redact-undo").click();
  await expect(page.getByTestId("redact-area").getByTestId("redaction-box")).toHaveCount(0);
  await dragBox(page);
  await finishEditor(page, 2);
  await expect(page.getByTestId("contract-page")).toHaveCount(2);

  // The registry is a PDF: it becomes pictures in the browser.
  await page.getByTestId("registry-files").setInputFiles(LEASE_FILES.riskyRegistry);
  await expect(page.getByTestId("redact-dialog")).toBeVisible();
  await finishEditor(page, 2);

  await expect(page.getByTestId("lease-submit")).toBeDisabled(); // no consent yet
  await page.getByTestId("lease-consent").click();

  // What leaves the browser: pictures only, with the box burned in.
  await page.getByTestId("lease-submit").click();
  await expect(page.getByTestId("facts-form-confirm")).toBeVisible();
  const sent = await inspectUpload(page);
  expect(sent.names).toEqual(["contract-1.jpg", "contract-2.jpg", "registry-1.jpg", "registry-2.jpg"]); // not the user's file names
  expect(new Set(sent.starts)).toEqual(new Set(["255,216,255"])); // all JPEG, no PDF
  expect(sent.inside).toBeLessThan(30);
  expect(sent.outside).toBeGreaterThan(200);

  // Human in the loop: no analysis before the user confirms the facts.
  await expect(page.locator("#lease-deposit")).toHaveValue(/^\d{1,3}(,\d{3})+$/);
  await expect(page.getByTestId("lease-check")).toBeDisabled();
  await page.getByTestId("lease-confirm").click();
  await page.getByTestId("lease-check").click();

  // The report: high risk for the right reasons.
  await expect(page.getByTestId("overall")).toHaveAttribute("data-status", "high");
  const high = page.getByTestId("group-high");
  for (const id of ["jeonse_ratio", "owner", "mortgage"]) await expect(high.locator(`[data-check="${id}"]`)).toBeVisible();
  await expect(page.locator('[data-check="term"]')).toHaveAttribute("data-status", "caution");
  await expect(page.getByTestId("deals").locator("tbody tr").first()).toBeVisible();
  await expect(page.getByTestId("lease-disclaimer")).toHaveCount(2); // top and bottom
  await expect(page.getByTestId("lease-save")).toHaveCount(0); // not logged in

  // No sideways scrolling on a phone.
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

  // One click: everything in English, with the Korean terms kept in brackets, and no new request.
  let requests = 0;
  page.on("request", (r) => (requests += r.url().includes("/lease/") ? 1 : 0));
  await page.getByTestId("site-language").click();
  await expect(page.getByTestId("overall")).toContainText("High risk");
  await expect(high.locator('[data-check="jeonse_ratio"]')).toContainText("전세가율");
  await expect(high.locator('[data-check="jeonse_ratio"] h4')).toContainText(/[A-Za-z]{4,}/);
  expect(requests).toBe(0);

  // A question about this contract, with its source.
  await page.getByTestId("ask-input").fill("How much is the deposit?");
  await page.getByTestId("ask-send").click();
  await expect(page.getByTestId("ask-answer")).toBeVisible();
  await expect(page.getByTestId("ask-citation").first()).toBeVisible();

  const download = page.waitForEvent("download");
  await page.getByTestId("download-pdf").click();
  expect((await download).suggestedFilename()).toMatch(/^lease-report-.*\.pdf$/);
});

test("safe contract: no high risk, and an edited value changes the result", async ({ page }) => {
  await openLease(page);
  await page.getByTestId("contract-files").setInputFiles(LEASE_FILES.safePage);
  await finishEditor(page, 1);
  await page.getByTestId("lease-consent").click();
  await page.getByTestId("lease-submit").click();
  await page.getByTestId("lease-confirm").click();
  await page.getByTestId("lease-check").click();
  await expect(page.getByTestId("overall")).toBeVisible();
  await expect(page.getByTestId("group-high")).toHaveCount(0);

  // A deposit far above the sale price: edit it on the report page and check again.
  await page.getByTestId("report-facts").locator("summary").first().click();
  await page.locator("#lease-deposit").fill("3000000000");
  await page.getByTestId("lease-check").click();
  await expect(page.getByTestId("overall")).toHaveAttribute("data-status", "high");
  await expect(page.locator('[data-check="jeonse_ratio"]')).toHaveAttribute("data-status", "high");
});

test("logged in: the report can be saved as a private document, and the admin sees only numbers", async ({ page }) => {
  await signUpNewOrg(page, newAccount("lease"));
  await openLease(page);
  await page.getByTestId("contract-files").setInputFiles(LEASE_FILES.safePage);
  await finishEditor(page, 1);
  await page.getByTestId("lease-consent").click();
  await page.getByTestId("lease-submit").click();
  await page.getByTestId("lease-confirm").click();
  await page.getByTestId("lease-check").click();
  await page.getByTestId("lease-save").click();
  await expect(page.getByTestId("lease-saved")).toBeVisible();

  // One PDF in "only me", not in the team's documents. (Waiting also leaves no work behind for the next test.)
  await open(page, "/workspace/documents");
  await expect(page.getByTestId("documents-empty")).toBeVisible();
  await page.getByTestId("scope-private").click();
  await expect(page.getByTestId("document-row")).toHaveCount(1);
  await expect(page.getByTestId("document-row")).toHaveAttribute("data-status", "ready", { timeout: 60_000 });

  await open(page, "/workspace/admin");
  await expect(page.getByTestId("lease-total-analyses")).toHaveText(/[1-9]/);
  await expect(page.getByTestId("lease-usage")).not.toContainText("홍길동");
});
