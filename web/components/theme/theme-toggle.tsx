"use client";

import { Monitor, Moon, Sun } from "lucide-react";

import { useTheme } from "@/components/theme/use-theme";
import { useI18n } from "@/lib/i18n";
import { THEME_CHOICES, type ThemeChoice } from "@/lib/theme";
import { cn } from "@/lib/utils";

const ICON = { system: Monitor, light: Sun, dark: Moon } satisfies Record<ThemeChoice, typeof Sun>;

/**
 * Three small radio buttons (system / light / dark). A real radio group, so it works with the
 * keyboard (Tab to it, arrow keys to choose) and screen readers announce the choice.
 */
export function ThemeToggle({ className, tone = "default" }: { className?: string; tone?: "default" | "hero" }) {
  const { t } = useI18n();
  const { choice, setChoice } = useTheme();

  return (
    <div
      role="radiogroup"
      aria-label={t("site.theme.label")}
      className={cn(
        "inline-flex items-center gap-0.5 rounded-full border p-0.5",
        tone === "hero" ? "border-hero-border bg-hero-surface" : "border-border bg-surface",
        className,
      )}
      data-testid="theme-toggle"
      onKeyDown={(e) => {
        if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
        e.preventDefault();
        const step = e.key === "ArrowRight" ? 1 : -1;
        const next = THEME_CHOICES[(THEME_CHOICES.indexOf(choice) + step + THEME_CHOICES.length) % THEME_CHOICES.length];
        setChoice(next);
        (e.currentTarget.querySelector(`[data-value="${next}"]`) as HTMLElement | null)?.focus();
      }}
    >
      {THEME_CHOICES.map((value) => {
        const Icon = ICON[value];
        const checked = choice === value;
        return (
          <button
            key={value}
            type="button"
            role="radio"
            aria-checked={checked}
            aria-label={t(`site.theme.${value}`)}
            title={t(`site.theme.${value}`)}
            data-value={value}
            tabIndex={checked ? 0 : -1}
            onClick={() => setChoice(value)}
            className={cn(
              "inline-flex size-7 items-center justify-center rounded-full transition-colors focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
              tone === "hero"
                ? checked
                  ? "bg-hero-border text-hero-foreground"
                  : "text-hero-muted hover:text-hero-foreground"
                : checked
                  ? "bg-surface-hover text-foreground"
                  : "text-muted-foreground hover:text-foreground",
            )}
          >
            <Icon className="size-3.5" aria-hidden />
          </button>
        );
      })}
    </div>
  );
}
