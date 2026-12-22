import type { NextConfig } from "next";

/**
 * Step 11: security headers for every page.
 *
 * Content-Security-Policy (CSP) = an allow-list the BROWSER enforces: where scripts, styles,
 * API calls, frames and images may come from. If an attacker ever got HTML into a page, the
 * browser would still refuse to load their script from another site or send data elsewhere.
 *
 * Why 'unsafe-inline' for scripts: Next.js puts small inline <script> tags in every page. The
 * strict alternative (a per-request nonce) needs fully dynamic rendering, which does not work
 * with Partial Prerendering (`cacheComponents`), so we use the "without nonces" policy from the
 * Next.js CSP guide. Our main XSS defence is that React escapes all text and we never use
 * dangerouslySetInnerHTML with data (see components/__tests__/xss.test.tsx). The one inline script we
 * write ourselves (lib/head-script.ts: theme + font class before the first paint) relies on this
 * policy too, so CSP did not change for it. Listed in SECURITY.md.
 */
const isDev = process.env.NODE_ENV === "development";
const isProduction = process.env.NODE_ENV === "production" && process.env.NEXT_PUBLIC_APP_ENV === "production";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
const SUPABASE_URL = process.env.NEXT_PUBLIC_SUPABASE_URL ?? "http://127.0.0.1:54321";

// Production build (Vercel): the CSP must name the REAL API and Supabase origins over https.
// A missing variable would silently fall back to localhost (a broken site), so stop the build.
if (isProduction) {
  for (const [name, value] of [
    ["NEXT_PUBLIC_API_URL", process.env.NEXT_PUBLIC_API_URL],
    ["NEXT_PUBLIC_SUPABASE_URL", process.env.NEXT_PUBLIC_SUPABASE_URL],
  ] as const) {
    if (!value?.startsWith("https://")) throw new Error(`${name} must be set to an https:// URL for a production build`);
  }
}

/** "http://127.0.0.1:54321/x" -> "http://127.0.0.1:54321" (CSP sources are origins). */
const origin = (url: string) => new URL(url).origin;

/** The bot check of the public /lease page: Cloudflare's script and its <iframe>. */
const TURNSTILE = "https://challenges.cloudflare.com";

const csp = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline' ${TURNSTILE}${isDev ? " 'unsafe-eval'" : ""}`, // dev: React debugging uses eval
  "style-src 'self' 'unsafe-inline'", // Tailwind / Base UI inline styles
  "img-src 'self' data: blob:",
  "font-src 'self'", // next/font serves the fonts from our own origin
  `media-src 'self' blob: ${origin(SUPABASE_URL)}`, // meeting audio: a signed Storage URL, or a fresh recording (blob:)
  // fetch / SSE: our API and Supabase (auth, direct upload of recordings). Dev: the hot-reload websocket.
  `connect-src 'self' ${origin(API_URL)} ${origin(SUPABASE_URL)}${isDev ? " ws: wss:" : ""}`,
  `frame-src ${origin(SUPABASE_URL)} ${TURNSTILE}`, // the PDF preview is a signed Storage URL in an <iframe>
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'", // nobody may put OUR pages in a frame (clickjacking)
  ...(isProduction ? ["upgrade-insecure-requests"] : []),
].join("; ");

/** The only page that may use the microphone (the meeting recorder). */
const RECORDER_PAGE = "/workspace/meetings/new";
const permissions = (microphone: string) => ({
  key: "Permissions-Policy",
  value: `camera=(), geolocation=(), microphone=${microphone}`,
});

const securityHeaders = [
  { key: "Content-Security-Policy", value: csp },
  { key: "X-Content-Type-Options", value: "nosniff" }, // never guess a file's type
  { key: "X-Frame-Options", value: "DENY" }, // old browsers: same as frame-ancestors 'none'
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" }, // other sites see only our origin
  permissions("()"), // camera, location and microphone off
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
  // HTTPS-only for two years, production only (on http://localhost it would break local dev).
  ...(isProduction ? [{ key: "Strict-Transport-Security", value: "max-age=63072000; includeSubDomains" }] : []),
];

const nextConfig: NextConfig = {
  // Step 14: the Docker image (web/Dockerfile) sets NEXT_OUTPUT=standalone: `next build` then writes
  // a minimal server (.next/standalone/server.js) with only the node_modules it needs. Vercel and
  // `next start` use the normal output.
  ...(process.env.NEXT_OUTPUT === "standalone" ? { output: "standalone" as const } : {}),
  cacheComponents: true,
  partialPrefetching: true,
  poweredByHeader: false, // don't advertise the framework
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async headers() {
    return [
      { source: "/(.*)", headers: securityHeaders },
      // Two rules match this page: for the same header the LAST one wins. The policy belongs to the
      // loaded HTML document, so links to this page must do a full page load (see MeetingsView).
      { source: RECORDER_PAGE, headers: [permissions("(self)")] },
      // Pretendard: the folder name has the version, so a file never changes: cache it for a year.
      { source: "/fonts/:path*", headers: [{ key: "Cache-Control", value: "public, max-age=31536000, immutable" }] },
    ];
  },
};

export default nextConfig;
