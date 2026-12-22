/**
 * Theme: "system" (follow the OS), "light" or "dark". The choice is saved in localStorage.
 *
 * No flash on load: THEME_SCRIPT runs in <head> BEFORE the first paint and puts the `dark` class on
 * <html>. It must be inline (an external file would wait for the network) and it is a fixed
 * string written by us, never built from user data, so dangerouslySetInnerHTML is safe here.
 * CSP already allows inline scripts (see next.config.ts), so CSP is unchanged.
 */
export type ThemeChoice = "system" | "light" | "dark";
export const THEME_KEY = "theme";
export const THEME_CHOICES: ThemeChoice[] = ["system", "light", "dark"];

export const THEME_SCRIPT = `(function(){try{var t=localStorage.getItem("${THEME_KEY}");var d=t==="dark"||(t!=="light"&&matchMedia("(prefers-color-scheme: dark)").matches);document.documentElement.classList.toggle("dark",d)}catch(e){}})()`;
