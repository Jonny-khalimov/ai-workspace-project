import { expect, test } from "@playwright/test";

import { open } from "./helpers";

test("a logged-out visitor opening /workspace is sent to /login", async ({ page }) => {
  await open(page, "/workspace");
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.locator('input[name="email"]')).toBeVisible();

  // Deep links are protected too (the proxy checks every /workspace/* path).
  await open(page, "/workspace/admin");
  await expect(page).toHaveURL(/\/login$/);
});
