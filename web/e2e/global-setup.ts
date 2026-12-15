import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";

import { MEETING_WAV, RULES_DOCX } from "./helpers";

/** Runs once before all tests: make sure the fixture files exist (they are generated, not committed). */
export default function globalSetup(): void {
  if (existsSync(RULES_DOCX) && existsSync(MEETING_WAV)) return;
  execFileSync("uv", ["run", "python", "tests/fixtures/make_fixtures.py"], {
    cwd: path.resolve(__dirname, "../../api"),
    stdio: "inherit",
  });
}
