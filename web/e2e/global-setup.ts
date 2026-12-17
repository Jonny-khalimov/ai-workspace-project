import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";

import { CAREER_FILES, LEASE_FILES, MEETING_WAV, RULES_DOCX } from "./helpers";

const python = (...args: string[]) =>
  execFileSync("uv", ["run", "python", ...args], { cwd: path.resolve(__dirname, "../../api"), stdio: "inherit" });

/** Runs once before all tests: make sure the fixture files exist (they are generated, not committed). */
export default function globalSetup(): void {
  if (![RULES_DOCX, MEETING_WAV].every(existsSync)) python("tests/fixtures/make_fixtures.py");
  if (!Object.values(LEASE_FILES).every(existsSync)) python("-m", "tests.fixtures.make_lease");
  if (!Object.values(CAREER_FILES).every(existsSync)) python("-m", "tests.fixtures.make_career");
}
