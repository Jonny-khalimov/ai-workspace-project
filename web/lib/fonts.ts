/**
 * Pretendard loading strategy (performance).
 *
 * Problem: a Korean page needs ~10-15 Pretendard subset files (~300 KB). If the page asks for them
 * while it renders, they compete with the HTML/CSS/JS of the first paint, and on a slow phone the
 * first paint and LCP move by seconds (measured: LCP 4.4 s with, 2.4 s without).
 *
 * Solution: the first paint never waits for Pretendard.
 *  1. Body text uses the system Korean font (Apple SD Gothic Neo / Noto Sans KR / Malgun Gothic)
 *     until <html> has the class FONT_CLASS; then it uses Pretendard (see globals.css).
 *  2. First visit: after the page has loaded and the browser is idle, <FontLoader> downloads the
 *     Pretendard pieces this page needs (into the HTTP cache) and remembers that in localStorage.
 *  3. The switch happens on the next navigation. A layout change right after a click is not
 *     counted as layout shift (CLS), and the new page is drawn anyway.
 *  4. Later visits: FONT_SCRIPT (in <head>) sets the class and adds the font CSS before the
 *     first paint, and the files come from the cache, so Pretendard shows at once.
 *  The @font-face rules live in their own file (FONT_CSS), not in the main CSS, so first-time
 *  visitors do not wait for ~15 KB of font rules they cannot use yet.
 */
export const FONT_CLASS = "font-pretendard";
export const FONT_KEY = "font-pretendard";
export const FONT_FAMILY = "Pretendard Variable";

/** Self-hosted from public/ (CSP: style-src and font-src 'self'). Versioned path = cached for a year. */
export const FONT_CSS = "/fonts/pretendard-1.3.9/pretendard.css";

// Repeat visit: add the class and the font CSS while the <head> is parsed. document.write makes the
// <link> parser-inserted, so it is render-blocking like any other stylesheet: the first paint
// already has Pretendard (from the cache) and nothing swaps later.
export const FONT_SCRIPT = `try{if(localStorage.getItem("${FONT_KEY}")==="1"){document.documentElement.classList.add("${FONT_CLASS}");document.write('<link rel="stylesheet" href="${FONT_CSS}">')}}catch(e){}`;

/** "U+ac00-ad0b, U+ff07" -> [[0xac00, 0xad0b], [0xff07, 0xff07]] */
export function parseUnicodeRange(range: string): [number, number][] {
  return range.split(",").flatMap((part) => {
    const m = /U\+([0-9a-f?]+)(?:-([0-9a-f]+))?/i.exec(part.trim());
    if (!m) return [];
    const [, from, to] = m;
    if (from.includes("?")) return [[parseInt(from.replace(/\?/g, "0"), 16), parseInt(from.replace(/\?/g, "f"), 16)]];
    return [[parseInt(from, 16), parseInt(to ?? from, 16)]];
  });
}

/** Does any character of `text` fall inside the font face's unicode-range? */
export function coversText(range: string, codePoints: Set<number>): boolean {
  const ranges = parseUnicodeRange(range);
  for (const code of codePoints) if (ranges.some(([a, b]) => code >= a && code <= b)) return true;
  return false;
}
