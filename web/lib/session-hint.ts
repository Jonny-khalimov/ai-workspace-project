/**
 * Does this browser have a Supabase session cookie? A cheap HINT for the public header only
 * (logged-in visitors see "Open workspace" + an avatar), without loading the Supabase client
 * (~40 KB) on the public pages. It is never used for access: /workspace checks the real session
 * on the server and sends a stale cookie to /login.
 */
export function hasSessionCookie(): boolean {
  if (typeof document === "undefined") return false;
  return /(?:^|;\s*)sb-[^=]+-auth-token(?:\.0)?=/.test(document.cookie);
}
