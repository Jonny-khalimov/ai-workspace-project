import { AA_NON_TEXT, AA_TEXT } from "@/lib/design/contrast";

/**
 * Every foreground/background token pair the UI actually uses, with the WCAG 2.2 AA minimum.
 * The test (contrast.test.ts) checks them in light AND dark; /dev/design shows the ratios.
 */
export type Pair = { fg: string; bg: string; min: number };

const PAGE = ["background", "surface", "surface-muted"];
const on = (fg: string, bgs: string[], min = AA_TEXT): Pair[] => bgs.map((bg) => ({ fg, bg, min }));

const STATUS = ["success", "warning", "danger", "info"] as const;
const LABELS = ["blue", "green", "violet", "orange", "pink", "cyan", "red"] as const;

export const TEXT_PAIRS: Pair[] = [
  ...on("text-primary", [...PAGE, "surface-hover", "highlight"]),
  ...on("text-secondary", PAGE),
  ...on("text-muted", PAGE),
  ...on("brand-foreground", ["brand", "brand-hover"]),
  ...on("brand", ["background", "surface"]), // links
  ...on("brand-subtle-foreground", ["brand-subtle"]),
  ...STATUS.flatMap((s) => on(`${s}-foreground`, [`${s}-subtle`, "background", "surface"])),
  ...on("on-danger", ["danger"]), // counter badge
  ...LABELS.flatMap((l) => on(`label-${l}`, ["background", "surface"])),
];

export const NON_TEXT_PAIRS: Pair[] = [
  ...on("focus-ring", ["background", "surface"], AA_NON_TEXT),
  ...on("border-strong", ["background", "surface"], AA_NON_TEXT), // input borders
  ...on("brand", ["surface"], AA_NON_TEXT),
  ...STATUS.flatMap((s) => on(s, ["background", "surface"], AA_NON_TEXT)), // icons, dots
];

/** The landing hero has its own colours: a light hero in light mode, a dark one in dark mode. */
export const HERO_PAIRS: Pair[] = [
  ...on("hero-text", ["hero-bg", "hero-surface"]),
  ...on("hero-text-muted", ["hero-bg", "hero-surface"]),
  ...on("hero-accent", ["hero-bg", "hero-surface"]),
];
