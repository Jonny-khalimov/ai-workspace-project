import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { HEAD_SCRIPT } from "@/lib/head-script";

/** Runs the head script against a fake browser and returns the classes it put on <html>. */
function run(saved: Record<string, string>, systemDark: boolean): string[] {
  const classes = new Set<string>();
  const written: string[] = [];
  const html = { classList: { toggle: (c: string, on: boolean) => (on ? classes.add(c) : classes.delete(c)), add: (c: string) => classes.add(c) } };
  const fn = new Function("localStorage", "matchMedia", "document", HEAD_SCRIPT);
  fn({ getItem: (k: string) => saved[k] ?? null }, () => ({ matches: systemDark }), { documentElement: html, write: (h: string) => written.push(h) });
  if (classes.has("font-pretendard")) expect(written.join("")).toContain('rel="stylesheet" href="/fonts/pretendard-1.3.9/pretendard.css"');
  else expect(written).toEqual([]);
  return [...classes].sort();
}

describe("head script", () => {
  it("is valid JavaScript", () => {
    expect(() => new Function(HEAD_SCRIPT)).not.toThrow();
  });

  it("follows the system theme unless a choice is saved", () => {
    expect(run({}, true)).toEqual(["dark"]);
    expect(run({}, false)).toEqual([]);
    expect(run({ theme: "light" }, true)).toEqual([]);
    expect(run({ theme: "dark" }, false)).toEqual(["dark"]);
  });

  it("uses Pretendard at once only when its files were cached on an earlier visit", () => {
    expect(run({ "font-pretendard": "1" }, false)).toEqual(["font-pretendard"]);
    expect(run({ "font-pretendard": "1", theme: "dark" }, false)).toEqual(["dark", "font-pretendard"]);
  });
});

describe("dangerouslySetInnerHTML", () => {
  // Only for content we write ourselves, never for data:
  //   app/layout.tsx        this head script (a constant string)
  //   components/ui/chart.tsx shadcn's <style> with chart colours from our own chart configs
  it("is used only where the content is written by us", () => {
    const root = fileURLToPath(new URL("..", import.meta.url));
    const walk = (dir: string): string[] =>
      readdirSync(dir).flatMap((name) => {
        const full = path.join(dir, name);
        if (name === "node_modules" || name === "__tests__" || name.startsWith(".")) return [];
        if (statSync(full).isDirectory()) return walk(full);
        return /\.tsx?$/.test(name) && !name.endsWith(".test.ts") ? [full] : [];
      });
    const users = ["app", "components", "lib"]
      .flatMap((dir) => walk(path.join(root, dir)))
      .filter((file) => readFileSync(file, "utf8").includes("dangerouslySetInnerHTML={"))
      .map((file) => path.relative(root, file));
    expect(users.sort()).toEqual(["app/layout.tsx", "components/ui/chart.tsx"]);
    expect(readFileSync(path.join(root, "app/layout.tsx"), "utf8")).toContain("dangerouslySetInnerHTML={{ __html: HEAD_SCRIPT }}");
  });
});
