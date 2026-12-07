import Link from "next/link";
import { redirect } from "next/navigation";
import { Suspense } from "react";

import { ChatView } from "@/components/chat/chat-view";
import { createClient } from "@/lib/supabase/server";

export default function ChatPage() {
  return (
    <main className="mx-auto flex h-dvh w-full max-w-6xl flex-col gap-4 p-4 sm:p-6">
      <div>
        <Link href="/workspace" className="text-sm text-muted-foreground hover:underline">
          ← Workspace
        </Link>
        <h1 className="text-2xl font-bold">Chat</h1>
        <p className="text-sm text-muted-foreground">
          Answers come only from your team&apos;s documents, with numbered citations you can click.
        </p>
      </div>
      {/* Reading cookies is per-request work, so it sits inside <Suspense> (cacheComponents). */}
      <Suspense fallback={<p className="text-muted-foreground">Loading your teams…</p>}>
        <ChatContent />
      </Suspense>
    </main>
  );
}

async function ChatContent() {
  const supabase = await createClient();
  const { data: claimsData } = await supabase.auth.getClaims();
  const userId = claimsData?.claims.sub;
  if (!userId) redirect("/login");

  // RLS: only the user's own memberships come back.
  const { data: memberships } = await supabase.from("team_members").select("teams(id, name)").eq("user_id", userId);
  const teams = (memberships ?? [])
    .flatMap((m) => (m.teams ? [m.teams] : []))
    .sort((a, b) => a.name.localeCompare(b.name, "ko"));

  if (teams.length === 0) {
    return <p className="text-muted-foreground">You are not in any team yet. Ask an admin to add you.</p>;
  }
  return <ChatView teams={teams} />;
}
