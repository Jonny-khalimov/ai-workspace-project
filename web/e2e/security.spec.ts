import { expect, test } from "@playwright/test";

test("a logged-out visitor opening /workspace is sent to /login", async ({ page }) => {
  await page.goto("/workspace");
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.locator('input[name="email"]')).toBeVisible();

  // Deep links are protected too (the proxy checks every /workspace/* path).
  await page.goto("/workspace/admin");
  await expect(page).toHaveURL(/\/login$/);
});
