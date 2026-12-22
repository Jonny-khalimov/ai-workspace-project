import { reportLogout } from "@/lib/activity";
import { createClient } from "@/lib/supabase/client";

/** Log out: tell the activity log first (it needs the token), then end the Supabase session. */
export async function logout(): Promise<void> {
  await reportLogout();
  await createClient().auth.signOut(); // clears the session cookies
}
