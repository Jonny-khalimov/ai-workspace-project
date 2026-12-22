"use client";

import { Languages, Menu } from "lucide-react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useRef, useState, useSyncExternalStore } from "react";

import { LogoMark } from "@/components/site/logo";
import { navItems } from "@/components/site/nav";
import { ThemeToggle } from "@/components/theme/theme-toggle";
import { buttonVariants } from "@/components/ui/button-variants";
import { useI18n } from "@/lib/i18n";
import { hasSessionCookie } from "@/lib/session-hint";
import { cn } from "@/lib/utils";

// Loaded only when needed: the mobile sheet on first open, the avatar menu only when logged in.
const MobileMenu = dynamic(() => import("@/components/site/mobile-menu").then((m) => m.MobileMenu), { ssr: false });
const AccountMenu = dynamic(() => import("@/components/site/account-menu").then((m) => m.AccountMenu), {
  ssr: false,
  loading: () => <span className="size-8" aria-hidden />,
});

const noSubscribe = () => () => {};

export type HeaderTone = "default" | "hero";

/** Colours per tone: "hero" matches the landing hero (light or dark, with the theme). */
export const TONE = {
  default: {
    bar: "border-border bg-background/85 text-foreground",
    sub: "text-muted-foreground",
    link: "hover:bg-surface-hover aria-[current=page]:bg-surface-hover",
    ghost: "",
  },
  hero: {
    bar: "border-hero-border bg-hero text-hero-foreground",
    sub: "text-hero-muted",
    link: "hover:bg-hero-surface aria-[current=page]:bg-hero-surface",
    ghost: "text-hero-foreground hover:bg-hero-surface hover:text-hero-foreground aria-expanded:bg-hero-surface aria-expanded:text-hero-foreground",
  },
} as const;

/**
 * Shared header of /, /career and /lease. Plain <a>/<button> elements with the Button styles
 * (no Base UI), so the landing page ships no component-library JavaScript. Server-rendered as "logged out"; after hydration a
 * cookie hint switches to "logged in" (third item + avatar). Below `xl` the items move into a
 * sheet behind a menu button.
 */
export function PublicHeader({ tone = "default" }: { tone?: HeaderTone }) {
  const { t, locale, setLocale } = useI18n();
  const pathname = usePathname();
  const loggedIn = useSyncExternalStore(noSubscribe, hasSessionCookie, () => false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [menuLoaded, setMenuLoaded] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const c = TONE[tone];
  const items = navItems(loggedIn);

  const languageButton = (
    <button
      type="button"
      className={cn(buttonVariants({ variant: "ghost", size: "sm" }), c.ghost)}
      onClick={() => void setLocale(locale === "ko" ? "en" : "ko")}
      aria-label={t("site.languageLabel")}
      lang={locale === "ko" ? "en" : "ko"}
      data-testid="site-language"
    >
      <Languages aria-hidden /> {t("site.language")}
    </button>
  );

  return (
    <header className={cn("sticky top-0 z-40 border-b backdrop-blur-md", c.bar)}>
      <a
        href="#main"
        className="sr-only rounded-md bg-brand px-3 py-2 text-sm text-brand-foreground focus:not-sr-only focus:absolute focus:top-3 focus:left-3 focus:z-50"
      >
        {t("site.skip")}
      </a>
      <div className="mx-auto flex h-header max-w-page items-center gap-4 px-4 sm:px-6">
        <Link href="/" className="flex shrink-0 items-center gap-2 rounded-md font-semibold tracking-tight" aria-label={t("site.home")} data-testid="site-home">
          <LogoMark />
          <span className="text-base">AI Workspace</span>
        </Link>

        <nav aria-label={t("site.primaryNav")} className="hidden flex-1 xl:block">
          <ul className="flex items-center gap-1">
            {items.map((item) => (
              <li key={item.testId}>
                <Link
                  href={item.href}
                  aria-current={pathname === item.href ? "page" : undefined}
                  className={cn("flex flex-col rounded-lg px-3 py-1.5 transition-colors", c.link)}
                  data-testid={item.testId}
                >
                  <span className="text-sm font-medium whitespace-nowrap">{t(item.title)}</span>
                  <span className={cn("text-2xs whitespace-nowrap", c.sub)}>{t(item.sub)}</span>
                </Link>
              </li>
            ))}
          </ul>
        </nav>

        {/* The language switch stays visible on every screen size; the rest moves into the sheet. */}
        <div className="ml-auto flex items-center gap-2">
          {languageButton}
          <div className="hidden items-center gap-2 xl:flex">
          <ThemeToggle tone={tone} />
          {loggedIn ? (
            <AccountMenu tone={tone} />
          ) : (
            <>
              <Link href="/login" className={cn(buttonVariants({ variant: "ghost", size: "sm" }), c.ghost)} data-testid="header-login">
                {t("site.login")}
              </Link>
              <Link href="/signup" className={buttonVariants({ size: "sm" })} data-testid="header-signup">
                {t("site.start")}
              </Link>
            </>
          )}
          </div>
        </div>

        <button
          ref={menuButton}
          type="button"
          className={cn(buttonVariants({ variant: "ghost", size: "icon" }), "xl:hidden", c.ghost)}
          aria-label={t("site.openMenu")}
          aria-expanded={menuOpen}
          aria-haspopup="dialog"
          onPointerEnter={() => setMenuLoaded(true)} // start downloading the sheet early
          onClick={() => {
            setMenuLoaded(true);
            setMenuOpen(true);
          }}
          data-testid="site-menu"
        >
          <Menu aria-hidden />
        </button>
      </div>

      {menuLoaded && (
        <MobileMenu
          open={menuOpen}
          onOpenChange={setMenuOpen}
          returnFocus={menuButton}
          items={items}
          loggedIn={loggedIn}
          pathname={pathname}
        />
      )}
    </header>
  );
}
