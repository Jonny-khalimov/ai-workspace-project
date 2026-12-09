import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";

import { RULES_DOCX } from "./helpers";

/** Runs once before all tests: make sure the 취업규칙 DOCX fixture exists (it is generated, not committed). */
export default function globalSetup(): void {
  if (existsSync(RULES_DOCX)) return;
  execFileSync("uv", ["run", "python", "tests/fixtures/make_fixtures.py"], {
    cwd: path.resolve(__dirname, "../../api"),
    stdio: "inherit",
  });
}
