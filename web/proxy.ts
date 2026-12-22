import { createServerClient } from "@supabase/ssr";
import { NextResponse, type NextRequest } from "next/server";

/**
 * Runs before every matched request:
 *  1. refreshes the Supabase session cookies when the access token expires, and
 *  2. sends logged-out visitors from /workspace/* to /login,
 *  3. sends old invite links (/invite/...) to /signup?type=employee without their token.
 * Everything else (landing page, /login, /signup, /lease) stays public.
 */
export async function proxy(request: NextRequest) {
  // The old invite links (/invite/<employee key>) put the key in the URL. They now go to the plain
  // employee sign-up form. A NEW URL is built so nothing from the old one (the key) is carried
  // over, and this runs before anything else, so the key is never sent anywhere or logged by us.
  const { pathname } = request.nextUrl;
  if (pathname === "/invite" || pathname.startsWith("/invite/")) {
    const redirect = NextResponse.redirect(new URL("/signup?type=employee", request.url));
    redirect.headers.set("Referrer-Policy", "no-referrer");
    return redirect;
  }

  let response = NextResponse.next({ request });

  const supabase = createServerClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY!,
    {
      cookies: {
        getAll() {
          return request.cookies.getAll();
        },
        setAll(cookiesToSet, headers) {
          // Update the request (for Server Components in this request) and the
          // response (so the browser stores the refreshed cookies).
          cookiesToSet.forEach(({ name, value }) => request.cookies.set(name, value));
          response = NextResponse.next({ request });
          cookiesToSet.forEach(({ name, value, options }) =>
            response.cookies.set(name, value, options),
          );
          // No-cache headers, so a CDN never serves one user's cookies to another.
          Object.entries(headers).forEach(([key, value]) => response.headers.set(key, value));
        },
      },
    },
  );

  // getClaims() verifies the JWT signature (do not trust getSession() here).
  const { data } = await supabase.auth.getClaims();
  const isLoggedIn = Boolean(data?.claims);

  if (!isLoggedIn && request.nextUrl.pathname.startsWith("/workspace")) {
    const loginUrl = request.nextUrl.clone();
    loginUrl.pathname = "/login";
    loginUrl.search = "";
    return NextResponse.redirect(loginUrl);
  }

  return response;
}

export const config = {
  // Skip static files and images.
  matcher: ["/((?!_next/static|_next/image|favicon.ico|pdfjs/|fonts/|.*\\.(?:svg|png|jpg|jpeg|gif|webp)$).*)"],
};
