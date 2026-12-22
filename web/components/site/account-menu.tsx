"use client";

import { LayoutDashboard, LogOut, UserRound } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import type { HeaderTone } from "@/components/site/public-header";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

/** Avatar menu of a logged-in visitor on the public pages. Loaded only for them. */
export function AccountMenu({ tone }: { tone: HeaderTone }) {
  const { t } = useI18n();
  const router = useRouter();
  const [busy, setBusy] = useState(false);

  async function onLogout() {
    setBusy(true);
    // The Supabase client is only downloaded when someone actually logs out here.
    const { logout } = await import("@/lib/auth-actions");
    await logout();
    window.location.reload(); // the header reads the cookie hint when the page loads
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <Button
            variant="ghost"
            size="icon"
            className={cn("rounded-full", tone === "hero" && "text-hero-foreground hover:bg-hero-surface hover:text-hero-foreground")}
            aria-label={t("site.account")}
            data-testid="header-account"
          />
        }
      >
        <span className="grid size-7 place-items-center rounded-full bg-brand-subtle text-brand-subtle-foreground">
          <UserRound className="size-4" aria-hidden />
        </span>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-52">
        <DropdownMenuItem onClick={() => router.push("/workspace")}>
          <LayoutDashboard /> {t("site.openWorkspace")}
        </DropdownMenuItem>
        <DropdownMenuItem onClick={() => void onLogout()} disabled={busy}>
          <LogOut /> {t("site.logout")}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
