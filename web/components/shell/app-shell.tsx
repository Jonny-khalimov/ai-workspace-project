"use client";

import {
  Bell,
  Check,
  ChevronsUpDown,
  FileText,
  LayoutDashboard,
  Languages,
  LogOut,
  Mail,
  MessageCircleQuestionMark,
  Menu,
  Mic,
  MessagesSquare,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  ShieldCheck,
  Sparkles,
  SunMoon,
  Trash2,
  UserSearch,
  Users,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { type ReactNode, useEffect, useState, useSyncExternalStore } from "react";
import { toast } from "sonner";

import { ActivityBell } from "@/components/activity/activity-bell";
import { DeleteAccountDialog } from "@/components/privacy/delete-dialogs";
import { useTheme } from "@/components/theme/use-theme";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { reportLogout } from "@/lib/activity";
import { type AgentSettings, getAgentSettings } from "@/lib/agent";
import { errorMessage } from "@/lib/api";
import { type Locale, type MessageKey, translate, useI18n } from "@/lib/i18n";
import { createClient } from "@/lib/supabase/client";
import { THEME_CHOICES } from "@/lib/theme";
import { cn } from "@/lib/utils";
import { type AnswerLanguage, useWorkspace } from "@/lib/workspace";

type NavItem = { href: string; label: MessageKey; icon: typeof MessagesSquare; adminOnly?: boolean; hiringOnly?: boolean };

const NAV: NavItem[] = [
  { href: "/workspace/chat", label: "nav.chat", icon: MessagesSquare },
  { href: "/workspace/search", label: "nav.search", icon: Search },
  { href: "/workspace/documents", label: "nav.documents", icon: FileText },
  { href: "/workspace/meetings", label: "nav.meetings", icon: Mic },
  { href: "/workspace/hiring", label: "nav.hiring", icon: UserSearch, hiringOnly: true },
  { href: "/workspace/teams", label: "nav.teams", icon: Users, adminOnly: true },
  { href: "/workspace/admin", label: "nav.dashboard", icon: LayoutDashboard, adminOnly: true },
  { href: "/workspace/activity", label: "nav.activity", icon: Bell },
];

// Collapsed sidebar: remembered in localStorage (same pattern as the locale).
const COLLAPSED_KEY = "workspace.sidebarCollapsed";
const collapseListeners = new Set<() => void>();
const readCollapsed = () => {
  try {
    return localStorage.getItem(COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
};
function writeCollapsed(value: boolean) {
  try {
    localStorage.setItem(COLLAPSED_KEY, value ? "1" : "0");
  } catch {
    // not remembered
  }
  collapseListeners.forEach((l) => l());
}
const subscribeCollapsed = (l: () => void) => {
  collapseListeners.add(l);
  return () => collapseListeners.delete(l);
};

export function AppShell({ children }: { children: ReactNode }) {
  const { t } = useI18n();
  const collapsed = useSyncExternalStore(subscribeCollapsed, readCollapsed, () => false);
  const [drawerOpen, setDrawerOpen] = useState(false);

  return (
    <div className="flex h-dvh w-full overflow-hidden bg-background">
      {/* Desktop sidebar */}
      <aside
        className={cn(
          "hidden shrink-0 flex-col border-r bg-muted/30 transition-[width] duration-200 md:flex",
          collapsed ? "w-16" : "w-60",
        )}
      >
        <div className={cn("flex h-14 items-center gap-2 border-b px-3", collapsed && "justify-center px-0")}>
          <Logo showName={!collapsed} />
        </div>
        <NavLinks collapsed={collapsed} />
        <div className={cn("border-t p-2", collapsed && "flex justify-center")}>
          <Button
            variant="ghost"
            size={collapsed ? "icon-sm" : "sm"}
            className={cn(!collapsed && "w-full justify-start")}
            onClick={() => writeCollapsed(!collapsed)}
            aria-label={collapsed ? t("nav.expand") : t("nav.collapse")}
            title={collapsed ? t("nav.expand") : t("nav.collapse")}
          >
            {collapsed ? <PanelLeftOpen /> : <PanelLeftClose />}
            {!collapsed && t("nav.collapse")}
          </Button>
        </div>
      </aside>

      {/* Mobile drawer */}
      <Sheet open={drawerOpen} onOpenChange={setDrawerOpen}>
        <SheetContent side="left" className="w-64 gap-0 p-0">
          <SheetTitle className="flex h-14 items-center border-b px-3">
            <Logo showName />
          </SheetTitle>
          <NavLinks collapsed={false} onNavigate={() => setDrawerOpen(false)} />
        </SheetContent>
      </Sheet>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center gap-2 border-b px-3 sm:px-4">
          <Button
            variant="ghost"
            size="icon-sm"
            className="md:hidden"
            onClick={() => setDrawerOpen(true)}
            aria-label={t("nav.openMenu")}
          >
            <Menu />
          </Button>
          <TeamSwitcher />
          <div className="ml-auto flex items-center gap-1">
            <ActivityBell />
            <UserMenu />
          </div>
        </header>
        <main className="flex min-h-0 flex-1 flex-col overflow-y-auto">{children}</main>
      </div>
    </div>
  );
}

function Logo({ showName }: { showName: boolean }) {
  const { t } = useI18n();
  const { withTeam } = useWorkspace();
  return (
    <Link href={withTeam("/workspace/chat")} className="flex items-center gap-2 font-semibold" aria-label={t("app.name")}>
      <span className="flex size-8 items-center justify-center rounded-lg bg-primary text-primary-foreground">
        <Sparkles className="size-4" />
      </span>
      {showName && <span className="truncate">{t("app.name")}</span>}
    </Link>
  );
}

function NavLinks({ collapsed, onNavigate }: { collapsed: boolean; onNavigate?: () => void }) {
  const { t } = useI18n();
  const { me, withTeam } = useWorkspace();
  const pathname = usePathname();
  return (
    <nav className="flex flex-1 flex-col gap-1 p-2" aria-label={t("nav.main")}>
      {NAV.filter((item) => (!item.adminOnly || me.role === "admin") && (!item.hiringOnly || me.canHire)).map((item) => {
        const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
        const Icon = item.icon;
        return (
          <Link
            key={item.href}
            href={withTeam(item.href)}
            onClick={onNavigate}
            aria-current={active ? "page" : undefined}
            data-testid={`side-${item.href.split("/").pop()}`}
            title={collapsed ? t(item.label) : undefined}
            className={cn(
              "flex h-9 items-center gap-3 rounded-md px-3 text-sm transition-colors hover:bg-muted",
              active ? "bg-primary/10 font-medium text-primary" : "text-muted-foreground hover:text-foreground",
              collapsed && "justify-center px-0",
            )}
          >
            <Icon className="size-4 shrink-0" />
            {collapsed ? <span className="sr-only">{t(item.label)}</span> : t(item.label)}
          </Link>
        );
      })}
    </nav>
  );
}

const ALL = "__all__";

function TeamSwitcher() {
  const { t } = useI18n();
  const { teams, teamId, setTeamId } = useWorkspace();
  const items = { [ALL]: t("common.allTeams"), ...Object.fromEntries(teams.map((team) => [team.id, team.name])) };
  return (
    <Select items={items} value={teamId ?? ALL} onValueChange={(value) => setTeamId(!value || value === ALL ? null : value)}>
      <SelectTrigger size="sm" className="min-w-36 max-w-56" aria-label={t("common.team")}>
        <Users className="size-3.5 text-muted-foreground" />
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>{t("common.allTeams")}</SelectItem>
        {teams.map((team) => (
          <SelectItem key={team.id} value={team.id}>
            {team.name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

const ANSWER_LANGUAGES: AnswerLanguage[] = ["auto", "ko", "en"];

function UserMenu() {
  const { t, locale, setLocale } = useI18n();
  const { choice: theme, setChoice: setTheme } = useTheme();
  const { me, answerLanguage, setAnswerLanguage } = useWorkspace();
  const router = useRouter();
  const [loggingOut, setLoggingOut] = useState(false);
  const [emailMode, setEmailMode] = useState<AgentSettings | null>(null);
  const [deleting, setDeleting] = useState(false);
  const name = me.fullName || me.email || "?";

  // Step 10: show where agent emails go (local Mailpit inbox or real Resend delivery).
  useEffect(() => {
    getAgentSettings()
      .then(setEmailMode)
      .catch(() => setEmailMode(null));
  }, []);

  async function saveAnswerLanguage(value: AnswerLanguage) {
    try {
      await setAnswerLanguage(value);
    } catch (err) {
      toast.error(errorMessage(err, t("common.unknownError")));
    }
  }

  // UI language and answer language are separate settings. Switching the UI to English
  // suggests (never forces) English answers too, e.g. for a foreign worker.
  async function changeLocale(next: Locale) {
    await setLocale(next); // resolves once the English text is loaded
    if (next === "en" && answerLanguage !== "en") {
      // `t` still has the old language in this render: translate with the new one.
      toast(translate(next, "user.suggestEnglishTitle"), {
        description: translate(next, "user.suggestEnglishBody"),
        action: { label: translate(next, "user.suggestEnglishAction"), onClick: () => void saveAnswerLanguage("en") },
        duration: 10_000,
      });
    }
  }

  async function logout() {
    setLoggingOut(true);
    await reportLogout(); // first: it needs the token that signOut() ends
    await createClient().auth.signOut(); // clears the session cookies
    router.replace("/login");
    router.refresh();
  }

  return (
    <>
    <DropdownMenu>
      <DropdownMenuTrigger
        render={<Button variant="ghost" size="sm" className="gap-2 px-2" aria-label={t("user.menu")} data-testid="user-menu" />}
      >
        <span className="flex size-7 items-center justify-center rounded-full bg-primary/10 text-xs font-semibold text-primary">
          {name.slice(0, 1).toUpperCase()}
        </span>
        <span className="hidden max-w-40 truncate text-sm sm:inline">{name}</span>
        <ChevronsUpDown className="size-3.5 text-muted-foreground" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-60">
        <DropdownMenuGroup>
          <DropdownMenuLabel className="flex flex-col gap-0.5 py-1.5">
            <span className="truncate text-sm font-medium text-foreground">{name}</span>
            <span className="truncate" data-testid="user-org">
              {me.orgName} · {t(`user.role.${me.role}`)}
            </span>
            {me.email && me.fullName && <span className="truncate">{me.email}</span>}
          </DropdownMenuLabel>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuLabel className="flex items-center gap-1.5">
            <Languages className="size-3.5" />
            {t("user.language")}
          </DropdownMenuLabel>
          {(["ko", "en"] as const).map((l) => (
            <DropdownMenuItem key={l} onClick={() => void changeLocale(l)} closeOnClick={false} data-testid={`language-${l}`}>
              <Check className={cn("size-4", locale === l ? "opacity-100" : "opacity-0")} />
              {l === "ko" ? t("user.korean") : t("user.english")}
            </DropdownMenuItem>
          ))}
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuLabel className="flex items-center gap-1.5">
            <SunMoon className="size-3.5" />
            {t("site.theme.label")}
          </DropdownMenuLabel>
          {THEME_CHOICES.map((value) => (
            <DropdownMenuItem key={value} onClick={() => setTheme(value)} closeOnClick={false} data-testid={`theme-${value}`}>
              <Check className={cn("size-4", theme === value ? "opacity-100" : "opacity-0")} />
              {t(`site.theme.${value}`)}
            </DropdownMenuItem>
          ))}
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuLabel className="flex items-center gap-1.5">
            <MessageCircleQuestionMark className="size-3.5" />
            {t("user.answerLanguage")}
          </DropdownMenuLabel>
          {ANSWER_LANGUAGES.map((l) => (
            <DropdownMenuItem
              key={l}
              onClick={() => void saveAnswerLanguage(l)}
              closeOnClick={false}
              data-testid={`answer-language-${l}`}
            >
              <Check className={cn("size-4", answerLanguage === l ? "opacity-100" : "opacity-0")} />
              {t(`user.answer.${l}`)}
            </DropdownMenuItem>
          ))}
        </DropdownMenuGroup>
        {emailMode && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuGroup>
              <DropdownMenuLabel className="flex items-center gap-1.5">
                <Mail className="size-3.5" />
                {t("agent.emailMode")}:{" "}
                <span className="text-foreground">
                  {t(
                    emailMode.email_provider === "mailpit"
                      ? "agent.emailMailpit"
                      : emailMode.email_provider === "demo"
                        ? "agent.emailDemo"
                        : emailMode.email_provider === "smtp"
                          ? "agent.emailSmtp"
                          : "agent.emailResend",
                  )}
                </span>
              </DropdownMenuLabel>
              {emailMode.mailpit_url && (
                <DropdownMenuItem onClick={() => window.open(emailMode.mailpit_url ?? "", "_blank", "noopener,noreferrer")}>
                  <Mail />
                  {t("agent.openMailpit")}
                </DropdownMenuItem>
              )}
            </DropdownMenuGroup>
          </>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem render={<Link href="/privacy" />}>
          <ShieldCheck />
          {t("privacy.title")}
        </DropdownMenuItem>
        <DropdownMenuItem onClick={() => setDeleting(true)} className="text-destructive">
          <Trash2 />
          {t("privacy.deleteAccount")}
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem onClick={() => void logout()} disabled={loggingOut}>
          <LogOut />
          {loggingOut ? t("user.loggingOut") : t("user.logout")}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
    <DeleteAccountDialog open={deleting} onOpenChange={setDeleting} />
    </>
  );
}
