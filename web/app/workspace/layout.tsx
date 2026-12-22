import { redirect } from "next/navigation";
import { type ReactNode, Suspense } from "react";

import { AppShell } from "@/components/shell/app-shell";
import { ShellSkeleton } from "@/components/shell/skeletons";
import { TooltipProvider } from "@/components/ui/tooltip";
import { I18nProvider } from "@/lib/i18n";
import { career } from "@/lib/i18n/messages/ko/career";
import { workspace } from "@/lib/i18n/messages/ko/workspace";
import { createClient } from "@/lib/supabase/server";
import { type AnswerLanguage, WorkspaceProvider } from "@/lib/workspace";

function toAnswerLanguage(value: string | null | undefined): AnswerLanguage {
  return value === "ko" || value === "en" ? value : "auto";
}

/**
 * Every /workspace page shares this shell: sidebar, team switcher, user menu.
 * Who I am and my teams are read ONCE here (with my session, so RLS filters them) and
 * shared with the pages through WorkspaceProvider.
 */
export default function WorkspaceLayout({ children }: { children: ReactNode }) {
  return (
    // Workspace text (+ career text, used by hiring). Tooltips are only used inside the workspace.
    <I18nProvider messages={{ workspace, career }}>
      <TooltipProvider>
        {/* Reading cookies is per-request work, so it sits inside <Suspense> (cacheComponents). */}
        <Suspense fallback={<ShellSkeleton />}>
          <Shell>{children}</Shell>
        </Suspense>
      </TooltipProvider>
    </I18nProvider>
  );
}

async function Shell({ children }: { children: ReactNode }) {
  const supabase = await createClient();
  // getClaims() verifies the token, so we can trust the user id.
  const { data: claimsData } = await supabase.auth.getClaims();
  const claims = claimsData?.claims;
  if (!claims?.sub) redirect("/login");

  const [{ data: profile }, { data: memberships }] = await Promise.all([
    supabase.from("profiles").select("full_name, role, can_hire, answer_language, organizations(name)").eq("id", claims.sub).single(),
    supabase.from("team_members").select("teams(id, name)").eq("user_id", claims.sub),
  ]);
  const teams = (memberships ?? [])
    .flatMap((m) => (m.teams ? [m.teams] : []))
    .sort((a, b) => (a.name === "General" ? -1 : b.name === "General" ? 1 : a.name.localeCompare(b.name, "ko")));

  const me = {
    userId: claims.sub,
    email: typeof claims.email === "string" ? claims.email : null,
    fullName: profile?.full_name ?? null,
    role: profile?.role === "admin" ? ("admin" as const) : ("member" as const),
    canHire: profile?.role === "admin" || profile?.can_hire === true,
    orgName: profile?.organizations?.name ?? "",
    answerLanguage: toAnswerLanguage(profile?.answer_language),
  };

  return (
    <WorkspaceProvider me={me} teams={teams}>
      <AppShell>{children}</AppShell>
    </WorkspaceProvider>
  );
}
