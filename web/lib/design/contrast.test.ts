import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { contrastRatio, readTokens } from "@/lib/design/contrast";
import { HERO_PAIRS, NON_TEXT_PAIRS, type Pair, TEXT_PAIRS } from "@/lib/design/pairs";

const css = readFileSync(fileURLToPath(new URL("../../app/globals.css", import.meta.url)), "utf8");
const light = readTokens(css, ":root");
// .dark only overrides colours, so a token it does not set keeps its light value.
const dark = { ...light, ...readTokens(css, ".dark") };

function failures(tokens: Record<string, string>, pairs: Pair[]): string[] {
  return pairs.flatMap(({ fg, bg, min }) => {
    if (!tokens[fg] || !tokens[bg]) return [`missing token: --${tokens[fg] ? bg : fg}`];
    const ratio = contrastRatio(tokens[fg], tokens[bg]);
    return ratio >= min ? [] : [`--${fg} on --${bg}: ${ratio.toFixed(2)} < ${min}`];
  });
}

describe("contrast math", () => {
  it("matches the WCAG reference values", () => {
    expect(contrastRatio("#000000", "#ffffff")).toBeCloseTo(21, 5);
    expect(contrastRatio("#777777", "#ffffff")).toBeCloseTo(4.48, 2);
    expect(contrastRatio("#fff", "#fff")).toBe(1);
  });
});

describe.each([
  ["light", light],
  ["dark", dark],
])("WCAG 2.2 AA, %s theme", (_name, tokens) => {
  it("text pairs reach 4.5:1", () => {
    expect(failures(tokens, TEXT_PAIRS)).toEqual([]);
  });
  it("focus ring, input borders, status icons reach 3:1", () => {
    expect(failures(tokens, NON_TEXT_PAIRS)).toEqual([]);
  });
});

describe.each([
  ["light", light],
  ["dark", dark],
])("landing hero, %s theme", (_name, tokens) => {
  it("text pairs reach 4.5:1", () => {
    expect(failures(tokens, HERO_PAIRS)).toEqual([]);
  });
});
