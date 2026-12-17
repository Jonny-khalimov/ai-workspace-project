import path from "node:path";

import { defineConfig, devices } from "@playwright/test";

/**
 * Step 14: end-to-end tests against the REAL stack in fake LLM mode:
 *   local Supabase (`supabase start`, not started here) + FastAPI (LLM_MODE=fake) + Next.js (production build).
 *
 * Playwright starts the API and the web app itself (webServer below) and stops them afterwards.
 * Ports 8000 and 3000 must be free: by default it refuses to reuse a running server, so a dev API
 * with REAL LLM keys can never be used by accident. E2E_REUSE_SERVERS=1 reuses servers you started
 * yourself in fake mode with ../scripts/e2e-stack.sh (handy with `npm run e2e:ui`).
 * E2E_SKIP_BUILD=1 skips `next build` (CI builds in an earlier step).
 */
const CI = Boolean(process.env.CI);
const reuse = process.env.E2E_REUSE_SERVERS === "1";
const webCommand = process.env.E2E_SKIP_BUILD === "1" ? "npm run start" : "npm run build && npm run start";

export default defineConfig({
  testDir: "./e2e",
  // One local database and one shared journey (sign up -> upload -> ask -> ...): run in order.
  fullyParallel: false,
  workers: 1,
  forbidOnly: CI,
  retries: CI ? 1 : 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: CI
    ? [["github"], ["list"], ["html", { open: "never" }]]
    : [["list"], ["html", { open: "never" }]],
  globalSetup: "./e2e/global-setup.ts",
  use: {
    baseURL: "http://localhost:3000",
    locale: "ko-KR",
    // On failure: a screenshot and a full trace (DOM snapshots, network, console) to replay with
    // `npx playwright show-trace`. Kept only for failed tests, so passing runs stay small.
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "off",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      command: "uv run uvicorn app.main:app --host 127.0.0.1 --port 8000",
      cwd: path.resolve(__dirname, "../api"),
      url: "http://localhost:8000/health",
      // mailpit = the fake mailbox of the local Supabase stack: no test can send a real email.
      env: {
        LLM_MODE: "fake", ENVIRONMENT: "local", EMAIL_PROVIDER: "mailpit", SMTP_HOST: "127.0.0.1", SMTP_PORT: "54325",
        // Every test run comes from 127.0.0.1 and the counters live in the database for a day.
        LEASE_ANALYSES_PER_DAY_IP: "1000", LEASE_ANALYSES_PER_DAY_TOTAL: "1000", LEASE_EXPORTS_PER_HOUR_IP: "1000",
        LEASE_QUESTIONS_PER_DAY_IP: "1000", LEASE_QUESTIONS_PER_DAY_TOTAL: "1000",
        CAREER_ANALYSES_PER_DAY_IP: "1000", CAREER_ANALYSES_PER_DAY_USER: "1000", CAREER_ANALYSES_PER_DAY_TOTAL: "1000",
        CAREER_ATTEMPTS_PER_MINUTE_IP: "1000", CAREER_EXPORTS_PER_HOUR_IP: "1000", CAREER_QUESTIONS_PER_DAY_IP: "1000",
        CAREER_QUESTIONS_PER_DAY_USER: "1000", CAREER_QUESTIONS_PER_DAY_TOTAL: "1000",
      },
      reuseExistingServer: reuse,
      timeout: 120_000,
      stdout: "ignore",
      stderr: "pipe",
    },
    {
      command: webCommand,
      // No Turnstile key = the test stub, even if .env.local has a real key (it is built into the page).
      env: { NEXT_PUBLIC_TURNSTILE_SITE_KEY: "" },
      url: "http://localhost:3000/login",
      reuseExistingServer: reuse,
      timeout: 300_000,
      stdout: "ignore",
      stderr: "pipe",
    },
  ],
});
