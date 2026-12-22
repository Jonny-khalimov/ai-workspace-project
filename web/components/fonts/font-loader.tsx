"use client";

import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";

import { coversText, FONT_CLASS, FONT_CSS, FONT_FAMILY, FONT_KEY } from "@/lib/fonts";

/** Adds the @font-face rules (not used yet: <html> has no FONT_CLASS), resolves when they are parsed. */
function loadFontCss(): Promise<void> {
  if (document.querySelector(`link[href="${FONT_CSS}"]`)) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const link = Object.assign(document.createElement("link"), { rel: "stylesheet", href: FONT_CSS });
    link.onload = () => resolve();
    link.onerror = () => reject(new Error("font css"));
    document.head.append(link);
  });
}

/** Downloads the Pretendard pieces for the text on screen. Resolves false after `ms`. */
async function warmFonts(ms: number): Promise<boolean> {
  const codePoints = new Set([...document.body.innerText].map((c) => c.codePointAt(0) ?? 0));
  const faces = [...document.fonts].filter((f) => f.family.replace(/["']/g, "") === FONT_FAMILY && coversText(f.unicodeRange, codePoints));
  if (faces.length === 0) return false;
  const timeout = new Promise<false>((resolve) => setTimeout(() => resolve(false), ms));
  return Promise.race([Promise.all(faces.map((f) => f.load())).then(() => true), timeout]).catch(() => false);
}

/** See lib/fonts.ts for the whole strategy. Renders nothing. */
export function FontLoader() {
  const pathname = usePathname();
  const warmed = useRef(false);
  const firstPath = useRef(pathname);

  // First visit: once the page has loaded and the browser is idle, fill the cache.
  useEffect(() => {
    const html = document.documentElement;
    if (html.classList.contains(FONT_CLASS)) return; // already using Pretendard
    const idle = (fn: () => void) => ("requestIdleCallback" in window ? requestIdleCallback(fn, { timeout: 4000 }) : setTimeout(fn, 1500));
    const start = () =>
      idle(() => {
        loadFontCss()
          .then(() => warmFonts(15_000))
          .then((ok) => {
            if (!ok) return;
            warmed.current = true;
            try {
              localStorage.setItem(FONT_KEY, "1");
            } catch {
              // private mode: the next visit simply starts with the system font again
            }
          })
          .catch(() => undefined); // offline: stay with the system font
      });
    if (document.readyState === "complete") start();
    else window.addEventListener("load", start, { once: true });
  }, []);

  // After a navigation (a click = user input, so no CLS): switch, once the new page's pieces are in.
  useEffect(() => {
    const html = document.documentElement;
    if (pathname === firstPath.current || !warmed.current || html.classList.contains(FONT_CLASS)) return;
    void warmFonts(400).then((ok) => {
      if (ok) html.classList.add(FONT_CLASS);
    });
  }, [pathname]);

  return null;
}
