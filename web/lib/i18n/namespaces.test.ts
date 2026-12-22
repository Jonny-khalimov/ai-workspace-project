import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { allKorean } from "@/lib/i18n/messages/ko";
import type { Namespace } from "@/lib/i18n/types";

/**
 * Each route loads only some dictionary parts (see the <I18nProvider> in its layout). A component
 * that uses a key from a part its route does not load would show the raw key. This test reads
 * the source and checks every "namespace.key" string against the parts allowed for that folder.
 */
const ROOT = fileURLToPath(new URL("../..", import.meta.url));

const WORKSPACE: Namespace[] = ["core", "workspace", "career"]; // app/workspace/layout.tsx
const RULES: [prefix: string, allowed: Namespace[]][] = [
  ["app/lease/", ["core", "lease"]], // app/lease/layout.tsx
  ["components/lease/", ["core", "lease"]],
  ["lib/lease/", ["core", "lease"]],
  ["components/ask-panel.tsx", ["core", "lease"]], // used on /lease and /career
  ["components/turnstile.tsx", ["core", "lease"]],
  ["app/career/", ["core", "career", "lease"]], // app/career/layout.tsx
  ["components/career/", ["core", "career", "lease"]],
  ["lib/career/", ["core", "career", "lease"]],
  ["components/site/", ["core"]], // public header + footer: on every public page
  ["components/landing/", ["core", "landing"]], // app/page.tsx
  ["components/theme/", ["core"]],
  ["components/login-form.tsx", ["core"]],
  ["components/signup-form.tsx", ["core"]],
  ["components/signup-check-email.tsx", ["core"]],
  ["app/privacy/", ["core"]],
  ["lib/api.ts", ["core"]],
  ...["activity", "admin", "chat", "documents", "hiring", "meetings", "search", "shell", "teams", "privacy"].map(
    (dir) => [`components/${dir}/`, WORKSPACE] as [string, Namespace[]],
  ),
  ["lib/hiring.ts", WORKSPACE],
  ["lib/meetings.ts", WORKSPACE],
];

/** Top-level key ("lease", "common", …) -> the namespace that holds it. */
const OWNER = new Map<string, Namespace>(
  Object.entries(allKorean).flatMap(([ns, messages]) => Object.keys(messages).map((key) => [key, ns as Namespace])),
);

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = path.join(dir, name);
    if (name === "__tests__" || name === "messages" || name === "node_modules") return [];
    if (statSync(full).isDirectory()) return files(full);
    return /\.(ts|tsx)$/.test(name) && !/\.test\.tsx?$/.test(name) ? [full] : [];
  });
}

const sources = [...files(path.join(ROOT, "components")), ...files(path.join(ROOT, "lib")), ...files(path.join(ROOT, "app"))].map(
  (full) => path.relative(ROOT, full),
);

describe("i18n namespaces", () => {
  it("every file that uses more than the shared part has a rule", () => {
    // "core" is loaded by the root layout on every page, so a core-only file is fine anywhere.
    const unruled = sources.filter((file) => !rule(file) && [...namespacesIn(file)].some((ns) => ns !== "core"));
    expect(unruled).toEqual([]);
  });

  it.each(RULES)("%s uses only its route's parts", (prefix, allowed) => {
    const bad = sources
      .filter((file) => file.startsWith(prefix))
      .flatMap((file) => [...namespacesIn(file)].filter((ns) => !allowed.includes(ns)).map((ns) => `${file}: ${ns}`));
    expect(bad).toEqual([]);
  });
});

function rule(file: string): Namespace[] | undefined {
  return RULES.find(([prefix]) => file.startsWith(prefix))?.[1];
}

function namespacesIn(file: string): Set<Namespace> {
  if (file.startsWith("lib/i18n/")) return new Set();
  const text = readFileSync(path.join(ROOT, file), "utf8");
  const found = new Set<Namespace>();
  for (const [, top] of text.matchAll(/["'`]([a-z][a-zA-Z]*)\.[a-zA-Z$]/g)) {
    const ns = OWNER.get(top);
    if (ns) found.add(ns);
  }
  return found;
}
