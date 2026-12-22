import { FONT_SCRIPT } from "@/lib/fonts";
import { THEME_SCRIPT } from "@/lib/theme";

/** The one inline <script> in <head> (app/layout.tsx): theme class + Pretendard class, before the first paint. */
export const HEAD_SCRIPT = `${THEME_SCRIPT};${FONT_SCRIPT}`;
