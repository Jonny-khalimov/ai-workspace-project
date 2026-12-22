"use client";

import Link from "next/link";
import type { RefObject } from "react";

import type { NavItem } from "@/components/site/nav";
import { ThemeToggle } from "@/components/theme/theme-toggle";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { useI18n } from "@/lib/i18n";
import { cn } from "@/lib/utils";

/**
 * The header's items for small screens, in a sheet. Base UI's dialog gives us the keyboard part:
 * focus moves into the sheet, Tab stays inside, Esc closes, and focus returns to the menu button.
 */
export function MobileMenu({
  open,
  onOpenChange,
  returnFocus,
  items,
  loggedIn,
  pathname,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  returnFocus: RefObject<HTMLButtonElement | null>;
  items: NavItem[];
  loggedIn: boolean;
  pathname: string;
}) {
  const { t } = useI18n();
  const close = () => onOpenChange(false);

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="right" finalFocus={returnFocus} className="w-80 gap-0 p-0" data-testid="site-menu-sheet">
        <SheetHeader className="border-b p-4">
          <SheetTitle>{t("site.menuTitle")}</SheetTitle>
        </SheetHeader>
        <nav aria-label={t("site.primaryNav")} className="p-2">
          <ul className="flex flex-col gap-1">
            {items.map((item) => (
              <li key={item.testId}>
                <Link
                  href={item.href}
                  onClick={close}
                  aria-current={pathname === item.href ? "page" : undefined}
                  data-testid={`menu-${item.testId}`}
                  className="flex flex-col rounded-lg px-3 py-2.5 hover:bg-surface-hover aria-[current=page]:bg-surface-hover"
                >
                  <span className="font-medium">{t(item.title)}</span>
                  <span className="text-xs text-muted-foreground">{t(item.sub)}</span>
                </Link>
              </li>
            ))}
          </ul>
        </nav>
        <div className="flex items-center justify-between gap-2 border-t p-4">
          <span className="text-sm text-muted-foreground">{t("site.theme.label")}</span>
          <ThemeToggle />
        </div>
        {!loggedIn && (
          <div className={cn("mt-auto flex flex-col gap-2 border-t p-4")}>
            <Button variant="outline" size="lg" nativeButton={false} render={<Link href="/login" onClick={close} />} data-testid="menu-login">
              {t("site.login")}
            </Button>
            <Button size="lg" nativeButton={false} render={<Link href="/signup" onClick={close} />} data-testid="menu-signup">
              {t("site.start")}
            </Button>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}
