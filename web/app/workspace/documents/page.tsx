import Link from "next/link";
import { redirect } from "next/navigation";
import { Suspense } from "react";

import { DocumentsView } from "@/components/documents/documents-view";
import { createClient } from "@/lib/supabase/server";

export default function DocumentsPage() {
  return (
    <main className="mx-auto flex w-full max-w-5xl flex-1 flex-col gap-6 p-8">
      <div className="flex items-center justify-between">
        <div>
          <Link href="/workspace" className="text-sm text-muted-foreground hover:underline">
            ← Workspace
          </Link>
          <h1 className="text-3xl font-bold">Documents</h1>
        </div>
      </div>
      {/* Reading cookies is per-request work, so it sits inside <Suspense> (cacheComponents). */}
      <Suspense fallback={<p className="text-muted-foreground">Loading your teams…</p>}>
        <DocumentsContent />
      </Suspense>
    </main>
  );
}

async function DocumentsContent() {
  const supabase = await createClient();
  const { data: claimsData } = await supabase.auth.getClaims();
  const userId = claimsData?.claims.sub;
  if (!userId) redirect("/login");

  // RLS: only the user's own memberships come back.
  const { data: memberships } = await supabase
    .from("team_members")
    .select("teams(id, name)")
    .eq("user_id", userId);
  const teams = (memberships ?? [])
    .flatMap((m) => (m.teams ? [m.teams] : []))
    .sort((a, b) => a.name.localeCompare(b.name, "ko"));

  if (teams.length === 0) {
    return <p className="text-muted-foreground">You are not in any team yet. Ask an admin to add you.</p>;
  }
  return <DocumentsView teams={teams} />;
}
