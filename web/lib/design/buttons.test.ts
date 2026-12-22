import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { buttonVariants } from "@/components/ui/button-variants";
import { AA_TEXT, contrastRatio, themeTokens } from "@/lib/design/contrast";

/**
 * Every Button variant, in its normal and hover state, must have readable text (WCAG AA 4.5:1)
 * in light AND dark. The colours come from the real classes in button-variants.ts and the real
 * tokens in globals.css, so changing either one re-runs this check.
 */
const css = readFileSync(fileURLToPath(new URL("../../app/globals.css", import.meta.url)), "utf8");

// Tailwind colour utilities -> CSS variables: `--color-primary: var(--primary)` means bg-primary uses --primary.
const COLOR_UTILITIES = Object.fromEntries([...css.matchAll(/--color-([\w-]+):\s*var\(--([\w-]+)\)/g)].map(([, utility, token]) => [utility, token]));

const VARIANTS = ["default", "outline", "secondary", "ghost", "destructive", "link"] as const;
// A button with no background of its own sits on the page or on a card.
const PAGE_BACKGROUNDS = ["background", "surface"];

/** The colour token behind the first `<prefix>bg-*` / `<prefix>text-*` class, if any. */
function colour(classes: string[], kind: "bg" | "text", prefix = ""): string | undefined {
  for (const name of classes) {
    const m = new RegExp(`^${prefix}${kind}-([\\w-]+)$`).exec(name);
    if (m && COLOR_UTILITIES[m[1]]) return COLOR_UTILITIES[m[1]];
  }
  return undefined;
}

function pairs(variant: (typeof VARIANTS)[number]) {
  const classes = buttonVariants({ variant }).split(/\s+/);
  const text = colour(classes, "text") ?? "text-primary"; // no text class: inherits the page text colour
  const bg = colour(classes, "bg");
  const normal = (bg ? [bg] : PAGE_BACKGROUNDS).map((b) => ({ state: "normal", fg: text, bg: b }));
  const hoverBg = colour(classes, "bg", "hover:");
  const hoverText = colour(classes, "text", "hover:") ?? text;
  const hover = hoverBg ? [{ state: "hover", fg: hoverText, bg: hoverBg }] : [];
  return [...normal, ...hover];
}

describe.each(["light", "dark"] as const)("Button contrast, %s theme", (theme) => {
  const tokens = themeTokens(css, theme);
  it.each(VARIANTS)("variant %s", (variant) => {
    const problems = pairs(variant).flatMap(({ state, fg, bg }) => {
      if (!tokens[fg] || !tokens[bg]) return [`${state}: missing token --${tokens[fg] ? bg : fg}`];
      const ratio = contrastRatio(tokens[fg], tokens[bg]);
      return ratio >= AA_TEXT ? [] : [`${state}: --${fg} on --${bg} = ${ratio.toFixed(2)}`];
    });
    expect(problems).toEqual([]);
  });
});

describe("the check itself", () => {
  it("reads the primary button as brand-foreground on brand", () => {
    expect(pairs("default")).toContainEqual({ state: "normal", fg: "primary-foreground", bg: "primary" });
  });
  it("would catch blue text on a blue button", () => {
    const light = themeTokens(css, "light");
    expect(contrastRatio(light.brand, light.primary)).toBeLessThan(AA_TEXT);
  });
});
