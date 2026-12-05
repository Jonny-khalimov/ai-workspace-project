import { createServerClient } from "@supabase/ssr";
import { io } from "next/cache";
import { cookies } from "next/headers";

import type { Database } from "@/lib/database.types";

/**
 * Supabase client for Server Components, Server Actions and Route Handlers.
 * Create a new one per request: it reads the session from that request's cookies.
 */
export async function createClient() {
  const cookieStore = await cookies();
  // Supabase reads the clock (token expiry) and talks to the network: that is
  // per-request work, so tell Next.js not to run it while prerendering.
  await io();

  return createServerClient<Database>(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY!,
    {
      cookies: {
        getAll() {
          return cookieStore.getAll();
        },
        setAll(cookiesToSet) {
          try {
            cookiesToSet.forEach(({ name, value, options }) =>
              cookieStore.set(name, value, options),
            );
          } catch {
            // Server Components cannot set cookies. That's fine: proxy.ts
            // refreshes the session cookies on every request.
          }
        },
      },
    },
  );
}
