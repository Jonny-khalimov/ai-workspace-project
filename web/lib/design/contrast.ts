/**
 * WCAG 2.2 contrast ratio between two colours (#rgb or #rrggbb).
 * https://www.w3.org/TR/WCAG22/#dfn-contrast-ratio
 *
 *   AA normal text  >= 4.5
 *   AA large text   >= 3   (24px, or 18.66px bold)
 *   UI parts/icons  >= 3   (1.4.11 non-text contrast)
 */

export const AA_TEXT = 4.5;
export const AA_NON_TEXT = 3;

function parseHex(hex: string): [number, number, number] {
  const h = hex.trim().replace(/^#/, "");
  const full = h.length === 3 ? [...h].map((c) => c + c).join("") : h;
  if (!/^[0-9a-f]{6}$/i.test(full)) throw new Error(`Not a #rrggbb colour: ${hex}`);
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16)) as [number, number, number];
}

/** Relative luminance: 0 = black, 1 = white. */
export function luminance(hex: string): number {
  const [r, g, b] = parseHex(hex).map((v) => {
    const c = v / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** 1 (same colour) … 21 (black on white). */
export function contrastRatio(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/**
 * All colour tokens of one theme, with aliases followed (`--primary: var(--brand)` -> brand's hex),
 * so the shadcn names components use (primary, secondary, accent, …) can be checked too.
 * Dark = the light block with the .dark block on top, resolved AFTER merging: an alias that .dark
 * does not redefine (like --primary) then points at the dark --brand, as in the browser.
 */
export function themeTokens(css: string, theme: "light" | "dark"): Record<string, string> {
  const raw: Record<string, string> = {};
  for (const selector of theme === "light" ? [":root"] : [":root", ".dark"]) {
    const escaped = selector.replace(".", "\\.");
    const block = new RegExp(`^${escaped}\\s*\\{([\\s\\S]*?)^\\}`, "m").exec(css)?.[1] ?? "";
    for (const [, name, value] of block.matchAll(/--([\w-]+):\s*([^;]+);/g)) raw[name] = value.trim();
  }
  const resolve = (value: string, depth = 0): string | undefined => {
    if (/^#[0-9a-fA-F]{3,6}$/.test(value)) return value;
    const alias = /^var\(--([\w-]+)\)$/.exec(value)?.[1];
    return alias && depth < 10 && raw[alias] ? resolve(raw[alias], depth + 1) : undefined;
  };
  return Object.fromEntries(Object.entries(raw).flatMap(([name, value]) => {
    const hex = resolve(value);
    return hex ? [[name, hex]] : [];
  }));
}

/**
 * Reads the raw `--name: #hex;` tokens of one CSS block (":root" or ".dark") from globals.css.
 * Only literal hex values are returned (aliases like var(--brand) are skipped).
 */
export function readTokens(css: string, selector: ":root" | ".dark"): Record<string, string> {
  const escaped = selector.replace(".", "\\.");
  const block = new RegExp(`^${escaped}\\s*\\{([\\s\\S]*?)^\\}`, "m").exec(css)?.[1];
  if (!block) throw new Error(`No ${selector} block found`);
  const tokens: Record<string, string> = {};
  for (const [, name, value] of block.matchAll(/--([\w-]+):\s*(#[0-9a-fA-F]{3,6})\s*;/g)) tokens[name] = value;
  return tokens;
}
