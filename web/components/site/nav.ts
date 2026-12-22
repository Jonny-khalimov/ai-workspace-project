import type { MessageKey } from "@/lib/i18n";

/** The three public entry points. Logged in, the third one opens the workspace instead. */
export type NavItem = { href: string; title: MessageKey; sub: MessageKey; testId: string };

export function navItems(loggedIn: boolean): NavItem[] {
  return [
    { href: "/career", title: "site.career.title", sub: "site.career.sub", testId: "nav-career" },
    { href: "/lease", title: "site.lease.title", sub: "site.lease.sub", testId: "nav-lease" },
    loggedIn
      ? { href: "/workspace", title: "site.openWorkspace", sub: "site.workspace.sub", testId: "nav-workspace" }
      : { href: "/login", title: "site.workspace.title", sub: "site.workspace.sub", testId: "nav-workspace" },
  ];
}
