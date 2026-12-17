"use client";

/**
 * Who I am + which team is selected, shared by every workspace page.
 *
 * The selected team lives in the URL (?team=<id>; no param = all my teams), so a link or a
 * reload keeps it, and in localStorage, so opening /workspace/chat later remembers it.
 */

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";

import { api } from "@/lib/api";

export type Team = { id: string; name: string };
/** Feature 2: the language of AI answers (auto = the language of each question). */
export type AnswerLanguage = "auto" | "ko" | "en";
export type Me = {
  userId: string;
  email: string | null;
  fullName: string | null;
  role: "admin" | "member";
  /** Admins, and members with the "hiring" permission. The API and RLS check it again. */
  canHire: boolean;
  orgName: string;
  answerLanguage: AnswerLanguage;
};

type Workspace = {
  me: Me;
  teams: Team[];
  /** null = all my teams */
  teamId: string | null;
  team: Team | null;
  setTeamId: (id: string | null) => void;
  /** Add the current ?team= to an in-app link. */
  withTeam: (href: string) => string;
  answerLanguage: AnswerLanguage;
  /** Saved in profiles.answer_language (per user, every device). */
  setAnswerLanguage: (value: AnswerLanguage) => Promise<void>;
};

const STORAGE_KEY = "workspace.team";
const WorkspaceContext = createContext<Workspace | null>(null);

export function WorkspaceProvider({ me, teams, children }: { me: Me; teams: Team[]; children: ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const fromUrl = params.get("team");
  // Only a team I am really in counts (an old link or a removed membership falls back to "all").
  const team = teams.find((t) => t.id === fromUrl) ?? null;
  const teamId = team?.id ?? null;

  const replaceTeam = useCallback(
    (id: string | null) => {
      const next = new URLSearchParams(params.toString());
      if (id) next.set("team", id);
      else next.delete("team");
      const qs = next.toString();
      router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
    },
    [params, pathname, router],
  );

  const setTeamId = useCallback(
    (id: string | null) => {
      try {
        if (id) localStorage.setItem(STORAGE_KEY, id);
        else localStorage.removeItem(STORAGE_KEY);
      } catch {
        // private mode: not remembered, the URL still works
      }
      replaceTeam(id);
    },
    [replaceTeam],
  );

  // No ?team= in the URL: restore the last choice once (if it is still one of my teams).
  useEffect(() => {
    if (fromUrl !== null) return;
    let saved: string | null = null;
    try {
      saved = localStorage.getItem(STORAGE_KEY);
    } catch {
      return;
    }
    if (saved && teams.some((t) => t.id === saved)) replaceTeam(saved);
  }, [fromUrl, teams, replaceTeam]);

  const withTeam = useCallback(
    (href: string) => {
      if (!teamId) return href;
      const [path, qs = ""] = href.split("?");
      const next = new URLSearchParams(qs);
      next.set("team", teamId);
      return `${path}?${next}`;
    },
    [teamId],
  );

  const [answerLanguage, setAnswerLanguageState] = useState<AnswerLanguage>(me.answerLanguage);
  const setAnswerLanguage = useCallback(
    async (value: AnswerLanguage) => {
      const previous = answerLanguage;
      setAnswerLanguageState(value); // optimistic: the menu updates at once
      try {
        await api("/me/preferences", { method: "PATCH", json: { answer_language: value } });
      } catch (err) {
        setAnswerLanguageState(previous);
        throw err;
      }
    },
    [answerLanguage],
  );

  const value = useMemo(
    () => ({ me, teams, teamId, team, setTeamId, withTeam, answerLanguage, setAnswerLanguage }),
    [me, teams, teamId, team, setTeamId, withTeam, answerLanguage, setAnswerLanguage],
  );
  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspace(): Workspace {
  const value = useContext(WorkspaceContext);
  if (!value) throw new Error("useWorkspace must be used inside <WorkspaceProvider>");
  return value;
}
