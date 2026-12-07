import { FileText, MessagesSquare, Search } from "lucide-react";
import Link from "next/link";
import { redirect } from "next/navigation";
import { Suspense } from "react";

import { LogoutButton } from "@/components/logout-button";
import { buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { createClient } from "@/lib/supabase/server";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

type MeResponse = {
  user_id: string;
  email: string | null;
  full_name: string | null;
  role: "admin" | "member";
  organization: { id: string; name: string };
  teams: { id: string; name: string }[];
};

type MeResult = { ok: true; data: MeResponse } | { ok: false; error: string };

export default function WorkspacePage() {
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-6 p-8">
      <div className="flex items-center justify-between">
        <h1 className="text-3xl font-bold">Workspace</h1>
        <LogoutButton />
      </div>
      {/* Reading cookies is per-request work, so it must sit inside <Suspense>
          (required by cacheComponents in Next.js 16). */}
      <Suspense fallback={<p className="text-muted-foreground">Loading your workspace…</p>}>
        <WorkspaceContent />
      </Suspense>
    </main>
  );
}

async function WorkspaceContent() {
  const supabase = await createClient();

  // getClaims() verifies the token, so we can trust the user id.
  const { data: claimsData } = await supabase.auth.getClaims();
  const userId = claimsData?.claims.sub;
  if (!userId) redirect("/login");

  // Both queries go straight to Supabase with the user's token: RLS filters them.
  const [{ data: profile }, { data: memberships }, { data: sessionData }] = await Promise.all([
    supabase.from("profiles").select("full_name, role, organizations(name)").eq("id", userId).single(),
    supabase.from("team_members").select("teams(id, name)").eq("user_id", userId),
    supabase.auth.getSession(),
  ]);

  const teams = (memberships ?? []).flatMap((m) => (m.teams ? [m.teams] : []));
  const accessToken = sessionData.session?.access_token;
  const me: MeResult = accessToken
    ? await fetchMe(accessToken)
    : { ok: false, error: "No access token" };

  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle>Chat</CardTitle>
          <CardDescription>Ask questions and get answers from your documents, with citations</CardDescription>
        </CardHeader>
        <CardContent>
          <Link href="/workspace/chat" className={buttonVariants()}>
            <MessagesSquare />
            Open chat
          </Link>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Documents</CardTitle>
          <CardDescription>Upload PDF, Word, Excel and HWP files and see the extracted text</CardDescription>
        </CardHeader>
        <CardContent>
          <Link href="/workspace/documents" className={buttonVariants()}>
            <FileText />
            Open documents
          </Link>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Search</CardTitle>
          <CardDescription>Find passages in your team&apos;s documents by keyword and meaning</CardDescription>
        </CardHeader>
        <CardContent>
          <Link href="/workspace/search" className={buttonVariants()}>
            <Search />
            Open search
          </Link>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Hello, {profile?.full_name ?? "there"} 👋</CardTitle>
          <CardDescription>Read directly from Supabase (protected by RLS)</CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="grid grid-cols-[8rem_1fr] gap-y-2 text-sm">
            <dt className="text-muted-foreground">Company</dt>
            <dd>{profile?.organizations?.name ?? "-"}</dd>
            <dt className="text-muted-foreground">Role</dt>
            <dd>{profile?.role ?? "-"}</dd>
            <dt className="text-muted-foreground">Teams</dt>
            <dd>{teams.map((t) => t.name).join(", ") || "-"}</dd>
          </dl>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Backend GET /me</CardTitle>
          <CardDescription>FastAPI verified your access token and queried as you</CardDescription>
        </CardHeader>
        <CardContent>
          {me.ok ? (
            <pre className="overflow-x-auto rounded-md bg-muted p-4 text-xs">
              {JSON.stringify(me.data, null, 2)}
            </pre>
          ) : (
            <p className="text-sm text-destructive">Backend error: {me.error}</p>
          )}
        </CardContent>
      </Card>
    </>
  );
}

async function fetchMe(accessToken: string): Promise<MeResult> {
  try {
    const res = await fetch(`${API_URL}/me`, {
      headers: { Authorization: `Bearer ${accessToken}` },
      cache: "no-store",
    });
    if (!res.ok) return { ok: false, error: `HTTP ${res.status}` };
    return { ok: true, data: (await res.json()) as MeResponse };
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : "Request failed" };
  }
}
